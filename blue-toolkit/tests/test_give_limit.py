# This file is part of blue-toolkit.
# blue-toolkit is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.

"""OwO daily give/receive limit parse + gate solve-cost.

Real bug tha: `owo give` ka limit reply (", you can only send **106,000**
more cowoncy today!") classify hi nahi hota tha — state `unknown` rehta tha,
bot confirm button dhoondhta rehta tha aur card par galat wajah
"confirm click nahi hua" chhapti thi.
"""

import os
import sys
import unittest

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)

from modules.cowoncy_ops import parse_give  # noqa: E402
from modules import captcha_gate  # noqa: E402


class GiveLimitParseTests(unittest.TestCase):
    def test_send_limit_extracts_allowed(self):
        parsed = parse_give("❌ | KILLER, you can only send **106,000** more cowoncy today!")
        self.assertEqual(parsed["state"], "limit")
        self.assertEqual(parsed["kind"], "send")
        self.assertEqual(parsed["amount"], 106_000)

    def test_receive_limit_extracts_allowed(self):
        parsed = parse_give(", **Notgabru** can only receive **5,000** more cowoncy today!")
        self.assertEqual(parsed["state"], "limit")
        self.assertEqual(parsed["kind"], "receive")
        self.assertEqual(parsed["amount"], 5_000)

    def test_already_hit_daily_limit(self):
        parsed = parse_give("you already hit your daily cowoncy give limit of: **106,000**")
        self.assertEqual(parsed["state"], "limit")
        self.assertIsNone(parsed["amount"])

    def test_cannot_receive_any_more(self):
        parsed = parse_give(", **x** cannot receive any more cowoncy today.")
        self.assertEqual(parsed["state"], "limit")
        self.assertEqual(parsed["kind"], "receive")

    def test_success_still_success(self):
        parsed = parse_give("KILLER gave 5,000 cowoncy to Notgabru!")
        self.assertEqual(parsed["state"], "ok")
        self.assertEqual(parsed["amount"], 5_000)

    def test_insufficient_not_confused_with_limit(self):
        parsed = parse_give("you silly hooman! You don't have enough cowoncy!")
        self.assertEqual(parsed["state"], "insufficient")


class CaptchalyCostTests(unittest.TestCase):
    def test_cost_is_realistic(self):
        # $0.10 (33x zyada) tha — $0.30 par hi provider pause ho jata tha.
        self.assertLessEqual(captcha_gate.solve_cost("captchaly"), 0.01)

    def test_solves_left_from_real_balance(self):
        solves = captcha_gate.solves_left(0.342, "captchaly")
        self.assertGreaterEqual(solves, 100)

    def test_floor_is_paisa_not_dollars(self):
        self.assertLess(captcha_gate.credit_floor("captchaly", 3), 0.05)


if __name__ == "__main__":
    unittest.main()
