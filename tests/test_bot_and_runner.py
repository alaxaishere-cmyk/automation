import asyncio
import base64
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
from accounts_manager import (
    NeuraAccountsManager,
    extract_user_id_from_token,
    mask_discord_token,
    parse_bulk_account_lines,
)
from backup_manager import create_backup_zip, restore_backup_zip
from bot import (
    BRAND_NAME,
    LOCAL_LOGO_PATH,
    AccountVaultView,
    AddAccountsModal,
    CaptchalyKeyModal,
    ControlPanelView,
    PoolManageView,
    SetChannelsModal,
    build_accounts_status_embed,
    build_pool_status_embed,
    create_bot_from_env,
    extract_captcha_events,
)
from owo_logger import (
    OWO_BOT_ID,
    OwologsStore,
    normalise_dm_event,
    parse_transfer,
    read_dm_events,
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


def _make_fake_discord_token(uid: str, suffix: str = "secret_hmac_xyz12345") -> str:
    b64_uid = base64.urlsafe_b64encode(uid.encode("ascii")).decode("ascii").rstrip("=")
    return f"{b64_uid}.G1a2b3.{suffix}"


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


class TestNeuraAccountsManager(unittest.IsolatedAsyncioTestCase):
    def test_token_uid_extraction_and_flexible_parsing(self) -> None:
        tok1 = _make_fake_discord_token("1344685549176225912", "aaaa1111bbbb2222")
        tok2 = _make_fake_discord_token("1413976491439554631", "cccc3333dddd4444")
        tok3 = _make_fake_discord_token("1551836632217550878", "eeee5555ffff6666")

        self.assertEqual(extract_user_id_from_token(tok1), "1344685549176225912")
        self.assertIn("••••", mask_discord_token(tok1))

        raw_lines = f"""
        1. {tok1}
        2) {tok2} : 123456789012345678
        vip_main | {tok3} | 987654321098765432 111222333444555666
        CP_ShouldBeRejectedAsCaptchalyKey1234567890
        too_short
        """
        parsed, invalid = parse_bulk_account_lines(raw_lines)
        self.assertEqual(len(parsed), 3)
        self.assertEqual(invalid, 2)
        self.assertEqual(parsed[0].user_id, "1344685549176225912")
        self.assertEqual(parsed[0].channels, [])
        self.assertEqual(parsed[1].channels, ["123456789012345678"])
        self.assertEqual(parsed[2].name, "vip_main")
        self.assertEqual(
            parsed[2].channels, ["987654321098765432", "111222333444555666"]
        )

    async def test_bulk_add_channel_inheritance_uid_update_toggle_and_remove(self) -> None:
        tok1 = _make_fake_discord_token("1344685549176225912", "initial_secret_1111")
        tok1_refreshed = _make_fake_discord_token(
            "1344685549176225912", "refreshed_secret_9999"
        )
        tok2 = _make_fake_discord_token("1413976491439554631", "second_secret_2222")
        tok3 = _make_fake_discord_token("1551836632217550878", "third_secret_3333")

        with tempfile.TemporaryDirectory() as tmpdir:
            base = Path(tmpdir)
            cfg = base / "config"
            cfg.mkdir(parents=True)

            # Seed template settings.json
            (cfg / "settings.json").write_text(
                json.dumps(
                    {
                        "core": {"monitor_bot_id": "408785106942164992", "prefix": "owo"},
                        "security": {
                            "enabled": True,
                            "captcha_solver": {
                                "enabled": True,
                                "service": "Captchaly",
                                "captchaly_api_key": "",
                            },
                        },
                    }
                ),
                encoding="utf-8",
            )

            mgr = NeuraAccountsManager(base)

            # 1. Add first account with explicit grind channel
            res1 = await mgr.add_accounts_bulk(
                raw_tokens_text=tok1,
                default_channels_raw="777888999000111222",
                active_captchaly_key="CP_LiveKey_01",
            )
            self.assertEqual(res1.added, 1)
            self.assertEqual(res1.provisioned_settings, 1)

            # Verify settings_<uid>.json was auto-created with active Captchaly key
            u1_cfg = json.loads((cfg / "settings_1344685549176225912.json").read_text())
            self.assertEqual(
                u1_cfg["security"]["captcha_solver"]["captchaly_api_key"],
                "CP_LiveKey_01",
            )

            # 2. Add tok2 & tok3 WITHOUT specifying channels -> auto-inherits 777888999000111222!
            res2 = await mgr.add_accounts_bulk(
                raw_tokens_text=f"{tok2}\n{tok3}",
                default_channels_raw="",
                active_captchaly_key="CP_LiveKey_01",
            )
            self.assertEqual(res2.added, 2)
            self.assertEqual(res2.total_accounts, 3)
            self.assertEqual(res2.inherited_channels, ["777888999000111222"])

            saved = mgr.load_accounts()
            self.assertEqual(
                [a["name"] for a in saved], ["acc1", "acc2", "acc3"]
            )
            self.assertEqual(saved[1]["channels"], ["777888999000111222"])
            self.assertIsNone(saved[1]["proxy_id"])
            self.assertTrue(saved[1]["enabled"])

            # 3. Paste refreshed token for UID 1 -> updates acc1 in-place without duplicating!
            res3 = await mgr.add_accounts_bulk(raw_tokens_text=tok1_refreshed)
            self.assertEqual(res3.added, 0)
            self.assertEqual(res3.updated, 1)
            self.assertEqual(res3.total_accounts, 3)
            self.assertEqual(mgr.load_accounts()[0]["token"], tok1_refreshed)

            # 4. Toggle acc2 OFF
            toggled = await mgr.toggle_account(1)
            self.assertEqual(toggled, ("acc2", False))
            self.assertEqual(mgr.counts(), (2, 3))

            # 5. Update channels for specific accounts ("1,3")
            upd_cnt, chans = await mgr.update_channels("555666777888999000", "1,3")
            self.assertEqual(upd_cnt, 2)
            self.assertEqual(chans, ["555666777888999000"])
            self.assertEqual(mgr.load_accounts()[0]["channels"], ["555666777888999000"])
            self.assertEqual(mgr.load_accounts()[1]["channels"], ["777888999000111222"])

            # 6. Remove ONLY acc2 -> acc1 and acc3 stay 100% intact!
            removed = await mgr.remove_account(1)
            self.assertIsNotNone(removed)
            self.assertEqual(removed["name"], "acc2")
            remaining_names = [a["name"] for a in mgr.load_accounts()]
            self.assertEqual(remaining_names, ["acc1", "acc3"])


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

                res1 = await mgr.add_keys_bulk(["key_01_aaaa"])
                self.assertEqual(res1.total_pool_size, 1)
                self.assertEqual(res1.active_key, "key_01_aaaa")

                batch = ["key_empty_00", "key_bad_xxxx", "key_02_bbbb", "key_03_cccc"] + [
                    f"key_{i:02d}_zzzz" for i in range(4, 26)
                ]
                res2 = await mgr.add_keys_bulk(batch)
                self.assertEqual(res2.total_pool_size, 25)
                self.assertEqual(res2.removed_empty_or_invalid, 2)
                self.assertEqual(mgr.active_key, "key_01_aaaa")
                self.assertAlmostEqual(mgr.total_pool_credits(), 2.50)

                fake_balances["key_01_aaaa"] = 0.05
                rot_keep = await mgr.check_and_rotate(force=True)
                self.assertFalse(rot_keep.rotated)
                self.assertEqual(len(mgr.pool), 25)

                fake_balances["key_01_aaaa"] = 0.0
                fake_balances["key_02_bbbb"] = 0.0
                rot_switch = await mgr.check_and_rotate(force=True)
                self.assertTrue(rot_switch.rotated)
                self.assertEqual(rot_switch.removed_count, 2)
                self.assertEqual(rot_switch.remaining_keys, 23)
                self.assertEqual(rot_switch.new_key, "key_03_cccc")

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
                acc_mgr = NeuraAccountsManager(base)
                controller = VPSControllerBot(
                    manager=mgr,
                    captchaly=cap,
                    accounts_mgr=acc_mgr,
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

            activate = repo_venv_activate
            if not activate.exists():  # sandbox/CI mein repo .venv nahi hota -> stub activate
                activate = Path(tmpdir) / "activate"
                activate.write_text("# stub activate\n", encoding="utf-8")
            cmd = f"cd {tmpdir} && source {activate} && python3 neura_setup.py"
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
    async def test_bento_renderer_accounts_vault_and_views(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            (base / "config").mkdir()
            tok = _make_fake_discord_token("1344685549176225912")
            (base / "config" / "accounts.json").write_text(
                json.dumps(
                    {
                        "accounts": [
                            {
                                "name": "acc1",
                                "token": tok,
                                "channels": ["123456789012345678"],
                                "enabled": True,
                                "proxy_id": None,
                            }
                        ]
                    }
                ),
                encoding="utf-8",
            )

            with patch.dict(
                os.environ,
                {"TARGET_COMMAND": f"cd {base} && python3 neura_setup.py"},
            ):
                bot = create_bot_from_env(enable_message_content=False)
                try:
                    self.assertEqual(BRAND_NAME, "Nexcord Digital Service")
                    self.assertTrue(LOCAL_LOGO_PATH.is_file())

                    cmd_names = {c.name for c in bot.commands}
                    self.assertTrue(
                        {
                            "panel",
                            "accounts",
                            "apikey",
                            "backup",
                            "restore",
                            "start",
                            "stop",
                            "status",
                        }.issubset(cmd_names)
                    )
                    slash_names = {c.name for c in bot.tree.get_commands()}
                    self.assertIn("restore", slash_names)
                    self.assertIn("backup", slash_names)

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
                            "vps_panel:accounts",
                            "vps_panel:apikey",
                            "vps_panel:token",
                            "vps_panel:cookie",
                        ],
                    )

                    acc_view = AccountVaultView(bot)
                    pool_view = PoolManageView(bot)

                    for v in (view, acc_view, pool_view):
                        for action_row in v.to_components():
                            for component in action_row["components"]:
                                self.assertNotIn("emoji", component)
                                if "label" in component:
                                    self.assertNotIn("clear", component["label"].lower())

                    for modal_cls in (AddAccountsModal, SetChannelsModal, CaptchalyKeyModal):
                        m = modal_cls(bot)
                        self.assertLessEqual(len(m.title), 45)
                        for child in m.children:
                            self.assertLessEqual(len(child.label), 45)

                    acc_embed = build_accounts_status_embed(bot.accounts_mgr)
                    self.assertIn("1/1 Active", acc_embed.title)

                    pool_embed = build_pool_status_embed(bot.captchaly)
                    self.assertIn("Unlimited", pool_embed.title)

                    png_bytes = render_dashboard_png_bytes(
                        bot.manager, bot.captchaly, False, bot.accounts_mgr
                    )
                    img = Image.open(io.BytesIO(png_bytes))
                    self.assertEqual(img.size, (1280, 720))
                    self.assertEqual(img.mode, "RGBA")
                finally:
                    await bot.close()


class TestCloudBackupAndMigration(unittest.IsolatedAsyncioTestCase):
    async def test_full_old_vps_to_new_vps_backup_and_restore(self) -> None:
        import zipfile

        tok1 = _make_fake_discord_token("1344685549176225912", "alpha_secret_111")
        tok2 = _make_fake_discord_token("1413976491439554631", "beta_secret_222")

        with tempfile.TemporaryDirectory() as old_vps_dir, tempfile.TemporaryDirectory() as new_vps_dir:
            old_base = Path(old_vps_dir)
            new_base = Path(new_vps_dir)

            (old_base / "config").mkdir(parents=True)
            (old_base / "data").mkdir(parents=True)

            # Populate Old VPS data: 2 accounts, Captchaly pool, settings, proxies, stats
            (old_base / ".nexcord_captchaly_pool.json").write_text(
                json.dumps(
                    {
                        "active_key": "CP_ActiveKey_vvhC",
                        "keys": [
                            {"key": "CP_ActiveKey_vvhC", "balance": 0.10, "status": "active"},
                            {"key": "CP_QueuedKey_xyz9", "balance": 0.10, "status": "ready"},
                        ],
                    }
                ),
                encoding="utf-8",
            )
            (old_base / "config" / "accounts.json").write_text(
                json.dumps(
                    {
                        "accounts": [
                            {
                                "name": "acc1",
                                "token": tok1,
                                "channels": ["123456789012345678"],
                                "enabled": True,
                                "proxy_id": None,
                            },
                            {
                                "name": "acc2",
                                "token": tok2,
                                "channels": ["123456789012345678"],
                                "enabled": True,
                                "proxy_id": None,
                            },
                        ]
                    }
                ),
                encoding="utf-8",
            )
            (old_base / "config" / "settings.json").write_text(
                json.dumps(
                    {
                        "core": {"prefix": "owo"},
                        "security": {
                            "enabled": False,
                            "captcha_solver": {
                                "enabled": False,
                                "service": "",
                                "captchaly_api_key": "",
                            },
                        },
                    }
                ),
                encoding="utf-8",
            )
            (old_base / "data" / "account_stats.json").write_text(
                json.dumps({"captchas_solved": 42}), encoding="utf-8"
            )

            # 1. Create backup ZIP from Old VPS
            bundle = create_backup_zip(old_base)
            self.assertEqual(bundle.accounts_total, 2)
            self.assertEqual(bundle.accounts_enabled, 2)
            self.assertEqual(bundle.captchaly_keys_count, 2)
            self.assertAlmostEqual(bundle.captchaly_total_usd, 0.20)
            self.assertTrue(bundle.filename.startswith("nexcord_backup_"))

            # Inject a malicious path-traversal entry to verify Zip-Slip is blocked
            tampered_buf = io.BytesIO(bundle.zip_bytes)
            out_buf = io.BytesIO()
            with zipfile.ZipFile(tampered_buf, "r") as zin, zipfile.ZipFile(
                out_buf, "w"
            ) as zout:
                for item in zin.infolist():
                    zout.writestr(item, zin.read(item.filename))
                zout.writestr("../evil_escape.json", '{"hacked": true}')

            # 2. Restore onto completely empty New VPS via bot.apply_restore_zip_bytes
            with patch.dict(
                os.environ,
                {"TARGET_COMMAND": f"cd {new_base} && python3 neura.py"},
            ):
                bot = create_bot_from_env(enable_message_content=False)
                try:
                    embed = await bot.apply_restore_zip_bytes(out_buf.getvalue())
                    self.assertIn("Restore Complete", embed.title)
                    self.assertEqual(bot.accounts_mgr.counts(), (2, 2))
                    self.assertEqual(len(bot.captchaly.pool), 2)
                    self.assertEqual(bot.captchaly.active_key, "CP_ActiveKey_vvhC")

                    # Verify Zip-Slip blocked
                    self.assertFalse((new_base.parent / "evil_escape.json").exists())

                    # Verify solver flags & active key were force-synced in restored settings.json
                    restored_s = json.loads(
                        (new_base / "config" / "settings.json").read_text()
                    )
                    self.assertTrue(restored_s["security"]["enabled"])
                    self.assertTrue(
                        restored_s["security"]["captcha_solver"]["enabled"]
                    )
                    self.assertEqual(
                        restored_s["security"]["captcha_solver"]["captchaly_api_key"],
                        "CP_ActiveKey_vvhC",
                    )

                    # Verify data stats also migrated
                    restored_stats = json.loads(
                        (new_base / "data" / "account_stats.json").read_text()
                    )
                    self.assertEqual(restored_stats["captchas_solved"], 42)
                finally:
                    await bot.close()


class CaptchaDmNotifierTests(unittest.TestCase):
    """Every captcha solve → exactly one DM, with no spam or duplicates."""

    def test_extract_detects_image_solves(self):
        lines = [
            "[SUCCESS] Captcha solved: AbCdE",
            "\x1b[32m[SUCCESS]\x1b[0m Captcha solved: vvhc",
            "AI Solver Answer: qwerty. Sending to OwO...",
        ]
        events = extract_captcha_events(lines)
        self.assertEqual([e["kind"] for e in events], ["image", "image", "image"])
        self.assertEqual(events[0]["code"], "abcde")
        self.assertEqual(events[1]["code"], "vvhc")
        self.assertEqual(events[2]["code"], "qwerty")
        self.assertNotIn("\x1b", events[1]["line"])

    def test_extract_detects_link_solves(self):
        lines = [
            "[SUCCESS] Captchaly solved hCaptcha successfully",
            "[SUCCESS] Verified detected in DM. Captcha solved successfully. Resuming...",
            "Captcha verified successfully, resuming grind",
        ]
        events = extract_captcha_events(lines)
        self.assertEqual(len(events), 3)
        self.assertTrue(all(e["kind"] == "link" for e in events))
        self.assertTrue(all(e["code"] is None for e in events))

    def test_extract_ignores_noise_and_blank(self):
        lines = [
            "",
            "Total solved captchas: 120",
            "Success rate 98% (49/50)",
            "Captcha solver loaded, waiting for captcha...",
            "Not Enough Funds",
        ]
        self.assertEqual(extract_captcha_events(lines), [])

    def test_buffer_tracks_new_lines_only(self):
        buf = TerminalBuffer(max_lines=20)
        buf.feed("booting\r\n")
        first_lines, cursor = buf.get_new_lines(0)
        self.assertEqual(first_lines, ["booting"])
        self.assertEqual(buf.get_new_lines(cursor), ([], cursor))

        buf.feed("[SUCCESS] Captcha solved: abcde\r\n")
        new_lines, cursor2 = buf.get_new_lines(cursor)
        self.assertEqual(new_lines, ["[SUCCESS] Captcha solved: abcde"])
        self.assertGreater(cursor2, cursor)

    def test_buffer_get_new_lines_safe_after_overflow(self):
        buf = TerminalBuffer(max_lines=5)
        for i in range(50):
            buf.feed(f"line {i}\r\n")
        lines, cursor = buf.get_new_lines(0)
        self.assertEqual(len(lines), 5)
        self.assertEqual(lines[-1], "line 49")
        self.assertEqual(buf.total_lines, 50)
        self.assertEqual(buf.get_new_lines(cursor)[0], [])

    def test_send_captcha_dm_sends_once_and_counts(self):
        async def runner():
            with tempfile.TemporaryDirectory() as tmp:
                old = os.environ.get("TARGET_COMMAND")
                os.environ["TARGET_COMMAND"] = f"cd {tmp} && python3 -c pass"
                os.environ["CHANNEL_ID"] = ""
                try:
                    bot = create_bot_from_env(enable_message_content=False)
                finally:
                    if old is None:
                        os.environ.pop("TARGET_COMMAND", None)
                    else:
                        os.environ["TARGET_COMMAND"] = old
                try:
                    sent = []

                    class _FakeUser:
                        id = 1556361490456649798

                        async def send(self, embed=None, **kwargs):
                            sent.append(embed)

                    bot.get_user = lambda uid: _FakeUser()
                    bot.captcha_dm_enabled = True
                    bot.captcha_dm_user_id = 1556361490456649798

                    ok = await bot.send_captcha_dm(
                        kind="image", code="abcde", raw_line="[SUCCESS] Captcha solved: abcde"
                    )
                    self.assertTrue(ok)
                    self.assertEqual(len(sent), 1)
                    self.assertEqual(bot.captcha_dm_total, 1)
                    self.assertIn("ABCDE", sent[0].description)

                    await bot.send_captcha_dm(kind="link")
                    self.assertEqual(len(sent), 2)
                    self.assertEqual(bot.captcha_dm_total, 2)
                finally:
                    await bot.close()

        asyncio.run(runner())

    def test_notifier_disabled_sends_nothing(self):
        async def runner():
            with tempfile.TemporaryDirectory() as tmp:
                old = os.environ.get("TARGET_COMMAND")
                os.environ["TARGET_COMMAND"] = f"cd {tmp} && python3 -c pass"
                try:
                    bot = create_bot_from_env(enable_message_content=False)
                finally:
                    if old is None:
                        os.environ.pop("TARGET_COMMAND", None)
                    else:
                        os.environ["TARGET_COMMAND"] = old
                try:
                    bot.captcha_dm_enabled = False
                    self.assertFalse(await bot.send_captcha_dm(kind="link"))
                finally:
                    await bot.close()

        asyncio.run(runner())


class OwologsTests(unittest.TestCase):
    """OwO cowoncy transfer logging (channel mirror + DM feed)."""

    @staticmethod
    def _names(event):
        return {k: event[k] for k in ("sender", "target", "amount")}

    def test_parse_transfer_variants(self):
        self.assertEqual(
            self._names(parse_transfer("**blue** sent **5,000** cowoncy to **tanziro**!")),
            {"sender": "blue", "target": "tanziro", "amount": 5000},
        )
        self.assertEqual(
            self._names(
                parse_transfer(
                    "**r0han_verma** gave **250** <:cowoncy:416043450337853441> to **acc_1**"
                )
            ),
            {"sender": "r0han_verma", "target": "acc_1", "amount": 250},
        )
        self.assertEqual(
            self._names(parse_transfer("**acc_1** → **700** → **someone**")),
            {"sender": "acc_1", "target": "someone", "amount": 700},
        )

    def test_parse_transfer_with_mentions(self):
        # Real OwO format: mentions + bold amount (see live channel logs).
        event = parse_transfer(
            "<@123456789012345678> sent **16,000** cowoncy to <@987654321001234567>! (edited)"
        )
        self.assertEqual(event["amount"], 16000)
        self.assertEqual(event["sender_id"], "123456789012345678")
        self.assertEqual(event["target_id"], "987654321001234567")

        plain = parse_transfer(
            "<@!123456789012345678> sent 700 cowoncy to <@987654321001234567>"
        )
        self.assertEqual(plain["amount"], 700)
        self.assertEqual(plain["sender_id"], "123456789012345678")

    def test_parse_transfer_ignores_noise(self):
        for text in (
            "",
            "owo bot online",
            "**blue**, you don't have enough cowoncy!",
            "you can't send cowoncy to yourself",
            "**blue** sent **0** cowoncy to **x**",
            None,
        ):
            self.assertIsNone(parse_transfer(text))

    def test_store_roundtrip(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            store = OwologsStore(base)
            self.assertFalse(store.enabled)
            store.set_channel(123456789)
            store.set_mode("mine")
            store.record_event()

            fresh = OwologsStore(base)
            self.assertTrue(fresh.enabled)
            self.assertEqual(fresh.channel_id, 123456789)
            self.assertEqual(fresh.mode, "mine")
            self.assertEqual(fresh.count, 1)

            fresh.disable()
            self.assertFalse(OwologsStore(base).enabled)

    def test_read_dm_events_waits_for_complete_lines(self):
        with tempfile.TemporaryDirectory() as tmp:
            feed = Path(tmp) / "owo_transfers.jsonl"
            feed.write_text(
                '{"sender":"a","target":"b","amount":10}\n'
                '{"sender":"c","target":"d","amount":20}\n'
                '{"sender":"e","tar',
                encoding="utf-8",
            )
            events, offset = read_dm_events(feed, 0)
            self.assertEqual([e["amount"] for e in events], [10, 20])

            with feed.open("a", encoding="utf-8") as handle:
                handle.write('get":"f","amount":30}\n')
            more, offset = read_dm_events(feed, offset)
            self.assertEqual([e["amount"] for e in more], [30])
            self.assertEqual(read_dm_events(feed, offset), ([], feed.stat().st_size))

    def test_normalise_dm_event(self):
        event = normalise_dm_event({"sender": "acc_1", "target": "r0han", "amount": "500"})
        self.assertEqual(event["amount"], 500)
        self.assertIn("event_id", event)
        self.assertIsNone(normalise_dm_event({"sender": "a"}))
        self.assertIsNone(normalise_dm_event({"sender": "a", "target": "b", "amount": "x"}))

    def test_channel_message_becomes_one_embed(self):
        async def runner():
            with tempfile.TemporaryDirectory() as tmp:
                old = os.environ.get("TARGET_COMMAND")
                os.environ["TARGET_COMMAND"] = f"cd {tmp} && python3 -c pass"
                try:
                    bot = create_bot_from_env(enable_message_content=False)
                finally:
                    if old is None:
                        os.environ.pop("TARGET_COMMAND", None)
                    else:
                        os.environ["TARGET_COMMAND"] = old
                try:
                    sent = []

                    class _FakeChannel:
                        async def send(self, embed=None, **kwargs):
                            sent.append(embed)

                    bot.owologs.set_channel(999)
                    bot.get_channel = lambda cid: _FakeChannel()

                    class _Author:
                        id = OWO_BOT_ID

                    class _Chan:
                        name = "grind"

                    class _Msg:
                        id = 555
                        author = _Author()
                        channel = _Chan()
                        guild = None
                        content = "**blue** sent **1,000** cowoncy to **tanziro**!"

                    await bot.handle_owo_transfer_message(_Msg())
                    self.assertEqual(len(sent), 1)
                    self.assertIn("Transfer", sent[0].title)
                    self.assertEqual(bot.owologs.count, 1)

                    # Same OwO message twice must not double-post.
                    await bot.handle_owo_transfer_message(_Msg())
                    self.assertEqual(len(sent), 1)

                    # Non-OwO authors are ignored.
                    class _Human(_Msg):
                        id = 556

                        class author:
                            id = 42

                    await bot.handle_owo_transfer_message(_Human())
                    self.assertEqual(len(sent), 1)

                    # mode=mine drops transfers between strangers.
                    bot.owologs.set_mode("mine")
                    class _Msg2(_Msg):
                        id = 557
                        content = "**stranger1** sent **50** cowoncy to **stranger2**!"

                    await bot.handle_owo_transfer_message(_Msg2())
                    self.assertEqual(len(sent), 1)

                    # Real live format: mentions + bold amount.
                    bot.owologs.set_mode("all")
                    class _Msg3(_Msg):
                        id = 558
                        content = (
                            "<@123456789012345678> sent **16,000** cowoncy "
                            "to <@987654321001234567>! (edited)"
                        )

                    await bot.handle_owo_transfer_message(_Msg3())
                    self.assertEqual(len(sent), 2)
                    self.assertIn("16,000", sent[1].fields[2].value)
                finally:
                    await bot.close()

        asyncio.run(runner())


if __name__ == "__main__":
    unittest.main()
