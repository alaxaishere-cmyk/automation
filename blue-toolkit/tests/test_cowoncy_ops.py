# This file is part of blue-toolkit.
# blue-toolkit is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.

"""Unit tests for modules/cowoncy_ops.py (pure helpers, no Discord)."""

import os
import sys
import unittest

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)

from modules.cowoncy_ops import (  # noqa: E402
    find_confirm_button,
    format_amount,
    is_give_prompt,
    parse_cash,
    parse_give,
    plan_transfer,
    stock_rows,
    steps_summary,
    total_cash,
)


class TestParseGiveNoUser(unittest.TestCase):
    """OwO ko target nahi mila → ``no_user`` (refused/unknown nahi)."""

    def test_cannot_find_that_user(self):
        self.assertEqual(parse_give("I cannot find that user!").get("state"), "no_user")

    def test_apostrophe_variant(self):
        self.assertEqual(parse_give("couldn't find that user").get("state"), "no_user")

    def test_unknown_user(self):
        self.assertEqual(parse_give("unknown user").get("state"), "no_user")

    def test_gave_still_ok(self):
        self.assertEqual(
            parse_give("**killer** gave **100** cowoncy to **BLUEX**!").get("state"),
            "ok",
        )


class TestParseCash(unittest.TestCase):
    def test_has_form(self):
        self.assertEqual(
            parse_cash("🌱 | **bluex_001** currently has **1,234,567** cowoncy!"),
            1_234_567,
        )

    def test_have_form(self):
        self.assertEqual(parse_cash("you currently have **123** cowoncy"), 123)

    def test_unknown(self):
        self.assertIsNone(parse_cash("owo cash is on cooldown"))
        self.assertIsNone(parse_cash(""))


class TestParseGive(unittest.TestCase):
    def test_success(self):
        result = parse_give("**blue** gave **5,000** cowoncy to **target**!")
        self.assertEqual(result["state"], "ok")
        self.assertEqual(result["amount"], 5_000)

    def test_insufficient(self):
        self.assertEqual(parse_give("you don't have enough cowoncy!")["state"], "insufficient")

    def test_refused(self):
        self.assertEqual(parse_give("owo give is disabled here")["state"], "refused")
        self.assertEqual(parse_give("you can't transfer to bots")["state"], "refused")

    def test_unknown(self):
        self.assertEqual(parse_give("")["state"], "unknown")
        self.assertEqual(parse_give("beep boop")["state"], "unknown")


class TestPlanTransfer(unittest.TestCase):
    def rows(self):
        return [
            {"uid": "1", "name": "big", "cash": 300_000},
            {"uid": "2", "name": "mid", "cash": 100_000},
            {"uid": "3", "name": "tiny", "cash": 1_200},
        ]

    def test_greedy(self):
        plan = plan_transfer(self.rows(), 350_000, reserve=1_000, min_give=10)
        self.assertEqual(
            [(s["uid"], s["amount"]) for s in plan["steps"]],
            [("1", 299_000), ("2", 51_000)],
        )
        self.assertEqual(plan["total"], 350_000)
        self.assertEqual(plan["shortfall"], 0)

    def test_no_double_use(self):
        plan = plan_transfer(self.rows(), 400_000, reserve=1_000, min_give=10)
        uids = [s["uid"] for s in plan["steps"]]
        self.assertEqual(len(uids), len(set(uids)))
        # 299,000 + 99,000 + 200 = 398,200 → 1,800 short of 400,000
        self.assertEqual(plan["total"], 398_200)
        self.assertEqual(plan["shortfall"], 1_800)

    def test_reserve_kept(self):
        plan = plan_transfer(self.rows(), 1_000_000, reserve=50_000, min_give=10)
        for step in plan["steps"]:
            self.assertGreaterEqual(step["balance"] - step["amount"], 50_000)

    def test_cap(self):
        plan = plan_transfer(self.rows(), 10_000_000, reserve=1_000, max_total=1_000)
        self.assertTrue(plan["capped"])
        self.assertEqual(plan["requested"], 1_000)

    def test_nothing_available(self):
        plan = plan_transfer([], 500)
        self.assertEqual(plan["steps"], [])
        self.assertEqual(plan["shortfall"], 500)


class TestStockRows(unittest.TestCase):
    def test_rows_and_total(self):
        stats = {
            "111": {"current_cash": 2_000, "username": "alpha"},
            "222": {"current_cash": None},
            "333": "not-a-dict",
        }
        rows = stock_rows(stats, {"111": "Alpha#1"})
        self.assertEqual(len(rows), 2)
        self.assertEqual(total_cash(rows), 2_000)
        self.assertEqual(rows[0]["name"], "Alpha#1")
        self.assertEqual(rows[0]["cash"], 2_000)

    def test_format(self):
        self.assertEqual(format_amount(1_234_567), "1,234,567")
        self.assertEqual(format_amount(None), "0")

    def test_summary(self):
        text = steps_summary([{"name": "a", "amount": 500}])
        self.assertIn("a", text)
        self.assertIn("500", text)


class FakeButton:
    def __init__(self, label, custom_id="", disabled=False):
        self.label = label
        self.custom_id = custom_id
        self.disabled = disabled


class FakeRow:
    def __init__(self, children):
        self.children = children


class TestGiveConfirmPrompt(unittest.TestCase):
    PROMPT = (
        "you are about to give cowoncy to ~ BLUEX\n"
        "To confirm this transaction, click ✅ Confirm."
    )

    def test_prompt_detected(self):
        self.assertTrue(is_give_prompt(self.PROMPT))
        self.assertTrue(is_give_prompt("ARE ABOUT TO GIVE COWONCY"))
        self.assertFalse(is_give_prompt("**KILLER** gave **100** cowoncy to **x**!"))
        self.assertFalse(is_give_prompt(""))

    def test_confirm_button_found(self):
        row = FakeRow(
            [FakeButton("✅ Confirm", "give_confirm"), FakeButton("❌ Cancel", "give_cancel")]
        )
        found = find_confirm_button([row])
        self.assertEqual(found["custom_id"], "give_confirm")
        self.assertEqual(found["label"], "✅ Confirm")

    def test_cancel_never_chosen(self):
        row = FakeRow([FakeButton("❌ Cancel", "give_cancel")])
        self.assertEqual(find_confirm_button([row]), {})

    def test_dict_shape_supported(self):
        row = {"components": [{"label": "Confirm", "custom_id": "c1"}]}
        found = find_confirm_button([row])
        self.assertEqual(found["custom_id"], "c1")

    def test_no_components(self):
        self.assertEqual(find_confirm_button(None), {})
        self.assertEqual(find_confirm_button([]), {})


if __name__ == "__main__":
    unittest.main()
