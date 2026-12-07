import asyncio
import io
import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from PIL import Image

import captchaly_manager
import process_manager
from bot import (
    BRAND_NAME,
    LOCAL_LOGO_PATH,
    CaptchalyKeyModal,
    ControlPanelView,
    PoolManageView,
    build_pool_status_embed,
    create_bot_from_env,
)
from captchaly_manager import (
    CaptchalyConfigManager,
    CaptchalyVerifyResult,
    _parse_balance_payload,
    detect_neuraself_dir,
    mask_api_key,
    parse_bulk_keys,
)
from dashboard_renderer import render_dashboard_png_bytes
from process_manager import (
    DEFAULT_TARGET_COMMAND,
    TerminalBuffer,
    VPSProcessManager,
)


class TestTerminalBuffer(unittest.TestCase):
    def test_ansi_and_carriage_return_cleaning(self) -> None:
        buf = TerminalBuffer()
        buf.feed(
            "\x1b[1;34mDownloading...\x1b[0m\r"
            "\x1b[2KDownloading 50%\r"
            "\x1b[2KDownloading 100%\r\n"
            "\x1b[1;32mInstalled rich!\x1b[0m\r\n"
        )
        log = buf.get_full_log()
        self.assertEqual(log, "Downloading 100%\nInstalled rich!")

    def test_default_command_exact_match(self) -> None:
        expected = (
            "apt update && apt install -y python3-venv python3-full && "
            "cd /home/noir/neuraself && python3 -m venv venv && "
            "source venv/bin/activate && pip install rich && python3 neura_setup.py"
        )
        self.assertEqual(DEFAULT_TARGET_COMMAND, expected)
        self.assertEqual(
            detect_neuraself_dir(DEFAULT_TARGET_COMMAND),
            Path("/home/noir/neuraself"),
        )


class TestUnlimitedCaptchalyVault(unittest.IsolatedAsyncioTestCase):
    def test_parse_bulk_keys(self) -> None:
        raw = """
        1. cap_key_alpha_0001
        2) "cap_key_beta_0002"
        - cap_key_gamma_0003, cap_key_delta_0004
        cap_key_alpha_0001
        """
        parsed = parse_bulk_keys(raw)
        self.assertEqual(
            parsed,
            [
                "cap_key_alpha_0001",
                "cap_key_beta_0002",
                "cap_key_gamma_0003",
                "cap_key_delta_0004",
            ],
        )

    async def test_unlimited_keys_and_auto_remove_empty_keys(self) -> None:
        """
        Verifies:
        1. Unlimited keys (>10, e.g. 25 keys) can be saved without cap.
        2. Empty ($0.00) or invalid keys are discarded automatically.
        3. On 1-minute check, while Key #1 has $0.05 credits, it stays untouched.
        4. When Key #1 hits $0.00 (and Key #2 is also $0.00), both are AUTOMATICALLY
           REMOVED from the pool and Key #3 becomes active across all settings*.json files.
        5. Updating/reloading manager from disk preserves all remaining keys untouched.
        """
        fake_balances = {
            "key_01_aaaa": 0.10,
            "key_02_bbbb": 0.10,
            "key_03_cccc": 0.10,
            "key_empty_00": 0.00,
            "key_bad_xxxx": -1.0,
        }
        for i in range(4, 26):
            fake_balances[f"key_{i:02d}_zzzz"] = 0.10

        async def fake_verify(api_key: str, timeout_sec: float = 8.0) -> CaptchalyVerifyResult:
            bal = fake_balances.get(api_key)
            if bal is None or bal < 0:
                return CaptchalyVerifyResult(valid=False, error="HTTP 401")
            return CaptchalyVerifyResult(valid=True, balance=bal)

        with tempfile.TemporaryDirectory() as tmpdir:
            base = Path(tmpdir)
            cfg_dir = base / "config"
            cfg_dir.mkdir(parents=True)

            for fname in ("settings.json", "settings_100001.json", "settings_100002.json"):
                (cfg_dir / fname).write_text(
                    json.dumps(
                        {
                            "security": {
                                "enabled": True,
                                "captcha_solver": {
                                    "enabled": True,
                                    "service": "Captchaly",
                                    "captchaly_api_key": "",
                                },
                            }
                        }
                    ),
                    encoding="utf-8",
                )

            with patch.object(captchaly_manager, "verify_captchaly_key", side_effect=fake_verify):
                mgr = CaptchalyConfigManager(base)

                # Step 1: Add 1 key first
                res1 = await mgr.add_keys_bulk(["key_01_aaaa"])
                self.assertEqual(res1.total_pool_size, 1)
                self.assertEqual(res1.active_key, "key_01_aaaa")

                # Step 2: Bulk-add 24 more valid keys + 1 empty + 1 invalid -> 25 total keys!
                batch = ["key_empty_00", "key_bad_xxxx", "key_02_bbbb", "key_03_cccc"] + [
                    f"key_{i:02d}_zzzz" for i in range(4, 26)
                ]
                res2 = await mgr.add_keys_bulk(batch)
                self.assertEqual(res2.total_pool_size, 25)
                self.assertEqual(res2.removed_empty_or_invalid, 2)
                self.assertEqual(mgr.active_key, "key_01_aaaa")
                self.assertAlmostEqual(mgr.total_pool_credits(), 2.50)

                # Step 3: Key #1 at $0.05 -> stays active, NOT removed!
                fake_balances["key_01_aaaa"] = 0.05
                rot_keep = await mgr.check_and_rotate(force=True)
                self.assertFalse(rot_keep.rotated)
                self.assertEqual(len(mgr.pool), 25)
                self.assertEqual(mgr.active_key, "key_01_aaaa")

                # Step 4: Key #1 hits $0.00 AND Key #2 hits $0.00 -> BOTH auto-removed, Key #3 active!
                fake_balances["key_01_aaaa"] = 0.0
                fake_balances["key_02_bbbb"] = 0.0
                rot_switch = await mgr.check_and_rotate(force=True)
                self.assertTrue(rot_switch.rotated)
                self.assertEqual(rot_switch.removed_count, 2)
                self.assertEqual(rot_switch.remaining_keys, 23)
                self.assertEqual(rot_switch.new_key, "key_03_cccc")
                self.assertFalse(any(e.key == "key_01_aaaa" for e in mgr.pool))
                self.assertFalse(any(e.key == "key_02_bbbb" for e in mgr.pool))

                for fname in ("settings.json", "settings_100001.json", "settings_100002.json"):
                    doc = json.loads((cfg_dir / fname).read_text())
                    self.assertEqual(
                        doc["security"]["captcha_solver"]["captchaly_api_key"],
                        "key_03_cccc",
                    )

                # Step 5: Simulate bot update/restart -> all 23 saved keys & active key preserved!
                mgr_after_update = CaptchalyConfigManager(base)
                self.assertEqual(len(mgr_after_update.pool), 23)
                self.assertEqual(mgr_after_update.active_key, "key_03_cccc")

    async def test_live_running_node_auto_reloads_with_new_key_on_rotation(self) -> None:
        balances = {"k1_live": 0.10, "k2_live": 0.10}

        async def fake_verify(api_key: str, timeout_sec: float = 8.0) -> CaptchalyVerifyResult:
            return CaptchalyVerifyResult(valid=True, balance=balances[api_key])

        with tempfile.TemporaryDirectory() as tmpdir:
            base = Path(tmpdir)
            cfg_dir = base / "config"
            cfg_dir.mkdir(parents=True)
            (cfg_dir / "settings.json").write_text(
                json.dumps({"security": {"captchaly_api_key": ""}}),
                encoding="utf-8",
            )
            loaded_key_log = base / "loaded_key.txt"
            runner_py = base / "mock_neura.py"
            runner_py.write_text(
                f"""import json, time
cfg = json.load(open({str(cfg_dir / 'settings.json')!r}))
with open({str(loaded_key_log)!r}, "w") as f:
    f.write(cfg["security"]["captchaly_api_key"])
print("MOCK_LIVE", flush=True)
while True:
    time.sleep(0.2)
""",
                encoding="utf-8",
            )

            with patch.object(captchaly_manager, "verify_captchaly_key", side_effect=fake_verify):
                from bot import VPSControllerBot

                mgr = VPSProcessManager(command=f"python3 {runner_py}", auto_confirm=True)
                cap = CaptchalyConfigManager(base)
                controller = VPSControllerBot(
                    manager=mgr,
                    captchaly=cap,
                    allowed_user_ids=set(),
                    enable_message_content=False,
                )
                try:
                    await cap.add_keys_bulk(["k1_live", "k2_live"])
                    await mgr.start()
                    for _ in range(30):
                        if loaded_key_log.exists() and loaded_key_log.read_text() == "k1_live":
                            break
                        await asyncio.sleep(0.1)
                    self.assertEqual(loaded_key_log.read_text(), "k1_live")

                    balances["k1_live"] = 0.0
                    rot = await cap.check_and_rotate(force=True)
                    self.assertTrue(rot.rotated)
                    self.assertEqual(len(cap.pool), 1)
                    await controller.handle_rotation_event(rot)

                    for _ in range(30):
                        if loaded_key_log.read_text() == "k2_live":
                            break
                        await asyncio.sleep(0.1)
                    self.assertEqual(loaded_key_log.read_text(), "k2_live")
                    self.assertTrue(mgr.is_running)
                finally:
                    await controller.close()

    def test_balance_payload_parsing(self) -> None:
        valid, bal, err = _parse_balance_payload('{"balance": 0.10}')
        self.assertTrue(valid)
        self.assertAlmostEqual(bal, 0.10)
        self.assertIsNone(err)
        self.assertEqual(mask_api_key("cap_123456789"), "••••6789")


class TestVPSProcessManager(unittest.IsolatedAsyncioTestCase):
    async def test_yn_gets_n_and_everything_else_gets_enter_even_in_restricted_docker(
        self,
    ) -> None:
        repo_venv_activate = (
            Path(__file__).resolve().parent.parent / ".venv" / "bin" / "activate"
        )

        with tempfile.TemporaryDirectory() as tmpdir:
            setup_script = Path(tmpdir) / "neura_setup.py"
            child_pid_file = Path(tmpdir) / "child.pid"

            setup_script.write_text(
                f"""import subprocess, sys, time
from rich.console import Console
from rich.panel import Panel
from rich.prompt import Confirm, Prompt

console = Console()

if Confirm.ask("1. Reconfigure existing settings?") is not False:
    sys.exit(11)

console.print(Panel("Do you want to reset saved account? (y/n)\\nDefault: keep current", title="Setup"))
ans2 = console.input("> ").strip().lower()
if ans2 != "n":
    sys.exit(12)

ans3 = input("3. Edit webhook settings? (y/n): ").strip().lower()
if ans3 != "n":
    sys.exit(13)

ans4 = console.input("[bold cyan]4. Add extra account? [Y/N]: [/bold cyan]").strip().lower()
if ans4 != "n":
    sys.exit(14)

ans5 = input("5. Press Enter to continue...")
if ans5 != "":
    sys.exit(15)

ans6 = input("6. Overwrite config? (yes/no): ").strip().lower()
if ans6 != "n":
    sys.exit(16)

region = Prompt.ask("7. Region", default="mumbai")
if region != "mumbai":
    sys.exit(17)

extra = input("8. Optional delay [leave blank]: ")
if extra != "":
    sys.exit(18)

child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"])
with open({str(child_pid_file)!r}, "w") as f:
    f.write(str(child.pid))

console.print("[bold green]NEURA_RUNNING_OK[/bold green]")
while True:
    time.sleep(0.2)
""",
                encoding="utf-8",
            )

            cmd = f"cd {tmpdir} && source {repo_venv_activate} && python3 neura_setup.py"
            manager = VPSProcessManager(command=cmd, auto_confirm=True)
            self.assertEqual(manager.auto_yn_value, "n")

            with patch.object(
                process_manager, "is_pty_waiting_on_stdin", return_value=False
            ):
                started = await manager.start()
                self.assertTrue(started)

                deadline = time.time() + 14.0
                while time.time() < deadline:
                    if "NEURA_RUNNING_OK" in manager.buffer.get_full_log():
                        break
                    if not manager.is_running:
                        self.fail(
                            f"Process exited prematurely with code {manager.exit_code}!\n"
                            f"Logs:\n{manager.buffer.get_full_log()}"
                        )
                    await asyncio.sleep(0.15)

                self.assertIn("NEURA_RUNNING_OK", manager.buffer.get_full_log())
                self.assertTrue(manager.is_running)
                self.assertGreaterEqual(manager.auto_answers_count, 8)

                self.assertTrue(child_pid_file.exists())
                grandchild_pid = int(child_pid_file.read_text().strip())
                os.kill(grandchild_pid, 0)

                stopped = await manager.stop()
                self.assertTrue(stopped)
                self.assertFalse(manager.is_running)
                self.assertTrue(manager.stopped_by_user)

                await asyncio.sleep(0.1)
                with self.assertRaises(ProcessLookupError):
                    os.kill(grandchild_pid, 0)

    async def test_custom_input_loop_guard_and_manual_send(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            script = Path(tmpdir) / "ask_token.py"
            script.write_text(
                """import sys
while True:
    val = input("Enter secret API token: ").strip()
    if val and val.lower() != "n":
        print(f"TOKEN_ACCEPTED:{val}", flush=True)
        sys.exit(0)
    print("Invalid token, cannot be empty!", flush=True)
""",
                encoding="utf-8",
            )

            manager = VPSProcessManager(command=f"python3 {script}", auto_confirm=True)
            await manager.start()

            deadline = time.time() + 10.0
            while time.time() < deadline:
                if manager.waiting_for_manual_input:
                    break
                await asyncio.sleep(0.15)

            self.assertTrue(manager.waiting_for_manual_input)
            self.assertTrue(manager.is_running)

            sent = manager.send_input("my_real_token_999")
            self.assertTrue(sent)

            deadline = time.time() + 4.0
            while time.time() < deadline and manager.is_running:
                await asyncio.sleep(0.1)

            self.assertFalse(manager.is_running)
            self.assertEqual(manager.exit_code, 0)
            self.assertIn(
                "TOKEN_ACCEPTED:my_real_token_999", manager.buffer.get_full_log()
            )


class TestDiscordBotAndBentoRenderer(unittest.IsolatedAsyncioTestCase):
    async def test_bento_renderer_no_clear_all_and_views(self) -> None:
        bot = create_bot_from_env(enable_message_content=False)
        try:
            self.assertEqual(BRAND_NAME, "Nexcord Digital Service")
            self.assertTrue(LOCAL_LOGO_PATH.is_file())
            self.assertTrue(
                (LOCAL_LOGO_PATH.parent / "nexcord_glass_bg.png").is_file()
            )

            cmd_names = {c.name for c in bot.commands}
            self.assertTrue(
                {"panel", "apikey", "start", "stop", "status"}.issubset(cmd_names)
            )

            view = ControlPanelView(bot)
            custom_ids = [
                child.custom_id
                for child in view.children
                if hasattr(child, "custom_id")
            ]
            self.assertEqual(
                custom_ids,
                [
                    "vps_panel:start",
                    "vps_panel:stop",
                    "vps_panel:restart",
                    "vps_panel:apikey",
                ],
            )

            pool_view = PoolManageView(bot)
            pool_labels = [
                comp.get("label", "")
                for row in pool_view.to_components()
                for comp in row["components"]
            ]
            # Verify NO 'Clear All' button exists anywhere!
            for lbl in pool_labels:
                self.assertNotIn("clear", lbl.lower())

            for v in (view, pool_view):
                for action_row in v.to_components():
                    for component in action_row["components"]:
                        self.assertNotIn("emoji", component)
                        self.assertTrue(component.get("label"))

            modal = CaptchalyKeyModal(bot)
            self.assertIn("Unlimited", modal.title)
            self.assertEqual(modal.api_keys_input.max_length, 4000)

            pool_embed = build_pool_status_embed(bot.captchaly)
            self.assertIn("Unlimited", pool_embed.title)

            # Verify Graphical Bento-Glass Dashboard renders crisp 1280x720 PNG
            png_standby = render_dashboard_png_bytes(bot.manager, bot.captchaly)
            img = Image.open(io.BytesIO(png_standby))
            self.assertEqual(img.size, (1280, 720))
            self.assertEqual(img.mode, "RGBA")

            png_reboot = render_dashboard_png_bytes(
                bot.manager, bot.captchaly, restarting=True
            )
            img2 = Image.open(io.BytesIO(png_reboot))
            self.assertEqual(img2.size, (1280, 720))
        finally:
            await bot.close()


if __name__ == "__main__":
    unittest.main()
