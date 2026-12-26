# This file is part of blue-toolkit.
"""Captchaly key rotation (live bug: ek hi key baar-baar, baaki 3 kabhi nahi).

26 Dec log:
    Auto-solve using Captchaly (CP_Bg9…qzWe, $0.0415)...
    ... 12s baad ...
    auto-solve failed (reason: keys_exhausted)
jabki vault me 4 funded keys ($0.34) thi.

Wajah: loop `pool.current()` use karta tha jo hamesha *active* key deta hai, aur
`seen` heuristic galat tha — isliye ek hi key repeat hoti thi aur baaki keys
kabhi try nahi hoti thi.
"""

import asyncio
import json
import sys
import tempfile
import types
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from modules.captcha_keys import load_pool  # noqa: E402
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


def make_solver(base_dir, balances):
    base = Path(base_dir)
    config_dir = base / "config"
    config_dir.mkdir(parents=True, exist_ok=True)
    keys = [
        {"key": f"CP_KEY_{index}", "balance": balance, "status": "ready"}
        for index, balance in enumerate(balances)
    ]
    (config_dir / "captchaly_keys.json").write_text(
        json.dumps({"active": keys[0]["key"] if keys else "", "keys": keys})
    )
    (config_dir / "settings.json").write_text(
        json.dumps({"security": {"captcha_solver": {}}})
    )
    solver = WebSolver.__new__(WebSolver)
    solver.bot = FakeBot(base)
    solver.site_key = "site"
    solver.solver_cfg = {}
    solver.last_solve_error = None
    solver.last_solve_provider = None
    solver.service = None
    solver.key_pool = load_pool(base)
    return solver


async def _noop_refresh(self=None):
    return None


class CaptchalyRotationTests(unittest.TestCase):
    def test_every_funded_key_is_tried(self):
        tmp = tempfile.TemporaryDirectory()
        with tmp:
            solver = make_solver(tmp.name, [0.0415, 0.1, 0.1, 0.1])
            solver.key_pool.refresh = types.MethodType(_noop_refresh, solver.key_pool)
            seen = []

            async def fake_attempt(self, service_name, attempt, page_url=None):
                seen.append(self.service.api_key)
                self.last_solve_error = "no_token"
                return False

            solver._attempt_solve = types.MethodType(fake_attempt, solver)
            ok = asyncio.run(solver._auto_verify_captchaly(1))

            self.assertFalse(ok)
            self.assertEqual(
                sorted(seen),
                ["CP_KEY_0", "CP_KEY_1", "CP_KEY_2", "CP_KEY_3"],
                "saari funded keys ek-ek baar try honi chahiye",
            )
            self.assertEqual(solver.last_solve_provider, "captchaly")
            # Asli wajah report ho, "keys_exhausted" nahi (keys to maujood hain).
            self.assertEqual(solver.last_solve_error, "no_token")

    def test_empty_pool_reports_keys_exhausted(self):
        tmp = tempfile.TemporaryDirectory()
        with tmp:
            solver = make_solver(tmp.name, [0.0, 0.0])
            solver.key_pool.refresh = types.MethodType(_noop_refresh, solver.key_pool)
            ok = asyncio.run(solver._auto_verify_captchaly(1))
            self.assertFalse(ok)
            self.assertEqual(solver.last_solve_error, "keys_exhausted")

    def test_spent_key_rotates_to_next_instantly(self):
        tmp = tempfile.TemporaryDirectory()
        with tmp:
            solver = make_solver(tmp.name, [0.1, 0.1])
            solver.key_pool.refresh = types.MethodType(_noop_refresh, solver.key_pool)
            seen = []

            async def fake_attempt(self, service_name, attempt, page_url=None):
                seen.append(self.service.api_key)
                if self.service.api_key == "CP_KEY_0":
                    self.last_solve_error = "insufficient"
                    return False
                return True

            solver._attempt_solve = types.MethodType(fake_attempt, solver)
            ok = asyncio.run(solver._auto_verify_captchaly(3))

            self.assertTrue(ok)
            self.assertEqual(seen, ["CP_KEY_0", "CP_KEY_1"])


if __name__ == "__main__":
    unittest.main()
