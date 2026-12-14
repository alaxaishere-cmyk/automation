"""Pink×blue banner panel: theme rendering + bot wiring."""

import io
import os
import unittest
from unittest.mock import MagicMock

from PIL import Image

import banner_panel
from banner_panel import CANVAS_H, CANVAS_W, THEMES, render_banner_panel, sample_stats


def _size(png: bytes):
    return Image.open(io.BytesIO(png)).size


class BannerRenderTests(unittest.TestCase):
    def test_all_themes_render_at_canvas_size(self):
        for theme in THEMES:
            png = render_banner_panel(theme=theme, **sample_stats())
            self.assertEqual(_size(png), (CANVAS_W, CANVAS_H), theme)
            self.assertGreater(len(png), 20_000, theme)

    def test_unknown_theme_falls_back_to_aurora(self):
        png = render_banner_panel(theme="does-not-exist", **sample_stats())
        self.assertEqual(_size(png), (CANVAS_W, CANVAS_H))

    def test_missing_psutil_values_do_not_crash(self):
        png = render_banner_panel(accounts_active=0, accounts_total=0)
        self.assertEqual(_size(png), (CANVAS_W, CANVAS_H))

    def test_credits_are_formatted_as_dollars(self):
        self.assertEqual(banner_panel._fmt_credits(0.19), "$0.19")
        self.assertEqual(banner_panel._fmt_credits(1234.0), "$1,234")

    def test_offline_state_renders(self):
        stats = dict(sample_stats())
        stats["running"] = False
        stats["restarting"] = True
        self.assertEqual(_size(render_banner_panel(**stats)), (CANVAS_W, CANVAS_H))


class BotPanelWiringTests(unittest.TestCase):
    def _bot(self):
        from bot import VPSControllerBot

        bot = object.__new__(VPSControllerBot)
        bot.panel_style = "banner"
        bot.panel_theme = "aurora"
        bot.manager = MagicMock(is_running=True)
        bot.manager.get_uptime_str.return_value = "1h 02m 03s"
        bot.captchaly = MagicMock()
        bot.captchaly.total_pool_credits.return_value = 0.19
        bot.captchaly.pool = [MagicMock(), MagicMock()]
        bot.accounts_mgr = MagicMock()
        bot.accounts_mgr.counts.return_value = (9, 9)
        bot._connection = MagicMock(user=MagicMock(id=999))
        return bot

    def test_kwargs_carry_live_stats(self):
        kwargs = self._bot().banner_panel_kwargs()
        self.assertEqual(kwargs["accounts_active"], 9)
        self.assertEqual(kwargs["key_count"], 2)
        self.assertAlmostEqual(kwargs["credits_usd"], 0.19)
        self.assertTrue(kwargs["running"])
        self.assertEqual(kwargs["theme"], "aurora")
        self.assertEqual(kwargs["runtime_text"], "1h 02m 03s")

    def test_apply_theme_persists_choice(self):
        import tempfile
        from pathlib import Path

        bot = self._bot()
        env_path = Path(tempfile.mkdtemp()) / ".env"
        self.assertTrue(bot.apply_panel_theme("candy", env_path))
        self.assertEqual(bot.panel_theme, "candy")
        self.assertEqual(bot.panel_style, "banner")
        self.assertIn("PANEL_THEME=candy", env_path.read_text())
        self.assertTrue(bot.apply_panel_theme("classic", env_path))
        self.assertEqual(bot.panel_style, "classic")
        self.assertIn("PANEL_STYLE=classic", env_path.read_text())
        self.assertFalse(bot.apply_panel_theme("nope", env_path))


if __name__ == "__main__":
    unittest.main()
