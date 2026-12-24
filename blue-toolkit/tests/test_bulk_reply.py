# This file is part of blue-toolkit.
# blue-toolkit is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.

"""Unit tests for bulk OwO replies (`owo sell all` / `lootbox all` / `crate all`)."""

import os
import sys
import unittest

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)

from modules.cowoncy_ops import (  # noqa: E402
    bulk_command,
    normalize_bulk_kind,
    parse_bulk_reply,
)


class KindTests(unittest.TestCase):
    def test_normalize(self):
        self.assertEqual(normalize_bulk_kind("sell"), "sell")
        self.assertEqual(normalize_bulk_kind("lb"), "lootbox")
        self.assertEqual(normalize_bulk_kind("WC"), "crate")
        self.assertEqual(normalize_bulk_kind("weapon crate"), "crate")
        self.assertIsNone(normalize_bulk_kind(""))

    def test_commands(self):
        self.assertEqual(bulk_command("sell"), "owo sell all")
        self.assertEqual(bulk_command("lb"), "owo lootbox all")
        self.assertEqual(bulk_command("wc"), "owo crate all")
        self.assertIsNone(bulk_command("nuke"))


class SellReplyTests(unittest.TestCase):
    def test_sold_with_cowoncy(self):
        out = parse_bulk_reply(
            "**💰 | test, you sold **24** animals for **1,240** cowoncy!**", "sell"
        )
        self.assertTrue(out["matched"])
        self.assertEqual(out["count"], 24)
        self.assertEqual(out["cowoncy"], 1240)
        self.assertFalse(out["empty"])

    def test_sold_variant_with_emoji_tag(self):
        out = parse_bulk_reply(
            "you sold 12 animals for 445 <:cowoncy:1234>", "sellall"
        )
        self.assertEqual(out["count"], 12)
        self.assertEqual(out["cowoncy"], 445)

    def test_nothing_to_sell(self):
        out = parse_bulk_reply(
            "**❌ | test, you don't have any animals to sell!**", "sell"
        )
        self.assertTrue(out["matched"])
        self.assertTrue(out["empty"])
        self.assertEqual(out["count"], 0)
        self.assertEqual(out["cowoncy"], 0)


class OpenReplyTests(unittest.TestCase):
    def test_lootboxes(self):
        out = parse_bulk_reply("**🎁 | test, you opened **5** lootboxes!**", "lb")
        self.assertTrue(out["matched"])
        self.assertEqual(out["count"], 5)

    def test_no_lootboxes(self):
        out = parse_bulk_reply("you don't have any lootboxes!", "lootbox")
        self.assertTrue(out["empty"])

    def test_weapon_crates(self):
        out = parse_bulk_reply("**🔫 | test, you opened **3** weapon crates!**", "wc")
        self.assertEqual(out["count"], 3)
        self.assertFalse(out["empty"])

    def test_no_crates(self):
        out = parse_bulk_reply("you don't have any crates!", "crate")
        self.assertTrue(out["empty"])

    def test_unrelated_chatter_not_matched(self):
        out = parse_bulk_reply("**test** currently has **1,234** cowoncy!", "sell")
        self.assertFalse(out["matched"])
        self.assertIsNone(out["count"])

    def test_unknown_kind_returns_blank(self):
        out = parse_bulk_reply("you sold 5 animals for 10 cowoncy", "nuke")
        self.assertEqual(out, {"count": None, "cowoncy": None, "empty": False, "matched": False})


if __name__ == "__main__":
    unittest.main()
