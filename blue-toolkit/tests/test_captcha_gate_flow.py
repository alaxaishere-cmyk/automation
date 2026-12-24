# This file is part of blue-toolkit.
# blue-toolkit is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.

"""Auto-pause / auto-resume flow of WebSolver (no network, no Discord)."""

import asyncio
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)

from modules.web_solver import WebSolver  # noqa: E402


from modules.captcha_gate import SOLVE_COST

CH_COST = SOLVE_COST["captchaly"]


class FakeBot:
    def __init__(self, base: Path, solver_cfg=None):
        self.base_dir = str(base)
        self.logs = []
        self.paused = False
        self.pause_reason = None
        self.user = type("U", (), {"id": 123})()
        self.config = {
            "security": {
                "captcha_solver": solver_cfg
                or {
                    "enabled": True,
                    "service": "captchaly",
                    "captchaly_api_key": "cap-key",
                    "yescaptcha_api_key": "yes-key",
                    "owo_click_verify": False,
                }
            }
        }

    def log(self, level, message):
        self.logs.append((level, str(message)))


def make_solver(tmp: str, solver_cfg=None):
    base = Path(tmp)
    (base / "config").mkdir(parents=True, exist_ok=True)
    (base / "config" / "settings.json").write_text(
        json.dumps({"security": {"captcha_solver": solver_cfg or {}}})
    )
    return WebSolver(FakeBot(base, solver_cfg)), base


class TestPauseResume(unittest.IsolatedAsyncioTestCase):
    async def test_pause_when_all_providers_empty(self):
        with tempfile.TemporaryDirectory() as tmp:
            solver, base = make_solver(tmp)
            solver.gate.note("captchaly", 0)
            solver.gate.note("yescaptcha", 0)
            await solver._pause_no_credits()
            self.assertTrue(solver.bot.paused)
            self.assertEqual(solver.bot.pause_reason, "credits")
            data = json.loads((base / "data" / "captcha_pause.json").read_text())
            self.assertEqual(data["reason"], "credits")
            self.assertTrue(any("Auto-pause" in msg for _, msg in solver.bot.logs))

    async def test_resume_after_topup(self):
        with tempfile.TemporaryDirectory() as tmp:
            solver, base = make_solver(tmp)
            solver.gate.note("captchaly", 0)
            solver.gate.note("yescaptcha", 0)
            await solver._pause_no_credits()
            solver.gate.note("captchaly", 5.0)
            solver._maybe_resume()
            self.assertFalse(solver.bot.paused)
            self.assertIsNone(solver.bot.pause_reason)
            self.assertFalse((base / "data" / "captcha_pause.json").exists())

    async def test_resume_does_not_touch_foreign_pause(self):
        with tempfile.TemporaryDirectory() as tmp:
            solver, _ = make_solver(tmp)
            solver.gate.note("captchaly", 5.0)
            solver.bot.paused = True
            solver.bot.pause_reason = "guard"
            solver._maybe_resume()
            self.assertTrue(solver.bot.paused)

    async def test_foreign_pause_without_file_is_kept(self):
        with tempfile.TemporaryDirectory() as tmp:
            solver, _ = make_solver(tmp)
            solver.bot.paused = True
            solver.bot.pause_reason = "credits"  # stale reason, no pause file
            solver.gate.note("captchaly", 5.0)
            solver._maybe_resume()
            self.assertTrue(solver.bot.paused)

    async def test_pause_is_idempotent(self):
        with tempfile.TemporaryDirectory() as tmp:
            solver, _ = make_solver(tmp)
            solver.gate.note("captchaly", 0)
            solver.gate.note("yescaptcha", 0)
            await solver._pause_no_credits()
            first = len(solver.bot.logs)
            await solver._pause_no_credits()
            self.assertEqual(len(solver.bot.logs), first)


class TestGateRefresh(unittest.IsolatedAsyncioTestCase):
    async def test_refresh_feeds_balances(self):
        with tempfile.TemporaryDirectory() as tmp:
            solver, _ = make_solver(tmp)

            async def fake_balance():
                return 9.5

            solver._gate_balance_getter = lambda name: fake_balance  # type: ignore[assignment]
            await solver._refresh_gate(["captchaly"])
            self.assertEqual(solver.gate.balances()["captchaly"], 9.5)
            self.assertEqual(solver.gate.state_of("captchaly"), "ok")

    async def test_low_credit_switches_to_second_provider(self):
        with tempfile.TemporaryDirectory() as tmp:
            solver, _ = make_solver(tmp)
            solver.gate.note("captchaly", CH_COST)    # 1 solve → low
            solver.gate.note("yescaptcha", 600)     # plenty
            self.assertEqual(solver.gate.state_of("captchaly"), "low")
            self.assertEqual(solver.gate.pick("captchaly"), "yescaptcha")
            self.assertFalse(solver.gate.exhausted())

    async def test_order_from_settings(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = {
                "enabled": True,
                "service": "yescaptcha",
                "yescaptcha_api_key": "y",
                "provider_order": ["yescaptcha", "captchaly"],
                "min_credits": 3,
                "owo_click_verify": False,
            }
            solver, _ = make_solver(tmp, cfg)
            self.assertEqual(solver.gate.order, ["yescaptcha", "captchaly"])
            self.assertEqual(solver.gate.min_credits, 3)


class TestNoCaptchaGate(unittest.IsolatedAsyncioTestCase):
    async def test_auto_verify_skips_paid_solve_when_no_captcha(self):
        with tempfile.TemporaryDirectory() as tmp:
            solver, _ = make_solver(tmp)

            async def fake_click_verify(*args, **kwargs):
                return {"ok": False, "reason": "no_challenge", "steps": []}

            solver.click_verify = fake_click_verify  # type: ignore[assignment]
            called = {"balance": 0}

            async def fake_getter(name):
                called["balance"] += 1
                return 10.0

            solver._gate_balance_getter = lambda name: fake_getter  # type: ignore[assignment]
            solver.solver_cfg["owo_click_verify"] = True

            result = await solver.auto_verify()
            self.assertFalse(result)
            self.assertEqual(called["balance"], 0)  # koi balance check / spend nahi
            self.assertEqual(solver.last_solve_error, "no_challenge")


if __name__ == "__main__":
    unittest.main()
