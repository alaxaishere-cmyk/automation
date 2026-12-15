"""Tests for jitter helpers and the Verify-Guard grind pause gate."""

import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "blue-toolkit"))

from utils.stagger import command_interval, start_stagger_delay, start_stagger_range  # noqa: E402

from modules.verify_guard import PauseStore  # noqa: E402


class StaggerTests(unittest.TestCase):
    def test_default_range(self):
        self.assertEqual(start_stagger_range(), (6.0, 18.0))

    def test_override_and_single_value(self):
        self.assertEqual(start_stagger_range("2,8"), (2.0, 8.0))
        self.assertEqual(start_stagger_range("5"), (5.0, 5.0))
        self.assertEqual(start_stagger_range("9,3"), (9.0, 9.0))  # high clamps to low

    def test_bad_input_falls_back(self):
        self.assertEqual(start_stagger_range("oops"), (6.0, 18.0))
        self.assertEqual(start_stagger_range(""), (6.0, 18.0))

    def test_delay_inside_range(self):
        for _ in range(50):
            delay = start_stagger_delay("4,6")
            self.assertGreaterEqual(delay, 4.0)
            self.assertLessEqual(delay, 6.0)

    def test_command_interval_is_jittered_per_account(self):
        values = {round(command_interval(2.2, 1.8), 4) for _ in range(25)}
        self.assertGreater(len(values), 1)  # never a metronome
        for value in values:
            self.assertGreaterEqual(value, 2.2)
            self.assertLessEqual(value, 4.0)


GUARD_SCRIPT = r"""
import asyncio, sys
base = sys.argv[1]
name = sys.argv[2]
sys.path.insert(0, ".")
import core.bot as cb

bot = object.__new__(cb.NeuraBot)
bot.base_dir = base
bot.username = name
bot.active = True
bot.paused = False
bot._guard_pause_checked_at = 0.0
bot._guard_pause_state = False
print("PAUSED", bot._guard_paused())
print("SENT", asyncio.run(bot.send_message("owo hunt")))
"""


class GuardPauseGateTests(unittest.TestCase):
    """A paused account must not send a single grind command.

    Runs in a child process: importing the bot opens its sqlite history under
    ``blue-toolkit/`` and must not switch the cwd of the whole test run.
    """

    def _run(self, base, name="bluex_001"):
        import subprocess

        proc = subprocess.run(
            [sys.executable, "-c", GUARD_SCRIPT, str(base), name],
            cwd=str(ROOT / "blue-toolkit"),
            capture_output=True,
            text=True,
            timeout=120,
        )
        out = proc.stdout.strip().splitlines()
        result = {}
        for line in out:
            if line.startswith("PAUSED "):
                result["paused"] = line.split()[1] == "True"
            elif line.startswith("SENT "):
                result["sent"] = line.split()[1] == "True"
        return result, proc

    def test_unpaused_account_is_not_blocked(self):
        with tempfile.TemporaryDirectory() as tmp:
            result, proc = self._run(Path(tmp))
            self.assertIn("paused", result, proc.stderr)
            self.assertFalse(result["paused"])

    def test_paused_account_cannot_send(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            PauseStore(base).pause("bluex_001", 600, "warning_5of5")
            result, proc = self._run(base)
            self.assertIn("paused", result, proc.stderr)
            self.assertTrue(result["paused"])
            self.assertFalse(result["sent"])  # grind command blocked

    def test_pause_is_per_account(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            PauseStore(base).pause("manishh0406", 600, "ban_notice")
            result, proc = self._run(base, "bluex_001")
            self.assertIn("paused", result, proc.stderr)
            self.assertFalse(result["paused"])
            result2, proc2 = self._run(base, "manishh0406")
            self.assertIn("paused", result2, proc2.stderr)
            self.assertTrue(result2["paused"])


if __name__ == "__main__":
    unittest.main()
