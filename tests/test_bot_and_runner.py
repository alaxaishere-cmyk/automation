import asyncio
import os
import tempfile
import time
import unittest
from pathlib import Path

from bot import ControlPanelView, build_panel_embed, create_bot_from_env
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


class TestVPSProcessManager(unittest.IsolatedAsyncioTestCase):
    async def test_six_plus_prompts_auto_confirm_and_instant_stop(self) -> None:
        repo_venv_activate = Path(__file__).resolve().parent.parent / ".venv" / "bin" / "activate"

        with tempfile.TemporaryDirectory() as tmpdir:
            setup_script = Path(tmpdir) / "neura_setup.py"
            child_pid_file = Path(tmpdir) / "child.pid"

            setup_script.write_text(
                f"""import subprocess, sys, time
from rich.console import Console
from rich.prompt import Confirm, Prompt

console = Console()

# 1. Rich Confirm WITHOUT default (requires 'y', bare Enter would fail!)
if not Confirm.ask("1. Install required modules?"):
    sys.exit(11)

# 2. Rich Confirm WITH default
if not Confirm.ask("2. Setup virtual config?", default=True):
    sys.exit(12)

# 3. Standard input (y/n)
ans3 = input("3. Overwrite existing session? (y/n): ").strip().lower()
if ans3 != "y":
    sys.exit(13)

# 4. Rich colored console.input [Y/N]
ans4 = console.input("[bold cyan]4. Enable auto-recovery? [Y/N]: [/bold cyan]").strip().lower()
if ans4 != "y":
    sys.exit(14)

# 5. Press Enter prompt (expects empty string from bare Enter)
ans5 = input("5. Press Enter to continue...")
if ans5 != "":
    sys.exit(15)

# 6. (yes/no) prompt
ans6 = input("6. Start NeuraSelf daemon now? (yes/no): ").strip().lower()
if not ans6.startswith("y"):
    sys.exit(16)

# 7. Generic prompt with default (no y/n in prompt text!)
region = Prompt.ask("7. Region", default="mumbai")
if region != "mumbai":
    sys.exit(17)

# Spawn a background child process to verify Stop kills entire tree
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

            started = await manager.start()
            self.assertTrue(started)

            # Wait up to 12 seconds for all 7 prompts to be auto-answered
            deadline = time.time() + 12.0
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
            self.assertGreaterEqual(manager.auto_answers_count, 7)

            # Verify grandchild PID exists and is alive before Stop
            self.assertTrue(child_pid_file.exists())
            grandchild_pid = int(child_pid_file.read_text().strip())
            os.kill(grandchild_pid, 0)  # Does not raise -> alive

            # Now click Stop!
            t0 = time.time()
            stopped = await manager.stop()
            stop_elapsed = time.time() - t0

            self.assertTrue(stopped)
            self.assertFalse(manager.is_running)
            self.assertTrue(manager.stopped_by_user)
            self.assertLess(stop_elapsed, 3.0)

            # Verify grandchild process was also terminated completely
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
    if val and val.lower() != "y":
        print(f"TOKEN_ACCEPTED:{val}", flush=True)
        sys.exit(0)
    print("Invalid token, cannot be empty!", flush=True)
""",
                encoding="utf-8",
            )

            manager = VPSProcessManager(command=f"python3 {script}", auto_confirm=True)
            await manager.start()

            deadline = time.time() + 8.0
            while time.time() < deadline:
                if manager.waiting_for_manual_input:
                    break
                await asyncio.sleep(0.15)

            self.assertTrue(manager.waiting_for_manual_input)
            self.assertTrue(manager.is_running)

            # Simulate user submitting custom text via Discord Modal
            sent = manager.send_input("my_real_token_999")
            self.assertTrue(sent)

            deadline = time.time() + 4.0
            while time.time() < deadline and manager.is_running:
                await asyncio.sleep(0.1)

            self.assertFalse(manager.is_running)
            self.assertEqual(manager.exit_code, 0)
            self.assertIn("TOKEN_ACCEPTED:my_real_token_999", manager.buffer.get_full_log())


class TestDiscordBotComponents(unittest.IsolatedAsyncioTestCase):
    async def test_bot_views_embeds_and_commands(self) -> None:
        bot = create_bot_from_env(enable_message_content=False)
        try:
            cmd_names = {c.name for c in bot.commands}
            self.assertTrue({"panel", "start", "stop", "status"}.issubset(cmd_names))

            view = ControlPanelView(bot)
            self.assertIsNone(view.timeout)
            custom_ids = [
                child.custom_id
                for child in view.children
                if hasattr(child, "custom_id")
            ]
            # Strictly only Start, Stop, Restart buttons
            self.assertEqual(
                custom_ids,
                ["vps_panel:start", "vps_panel:stop", "vps_panel:restart"],
            )

            # Ensure no button passes an emoji object that Discord REST API could reject
            for action_row in view.to_components():
                for component in action_row["components"]:
                    self.assertNotIn("emoji", component)
                    self.assertTrue(component.get("label"))

            # Ensure console logs and raw bash commands are hidden from the premium embed
            bot.manager.buffer.feed("SECRET_RAW_TERMINAL_LOG_LINE\r\n")
            embed = build_panel_embed(bot.manager)
            self.assertIn("VPS Instance Control Center", embed.title)
            self.assertNotIn("neura_setup.py", embed.description)
            self.assertNotIn("SECRET_RAW_TERMINAL_LOG_LINE", embed.description)
            self.assertEqual(len(embed.fields), 6)

            reboot_embed = build_panel_embed(bot.manager, restarting=True)
            self.assertIn("REBOOTING", reboot_embed.description)
        finally:
            await bot.close()


if __name__ == "__main__":
    unittest.main()
