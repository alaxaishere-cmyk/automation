import asyncio
import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

import captchaly_manager
import process_manager
from bot import (
    BRAND_NAME,
    LOCAL_LOGO_PATH,
    NEXCORD_BANNER_URL,
    NEXCORD_LOGO_URL,
    CaptchalyKeyModal,
    ControlPanelView,
    PoolManageView,
    build_panel_embed,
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


class TestCaptchalyPoolRotation(unittest.IsolatedAsyncioTestCase):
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

    async def test_bulk_pool_max_10_and_auto_switch_on_zero_credits(self) -> None:
        """
        End-to-end simulation of the 10-key pool:
        1. User first adds 1 API key ($0.10) -> synced across all settings*.json files.
        2. User bulk-adds more keys (testing >10 cap & invalid key filtering).
        3. 1-minute watchdog checks Key #1: while $0.06 > threshold, keeps Key #1.
        4. Key #1 hits $0.00 and Key #2 is also $0.00 -> watchdog skips Key #2 and
           auto-switches all account configs to Key #3 ($0.10)!
        5. Pool state persists across manager restarts.
        """
        fake_balances = {
            "key_01_aaaa": 0.10,
            "key_02_bbbb": 0.10,
            "key_03_cccc": 0.10,
            "key_bad_xxxx": -1.0,  # invalid
        }
        for i in range(4, 13):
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

            # Create settings.json + 2 per-account settings_<id>.json + unrelated accounts.json
            (cfg_dir / "settings.json").write_text(
                json.dumps(
                    {
                        "security": {
                            "enabled": True,
                            "captcha_solver": {
                                "enabled": True,
                                "service": "Captchaly",
                                "captchaly_api_key": "",
                                "twocaptcha_api_key": "keep_untouched",
                            },
                        }
                    }
                ),
                encoding="utf-8",
            )
            (cfg_dir / "settings_100001.json").write_text(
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
            (cfg_dir / "settings_100002.json").write_text(
                json.dumps({"security": {"enabled": True}}),
                encoding="utf-8",
            )
            (cfg_dir / "accounts.json").write_text(
                json.dumps({"tokens": ["tok1"]}), encoding="utf-8"
            )

            with patch.object(captchaly_manager, "verify_captchaly_key", side_effect=fake_verify):
                mgr = CaptchalyConfigManager(base, max_keys=10)
                self.assertEqual(mgr.format_panel_pill(), "`0/10 KEYS`")

                # Step 1: User adds 1 key first ($0.10)
                res1 = await mgr.add_keys_bulk(["key_01_aaaa"])
                self.assertEqual(res1.total_pool_size, 1)
                self.assertEqual(res1.active_key, "key_01_aaaa")
                self.assertEqual(mgr.format_panel_pill(), "`$0.10 · 1/1`")

                # Verify written to all 3 settings*.json files
                for fname in ("settings.json", "settings_100001.json", "settings_100002.json"):
                    doc = json.loads((cfg_dir / fname).read_text())
                    self.assertEqual(
                        doc["security"]["captcha_solver"]["captchaly_api_key"],
                        "key_01_aaaa",
                    )

                # Step 2: User bulk-pastes 12 more keys (1 invalid + 11 valid -> capped at 10 total!)
                more_keys = ["key_bad_xxxx", "key_02_bbbb", "key_03_cccc"] + [
                    f"key_{i:02d}_zzzz" for i in range(4, 13)
                ]
                res2 = await mgr.add_keys_bulk(more_keys)
                self.assertEqual(res2.total_pool_size, 10)
                self.assertEqual(len(res2.invalid_keys), 1)
                self.assertEqual(res2.skipped_over_limit, 2)
                self.assertEqual(mgr.active_key, "key_01_aaaa")
                self.assertFalse(res2.switched_active)  # Key #1 is still healthy!
                self.assertEqual(mgr.format_panel_pill(), "`$0.10 · 10/10`")

                # Step 3: 1 minute later, Key #1 has $0.05 left -> stays on Key #1!
                fake_balances["key_01_aaaa"] = 0.05
                rot_ok = await mgr.check_and_rotate(force=True)
                self.assertFalse(rot_ok.rotated)
                self.assertEqual(mgr.active_key, "key_01_aaaa")
                self.assertEqual(mgr.format_panel_pill(), "`$0.05 · 10/10`")

                # Step 4: Key #1 drops to $0.00 AND Key #2 is also $0.00 -> must switch to Key #3 ($0.10)!
                fake_balances["key_01_aaaa"] = 0.0
                fake_balances["key_02_bbbb"] = 0.0
                rot_switch = await mgr.check_and_rotate(force=True)
                self.assertTrue(rot_switch.rotated)
                self.assertEqual(rot_switch.previous_key, "key_01_aaaa")
                self.assertEqual(rot_switch.new_key, "key_03_cccc")
                self.assertEqual(rot_switch.new_slot, 3)
                self.assertEqual(rot_switch.funded_keys, 8)
                self.assertEqual(mgr.format_panel_pill(), "`$0.10 · 8/10`")

                # Verify all 3 settings*.json files now contain Key #3!
                for fname in ("settings.json", "settings_100001.json", "settings_100002.json"):
                    doc = json.loads((cfg_dir / fname).read_text())
                    self.assertEqual(
                        doc["security"]["captcha_solver"]["captchaly_api_key"],
                        "key_03_cccc",
                    )
                # Unrelated accounts.json untouched
                self.assertEqual(
                    json.loads((cfg_dir / "accounts.json").read_text()),
                    {"tokens": ["tok1"]},
                )

                # Step 5: Reload manager from disk -> pool & active key persist!
                mgr_reloaded = CaptchalyConfigManager(base, max_keys=10)
                self.assertEqual(len(mgr_reloaded.pool), 10)
                self.assertEqual(mgr_reloaded.active_key, "key_03_cccc")

                # Step 6: Eviction of exhausted slots when adding a brand new key at 10/10
                fake_balances["key_99_fresh"] = 0.10
                res3 = await mgr_reloaded.add_keys_bulk(["key_99_fresh"])
                self.assertEqual(res3.total_pool_size, 10)
                self.assertEqual(res3.skipped_over_limit, 0)
                self.assertTrue(any(e.key == "key_99_fresh" for e in mgr_reloaded.pool))

    def test_balance_payload_parsing(self) -> None:
        valid, bal, err = _parse_balance_payload('{"balance": 0.10}')
        self.assertTrue(valid)
        self.assertAlmostEqual(bal, 0.10)
        self.assertIsNone(err)

        valid2, bal2, err2 = _parse_balance_payload('{"error": "Invalid API key"}')
        self.assertFalse(valid2)
        self.assertIsNone(bal2)
        self.assertIn("Invalid", err2)
        self.assertEqual(mask_api_key("cap_123456789"), "••••6789")

    async def test_live_running_node_auto_reloads_with_new_key_on_rotation(self) -> None:
        """
        Verifies that when a running node's active API key runs out of $0.10 credits,
        rotation writes Key #2 to settings.json AND restarts the running process so
        the live process in RAM actually loads Key #2!
        """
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
                mgr = VPSProcessManager(command=f"python3 {runner_py}", auto_confirm=True)
                cap = CaptchalyConfigManager(base, max_keys=10)
                bot = captchaly_manager  # unused alias check
                from bot import VPSControllerBot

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

                    # Drain Key #1 to $0.00 -> trigger rotation + live node reload
                    balances["k1_live"] = 0.0
                    rot = await cap.check_and_rotate(force=True)
                    self.assertTrue(rot.rotated)
                    await controller.handle_rotation_event(rot)

                    for _ in range(30):
                        if loaded_key_log.read_text() == "k2_live":
                            break
                        await asyncio.sleep(0.1)
                    self.assertEqual(loaded_key_log.read_text(), "k2_live")
                    self.assertTrue(mgr.is_running)
                finally:
                    await controller.close()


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


class TestDiscordBotComponents(unittest.IsolatedAsyncioTestCase):
    async def test_bot_views_modals_embeds_and_commands(self) -> None:
        bot = create_bot_from_env(enable_message_content=False)
        try:
            self.assertEqual(bot.manager.auto_yn_value, "n")
            cmd_names = {c.name for c in bot.commands}
            self.assertTrue(
                {"panel", "apikey", "start", "stop", "status"}.issubset(cmd_names)
            )

            view = ControlPanelView(bot)
            self.assertIsNone(view.timeout)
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

            for v in (view, PoolManageView(bot)):
                for action_row in v.to_components():
                    for component in action_row["components"]:
                        self.assertNotIn("emoji", component)
                        self.assertTrue(component.get("label"))

            modal = CaptchalyKeyModal(bot)
            self.assertIn("Captchaly API Pool", modal.title)
            self.assertLessEqual(len(modal.api_keys_input.label), 45)

            pool_embed = build_pool_status_embed(bot.captchaly)
            self.assertIn("Captchaly API Pool", pool_embed.title)

            bot.manager.buffer.feed("SECRET_RAW_TERMINAL_LOG_LINE\r\n")
            embed = build_panel_embed(bot.manager, captchaly=bot.captchaly)
            self.assertEqual(BRAND_NAME, "Nexcord Digital Service")
            self.assertTrue(LOCAL_LOGO_PATH.is_file())
            self.assertTrue(
                (LOCAL_LOGO_PATH.parent / "nexcord_banner.png").is_file()
            )
            self.assertEqual(embed.title, "Cloud Control Suite")
            self.assertEqual(embed.author.name, "NEXCORD DIGITAL SERVICE")
            self.assertIn("Nexcord Digital Service", embed.footer.text)
            self.assertIsNone(embed.thumbnail.url)
            self.assertEqual(embed.image.url, NEXCORD_BANNER_URL)
            self.assertEqual(embed.author.icon_url, NEXCORD_LOGO_URL)
            self.assertNotIn("neura_setup.py", embed.description)
            self.assertNotIn("SECRET_RAW_TERMINAL_LOG_LINE", embed.description)
            self.assertEqual(len(embed.fields), 6)
            field_names = [f.name for f in embed.fields]
            self.assertIn("Captchaly", field_names)
            for field in embed.fields:
                self.assertLessEqual(len(field.name), 12)
                self.assertNotIn("\n", field.value)

            reboot_embed = build_panel_embed(
                bot.manager, captchaly=bot.captchaly, restarting=True
            )
            self.assertIn("Rebooting", reboot_embed.description)
        finally:
            await bot.close()


if __name__ == "__main__":
    unittest.main()
