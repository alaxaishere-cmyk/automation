"""🔑 API Keys UX: provider chooser + galat-vault hint."""

import sys
from pathlib import Path

import unittest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import bot as bot_module  # noqa: E402


class KeySectionHintTests(unittest.TestCase):
    def test_captchaly_shape_detected(self):
        self.assertTrue(bot_module.looks_like_captchaly("CP_abc123"))
        self.assertTrue(bot_module.looks_like_captchaly("  cp_zzz "))
        self.assertFalse(bot_module.looks_like_captchaly("9f8e7d6c5b4a"))

    def test_yescaptcha_key_in_captchaly_vault_gets_hint(self):
        hint = bot_module.key_section_hint(["9a8b7c6d5e4f3a2b"], "captchaly")
        self.assertIn("YesCaptcha", hint)
        self.assertIn("1", hint)

    def test_captchaly_key_in_yescaptcha_vault_gets_hint(self):
        hint = bot_module.key_section_hint(["CP_live_key"], "yescaptcha")
        self.assertIn("Captchaly", hint)

    def test_correct_vault_has_no_hint(self):
        self.assertEqual(bot_module.key_section_hint(["CP_ok"], "captchaly"), "")
        self.assertEqual(bot_module.key_section_hint(["9a8b7c"], "yescaptcha"), "")
        self.assertEqual(bot_module.key_section_hint([], "captchaly"), "")


class ChooserViewTests(unittest.TestCase):
    def test_chooser_has_both_providers(self):
        import asyncio

        async def build():
            return bot_module.ApiKeyChooserView(bot=None)

        view = asyncio.run(build())
        labels = [item.label for item in view.children]
        self.assertTrue(any("Captchaly" in label for label in labels))
        self.assertTrue(any("YesCaptcha" in label for label in labels))
