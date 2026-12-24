"""Panel side cowoncy bridge: parse, plan, queue, reports."""

import json
import tempfile
import unittest
import unittest.mock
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

    def _stats_base(self, tmp, doc):
        base = Path(tmp)
        (base / "data").mkdir(parents=True, exist_ok=True)
        (base / "data" / "stats.json").write_text(json.dumps(doc))
        return base

    def test_staleness_flags_old_records(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = self._stats_base(
                tmp,
                {
                    "111": {"current_cash": 500, "last_cash_update": 0},
                    "222": {"current_cash": 900, "last_cash_update": 1_000_000},
                },
            )
            rows = cc.read_balances(base, {}, stale_hours=6, now=1_000_000 + 60)
            by_uid = {row["uid"]: row for row in rows}
            self.assertTrue(by_uid["111"]["stale"])     # timestamp 0 = purana
            self.assertFalse(by_uid["222"]["stale"])    # 1 min purana = fresh

    def test_only_uids_filters_old_accounts(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = self._stats_base(
                tmp,
                {
                    "111": {"current_cash": 500},
                    "999": {"current_cash": 999_999},
                },
            )
            rows = cc.read_balances(base, {}, only_uids={"111"})
            self.assertEqual([row["uid"] for row in rows], ["111"])

    def test_balance_rows_covers_configured_accounts(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = self._stats_base(tmp, {"111": {"current_cash": 500}})
            rows = cc.balance_rows(
                base, {"111": "killer1", "222": "acc2"}, stale_hours=6
            )
            by_name = {row["name"]: row for row in rows}
            self.assertEqual(len(rows), 2)
            self.assertTrue(by_name["killer1"]["has_data"])
            self.assertFalse(by_name["acc2"]["has_data"])  # no data, not fake 0

    def test_hidden_records_counts_old_accounts(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = self._stats_base(
                tmp,
                {"111": {"current_cash": 1}, "888": {}, "999": {}},
            )
            self.assertEqual(cc.hidden_records(base, {"111": "killer1"}), 2)
            self.assertEqual(cc.hidden_records(base, {}), 0)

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

    def test_report_limit_state_honest(self):
        """OwO daily give limit — card bole limit, 'confirm nahi hua' nahi."""
        text = cc.give_report_lines(
            {
                "target": TARGET,
                "moved_total": 0,
                "results": [
                    {
                        "name": "killer1",
                        "state": "limit",
                        "amount": 77_157,
                        "planned": 77_157,
                        "limit": 106_000,
                        "detail": "Daily give limit — aaj sirf 106,000 bhej sakte the",
                    }
                ],
            }
        )
        self.assertIn("⏳", text)
        self.assertIn("give limit", text.lower())
        self.assertNotIn("Confirm click nahi hua", text)

    def test_report_shows_confirm_state(self):
        text = cc.give_report_lines(
            {
                "target": TARGET,
                "moved_total": 500,
                "results": [
                    {
                        "name": "a",
                        "state": "ok",
                        "amount": 500,
                        "moved": 500,
                        "confirm": "clicked",
                    },
                    {"name": "b", "state": "confirm_failed", "amount": 100, "confirm": "failed"},
                ],
            }
        )
        self.assertIn("confirm:clicked", text)
        self.assertIn("confirm:failed", text)
        self.assertIn("🖐", text)

    def test_report_shows_verified_via(self):
        text = cc.give_report_lines(
            {
                "target": TARGET,
                "moved_total": 200,
                "results": [
                    {"name": "a", "state": "ok", "amount": 100, "moved": 100,
                     "confirm": "clicked", "verified": "reply"},
                    {"name": "b", "state": "ok", "amount": 100, "moved": 100,
                     "confirm": "clicked", "verified": "balance"},
                ],
            }
        )
        self.assertIn("via reply", text)
        self.assertIn("via balance", text)
        self.assertIn("moved 100", text)


class TestAccountLookups(unittest.TestCase):
    def accounts(self):
        return [
            {"name": "killer1", "token": "a.b.c", "user_id": "111"},
            {"name": "rocky", "token": "d.e.f", "id": "222"},
        ]

    def test_name_for_uid(self):
        self.assertEqual(cc.name_for_uid(self.accounts(), "111"), "killer1")
        self.assertEqual(cc.name_for_uid(self.accounts(), "222"), "rocky")
        self.assertEqual(cc.name_for_uid(self.accounts(), "999"), "")

    def test_accounts_summary(self):
        text = cc.accounts_summary(self.accounts())
        self.assertIn("`killer1`", text)
        self.assertIn("`rocky`", text)

    def test_accounts_summary_empty(self):
        self.assertEqual(cc.accounts_summary([]), "koi account nahi")


class TestBotAuthHeader(unittest.TestCase):
    """Bot token ke saath `Bot ` prefix — warna Discord 401 deta hai."""

    def test_bot_prefix_added(self):
        self.assertEqual(cc.auth_header("MTIz.abc.def", True), "Bot MTIz.abc.def")

    def test_user_token_untouched(self):
        self.assertEqual(cc.auth_header("MTIz.abc.def"), "MTIz.abc.def")

    def test_prefix_not_doubled(self):
        self.assertEqual(cc.auth_header("Bot MTIz.abc.def", True), "Bot MTIz.abc.def")

    def test_empty(self):
        self.assertEqual(cc.auth_header("", True), "")

    def test_401_text_is_token_hint(self):
        text = cc.invite_error_text("http_401")
        self.assertIn("401", text)
        self.assertIn("DISCORD_BOT_TOKEN", text)


class TestInviteAuth(unittest.IsolatedAsyncioTestCase):
    async def test_invite_uses_bot_auth(self):
        calls = []

        async def fake_request(method, url, token, **kwargs):
            calls.append((token, kwargs.get("bot_auth")))
            return 200, '{"code": "abc123"}'

        with unittest.mock.patch.object(cc, "_request", fake_request):
            share = await cc.invite_for_share("bottoken", "55")
        self.assertEqual(share["link"], "https://discord.gg/abc123")
        self.assertEqual(calls[0], ("bottoken", True))

    async def test_invite_falls_back_to_user_token(self):
        calls = []

        async def fake_request(method, url, token, **kwargs):
            calls.append((token, kwargs.get("bot_auth")))
            if token == "bottoken":
                return 401, '{"message": "401: Unauthorized"}'
            return 200, '{"code": "usercode"}'

        with unittest.mock.patch.object(cc, "_request", fake_request), \
             unittest.mock.patch.object(cc, "dm_invite", lambda *a, **k: "sent"):
            share = await cc.invite_for_share(
                "bottoken", "55", user_tokens=["usertoken"]
            )
        self.assertEqual(share["link"], "https://discord.gg/usercode")
        self.assertEqual(calls, [("bottoken", True), ("usertoken", False)])

    async def test_member_state_uses_bot_prefix_then_user_tokens(self):
        calls = []

        async def fake_request(method, url, token, **kwargs):
            calls.append((token, kwargs.get("bot_auth")))
            if token == "bottoken":
                return 403, "{}"
            return 404, "{}"

        with unittest.mock.patch.object(cc, "_request", fake_request):
            state = await cc.member_state("bottoken", "g", "u", ["usertoken"])
        self.assertEqual(state, cc.NOT_MEMBER)
        self.assertEqual(calls[0], ("bottoken", True))
        self.assertEqual(calls[1], ("usertoken", None))

    async def test_dm_invite_uses_bot_auth(self):
        calls = []

        async def fake_request(method, url, token, **kwargs):
            calls.append(kwargs.get("bot_auth"))
            if url.endswith("/users/@me/channels"):
                return 200, '{"id": "999"}'
            return 200, "{}"

        with unittest.mock.patch.object(cc, "_request", fake_request):
            state = await cc.dm_invite("bottoken", "42", "https://discord.gg/abc")
        self.assertEqual(state, "sent")
        self.assertEqual(calls, [True, True])


class TestEnsureMemberFallback(unittest.IsolatedAsyncioTestCase):
    """Bot token 401 ho to invite target/user token se bane, phir join ho."""

    async def test_invite_falls_back_to_target_token(self):
        calls = []

        async def fake_request(method, url, token, **kwargs):
            calls.append((method, url, token, kwargs.get("bot_auth")))
            if "/members/" in url:
                if token == "bottoken":
                    return 403, "{}"          # GUILD_MEMBERS intent off
                return 404, "{}"              # target abhi member nahi
            if "/invites" in url and method == "POST":
                if token == "bottoken":
                    return 401, '{"message": "401: Unauthorized"}'
                return 200, '{"code": "xyz789"}'
            if url.endswith("/invites/xyz789"):
                return 204, ""
            return 404, "{}"

        with unittest.mock.patch.object(cc, "_request", fake_request):
            out = await cc.ensure_member(
                "bottoken", "55", TARGET, "targettoken",
                guild_id="111", user_tokens=["targettoken"],
            )
        self.assertTrue(out["ok"], out)
        self.assertEqual(out["invite"], "xyz789")
        # bot token call me prefix flag True, user token call me False/None
        invite_calls = [c for c in calls if c[0] == "POST" and c[1].endswith("/invites")]
        self.assertEqual(invite_calls[0][3], True)
        self.assertIn(False, [c[3] for c in invite_calls[1:]])

    async def test_invite_failure_reason_survives(self):
        async def fake_request(method, url, token, **kwargs):
            if "/members/" in url:
                return 404, "{}"
            return 401, '{"message": "401: Unauthorized"}'

        with unittest.mock.patch.object(cc, "_request", fake_request):
            out = await cc.ensure_member(
                "bottoken", "55", TARGET, "targettoken", guild_id="111"
            )
        self.assertFalse(out["ok"])
        self.assertEqual(out["reason"], "invite_failed")


class TestNoUserCard(unittest.TestCase):
    """OwO ka 'cannot find that user' → 🚷 no_user card (parse engine side)."""

    def test_card_shows_no_user(self):
        text = cc.give_report_lines(
            {
                "target": TARGET,
                "moved_total": 0,
                "results": [
                    {"name": "killer", "state": "no_user", "amount": 100,
                     "confirm": "no_prompt"},
                ],
            }
        )
        self.assertIn("🚷", text)
        self.assertIn("1 step(s) fail", text)


class TestEnsureMember(unittest.IsolatedAsyncioTestCase):
    """`!give` ka auto-join: pehle server me, phir transfer."""

    async def test_already_member_needs_no_invite(self):
        calls = {"invite": 0}

        async def fake_state(*args, **kwargs):
            return cc.MEMBER

        async def fake_invite(*args, **kwargs):
            calls["invite"] += 1
            return "abc"

        with unittest.mock.patch.object(cc, "member_state", fake_state), \
             unittest.mock.patch.object(cc, "create_invite", fake_invite):
            out = await cc.ensure_member("bot", "chan", TARGET, None, guild_id="999")
        self.assertTrue(out["ok"])
        self.assertEqual(out["reason"], "already_member")
        self.assertEqual(calls["invite"], 0)

    async def test_join_with_target_token(self):
        async def fake_state(*args, **kwargs):
            return cc.NOT_MEMBER

        async def fake_invite(bot_token, channel_id, **kwargs):
            self.invite_kwargs = kwargs
            return "code1"

        async def fake_join(token, code):
            return "ok"

        with unittest.mock.patch.object(cc, "member_state", fake_state), \
             unittest.mock.patch.object(cc, "create_invite", fake_invite), \
             unittest.mock.patch.object(cc, "join_invite", fake_join):
            out = await cc.ensure_member("bot", "chan", TARGET, "user-token", guild_id="999")
        self.assertTrue(out["ok"])
        self.assertEqual(out["invite"], "code1")
        self.assertEqual(out["guild_id"], "999")

    async def test_no_target_token_gives_actionable_reason(self):
        async def fake_state(*args, **kwargs):
            return cc.NOT_MEMBER

        with unittest.mock.patch.object(cc, "member_state", fake_state):
            out = await cc.ensure_member("bot", "chan", TARGET, "", guild_id="999")
        self.assertFalse(out["ok"])
        self.assertEqual(out["reason"], "no_token")
        self.assertIn("token", cc.join_error_text("no_token"))

    async def test_guild_resolution_failure(self):
        async def fake_guild(bot_token, channel_id):
            return ""

        with unittest.mock.patch.object(cc, "guild_id_for_channel", fake_guild):
            out = await cc.ensure_member("bot", "", TARGET, "tok")
        self.assertFalse(out["ok"])
        self.assertEqual(out["reason"], "guild_unknown")

    async def test_rate_limited_join(self):
        async def fake_state(*args, **kwargs):
            return cc.NOT_MEMBER

        async def fake_invite(bot_token, channel_id, **kwargs):
            return "code1"

        async def fake_join(token, code):
            return "rate_limited"

        with unittest.mock.patch.object(cc, "member_state", fake_state), \
             unittest.mock.patch.object(cc, "create_invite", fake_invite), \
             unittest.mock.patch.object(cc, "join_invite", fake_join):
            out = await cc.ensure_member("bot", "chan", TARGET, "tok", guild_id="1")
        self.assertFalse(out["ok"])
        self.assertEqual(out["reason"], "rate_limited")

    async def test_invite_link(self):
        async def fake_invite(bot_token, channel_id, **kwargs):
            return "abc123"

        with unittest.mock.patch.object(cc, "create_invite", fake_invite):
            self.assertEqual(
                await cc.invite_link("bot", "chan"), "https://discord.gg/abc123"
            )

        async def broken(bot_token, channel_id, **kwargs):
            return ""

        with unittest.mock.patch.object(cc, "create_invite", broken):
            self.assertEqual(await cc.invite_link("bot", "chan"), "")

    async def test_create_invite_sends_max_age(self):
        captured = {}

        async def fake_request(method, url, token, **kwargs):
            captured.update(kwargs)
            captured["url"] = url
            return 200, '{"code": "zzz"}'

        with unittest.mock.patch.object(cc, "_request", fake_request):
            code = await cc.create_invite("bot", "chan", max_age=1800)
        self.assertEqual(code, "zzz")
        self.assertEqual(captured["payload"]["max_age"], 1800)
        self.assertIn("/channels/chan/invites", captured["url"])


class TestMemberState(unittest.IsolatedAsyncioTestCase):
    """Bot token 403 (GUILD_MEMBERS off) ho to user token se verify."""

    async def test_bot_token_200_is_member(self):
        async def fake(method, url, token, **kw):
            return 200, "{}"

        with unittest.mock.patch.object(cc, "_request", fake):
            self.assertEqual(await cc.member_state("bot", "1", TARGET), cc.MEMBER)

    async def test_404_is_not_member(self):
        async def fake(method, url, token, **kw):
            return 404, "{}"

        with unittest.mock.patch.object(cc, "_request", fake):
            self.assertEqual(await cc.member_state("bot", "1", TARGET), cc.NOT_MEMBER)

    async def test_403_falls_back_to_user_token(self):
        calls = []

        async def fake(method, url, token, **kw):
            calls.append(token)
            if token == "bot-token":
                return 403, "Missing Access"
            return 200, "{}"

        with unittest.mock.patch.object(cc, "_request", fake):
            state = await cc.member_state("bot-token", "1", TARGET, ["user-token"])
        self.assertEqual(state, cc.MEMBER)
        self.assertEqual(calls, ["bot-token", "user-token"])

    async def test_all_403_is_unknown(self):
        async def fake(method, url, token, **kw):
            return 403, "Missing Access"

        with unittest.mock.patch.object(cc, "_request", fake):
            state = await cc.member_state("bot-token", "1", TARGET, ["u1", "u2"])
        self.assertEqual(state, cc.UNKNOWN)

    async def test_missing_ids_unknown(self):
        self.assertEqual(await cc.member_state("bot", "", TARGET), cc.UNKNOWN)


class TestEnsureMemberUnverified(unittest.IsolatedAsyncioTestCase):
    async def test_unknown_without_token_does_not_block(self):
        async def fake_state(*args, **kwargs):
            return cc.UNKNOWN

        with unittest.mock.patch.object(cc, "member_state", fake_state):
            out = await cc.ensure_member("bot", "chan", TARGET, "", guild_id="9")
        self.assertTrue(out["ok"])
        self.assertEqual(out["reason"], "unverified")

    async def test_unknown_with_token_tries_join(self):
        async def fake_state(*args, **kwargs):
            return cc.UNKNOWN

        async def fake_invite(bot_token, channel_id, **kw):
            return "code"

        async def fake_join(token, code):
            return "ok"

        with unittest.mock.patch.object(cc, "member_state", fake_state), \
             unittest.mock.patch.object(cc, "create_invite", fake_invite), \
             unittest.mock.patch.object(cc, "join_invite", fake_join):
            out = await cc.ensure_member("bot", "chan", TARGET, "tok", guild_id="9")
        self.assertTrue(out["ok"])
        self.assertEqual(out["invite"], "code")


class TestInviteSharing(unittest.IsolatedAsyncioTestCase):
    async def test_invite_for_share_ok(self):
        async def fake(method, url, token, **kw):
            return 201, json.dumps({"code": "xyz9"})

        with unittest.mock.patch.object(cc, "_request", fake):
            out = await cc.invite_for_share("bot", "chan")
        self.assertEqual(out["link"], "https://discord.gg/xyz9")
        self.assertEqual(out["reason"], "ok")

    async def test_invite_for_share_forbidden(self):
        async def fake(method, url, token, **kw):
            return 403, ""

        with unittest.mock.patch.object(cc, "_request", fake):
            out = await cc.invite_for_share("bot", "chan")
        self.assertEqual(out["link"], "")
        self.assertIn("Create Invite", cc.invite_error_text(out["reason"]))

    async def test_invite_for_share_missing_channel(self):
        out = await cc.invite_for_share("bot", "")
        self.assertEqual(out["reason"], "channel_missing")

    async def test_dm_invite_sent(self):
        calls = []

        async def fake(method, url, token, **kw):
            calls.append(url)
            if url.endswith("/users/@me/channels"):
                return 200, json.dumps({"id": "dm1"})
            return 200, "{}"

        with unittest.mock.patch.object(cc, "_request", fake):
            state = await cc.dm_invite("bot", TARGET, "https://discord.gg/x")
        self.assertEqual(state, "sent")
        self.assertTrue(calls[1].endswith("/channels/dm1/messages"))

    async def test_dm_blocked(self):
        async def fake(method, url, token, **kw):
            return 403, ""

        with unittest.mock.patch.object(cc, "_request", fake):
            self.assertEqual(await cc.dm_invite("bot", TARGET, "link"), "blocked")

    async def test_dm_without_args(self):
        self.assertEqual(await cc.dm_invite("bot", "", ""), "failed")


class TestGiveFlowText(unittest.TestCase):
    def test_join_errors_are_human(self):
        for reason in ("no_token", "invite_failed", "guild_unknown", "forbidden", "rate_limited"):
            text = cc.join_error_text(reason)
            self.assertTrue(text)
            self.assertNotEqual(text, reason)


if __name__ == "__main__":
    unittest.main()


class TestPrepareGiveAccounts(unittest.IsolatedAsyncioTestCase):
    """Give se pehle sirf *hamare* accounts ka self-join (client ka nahi)."""

    async def test_already_members_need_no_invite(self):
        async def no_request(*a, **k):  # pragma: no cover - must not run
            raise AssertionError("invite API call nahi honi chahiye")

        async def member_state(bot_token, guild, uid, user_tokens=()):
            return cc.MEMBER

        with unittest.mock.patch.object(cc, "member_state", member_state), \
             unittest.mock.patch.object(cc, "_request", no_request):
            prep = await cc.prepare_give_accounts(
                "bottoken", "111", "222", ["1", "2"], {"1": "tok1", "2": "tok2"}
            )
        self.assertEqual(prep["already"], ["1", "2"])
        self.assertEqual(prep["joined"], [])
        self.assertEqual(prep["failed"], [])
        self.assertIn("pehle se server me", cc.prepare_summary(prep))

    async def test_missing_account_joins_with_its_own_token(self):
        joined_with = []

        async def member_state(bot_token, guild, uid, user_tokens=()):
            return cc.NOT_MEMBER

        async def create_invite(token, channel_id, **kwargs):
            self.assertEqual(token, "bottoken")
            return "code123"

        async def join_invite(token, code):
            joined_with.append((token, code))
            return "ok"

        with unittest.mock.patch.object(cc, "member_state", member_state), \
             unittest.mock.patch.object(cc, "create_invite", create_invite), \
             unittest.mock.patch.object(cc, "join_invite", join_invite):
            prep = await cc.prepare_give_accounts(
                "bottoken", "111", "222", ["1"], {"1": "tok1"}
            )
        self.assertEqual(joined_with, [("tok1", "code123")])
        self.assertEqual(prep["joined"], ["1"])
        self.assertIn("join karaya", cc.prepare_summary(prep))

    async def test_account_without_token_is_reported_not_blocked(self):
        async def member_state(bot_token, guild, uid, user_tokens=()):
            return cc.NOT_MEMBER

        with unittest.mock.patch.object(cc, "member_state", member_state):
            prep = await cc.prepare_give_accounts(
                "bottoken", "111", "222", ["9"], {}
            )
        self.assertEqual(prep["failed"], [{"uid": "9", "reason": "no_token"}])
        self.assertIn("join nahi hue", cc.prepare_summary(prep))

    async def test_unknown_guild_is_reported(self):
        prep = await cc.prepare_give_accounts("bottoken", "", "", ["1"], {"1": "tok"})
        self.assertEqual(prep["failed"][0]["reason"], "guild_unknown")


class TestUnconfirmedReport(unittest.TestCase):
    def test_unconfirmed_is_not_success(self):
        summary = {
            "target": TARGET,
            "moved_total": 0,
            "results": [
                {
                    "uid": "1",
                    "name": "killer1",
                    "amount": 100,
                    "state": "unconfirmed",
                    "confirm": "no_prompt",
                    "detail": "OwO ka Confirm click nahi hua",
                }
            ],
        }
        text = cc.give_report_lines(summary)
        self.assertIn("Confirm click nahi hua", text)
        self.assertIn("moved **0**", text)
        self.assertNotIn("✅ `killer1`", text)


class TestOwoErrorReport(unittest.TestCase):
    def test_owo_error_is_not_success(self):
        summary = {
            "target": TARGET,
            "moved_total": 0,
            "results": [
                {
                    "uid": "1",
                    "name": "killer1",
                    "amount": 100,
                    "state": "owo_error",
                    "confirm": "clicked",
                    "detail": "OwO ne khud error diya",
                }
            ],
        }
        text = cc.give_report_lines(summary)
        self.assertIn("moved **0**", text)
        self.assertIn("error sending cowoncy", text)
        self.assertIn("owo daily", text)
        self.assertIn("💥", text)
        self.assertNotIn("✅ `killer1`", text)


class TestUidFromToken(unittest.TestCase):
    def test_uid_comes_from_first_segment(self):
        import base64

        uid = "123456789012345678"
        encoded = base64.b64encode(uid.encode()).decode().rstrip("=")
        self.assertEqual(cc.uid_from_token(f"{encoded}.abc.def"), uid)
        self.assertEqual(cc.uid_from_token("garbage"), "")
