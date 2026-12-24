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
    embed_text,
    message_text,
    normalize_bulk_kind,
    parse_bulk_reply,
    parse_zoo,
    zoo_pages,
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


class OwORealFormatTests(unittest.TestCase):
    """Live bug: OwO "opens 12 weapon crates" likhta hai — "opened" nahi."""

    def test_opens_variant_crate(self):
        out = parse_bulk_reply(
            "Reyansh Thakur opens 12 weapon crates | and finds: "
            "<:sword:1> <:axe:2> <:shield:3>",
            "crate",
        )
        self.assertTrue(out["matched"])
        self.assertEqual(out["count"], 12)

    def test_opens_variant_lootbox(self):
        out = parse_bulk_reply("**blue** opens 5 lootboxes and finds: <:gem:1>", "lootbox")
        self.assertTrue(out["matched"])
        self.assertEqual(out["count"], 5)

    def test_and_finds_without_count_still_matched(self):
        out = parse_bulk_reply("someone opens some crates and finds: <:a:1>", "crate")
        self.assertTrue(out["matched"])
        self.assertIsNone(out["count"])

    def test_generic_open_mention_matched(self):
        out = parse_bulk_reply("you can open lootboxes with owo lootbox", "lootbox")
        self.assertTrue(out["matched"])


class ZooParseTests(unittest.TestCase):
    def test_bold_emoji_rows(self):
        body = "**test's zoo!**\n:bee: **Bee** ×3 :bug: **Bug** x 4\n**Fox** ×2"
        animals = parse_zoo(body)
        self.assertEqual(animals["bee"], 3)
        self.assertEqual(animals["bug"], 4)
        self.assertEqual(animals["fox"], 2)

    def test_parenthesis_format(self):
        animals = parse_zoo("Owl (5) · Squid (2)")
        self.assertEqual(animals["owl"], 5)
        self.assertEqual(animals["squid"], 2)

    def test_skip_words_not_animals(self):
        animals = parse_zoo("zoo page 1 of 3, total animals: 12")
        self.assertEqual(animals, {})

    def test_garbage_gives_empty(self):
        self.assertEqual(parse_zoo("Permission denied"), {})
        self.assertEqual(parse_zoo(""), {})


class EmbedTextTests(unittest.TestCase):
    """Live bug: `owo zoo` embed me aata hai, engine sirf content padhta tha."""

    EMBED = {
        "title": "**killer's zoo!**",
        "description": "**Common**\n<:bee:111> **Bee** ×12 <:bug:222> **Bug** ×3",
        "fields": [
            {"name": "**Rare**", "value": "<:cat:333> Cat ×2"},
        ],
        "footer": {"text": "page 1/2"},
    }

    def test_embed_text_collects_everything(self):
        text = embed_text(self.EMBED)
        self.assertIn("killer's zoo", text)
        self.assertIn("Bee", text)
        self.assertIn("Cat", text)
        self.assertIn("page 1/2", text)

    def test_message_text_merges_content_and_embeds(self):
        text = message_text("header", [self.EMBED])
        self.assertTrue(text.startswith("header"))
        self.assertIn("**Bug** ×3", text)

    def test_message_text_without_embeds(self):
        self.assertEqual(message_text("  hello  ", None), "hello")
        self.assertEqual(message_text("", []), "")

    def test_object_style_embed(self):
        class Footer:
            text = "foot"

        class Embed:
            title = "t"
            description = "**Bee** ×2"
            fields = []
            footer = Footer()

        text = embed_text(Embed())
        self.assertIn("Bee", text)
        self.assertIn("foot", text)


class ZooEmbedParseTests(unittest.TestCase):
    def test_emoji_id_never_becomes_count(self):
        # Regression: `<:bee:111>` ka 111 count ban raha tha.
        animals = parse_zoo("<:bee:111> **Bee** ×12")
        self.assertEqual(animals["bee"], 12)

    def test_emoji_only_rows_use_map(self):
        animals = parse_zoo(
            "<:bee:111> ×12 <:cat:222> ×3",
            {"<:bee:111>": "bee", "<:cat:222>": "cat"},
        )
        self.assertEqual(animals, {"bee": 12, "cat": 3})

    def test_rank_headings_not_animals(self):
        animals = parse_zoo("**Common** \n**Rare** \n**Bee** ×2")
        self.assertEqual(animals, {"bee": 2})

    def test_dash_and_colon_rows(self):
        animals = parse_zoo("Fox — 3\nCat: 2")
        self.assertEqual(animals["fox"], 3)
        self.assertEqual(animals["cat"], 2)

    def test_full_embed_flow(self):
        text = message_text("", [EmbedTextTests.EMBED])
        animals = parse_zoo(text, {":bee:": "bee", ":bug:": "bug", ":cat:": "cat"})
        self.assertEqual(animals["bee"], 12)
        self.assertEqual(animals["bug"], 3)
        self.assertEqual(animals["cat"], 2)

    def test_page_detection(self):
        self.assertEqual(zoo_pages("page 1/3"), {"page": 1, "total": 3})
        self.assertEqual(zoo_pages("(2/5)"), {"page": 2, "total": 5})
        self.assertEqual(zoo_pages("no pages here"), {})
        self.assertEqual(zoo_pages("page 4/2"), {})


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
