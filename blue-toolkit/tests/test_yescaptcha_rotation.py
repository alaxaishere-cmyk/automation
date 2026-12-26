"""Yescaptcha multi-key rotation (live bug: key khatam -> solve fail)."""

import asyncio
import json
import sys
import tempfile
import types
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from modules.web_solver import WebSolver  # noqa: E402


class FakeBot:
    def __init__(self, base_dir):
        self.base_dir = Path(base_dir)
        self.token = "fake-token"
        self.config = {}
        self.user = types.SimpleNamespace(id=1)
        self.logs = []

    def log(self, level, message):
        self.logs.append((level, message))


def make_solver(base_dir, api_key, keys):
    solver = WebSolver.__new__(WebSolver)
    solver.bot = FakeBot(base_dir)
    solver.site_key = "site"
    solver.solver_cfg = {
        "yescaptcha_api_key": api_key,
        "yescaptcha_api_keys": list(keys),
    }
    solver.last_solve_error = None
    solver.service = None
    return solver


class KeyOrderTests(unittest.TestCase):
    def test_primary_first_dedup_and_exhausted_last(self):
        tmp = tempfile.TemporaryDirectory()
        with tmp:
            solver = make_solver(tmp.name, "key-A", ["key-B", "key-A", "key-C"])
            solver._save_yescaptcha_state({"exhausted": ["key-B"]})
            entries = solver._yescaptcha_keys()
            self.assertEqual([e["key"] for e in entries], ["key-A", "key-C", "key-B"])
            self.assertTrue(entries[-1]["exhausted"])

    def test_empty_settings_gives_no_keys(self):
        tmp = tempfile.TemporaryDirectory()
        with tmp:
            solver = make_solver(tmp.name, "", [])
            self.assertEqual(solver._yescaptcha_keys(), [])


class RotationTests(unittest.TestCase):
    def _prepare(self, tmp, api_key, keys):
        base = Path(tmp)
        (base / "config").mkdir(parents=True, exist_ok=True)
        (base / "config" / "settings.json").write_text(
            json.dumps({"security": {"captcha_solver": {"yescaptcha_api_key": api_key}}})
        )
        return make_solver(base, api_key, keys)

    def test_dead_key_switches_to_next_key_same_challenge(self):
        tmp = tempfile.TemporaryDirectory()
        with tmp:
            solver = self._prepare(tmp.name, "dead-key", ["dead-key", "live-key"])
            seen = []

            async def fake_attempt(self, service_name, attempt, page_url=None):
                seen.append(self.service.api_key)
                if self.service.api_key == "dead-key":
                    self.last_solve_error = "insufficient"
                    return False
                self.last_solve_error = None
                return True

            solver._attempt_solve = types.MethodType(fake_attempt, solver)
            ok = asyncio.run(solver._auto_verify_yescaptcha(3))

            self.assertTrue(ok)
            self.assertEqual(seen, ["dead-key", "live-key"])
            state = solver._load_yescaptcha_state()
            self.assertEqual(state["exhausted"], ["dead-key"])
            self.assertEqual(state["active"], "live-key")
            doc = json.loads((Path(tmp.name) / "config" / "settings.json").read_text())
            self.assertEqual(
                doc["security"]["captcha_solver"]["yescaptcha_api_key"], "live-key"
            )

    def test_all_keys_dead_reports_keys_exhausted(self):
        tmp = tempfile.TemporaryDirectory()
        with tmp:
            solver = self._prepare(tmp.name, "k1", ["k1", "k2"])

            async def fake_attempt(self, service_name, attempt, page_url=None):
                self.last_solve_error = "insufficient"
                return False

            solver._attempt_solve = types.MethodType(fake_attempt, solver)
            ok = asyncio.run(solver._auto_verify_yescaptcha(2))
            self.assertFalse(ok)
            self.assertEqual(solver.last_solve_error, "keys_exhausted")
            self.assertEqual(
                sorted(solver._load_yescaptcha_state()["exhausted"]), ["k1", "k2"]
            )

    def test_stale_exhausted_marks_are_retried_once(self):
        """Top-up ke baad bhi keys_exhausted aata tha — ab marks clear hote hain."""
        tmp = tempfile.TemporaryDirectory()
        with tmp:
            solver = self._prepare(tmp.name, "k1", ["k1", "k2"])
            solver._save_yescaptcha_state({"exhausted": ["k1", "k2"]})
            seen = []

            async def fake_attempt(self, service_name, attempt, page_url=None):
                seen.append(self.service.api_key)
                return True

            solver._attempt_solve = types.MethodType(fake_attempt, solver)
            ok = asyncio.run(solver._auto_verify_yescaptcha(1))

            self.assertTrue(ok)
            self.assertTrue(seen, "stale exhausted marks ke baad bhi try hona chahiye")
            self.assertEqual(solver._load_yescaptcha_state().get("exhausted"), [])

    def test_exhausted_keys_are_skipped_on_next_run(self):
        tmp = tempfile.TemporaryDirectory()
        with tmp:
            solver = self._prepare(tmp.name, "k1", ["k1", "k2"])
            solver._save_yescaptcha_state({"exhausted": ["k1"]})
            seen = []

            async def fake_attempt(self, service_name, attempt, page_url=None):
                seen.append(self.service.api_key)
                return True

            solver._attempt_solve = types.MethodType(fake_attempt, solver)
            self.assertTrue(asyncio.run(solver._auto_verify_yescaptcha(1)))
            self.assertEqual(seen, ["k2"])


if __name__ == "__main__":
    unittest.main()
