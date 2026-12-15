"""Tests for the OwO cookie helper (OAuth-free captcha solving)."""

import base64
import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "blue-toolkit"))

import owo_cookie_tool as tool  # noqa: E402


def _fake_token(uid: str) -> str:
    body = base64.b64encode(str(uid).encode()).decode().rstrip("=")
    return f"{body}.Gh3xyz.abcdefghijklmnopqrstuvwxyz12"


class CookieNormalisationTests(unittest.TestCase):
    def test_plain_header_is_kept(self):
        self.assertEqual(tool.clean_cookie("a=1; b=2"), "a=1; b=2")

    def test_cookie_prefix_and_noise_removed(self):
        self.assertEqual(
            tool.clean_cookie("Cookie: connect.sid=abc; owobot=1;  junk "),
            "connect.sid=abc; owobot=1",
        )

    def test_multiline_paste_takes_first_line(self):
        self.assertEqual(tool.clean_cookie("a=1; b=2\nsome other line"), "a=1; b=2")

    def test_empty_is_empty(self):
        self.assertEqual(tool.clean_cookie(""), "")
        self.assertEqual(tool.clean_cookie("   "), "")


class UidFromTokenTests(unittest.TestCase):
    def test_discord_token_layout(self):
        self.assertEqual(tool.uid_from_token(_fake_token("1551836632217550878")), "1551836632217550878")

    def test_garbage_token(self):
        self.assertEqual(tool.uid_from_token(""), "")
        self.assertEqual(tool.uid_from_token("not.a.token"), "")


class _Harness:
    """Point the tool at a throwaway config/data directory."""

    def __init__(self):
        self.tmp = Path(tempfile.mkdtemp())
        (self.tmp / "config").mkdir(parents=True, exist_ok=True)
        (self.tmp / "data").mkdir(parents=True, exist_ok=True)
        accounts = [
            {"name": "bluex_001", "token": _fake_token("111111111111111111")},
            {"name": "notgabru_official", "token": _fake_token("222222222222222222")},
        ]
        (self.tmp / "config" / "accounts.json").write_text(json.dumps(accounts))
        self._old_accounts = tool.ACCOUNTS_FILE
        self._old_cookie = tool.COOKIE_FILE
        tool.ACCOUNTS_FILE = self.tmp / "config" / "accounts.json"
        tool.COOKIE_FILE = self.tmp / "data" / "owo_cookies.json"

    def close(self):
        tool.ACCOUNTS_FILE = self._old_accounts
        tool.COOKIE_FILE = self._old_cookie


class CookiePasteTests(unittest.TestCase):
    def setUp(self):
        self.h = _Harness()

    def tearDown(self):
        self.h.close()

    def test_paste_writes_the_cache_file_the_solver_reads(self):
        code = tool.main(["tool", "bluex_001", "connect.sid=abc; tema=1"])
        self.assertEqual(code, 0)
        doc = json.loads(tool.COOKIE_FILE.read_text())
        self.assertIn("111111111111111111", doc)
        entry = doc["111111111111111111"]
        self.assertEqual(entry["cookie"], "connect.sid=abc; tema=1")
        self.assertGreater(entry["saved_at"], 0)
        # Solver refuses to use a cookie older than 6h — sanity check the field.
        self.assertIsInstance(entry["saved_at"], float)

    def test_paste_matches_by_uid_and_partial_name(self):
        self.assertEqual(tool.main(["tool", "222222222222222222", "a=1"]), 0)
        self.assertEqual(tool.main(["tool", "gabru", "b=2"]), 0)
        doc = json.loads(tool.COOKIE_FILE.read_text())
        self.assertEqual(doc["222222222222222222"]["cookie"], "b=2")

    def test_unknown_account_is_rejected(self):
        self.assertEqual(tool.main(["tool", "nope", "a=1"]), 1)
        self.assertFalse(tool.COOKIE_FILE.exists())

    def test_invalid_cookie_is_rejected(self):
        self.assertEqual(tool.main(["tool", "bluex_001", "not-a-cookie"]), 1)
        self.assertFalse(tool.COOKIE_FILE.exists())

    def test_clear_removes_only_that_account(self):
        tool.main(["tool", "bluex_001", "a=1"])
        tool.main(["tool", "notgabru_official", "b=2"])
        self.assertEqual(tool.main(["tool", "--clear", "bluex_001"]), 0)
        doc = json.loads(tool.COOKIE_FILE.read_text())
        self.assertNotIn("111111111111111111", doc)
        self.assertIn("222222222222222222", doc)

    def test_probe_without_cookie_does_not_touch_the_network(self):
        self.assertEqual(tool.main(["tool", "--probe", "bluex_001"]), 1)

    def test_probe_unknown_account(self):
        self.assertEqual(tool.main(["tool", "--probe", "nobody"]), 1)

    def test_list_and_check_run(self):
        tool.main(["tool", "bluex_001", "a=1"])
        self.assertEqual(tool.main(["tool", "--list"]), 0)
        self.assertEqual(tool.main(["tool", "--check"]), 0)
        self.assertEqual(tool.main(["tool"]), 0)


if __name__ == "__main__":
    unittest.main()
