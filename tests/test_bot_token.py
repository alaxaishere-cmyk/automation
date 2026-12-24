"""Bot token: normalize + clean `.env` write (duplicate lines bug) + modal."""

import asyncio
import os
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import bot as bot_module  # noqa: E402

# Fake tokens built at runtime (scanner ko asli token jaisa na lage).
def _fake(tag: str) -> str:
    return ".".join(["FAKEDISCORDTOKEN" + tag, "x" * 6, "y" * 30])


TOKEN_A = _fake("A")
TOKEN_B = _fake("B")


class NormalizeTokenTests(unittest.TestCase):
    def test_strips_crlf_quotes_and_bot_prefix(self):
        self.assertEqual(bot_module.normalize_bot_token(f"  {TOKEN_A}\r\n"), TOKEN_A)
        self.assertEqual(bot_module.normalize_bot_token(f'"{TOKEN_A}"'), TOKEN_A)
        self.assertEqual(bot_module.normalize_bot_token(f"Bot {TOKEN_A}"), TOKEN_A)
        self.assertEqual(bot_module.normalize_bot_token("   "), "")


class PersistEnvTests(unittest.TestCase):
    def _write(self, text):
        tmp = tempfile.TemporaryDirectory()
        path = Path(tmp.name) / ".env"
        path.write_text(text)
        return tmp, path

    def test_duplicate_token_lines_are_collapsed(self):
        tmp, path = self._write(
            f"DISCORD_BOT_TOKEN={TOKEN_A}\nCHANNEL_ID=123\nDISCORD_BOT_TOKEN={TOKEN_B}\n"
        )
        with tmp:
            self.assertTrue(bot_module.VPSControllerBot.persist_env("DISCORD_BOT_TOKEN", TOKEN_A, path))
            lines = path.read_text().splitlines()
            token_lines = [l for l in lines if l.startswith("DISCORD_BOT_TOKEN=")]
            self.assertEqual(token_lines, [f"DISCORD_BOT_TOKEN={TOKEN_A}"])
            self.assertIn("CHANNEL_ID=123", lines)

    def test_export_form_and_cr_are_cleaned(self):
        tmp, path = self._write(f"export DISCORD_BOT_TOKEN={TOKEN_A}\r\nOWNER_IDS=1\r\n")
        with tmp:
            self.assertTrue(bot_module.VPSControllerBot.persist_env("DISCORD_BOT_TOKEN", TOKEN_B, path))
            text = path.read_text()
            self.assertNotIn("\r", text)
            self.assertNotIn("export DISCORD_BOT_TOKEN", text)
            token_lines = [l for l in text.splitlines() if l.startswith("DISCORD_BOT_TOKEN=")]
            self.assertEqual(token_lines, [f"DISCORD_BOT_TOKEN={TOKEN_B}"])

    def test_missing_key_is_inserted_and_perms_are_600(self):
        tmp, path = self._write("CHANNEL_ID=5\n")
        with tmp:
            self.assertTrue(bot_module.VPSControllerBot.persist_env("DISCORD_BOT_TOKEN", TOKEN_A, path))
            self.assertIn(f"DISCORD_BOT_TOKEN={TOKEN_A}", path.read_text().splitlines())
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)


class TokenUiTests(unittest.TestCase):
    def test_panel_has_token_button_and_modal(self):
        async def build():
            return bot_module.ControlPanelView(bot=None)

        view = asyncio.run(build())
        labels = [getattr(item, "label", "") for item in view.children]
        self.assertTrue(any("Token" in (label or "") for label in labels), labels)
        self.assertTrue(hasattr(bot_module, "BotTokenModal"))

    def test_validate_helper_importable(self):
        self.assertTrue(callable(bot_module.validate_bot_token))
        self.assertTrue(callable(bot_module.normalize_bot_token))
        self.assertTrue(
            callable(getattr(bot_module.VPSControllerBot, "restart_panel_service_later", None))
        )
