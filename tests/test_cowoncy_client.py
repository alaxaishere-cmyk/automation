"""Panel side cowoncy bridge: parse, plan, queue, reports."""

import json
import tempfile
import unittest
from pathlib import Path

import cowoncy_client as cc

TARGET = "1413976491439554631"


class TestParseTarget(unittest.TestCase):
    def test_mention(self):
        self.assertEqual(cc.parse_target(f"<@{TARGET}>"), TARGET)
        self.assertEqual(cc.parse_target(f"<@!{TARGET}>"), TARGET)

    def test_raw_id(self):
        self.assertEqual(cc.parse_target(TARGET), TARGET)
        self.assertEqual(cc.parse_target(f"  {TARGET} "), TARGET)

    def test_garbage(self):
        for raw in ("", None, "someone", "<@abc>", "12"):
            self.assertEqual(cc.parse_target(raw), "")


class TestPlanGive(unittest.TestCase):
    def rows(self):
        return [
            {"uid": "1", "name": "big", "cash": 400_000},
            {"uid": "2", "name": "mid", "cash": 150_000},
            {"uid": "3", "name": "small", "cash": 1_400},
            {"uid": "4", "name": "empty", "cash": 0},
        ]

    def test_greedy_spread(self):
        plan = cc.plan_give(self.rows(), 500_000, reserve=1_000, min_give=10)
        by_uid = {s["uid"]: s["amount"] for s in plan["steps"]}
        self.assertEqual(by_uid, {"1": 399_000, "2": 101_000})
        self.assertEqual(plan["total"], 500_000)
        self.assertEqual(plan["shortfall"], 0)

    def test_reserve_respected(self):
        plan = cc.plan_give(self.rows(), 10_000_000, reserve=50_000, min_give=10)
        # 400k - 50k = 350k, 150k - 50k = 100k, 1.4k reserve ke neeche
        self.assertEqual(sum(s["amount"] for s in plan["steps"]), 450_000)
        for step in plan["steps"]:
            self.assertGreaterEqual(step["balance"] - step["amount"], 50_000)

    def test_cap_and_shortfall(self):
        plan = cc.plan_give(self.rows(), 99_000_000, reserve=1_000, max_total=1_000)
        self.assertTrue(plan["capped"])
        self.assertEqual(plan["requested"], 1_000)
        plan = cc.plan_give(self.rows(), 5_000_000, reserve=1_000, max_total=0)
        self.assertGreater(plan["shortfall"], 0)

    def test_exclude_target_account(self):
        rows = self.rows()
        plan = cc.plan_give(rows, 10_000, reserve=1_000, exclude=[TARGET])
        self.assertNotIn(TARGET, {s["uid"] for s in plan["steps"]})
        plan = cc.plan_give(
            [{"uid": TARGET, "name": "target", "cash": 900_000}],
            10_000,
            exclude=[TARGET],
        )
        self.assertEqual(plan["steps"], [])

    def test_step_cap(self):
        rows = [{"uid": str(i), "name": f"a{i}", "cash": 100_000} for i in range(50)]
        plan = cc.plan_give(rows, 5_000_000, reserve=1_000, max_steps=3)
        self.assertEqual(len(plan["steps"]), 3)
        self.assertTrue(plan["truncated"])

    def test_nothing_to_give(self):
        plan = cc.plan_give([{"uid": "1", "cash": 500}], 10_000, reserve=1_000)
        self.assertEqual(plan["steps"], [])
        self.assertEqual(plan["total"], 0)
        self.assertEqual(plan["shortfall"], 10_000)


class TestQueue(unittest.TestCase):
    def test_roundtrip(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            rid = cc.submit_request(base, {"action": "cash"})
            req = cc.remote_dir(base) / f"{rid}.req.json"
            self.assertTrue(req.exists())
            self.assertEqual(json.loads(req.read_text())["action"], "cash")
            self.assertIsNone(cc.fetch_result(base, rid))
            self.assertIsNone(cc.fetch_result(Path(tmp) / "nope", "nope"))

            (cc.remote_dir(base) / f"{rid}.res.json").write_text(
                json.dumps({"ok": True, "accounts": [{"uid": "1", "cash": 5}]})
            )
            self.assertEqual(cc.fetch_result(base, rid)["accounts"][0]["cash"], 5)
            cc.clear_result(base, rid)
            self.assertIsNone(cc.fetch_result(base, rid))

    def test_read_balances_missing_stats(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(cc.read_balances(Path(tmp)), [])

    def test_read_balances_from_stats(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            (base / "data").mkdir(parents=True)
            (base / "data" / "stats.json").write_text(
                json.dumps(
                    {
                        "111": {"current_cash": 1_500, "username": "alpha"},
                        "222": {"current_cash": None},
                    }
                )
            )
            rows = cc.read_balances(base, {"111": "Alpha#1"})
            self.assertEqual(cc.total(rows), 1_500)
            self.assertEqual(rows[0]["name"], "Alpha#1")
            self.assertEqual(len(rows), 2)

    def test_submit_rejects_non_mapping(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(ValueError):
                cc.submit_request(Path(tmp), ["not", "a", "dict"])  # type: ignore[arg-type]


class TestMisc(unittest.TestCase):
    def test_classify_status(self):
        self.assertEqual(cc.classify_status(200, "{}"), "ok")
        self.assertEqual(cc.classify_status(403, "{}"), "forbidden")
        self.assertEqual(cc.classify_status(404, "{}"), "not_found")
        self.assertEqual(cc.classify_status(429, "{}"), "rate_limited")
        self.assertEqual(
            cc.classify_status(403, json.dumps({"message": "Needs verification"})),
            "verification_required",
        )
        self.assertEqual(cc.classify_status(401, ""), "invalid_token")
        self.assertEqual(cc.classify_status(400, ""), "http_400")
        self.assertTrue(cc.classify_status(500, "").startswith("http_5"))

    def test_join_error_text(self):
        self.assertIn("Create Invite", cc.join_error_text("forbidden"))
        self.assertIn("rate-limit", cc.join_error_text("rate_limited"))
        self.assertIn("500", cc.join_error_text("http_500"))
        self.assertEqual(cc.join_error_text("custom note"), "custom note")
        self.assertTrue(cc.join_error_text(""))

    def test_stale_marker_in_stock_lines(self):
        text = cc.stock_lines(
            [{"uid": "1", "name": "a", "cash": 5, "stale": True}, {"uid": "2", "name": "b", "cash": 1}]
        )
        self.assertIn("stale", text)
        self.assertEqual(text.count("stale"), 1)

    def test_token_for_uid_and_names(self):
        accounts = [
            {"name": "one", "token": "aaa.bbb.ccc", "user_id": "111"},
            {"name": "two", "token": "ddd.eee.fff"},
        ]
        self.assertEqual(cc.token_for_uid(accounts, "111"), "aaa.bbb.ccc")
        self.assertEqual(cc.token_for_uid(accounts, "999"), "")
        names = cc.account_names(accounts)
        self.assertEqual(names.get("111"), "one")

    def test_report_lines(self):
        text = cc.give_report_lines(
            {
                "target": TARGET,
                "moved_total": 1_500,
                "results": [
                    {"name": "a", "state": "ok", "amount": 1_000, "moved": 1_000},
                    {"name": "b", "state": "unchanged", "amount": 500},
                ],
            }
        )
        self.assertIn("✅", text)
        self.assertIn("⚠️", text)
        self.assertIn("1,500", text)


if __name__ == "__main__":
    unittest.main()
