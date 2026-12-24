"""Naye light box cards (`!stock`, `!web`) + pinggy tunnel helpers."""

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import panel_ui  # noqa: E402
import web_tunnel  # noqa: E402


ROWS = [
    {"uid": "1", "name": "bluex_001", "cash": 120000},
    {"uid": "2", "name": "rocky_bhai", "cash": 5000, "stale": True},
]


class StockCardTests(unittest.TestCase):
    def test_header_total_and_accounts(self):
        lines = panel_ui.stock_card_lines(ROWS, total=125000)
        text = "\n".join(lines)
        self.assertIn("## 📦 NEXCORD STOCK", text)
        self.assertIn("125,000", text)
        self.assertIn("**Accounts** — 2 (1 active)", text)

    def test_rows_are_bulleted_with_names_and_amounts(self):
        text = "\n".join(panel_ui.stock_card_lines(ROWS, total=125000))
        self.assertIn("» `bluex_001` — **120,000**", text)
        self.assertIn("» `rocky_bhai` — **5,000** ⚠️", text)

    def test_limit_and_overflow_note(self):
        rows = [{"name": f"acc{i}", "cash": i} for i in range(5)]
        text = "\n".join(panel_ui.stock_card_lines(rows, total=10, limit=3))
        self.assertIn("acc0", text)
        self.assertNotIn("acc3", text)
        self.assertIn("+2 more", text)

    def test_empty_state(self):
        text = "\n".join(panel_ui.stock_card_lines([], total=0))
        self.assertIn("Koi balance nahi mila", text)


class WebCardTests(unittest.TestCase):
    def test_offline_state(self):
        text = "\n".join(panel_ui.web_card_lines({}, port=8000))
        self.assertIn("## 🌐 DASHBOARD", text)
        self.assertIn("tunnel off", text)
        self.assertIn("8000", text)

    def test_online_state_shows_url_and_uptime(self):
        state = {"url": "https://abc.a.free.pinggy.link", "pid": 1234, "started_at": 1000.0}
        text = "\n".join(
            panel_ui.web_card_lines(state, port=8000, ttl_min=55, now=1000.0 + 125)
        )
        self.assertIn("https://abc.a.free.pinggy.link", text)
        self.assertIn("02:05", text)
        self.assertIn("~53 min", text)


class TunnelUrlParseTests(unittest.TestCase):
    def test_pinggy_formats(self):
        cases = [
            ("Forwarding  https://abc123.a.free.pinggy.link -> localhost:8000", "https://abc123.a.free.pinggy.link"),
            ("https://xyz.pinggy.link", "https://xyz.pinggy.link"),
            ("  open https://q1w2.a.free.pinggy.link/ now", "https://q1w2.a.free.pinggy.link/"),
        ]
        for raw, expected in cases:
            self.assertEqual(web_tunnel.parse_tunnel_url(raw), expected, raw)

    def test_garbage_returns_none(self):
        self.assertIsNone(web_tunnel.parse_tunnel_url("Permission denied (publickey)"))
        self.assertIsNone(web_tunnel.parse_tunnel_url(""))


class TunnelStateTests(unittest.TestCase):
    def test_needs_refresh_without_url(self):
        self.assertTrue(web_tunnel.needs_refresh({}))

    def test_needs_refresh_when_process_dead(self):
        state = {"url": "https://x.pinggy.link", "pid": 999999, "started_at": 0.0}
        self.assertTrue(web_tunnel.needs_refresh(state))

    def test_needs_refresh_after_ttl(self):
        real = web_tunnel.process_alive
        web_tunnel.process_alive = lambda pid: True
        try:
            state = {"url": "https://x.pinggy.link", "pid": 1, "started_at": 1000.0}
            self.assertFalse(web_tunnel.needs_refresh(state, ttl_min=55, now=1100.0))
            self.assertTrue(web_tunnel.needs_refresh(state, ttl_min=55, now=1000.0 + 56 * 60))
        finally:
            web_tunnel.process_alive = real

    def test_state_roundtrip(self):
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            web_tunnel.write_state(tmp, {"url": "https://a.pinggy.link", "pid": 5})
            self.assertEqual(web_tunnel.read_state(tmp)["pid"], 5)
            self.assertTrue(web_tunnel.state_path(tmp).is_file())


class BuildTests(unittest.TestCase):
    def test_fallback_embed_strips_heading_markdown(self):
        lines = panel_ui.stock_card_lines(ROWS, total=125000)
        embed = panel_ui.build_fallback_embed(lines)
        self.assertNotIn("## ", embed.description)
        self.assertIn("NEXCORD STOCK", embed.description)

    def test_box_view_matches_components_v2_support(self):
        lines = panel_ui.stock_card_lines(ROWS, total=125000)
        view = panel_ui.build_box_view(lines)
        if panel_ui.components_v2_available():
            self.assertIsNotNone(view)
        else:
            self.assertIsNone(view)  # purana discord.py -> embed fallback

    def test_commands_registered(self):
        source = (ROOT / "bot.py").read_text(encoding="utf-8")
        self.assertIn('name="stock"', source)
        self.assertIn('name="web"', source)
        self.assertIn("panel_ui.build_box_view", source)


if __name__ == "__main__":
    unittest.main()
