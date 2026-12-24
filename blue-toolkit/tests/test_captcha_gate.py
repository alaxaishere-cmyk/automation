# This file is part of blue-toolkit.
# blue-toolkit is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.

"""Unit tests for modules/captcha_gate.py (provider order, low-credit pause)."""

import os
import sys
import unittest

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)

from modules.captcha_gate import (  # noqa: E402
    CaptchaGate,
    credit_floor,
    SOLVE_COST,
    needs_paid_solve,
    next_provider,
    normalize_order,
    provider_state,
    select_provider,
    should_pause,
    solves_left,
    summarize,
)


# Captchaly ka asli per-solve rate (modules.captcha_gate se) — tests isi
# ke hisaab se low/floor check karte hain (pehle $0.10 hardcoded tha).
CH_COST = SOLVE_COST["captchaly"]


class TestOrder(unittest.TestCase):
    def test_normalize(self):
        self.assertEqual(normalize_order("yescaptcha,captchaly"), ["yescaptcha", "captchaly"])
        self.assertEqual(normalize_order(["Captchaly", "captchaly"]), ["captchaly", "yescaptcha"])
        self.assertEqual(normalize_order(""), ["captchaly", "yescaptcha"])
        self.assertEqual(normalize_order("nope"), ["captchaly", "yescaptcha"])

    def test_next(self):
        self.assertEqual(next_provider(["captchaly", "yescaptcha"], "captchaly"), "yescaptcha")
        self.assertEqual(next_provider(["captchaly", "yescaptcha"], "yescaptcha"), "captchaly")
        self.assertEqual(next_provider(["captchaly", "yescaptcha"], None), "captchaly")


class TestCredits(unittest.TestCase):
    def test_floor_is_two_solves(self):
        self.assertAlmostEqual(credit_floor("captchaly", 2), round(CH_COST * 2, 6))
        self.assertAlmostEqual(credit_floor("yescaptcha", 2), 60.0)
        self.assertEqual(credit_floor("captchaly", 0), 0.0)

    def test_states(self):
        self.assertEqual(provider_state(None, "captchaly"), "unknown")
        self.assertEqual(provider_state(0, "captchaly"), "empty")
        self.assertEqual(provider_state(CH_COST, "captchaly"), "low")   # ~1 solve left
        self.assertEqual(provider_state(CH_COST * 100, "captchaly"), "ok")
        self.assertEqual(provider_state(45, "yescaptcha"), "low")
        self.assertEqual(provider_state(300, "yescaptcha"), "ok")

    def test_solves_left(self):
        self.assertEqual(solves_left(1.0, "captchaly"), int(1.0 / CH_COST))
        self.assertEqual(solves_left(300, "yescaptcha"), 10)
        self.assertIsNone(solves_left(None, "captchaly"))


class TestSelection(unittest.TestCase):
    def test_first_usable_in_order(self):
        states = {"captchaly": "ok", "yescaptcha": "ok"}
        self.assertEqual(select_provider(states, ["yescaptcha", "captchaly"]), "yescaptcha")
        self.assertEqual(select_provider(states, ["captchaly", "yescaptcha"]), "captchaly")

    def test_failover(self):
        states = {"captchaly": "empty", "yescaptcha": "ok"}
        self.assertEqual(select_provider(states, ["captchaly", "yescaptcha"]), "yescaptcha")

    def test_low_counts_as_unusable(self):
        states = {"captchaly": "low", "yescaptcha": "low"}
        self.assertIsNone(select_provider(states, ["captchaly", "yescaptcha"]))
        self.assertTrue(should_pause(states, ["captchaly", "yescaptcha"]))

    def test_unknown_does_not_block(self):
        states = {"captchaly": "unknown", "yescaptcha": "empty"}
        self.assertEqual(select_provider(states, ["captchaly", "yescaptcha"]), "captchaly")
        self.assertFalse(should_pause(states, ["captchaly", "yescaptcha"]))

    def test_summary_marks_low(self):
        text = summarize({"captchaly": "low", "yescaptcha": "ok"}, {"captchaly": 0.1, "yescaptcha": 900})
        self.assertIn("🟡", text)
        self.assertIn("🟢", text)
        self.assertIn("low", text)


class TestPaidSolveGate(unittest.TestCase):
    def test_no_captcha_means_no_spend(self):
        for reason in ("no_challenge", "no_active_challenge", "no_captcha_token"):
            self.assertFalse(needs_paid_solve(reason))

    def test_real_failures_need_a_solve(self):
        self.assertTrue(needs_paid_solve("click_verify_failed"))
        self.assertTrue(needs_paid_solve(""))
        self.assertTrue(needs_paid_solve(None))
        self.assertTrue(needs_paid_solve("timeout_while_solving"))


class TestGateRuntime(unittest.TestCase):
    def gate(self, order=None, min_credits=2):
        return CaptchaGate(order=order or ["captchaly", "yescaptcha"], min_credits=min_credits, ttl=60)

    def test_pick_prefers_configured_first(self):
        gate = self.gate()
        gate.note("captchaly", 5.0)
        gate.note("yescaptcha", 900)
        self.assertEqual(gate.pick(), "captchaly")

    def test_auto_switch_when_low(self):
        gate = self.gate()
        gate.note("captchaly", CH_COST)   # 1 solve left → low
        gate.note("yescaptcha", 900)
        self.assertEqual(gate.state_of("captchaly"), "low")
        self.assertEqual(gate.pick("captchaly"), "yescaptcha")
        self.assertEqual(gate.last_switch, {"from": "captchaly", "to": "yescaptcha"})

    def test_resume_after_topup(self):
        gate = self.gate()
        gate.note("captchaly", CH_COST)
        gate.note("yescaptcha", 0)
        self.assertTrue(gate.exhausted())
        gate.note("captchaly", 8.0)   # topped up
        self.assertFalse(gate.exhausted())
        self.assertEqual(gate.pick(), "captchaly")

    def test_mark_empty_on_insufficient(self):
        gate = self.gate()
        gate.note("captchaly", 5.0)
        gate.note("yescaptcha", 900)
        gate.mark_empty("captchaly")
        self.assertEqual(gate.state_of("captchaly"), "empty")
        self.assertEqual(gate.pick(), "yescaptcha")

    def test_freshness(self):
        gate = self.gate()
        self.assertIn("captchaly", gate.stale_providers())
        gate.note("captchaly", 5.0)
        self.assertNotIn("captchaly", gate.stale_providers())

    def test_configure_changes_order(self):
        gate = self.gate()
        self.assertTrue(gate.configure(order="yescaptcha,captchaly", min_credits=3))
        self.assertEqual(gate.order, ["yescaptcha", "captchaly"])
        self.assertEqual(gate.min_credits, 3)
        self.assertFalse(gate.configure(order="yescaptcha,captchaly", min_credits=3))

    def test_snapshot(self):
        gate = self.gate()
        gate.note("captchaly", 5.0)
        snap = gate.snapshot()
        self.assertEqual(snap["order"], ["captchaly", "yescaptcha"])
        self.assertFalse(snap["exhausted"])
        self.assertEqual(snap["states"]["captchaly"], "ok")


if __name__ == "__main__":
    unittest.main()
