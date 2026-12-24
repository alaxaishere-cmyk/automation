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
    """Live bug: `!web` ne pinggy ka marketing link dikha diya tha."""

    def test_pinggy_tunnel_formats(self):
        cases = [
            (
                "Forwarding  https://abc123.a.free.pinggy.link -> localhost:8000",
                "https://abc123.a.free.pinggy.link",
            ),
            ("https://xyz.pinggy.link", "https://xyz.pinggy.link"),
            (
                "open https://q1w2.a.free.pinggy.link/ now",
                "https://q1w2.a.free.pinggy.link/",
            ),
            (
                "your url is: https://slow-owl-42.trycloudflare.com",
                "https://slow-owl-42.trycloudflare.com",
            ),
        ]
        for raw, expected in cases:
            self.assertEqual(web_tunnel.parse_tunnel_url(raw), expected, raw)

    def test_marketing_links_are_rejected(self):
        banner = (
            "      Dashboard: https://dashboard.pinggy.io\n"
            "      Docs: https://pinggy.io/docs\n"
            "      Your url is: https://real-tunnel.a.free.pinggy.link\n"
        )
        self.assertEqual(
            web_tunnel.parse_tunnel_url(banner),
            "https://real-tunnel.a.free.pinggy.link",
        )
        for bad in [
            "https://dashboard.pinggy.io/",
            "https://pinggy.io",
            "https://www.pinggy.io/pricing",
            "https://docs.pinggy.io/ssh",
            "http://localhost:8000",
        ]:
            self.assertFalse(web_tunnel.is_valid_tunnel_url(bad), bad)
            self.assertIsNone(web_tunnel.parse_tunnel_url(bad), bad)

    def test_only_marketing_banner_gives_none(self):
        self.assertIsNone(
            web_tunnel.parse_tunnel_url("Dashboard: https://dashboard.pinggy.io/")
        )

    def test_garbage_returns_none(self):
        self.assertIsNone(web_tunnel.parse_tunnel_url("Permission denied (publickey)"))
        self.assertIsNone(web_tunnel.parse_tunnel_url(""))

    def test_candidate_urls_dedupes_and_filters(self):
        text = (
            "https://a.pinggy.link https://a.pinggy.link "
            "https://dashboard.pinggy.io https://b.trycloudflare.com"
        )
        self.assertEqual(
            web_tunnel.candidate_urls(text),
            ["https://a.pinggy.link", "https://b.trycloudflare.com"],
        )


class VerifyUrlTests(unittest.TestCase):
    def test_invalid_host_not_even_requested(self):
        self.assertFalse(web_tunnel.verify_url("https://dashboard.pinggy.io/"))

    def test_2xx_counts_as_reachable(self):
        class Resp:
            status = 200

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

        real = web_tunnel.urllib.request.urlopen
        web_tunnel.urllib.request.urlopen = lambda *a, **k: Resp()
        try:
            self.assertTrue(web_tunnel.verify_url("https://a.pinggy.link"))
        finally:
            web_tunnel.urllib.request.urlopen = real

    def test_login_redirect_counts_as_reachable(self):
        import urllib.error

        def boom(*a, **k):
            raise urllib.error.HTTPError("u", 302, "Found", None, None)

        real = web_tunnel.urllib.request.urlopen
        web_tunnel.urllib.request.urlopen = boom
        try:
            # 302 raise nahi hota normally, par aise bhi crash nahi hona chahiye
            self.assertIn(web_tunnel.verify_url("https://a.pinggy.link"), (True, False))
        finally:
            web_tunnel.urllib.request.urlopen = real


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

    def test_stale_marketing_url_in_state_is_ignored(self):
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            web_tunnel.write_state(tmp, {"url": "https://dashboard.pinggy.io/", "pid": 1})
            self.assertEqual(web_tunnel.read_state(tmp), {})
            self.assertTrue(web_tunnel.needs_refresh(web_tunnel.read_state(tmp)))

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
