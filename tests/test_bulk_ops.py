"""Tests for `bulk_ops.py` — `!sell all` / `!lb all` / `!wc all` cards.

Cards pure functions hain (Discord ke bina), isliye ye tests offline chalte hain.
Engine side ke parsers `blue-toolkit/tests/test_bulk_reply.py` me test hote hain.
"""

import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import bulk_ops  # noqa: E402

NAMES = ["acc_one", "acc_two", "acc_three"]

SELL_ROWS = [
    {"uid": "1", "name": "acc_one", "count": 24, "cowoncy": 1240, "empty": False},
    {"uid": "2", "name": "acc_two", "count": 18, "cowoncy": 980, "empty": False},
    {"uid": "3", "name": "acc_three", "count": 0, "cowoncy": 0, "empty": True},
    {"uid": "4", "name": "acc_four", "error": "reply nahi aaya"},
]

OPEN_ROWS = [
    {"uid": "1", "name": "acc_one", "count": 5, "empty": False},
    {"uid": "2", "name": "acc_two", "count": 3, "empty": False},
]


class KindTests(unittest.TestCase):
    def test_aliases(self):
        self.assertEqual(bulk_ops.normalize_kind("sell"), "sell")
        self.assertEqual(bulk_ops.normalize_kind("lb"), "lootbox")
        self.assertEqual(bulk_ops.normalize_kind("lootbox"), "lootbox")
        self.assertEqual(bulk_ops.normalize_kind("wc"), "crate")
        self.assertEqual(bulk_ops.normalize_kind("Weapon Crate"), "crate")
        self.assertIsNone(bulk_ops.normalize_kind("nuke"))

    def test_owo_commands(self):
        self.assertEqual(bulk_ops.kind_info("sell")["owo"], "owo sell all")
        self.assertEqual(bulk_ops.kind_info("lb")["owo"], "owo lootbox all")
        self.assertEqual(bulk_ops.kind_info("wc")["owo"], "owo crate all")

    def test_accents_differ(self):
        accents = {bulk_ops.accent_of(k) for k in ("sell", "lb", "wc")}
        self.assertEqual(len(accents), 3)

    def test_request_payload(self):
        payload = bulk_ops.request_payload("lb", gap_sec=5)
        self.assertEqual(payload["action"], "bulk")
        self.assertEqual(payload["what"], "lootbox")
        self.assertEqual(payload["gap_sec"], 5.0)


class ConfirmCardTests(unittest.TestCase):
    def test_shows_count_command_and_warning(self):
        lines = bulk_ops.confirm_lines("sell", NAMES, gap_sec=6)
        body = "\n".join(lines)
        self.assertIn("SELL ALL", body)
        self.assertIn("**Accounts** — 3", body)
        self.assertIn("`owo sell all`", body)
        self.assertIn("wapas nahi aayenge", body)
        self.assertIn("✅ Confirm", body)
        self.assertIn("`acc_two`", body)

    def test_lootbox_and_crate_wording(self):
        self.assertIn("`owo lootbox all`", "\n".join(bulk_ops.confirm_lines("lb", NAMES)))
        self.assertIn("`owo crate all`", "\n".join(bulk_ops.confirm_lines("wc", NAMES)))

    def test_no_accounts_gives_hint(self):
        body = "\n".join(bulk_ops.confirm_lines("sell", []))
        self.assertIn("Koi account nahi mila", body)

    def test_long_name_list_truncated(self):
        names = [f"acc_{i}" for i in range(20)]
        body = "\n".join(bulk_ops.confirm_lines("sell", names))
        self.assertIn("+8 more", body)


class RunningCardTests(unittest.TestCase):
    def test_eta_math(self):
        lines = bulk_ops.running_lines("sell", 9, gap_sec=6)
        body = "\n".join(lines)
        self.assertIn("chal raha hai", body)
        # 9 accounts * 14s = 126s -> 2m 06s
        self.assertIn("~2m 06s", body)

    def test_one_account_short_eta(self):
        body = "\n".join(bulk_ops.running_lines("lb", 1, gap_sec=6))
        self.assertIn("~0m 14s", body)


class ResultCardTests(unittest.TestCase):
    def test_totals_and_status_counts(self):
        lines = bulk_ops.result_lines("sell", SELL_ROWS, took=134, engine="bulk-1")
        body = "\n".join(lines)
        self.assertIn("**Accounts** — 4 (2 ok · 1 empty · 1 fail)", body)
        self.assertIn("**Total** — **42** animals · **+2,220** cowoncy", body)
        self.assertIn("+1,240", body)
        self.assertIn("kuch nahi tha", body)
        self.assertIn("reply nahi aaya", body)
        self.assertIn("2m 14s", body)
        self.assertIn("engine bulk-1", body)

    def test_open_kind_has_no_cowoncy_column(self):
        body = "\n".join(bulk_ops.result_lines("lb", OPEN_ROWS))
        self.assertIn("**Total** — **8** lootboxes", body)
        self.assertNotIn("cowoncy", body.split("Total")[-1])

    def test_rows_limited_with_overflow(self):
        rows = [
            {"uid": str(i), "name": f"acc_{i}", "count": 1, "empty": False}
            for i in range(30)
        ]
        body = "\n".join(bulk_ops.result_lines("wc", rows, limit=25))
        self.assertIn("+5 more", body)

    def test_empty_rows_message(self):
        body = "\n".join(bulk_ops.result_lines("sell", []))
        self.assertIn("koi account report nahi kiya", body)

    def test_unparsed_reply_counts_as_failure(self):
        rows = [{"uid": "1", "name": "a", "error": "reply samajh nahi aaya", "matched": False}]
        body = "\n".join(bulk_ops.result_lines("sell", rows))
        self.assertIn("(0 ok · 0 empty · 1 fail)", body)
        self.assertIn("samajh nahi aaya", body)

    def test_small_took_shows_seconds(self):
        body = "\n".join(bulk_ops.result_lines("lb", OPEN_ROWS, took=42))
        self.assertIn("-# 42s", body)


class ReplyStatusTests(unittest.TestCase):
    """OwO ne kaam kiya par count nahi mila — jhoothe "reply nahi aaya" na dikhe."""

    def test_count_none_shows_chala(self):
        rows = [{"uid": "1", "name": "acc", "count": None, "matched": True}]
        body = "\n".join(bulk_ops.result_lines("crate", rows))
        self.assertIn("✅ chala (count nahi mila)", body)
        self.assertIn("(1 ok · 0 empty · 0 fail)", body)

    def test_unmatched_row_shows_reply_snippet(self):
        rows = [
            {
                "uid": "1",
                "name": "acc",
                "error": "reply samajh nahi aaya",
                "matched": False,
                "reply": "Reyansh Thakur opens 12 weapon crates | and finds:",
            }
        ]
        body = "\n".join(bulk_ops.result_lines("crate", rows))
        self.assertIn("opens 12 weapon crates", body)
        self.assertIn("(0 ok · 0 empty · 1 fail)", body)


class ZooPreviewTests(unittest.TestCase):
    ZOO_ROWS = [
        {
            "uid": "1",
            "name": "killer_01",
            "animals": [{"name": "bee", "count": 10}, {"name": "wolf", "count": 1}],
            "total": 11,
        },
        {"uid": "2", "name": "killer_02", "error": "zoo reply nahi mila"},
    ]

    def test_preview_totals_and_failures(self):
        body = "\n".join(bulk_ops.preview_lines(self.ZOO_ROWS, took=95))
        self.assertIn("SELL ALL · preview", body)
        self.assertIn("(1 zoo ok · 1 fail)", body)
        self.assertIn("**11** animals · ≈ **250,010** cowoncy", body)
        self.assertIn("owo zoo` (kuch nahi becha", body)
        self.assertIn("Sell All dabao", body)
        self.assertIn("1m 35s", body)

    def test_preview_unknown_animal_flagged(self):
        rows = [
            {
                "uid": "1",
                "name": "a",
                "animals": [{"name": "mystery_beast", "count": 3}],
                "total": 3,
            }
        ]
        body = "\n".join(bulk_ops.preview_lines(rows))
        self.assertIn("Unknown", body)
        self.assertIn("mystery_beast", body)
        self.assertIn("≈ **0** cowoncy", body)

    def test_preview_top_value(self):
        body = "\n".join(bulk_ops.preview_lines(self.ZOO_ROWS))
        self.assertIn("Top value", body)
        self.assertIn("wolf` ×1 (250,000)", body)

    def test_preview_total_matches_rows(self):
        self.assertEqual(bulk_ops.preview_total(self.ZOO_ROWS), 250010)

    def test_preview_rows_limited(self):
        rows = [
            {"uid": str(i), "name": f"acc_{i}", "animals": [{"name": "bee", "count": 1}]}
            for i in range(30)
        ]
        body = "\n".join(bulk_ops.preview_lines(rows, limit=25))
        self.assertIn("+5 more", body)

    def test_failed_row_shows_owo_raw_snippet(self):
        rows = [
            {
                "uid": "1",
                "name": "acc.",
                "error": "zoo reply nahi mila / parse nahi hua",
                "raw": "**acc.'s zoo!** something odd",
            }
        ]
        body = "\n".join(bulk_ops.preview_lines(rows))
        self.assertIn("something odd", body)

    def test_names_have_trailing_dot_stripped(self):
        rows = [{"uid": "1", "name": "i_m_rocky_bhai.", "animals": [{"name": "bee", "count": 1}]}]
        body = "\n".join(bulk_ops.preview_lines(rows))
        self.assertIn("`i_m_rocky_bhai`", body)
        self.assertNotIn("i_m_rocky_bhai.`", body)

    def test_clean_name_helper(self):
        self.assertEqual(bulk_ops.clean_name(" acc.  "), "acc")
        self.assertEqual(bulk_ops.clean_name(""), "?")
        self.assertEqual(bulk_ops.clean_name(None), "?")

    def test_zoo_running_eta(self):
        body = "\n".join(bulk_ops.zoo_running_lines(3, gap_sec=4))
        self.assertIn("zoo check", body)
        self.assertIn("~1m 12s", body)
        self.assertIn("kuch nahi becha", body)


class SoldCompareTests(unittest.TestCase):
    def test_estimate_line_added(self):
        rows = [{"uid": "1", "name": "a", "count": 11, "cowoncy": 250010}]
        body = "\n".join(
            bulk_ops.sold_compare_lines(
                "sell", rows, estimate_cowoncy=250010, took=90, engine="bulk-1"
            )
        )
        self.assertIn("Estimate", body)
        self.assertIn("actual **250,010**", body)

    def test_no_estimate_no_line(self):
        rows = [{"uid": "1", "name": "a", "count": 1, "cowoncy": 10}]
        body = "\n".join(bulk_ops.sold_compare_lines("sell", rows))
        self.assertNotIn("Estimate", body)


class CancelFailCardTests(unittest.TestCase):
    def test_cancel_says_nothing_ran(self):
        body = "\n".join(bulk_ops.cancelled_lines("sell"))
        self.assertIn("kuch nahi chala", body)
        self.assertIn("koi bhi account touch nahi hua", body)

    def test_failure_truncates_error(self):
        body = "\n".join(bulk_ops.failure_lines("lb", "x" * 500))
        self.assertIn("engine se jawab nahi aaya", body)
        self.assertLess(len(body), 520)


class PanelWiringTests(unittest.TestCase):
    def _read(self, *parts):
        with open(os.path.join(ROOT, *parts), encoding="utf-8") as handle:
            return handle.read()

    def test_commands_and_engine_action_registered(self):
        source = self._read("bot.py")
        self.assertIn('name="sell"', source)
        self.assertIn('name="lb"', source)
        self.assertIn('name="wc"', source)
        self.assertIn("bulk_ops.request_payload", source)
        self.assertIn("bulk_ops.confirm_lines", source)

    def test_engine_handles_bulk_action(self):
        cog = self._read("blue-toolkit", "cogs", "cowoncy_ops.py")
        self.assertIn('action == "bulk"', cog)
        self.assertIn("_action_bulk", cog)
        self.assertIn("owo sell all", self._read("blue-toolkit", "modules", "cowoncy_ops.py"))


if __name__ == "__main__":
    unittest.main()
