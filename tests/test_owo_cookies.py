"""Tests for the panel-side OwO cookie vault (OAuth-free captcha solving)."""

import base64
import json
import stat
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import owo_cookies as vault  # noqa: E402


def _token(uid: str) -> str:
    body = base64.b64encode(str(uid).encode()).decode().rstrip("=")
    return f"{body}.Gh3xyz.abcdefghijklmnopqrstuvwxyz12"


def _make_base(accounts=None) -> Path:
    base = Path(tempfile.mkdtemp())
    (base / "config").mkdir(parents=True, exist_ok=True)
    (base / "data").mkdir(parents=True, exist_ok=True)
    rows = accounts if accounts is not None else [
        {"name": "bluex_001", "token": _token("111111111111111111")},
        {"name": "manishh0406", "token": _token("222222222222222222")},
        {"name": "bluex_006", "enabled": False, "token": _token("333333333333333333")},
    ]
    (base / "config" / "accounts.json").write_text(json.dumps(rows))
    return base



def _in_loop(factory):
    """discord.py>=2.4 ``View`` ko running event loop chahiye; test mein loop ke andar banao."""
    import asyncio

    async def _build():
        return factory()

    return asyncio.run(_build())


class CookieCleanTests(unittest.TestCase):
    def test_prefix_and_whitespace(self):
        self.assertEqual(vault.clean_cookie("Cookie: a=1; b=2"), "a=1; b=2")

    def test_paragraph_paste_is_one_line(self):
        self.assertEqual(vault.clean_cookie("a=1;\nb=2\n"), "a=1; b=2")

    def test_duplicate_names_last_wins(self):
        self.assertEqual(vault.clean_cookie("a=1; a=2"), "a=2")

    def test_junk_ignored(self):
        self.assertEqual(vault.clean_cookie("; ; noequals ; a=1"), "a=1")

    def test_empty(self):
        self.assertEqual(vault.clean_cookie(""), "")
        self.assertEqual(vault.clean_cookie("Cookie:"), "")


class AccountLookupTests(unittest.TestCase):
    def test_uid_from_token(self):
        self.assertEqual(vault.uid_from_token(_token("123456789012345678")), "123456789012345678")
        self.assertEqual(vault.uid_from_token("garbage"), "")

    def test_find_by_name_uid_and_partial(self):
        rows = vault.load_accounts(_make_base())
        self.assertEqual(vault.account_name(vault.find_account(rows, "bluex_001")), "bluex_001")
        self.assertEqual(
            vault.account_name(vault.find_account(rows, "222222222222222222")), "manishh0406"
        )
        # "gabru" is not part of any name in this fixture
        self.assertIsNone(vault.find_account(rows, "gabru"))
        # "blue" is ambiguous -> first match wins, never raises
        self.assertEqual(vault.account_name(vault.find_account(rows, "blue")), "bluex_001")
        self.assertIsNone(vault.find_account(rows, "boltu"))

    def test_disabled_account_still_listed(self):
        rows = vault.load_accounts(_make_base())
        names = [vault.account_name(r) for r in rows]
        self.assertIn("bluex_006", names)


class CookieVaultTests(unittest.TestCase):
    def test_set_cookie_writes_the_file_the_solver_reads(self):
        base = _make_base()
        result = vault.set_cookie(base, "bluex_001", "connect.sid=s%3Aabc; tema=dark")
        self.assertTrue(result["ok"])
        doc = json.loads((base / "data" / "owo_cookies.json").read_text())
        entry = doc["111111111111111111"]
        self.assertEqual(entry["cookie"], "connect.sid=s%3Aabc; tema=dark")
        self.assertIsInstance(entry["saved_at"], float)
        # 0600: a live session must not be world readable
        mode = stat.S_IMODE((base / "data" / "owo_cookies.json").stat().st_mode)
        self.assertEqual(mode, 0o600)

    def test_set_cookie_rejects_unknown_account(self):
        base = _make_base()
        result = vault.set_cookie(base, "nobody", "a=1")
        self.assertFalse(result["ok"])
        self.assertIn("nahi mila", result["error"])
        self.assertFalse((base / "data" / "owo_cookies.json").exists())

    def test_set_cookie_rejects_empty_cookie(self):
        base = _make_base()
        self.assertFalse(vault.set_cookie(base, "bluex_001", "   ")["ok"])

    def test_clear_cookie(self):
        base = _make_base()
        vault.set_cookie(base, "bluex_001", "a=1")
        vault.set_cookie(base, "manishh0406", "b=2")
        self.assertTrue(vault.clear_cookie(base, "bluex_001")["ok"])
        doc = json.loads((base / "data" / "owo_cookies.json").read_text())
        self.assertNotIn("111111111111111111", doc)
        self.assertIn("222222222222222222", doc)
        self.assertFalse(vault.clear_cookie(base, "bluex_001")["ok"])

    def test_status_rows_and_text(self):
        base = _make_base()
        vault.set_cookie(base, "bluex_001", "a=1")
        rows = vault.status_rows(base)
        self.assertEqual(len(rows), 3)
        states = {row["name"]: row["state"] for row in rows}
        self.assertEqual(states["bluex_001"], "live")
        self.assertEqual(states["manishh0406"], "none")
        text, live = vault.status_text(base)
        self.assertEqual(live, 1)
        self.assertIn("bluex_001", text)
        self.assertIn("✅", text)

    def test_expired_cookie_is_reported_not_used(self):
        base = _make_base()
        vault.save_cookies(
            base, {"111111111111111111": {"cookie": "a=1", "saved_at": 0}}
        )
        rows = {row["name"]: row for row in vault.status_rows(base)}
        self.assertEqual(rows["bluex_001"]["state"], "expired")
        self.assertEqual(rows["bluex_001"]["ttl"], 0)
        self.assertEqual(vault.human_ttl(0), "expired")
        self.assertEqual(vault.human_ttl(59), "0 min")
        self.assertEqual(vault.human_ttl(6 * 3600), "6h 0m")


class CookieTtlTests(unittest.TestCase):
    """Sliding TTL: 6h hardcode gaya, env knob + touch-on-success aaya."""

    def tearDown(self):
        import os

        os.environ.pop("OWO_COOKIE_MAX_AGE_H", None)

    def test_default_is_24h(self):
        import os

        os.environ.pop("OWO_COOKIE_MAX_AGE_H", None)
        self.assertEqual(vault.cookie_ttl_sec(), 24 * 3600)

    def test_env_override_and_clamp(self):
        import os

        os.environ["OWO_COOKIE_MAX_AGE_H"] = "72"
        self.assertEqual(vault.cookie_ttl_sec(), 72 * 3600)
        os.environ["OWO_COOKIE_MAX_AGE_H"] = "9999"
        self.assertEqual(vault.cookie_ttl_sec(), 30 * 24 * 3600)
        os.environ["OWO_COOKIE_MAX_AGE_H"] = "0"
        self.assertEqual(vault.cookie_ttl_sec(), 3600)
        os.environ["OWO_COOKIE_MAX_AGE_H"] = "garbage"
        self.assertEqual(vault.cookie_ttl_sec(), 24 * 3600)

    def test_old_cookie_would_expire_but_touch_revives_it(self):
        import os
        import time

        os.environ["OWO_COOKIE_MAX_AGE_H"] = "24"
        base = _make_base()
        old = time.time() - 20 * 3600  # 20h purani — 6h rule me mar chuki hoti
        vault.save_cookies(
            base, {"111111111111111111": {"cookie": "a=1", "saved_at": old}}
        )
        rows = {row["name"]: row for row in vault.status_rows(base)}
        self.assertEqual(rows["bluex_001"]["state"], "live")
        self.assertGreater(rows["bluex_001"]["ttl"], 3 * 3600)

        res = vault.touch_cookie(base, "bluex_001")
        self.assertTrue(res["ok"])
        self.assertGreater(res["ttl"], 23 * 3600)
        doc = json.loads((base / "data" / "owo_cookies.json").read_text())
        self.assertGreater(doc["111111111111111111"]["saved_at"], old)

    def test_touch_unknown_account(self):
        base = _make_base()
        self.assertFalse(vault.touch_cookie(base, "nobody")["ok"])
        self.assertFalse(vault.touch_cookie(base, "bluex_001")["ok"])


class CookieDeadProbeTests(unittest.TestCase):
    """401/403 probe = cookie turant dead (pehle 24h tak 'live' dikhti thi)."""

    def tearDown(self):
        import os

        os.environ.pop("OWO_COOKIE_MAX_AGE_H", None)

    def test_probe_ok_is_sliding_ttl(self):
        now = 1_700_000_000.0
        entry = {"cookie": "a=1", "saved_at": now - 3600, "invalid_at": now - 60}
        out = vault.apply_probe(entry, {"ok": True, "status": 200, "username": "KILLER"}, now)
        self.assertEqual(out["saved_at"], now)
        self.assertEqual(out["last_ok"], now)
        self.assertNotIn("invalid_at", out)
        self.assertTrue(out["last_probe"]["ok"])
        self.assertEqual(out["last_probe"]["username"], "KILLER")

    def test_probe_401_marks_dead_immediately(self):
        now = 1_700_000_000.0
        entry = {"cookie": "a=1", "saved_at": now - 60}
        out = vault.apply_probe(entry, {"ok": False, "status": 401, "error": "unauthorized"}, now)
        self.assertEqual(out["invalid_at"], now)
        self.assertEqual(out["invalid_status"], 401)
        self.assertEqual(vault.cookie_age(out), float("inf"))
        self.assertEqual(vault.remaining_ttl(out), 0)

    def test_probe_network_blip_keeps_cookie_alive(self):
        import time

        now = time.time()
        entry = {"cookie": "a=1", "saved_at": now - 30}
        out = vault.apply_probe(entry, {"ok": False, "status": 0, "error": "timeout"}, now)
        self.assertNotIn("invalid_at", out)
        self.assertFalse(out["last_probe"]["ok"])
        self.assertEqual(vault.remaining_ttl(out) > 0, True)

    def test_status_rows_show_dead_and_probe(self):
        import time

        base = _make_base()
        now = time.time()
        vault.save_cookies(
            base,
            {
                "111111111111111111": {
                    "cookie": "a=1",
                    "saved_at": now - 120,
                    "invalid_at": now - 60,
                    "invalid_status": 403,
                    "invalid_reason": "http_403",
                    "last_probe": {"at": now - 60, "ok": False, "status": 403},
                },
                "222222222222222222": {
                    "cookie": "b=2",
                    "saved_at": now - 60,
                    "last_probe": {"at": now - 60, "ok": True, "status": 200},
                },
            },
        )
        rows = {row["name"]: row for row in vault.status_rows(base)}
        self.assertEqual(rows["bluex_001"]["state"], "dead")
        self.assertIn("403", rows["bluex_001"]["reason"])
        self.assertEqual(rows["manishh0406"]["state"], "live")
        self.assertTrue(rows["manishh0406"]["probe"]["ok"])

        text, live = vault.status_text(base)
        self.assertEqual(live, 1)
        self.assertIn("💀", text)
        self.assertIn("probe ❌", text)
        self.assertIn("probe ✅", text)

    def test_touch_clears_dead_state(self):
        import time

        base = _make_base()
        vault.save_cookies(
            base,
            {
                "111111111111111111": {
                    "cookie": "a=1",
                    "saved_at": time.time() - 120,
                    "invalid_at": time.time() - 60,
                    "invalid_reason": "http_401",
                }
            },
        )
        rows = {row["name"]: row for row in vault.status_rows(base)}
        self.assertEqual(rows["bluex_001"]["state"], "dead")
        self.assertTrue(vault.touch_cookie(base, "bluex_001")["ok"])
        rows = {row["name"]: row for row in vault.status_rows(base)}
        self.assertEqual(rows["bluex_001"]["state"], "live")


class PasteAndProbeTests(unittest.TestCase):
    """paste_and_probe: store -> probe -> roll back when the cookie is dead."""

    def setUp(self):
        self.base = _make_base()

    def _with_probe(self, fake):
        original = vault.probe_cookie
        vault.probe_cookie = fake
        self.addCleanup(setattr, vault, "probe_cookie", original)

    def test_successful_probe_keeps_cookie(self):
        self._with_probe(
            lambda raw, timeout=20.0: {
                "ok": True,
                "status": 200,
                "username": "bluex_001",
                "captcha_active": True,
            }
        )
        result = vault.paste_and_probe(self.base, "bluex_001", "a=1")
        self.assertTrue(result["ok"])
        self.assertTrue(result["probe"]["ok"])
        self.assertTrue(result["probe"]["captcha_active"])
        self.assertEqual(result["message"], "login OK")
        self.assertTrue((self.base / "data" / "owo_cookies.json").is_file())

    def test_dead_cookie_is_rolled_back(self):
        self._with_probe(lambda raw, timeout=20.0: {"ok": False, "status": 403, "error": "nope"})
        result = vault.paste_and_probe(self.base, "bluex_001", "a=1")
        self.assertFalse(result["ok"])
        self.assertTrue(result["rolled_back"])
        doc = json.loads((self.base / "data" / "owo_cookies.json").read_text())
        self.assertNotIn("111111111111111111", doc)  # never leave a dead cookie

    def test_network_error_keeps_cookie_with_warning(self):
        self._with_probe(lambda raw, timeout=20.0: {"ok": False, "status": 0, "error": "timeout"})
        result = vault.paste_and_probe(self.base, "bluex_001", "a=1")
        self.assertTrue(result["ok"])
        self.assertIn("timeout", result["warn"])

    def test_bad_account_never_probes(self):
        calls = []
        self._with_probe(lambda raw, timeout=20.0: calls.append(1) or {"ok": True, "status": 200})
        result = vault.paste_and_probe(self.base, "nobody", "a=1")
        self.assertFalse(result["ok"])
        self.assertEqual(calls, [])

    def test_probe_empty_cookie_never_hits_the_network(self):
        self.assertFalse(vault.probe_cookie("")["ok"])


if __name__ == "__main__":
    unittest.main()


class DiscordLimitTests(unittest.TestCase):
    """Discord rejects a modal whose labels/titles exceed 45 characters."""

    @classmethod
    def setUpClass(cls):
        import importlib

        try:
            cls.bot_module = importlib.import_module("bot")
        except Exception as exc:  # optional dependency missing in some envs
            raise unittest.SkipTest(f"bot module unavailable: {exc}")

    def _check(self, component_kind, entry):
        for name, value in entry.items():
            label = getattr(value, "label", "")
            self.assertLessEqual(len(label), 45, f"{component_kind}.{name} label too long")
            placeholder = getattr(value, "placeholder", "")
            self.assertLessEqual(len(placeholder), 100)

    def test_modal_limits(self):
        module = self.bot_module
        cookie_modal = module.OwOCookieModal
        self.assertLessEqual(len(cookie_modal.title), 45)
        self._check(
            "OwOCookieModal",
            {"account": cookie_modal.account, "cookie": cookie_modal.cookie},
        )
        clear_modal = module.OwOCookieClearModal
        self.assertLessEqual(len(clear_modal.title), 45)
        self._check("OwOCookieClearModal", {"account": clear_modal.account})

    def test_panel_has_cookie_button(self):
        view = _in_loop(lambda: self.bot_module.ControlPanelView(bot=None))
        ids = [child.custom_id for child in view.children]
        self.assertIn("vps_panel:cookie", ids)
        labels = [getattr(child, "label", "") for child in view.children]
        for label in labels:
            self.assertLessEqual(len(label), 80)  # Discord button label limit
