import asyncio
import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

import process_manager
from bot import (
    BRAND_NAME,
    LOCAL_LOGO_PATH,
    NEXCORD_BANNER_URL,
    NEXCORD_LOGO_URL,
    CaptchalyKeyModal,
    ControlPanelView,
    build_panel_embed,
    create_bot_from_env,
)
from captchaly_manager import (
    CaptchalyConfigManager,
    _parse_balance_payload,
    detect_neuraself_dir,
    mask_api_key,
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


class TestCaptchalyConfigManager(unittest.IsolatedAsyncioTestCase):
    async def test_multi_account_settings_sync_and_balance_badges(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            base = Path(tmpdir)
            cfg_dir = base / "config"
            cfg_dir.mkdir(parents=True)

            # Simulate settings.json + multiple settings_<account_id>.json + unrelated json
            (cfg_dir / "settings.json").write_text(
                json.dumps(
                    {
                        "security": {
                            "enabled": True,
                            "captcha_solver": {
                                "enabled": True,
                                "service": "Captchaly",
                                "captchaly_api_key": "",
                                "twocaptcha_api_key": "keep_2cap_untouched",
                            },
                        }
                    },
                    indent=4,
                ),
                encoding="utf-8",
            )
            (cfg_dir / "settings_547904704680689665.json").write_text(
                json.dumps(
                    {
                        "security": {
                            "enabled": True,
                            "captcha_solver": {
                                "enabled": True,
                                "service": "Captchaly",
                                "captchaly_api_key": "old_key_0001",
                            },
                        },
                        "stealth": {"human_delay": True},
                    },
                    indent=4,
                ),
                encoding="utf-8",
            )
            # Account file missing captcha_solver sub-dict initially
            (cfg_dir / "settings_1553693099618730045.json").write_text(
                json.dumps({"security": {"enabled": True}}, indent=4),
                encoding="utf-8",
            )
            # Unrelated config file must never be touched
            (cfg_dir / "accounts.json").write_text(
                json.dumps({"tokens": ["abc"]}), encoding="utf-8"
            )

            mgr = CaptchalyConfigManager(base)
            self.assertEqual(mgr.get_current_api_key(), "old_key_0001")
            self.assertEqual(mgr.format_panel_pill(), "`KEY SET`")

            res = await mgr.update_api_key("cap_live_newkey_9876", verified_balance=0.05)
            self.assertEqual(res.updated_files, 3)
            self.assertEqual(res.masked_key, "••••••9876")
            self.assertEqual(mgr.get_current_api_key(), "cap_live_newkey_9876")
            self.assertEqual(mgr.format_panel_pill(), "`$0.05 · OK`")

            mgr.last_balance = 0.02
            self.assertEqual(mgr.format_panel_pill(), "`$0.02 · LOW`")

            # Verify every settings*.json updated cleanly while preserving other keys
            s_main = json.loads((cfg_dir / "settings.json").read_text())
            s_acc1 = json.loads((cfg_dir / "settings_547904704680689665.json").read_text())
            s_acc2 = json.loads((cfg_dir / "settings_1553693099618730045.json").read_text())
            s_unrelated = json.loads((cfg_dir / "accounts.json").read_text())

            self.assertEqual(
                s_main["security"]["captcha_solver"]["captchaly_api_key"],
                "cap_live_newkey_9876",
            )
            self.assertEqual(
                s_main["security"]["captcha_solver"]["service"], "Captchaly"
            )
            self.assertEqual(
                s_main["security"]["captcha_solver"]["twocaptcha_api_key"],
                "keep_2cap_untouched",
            )
            self.assertEqual(
                s_acc1["security"]["captcha_solver"]["captchaly_api_key"],
                "cap_live_newkey_9876",
            )
            self.assertTrue(s_acc1["stealth"]["human_delay"])
            self.assertEqual(
                s_acc2["security"]["captcha_solver"]["captchaly_api_key"],
                "cap_live_newkey_9876",
            )
            self.assertEqual(s_unrelated, {"tokens": ["abc"]})

    def test_generic_api_key_fallback_and_balance_parsing(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            base = Path(tmpdir)
            cfg_dir = base / "config"
            cfg_dir.mkdir(parents=True)
            (cfg_dir / "settings.json").write_text(
                json.dumps(
                    {
                        "security": {
                            "service": "Captchaly",
                            "api_key": "generic_cap_5555",
                        }
                    }
                ),
                encoding="utf-8",
            )
            mgr = CaptchalyConfigManager(base)
            self.assertEqual(mgr.get_current_api_key(), "generic_cap_5555")
            self.assertEqual(mask_api_key("generic_cap_5555"), "••••••5555")

        valid, bal, err = _parse_balance_payload('{"balance": 0.05}')
        self.assertTrue(valid)
        self.assertAlmostEqual(bal, 0.05)
        self.assertIsNone(err)

        valid2, bal2, err2 = _parse_balance_payload('{"error": "Invalid API key"}')
        self.assertFalse(valid2)
        self.assertIsNone(bal2)
        self.assertIn("Invalid", err2)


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

            for action_row in view.to_components():
                for component in action_row["components"]:
                    self.assertNotIn("emoji", component)
                    self.assertTrue(component.get("label"))

            modal = CaptchalyKeyModal(bot)
            self.assertEqual(modal.title, "Captchaly API Manager")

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
