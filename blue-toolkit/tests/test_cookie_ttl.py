"""OwO cookie sliding TTL (fixed 6h window band)."""

import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)

from modules import owo_verify  # noqa: E402


class CookieTtlTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        (self.dir / "data").mkdir(parents=True, exist_ok=True)
        self.path = self.dir / "data" / "owo_cookies.json"
        self.verifier = owo_verify.OwOVerifier(
            token="tok", state_dir=str(self.dir), user_id="111"
        )

    def tearDown(self):
        os.environ.pop("OWO_COOKIE_MAX_AGE_H", None)
        self.tmp.cleanup()

    def _write(self, saved_at):
        self.path.write_text(
            json.dumps({"111": {"cookie": "connect.sid=abc", "saved_at": saved_at}})
        )

    def test_env_defaults_to_24h(self):
        os.environ.pop("OWO_COOKIE_MAX_AGE_H", None)
        self.assertEqual(owo_verify._env_cookie_max_age(), 24 * 3600)

    def test_load_cookie_uses_env_ttl(self):
        now = time.time()
        self._write(now - 20 * 3600)  # 20h purani
        os.environ["OWO_COOKIE_MAX_AGE_H"] = "24"
        self.assertEqual(self.verifier._load_cookie(), "connect.sid=abc")
        os.environ["OWO_COOKIE_MAX_AGE_H"] = "6"  # purana behaviour
        self.assertEqual(self.verifier._load_cookie(), "")

    def test_touch_extends_saved_at(self):
        old = time.time() - 5 * 3600
        self._write(old)
        self.verifier._touch_cookie()
        entry = json.loads(self.path.read_text())["111"]
        self.assertGreater(entry["saved_at"], old)
        self.assertIn("last_ok", entry)

    def test_touch_tolerates_missing_entry(self):
        self.path.write_text(json.dumps({}))
        self.verifier._touch_cookie()  # crash nahi hona chahiye
        self.assertEqual(json.loads(self.path.read_text()), {})
