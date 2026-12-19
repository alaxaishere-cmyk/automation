"""Bulk "join this server" tests — no network, no Discord."""

import asyncio
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
for path in (str(ROOT), str(ROOT / "blue-toolkit")):
    if path not in sys.path:
        sys.path.insert(0, path)

import server_joiner as sj  # noqa: E402

USER_AGENT_TOKEN = "OTE1YTM4MzUxMjM0NTY3ODkw.Gabcde.abcdefghijklmnopqrstuvwxyz0123456789"


class InviteParseTests(unittest.TestCase):
    def test_full_urls(self):
        self.assertEqual(sj.parse_invite("https://discord.gg/abc123"), "abc123")
        self.assertEqual(sj.parse_invite("https://discord.com/invite/QQ7VhRQm"), "QQ7VhRQm")
        self.assertEqual(sj.parse_invite("discord.gg/xyz?event=1"), "xyz")
        self.assertEqual(sj.parse_invite("  discordapp.com/join/abc  "), "abc")

    def test_bare_code(self):
        self.assertEqual(sj.parse_invite("abc123"), "abc123")
        self.assertEqual(sj.parse_invite("/abc123/"), "abc123")

    def test_rejects_junk(self):
        for raw in ("", None, "hello world", "https://example.com/abc", "a b c"):
            self.assertEqual(sj.parse_invite(raw or ""), "", raw)


class ClassifyTests(unittest.TestCase):
    def test_success(self):
        self.assertEqual(sj.classify(204, "")["state"], sj.JOINED)
        self.assertEqual(sj.classify(200, '{"guild_id": "1"}')["state"], sj.JOINED)

    def test_verification_form(self):
        out = sj.classify(200, '{"show_verification_form": true}')
        self.assertEqual(out["state"], sj.JOINED_VERIFY)

    def test_invalid_invite(self):
        self.assertEqual(sj.classify(404, "")["state"], sj.INVALID_INVITE)
        self.assertEqual(
            sj.classify(400, '{"code": 10006, "message": "Unknown Invite"}')["state"],
            sj.INVALID_INVITE,
        )

    def test_token_and_ban(self):
        self.assertEqual(sj.classify(401, "")["state"], sj.INVALID_TOKEN)
        self.assertEqual(
            sj.classify(403, '{"message": "You are banned from this guild"}')["state"],
            sj.BANNED,
        )

    def test_phone_verification(self):
        out = sj.classify(403, '{"message": "You need to verify your phone"}')
        self.assertEqual(out["state"], sj.VERIFICATION_REQUIRED)

    def test_rate_limit_carries_retry_after(self):
        out = sj.classify(429, '{"retry_after": 4.5}')
        self.assertEqual(out["state"], sj.RATE_LIMITED)
        self.assertAlmostEqual(out["retry_after"], 4.5)

    def test_unknown_becomes_failed(self):
        out = sj.classify(500, "boom")
        self.assertEqual(out["state"], sj.FAILED)
        self.assertIn("500", out["detail"])


class JoinBulkTests(unittest.IsolatedAsyncioTestCase):
    def _accounts(self, count=3):
        return [{"name": f"acc{i}", "token": f"tok{i}"} for i in range(1, count + 1)]

    async def test_joins_each_account_with_gap(self):
        calls, sleeps = [], []

        async def joiner(code, token):
            calls.append((code, token))
            return {"state": sj.JOINED, "detail": ""}

        async def sleeper(sec):
            sleeps.append(sec)

        summary = await sj.join_accounts(
            "abc", self._accounts(3), delay=15, join_fn=joiner, sleep_fn=sleeper
        )
        self.assertEqual(len(calls), 3)
        self.assertEqual(sleeps, [15, 15])  # gap after each except the last
        self.assertEqual(summary["counts"][sj.JOINED], 3)

    async def test_mixed_results_never_raise(self):
        states = {
            "tok1": {"state": sj.JOINED},
            "tok2": {"state": sj.INVALID_INVITE, "detail": "expired"},
            "tok3": {"state": sj.VERIFICATION_REQUIRED},
        }

        async def joiner(code, token):
            return states[token]

        async def sleeper(_):
            return None

        summary = await sj.join_accounts(
            "abc", self._accounts(3), delay=0, join_fn=joiner, sleep_fn=sleeper
        )
        self.assertEqual(summary["results"][1]["state"], sj.INVALID_INVITE)
        self.assertEqual(sum(summary["counts"].values()), 3)

    async def test_exception_is_isolated(self):
        async def joiner(code, token):
            if token == "tok2":
                raise RuntimeError("boom")
            return {"state": sj.JOINED}

        async def sleeper(_):
            return None

        summary = await sj.join_accounts(
            "abc", self._accounts(3), delay=0, join_fn=joiner, sleep_fn=sleeper
        )
        self.assertEqual(summary["counts"][sj.JOINED], 2)
        self.assertEqual(summary["counts"][sj.FAILED], 1)

    async def test_rate_limit_is_retried_once(self):
        seen = []

        async def joiner(code, token):
            seen.append(token)
            if len(seen) == 1:
                return {"state": sj.RATE_LIMITED, "retry_after": 3}
            return {"state": sj.JOINED}

        async def sleeper(_):
            return None

        summary = await sj.join_accounts(
            "abc", self._accounts(1), delay=0, join_fn=joiner, sleep_fn=sleeper
        )
        self.assertEqual(summary["counts"][sj.JOINED], 1)
        self.assertEqual(len(seen), 2)

    async def test_missing_token_is_skipped(self):
        accounts = [{"name": "acc1", "token": ""}]

        async def joiner(code, token):  # pragma: no cover - must not be called
            raise AssertionError("should not join empty token")

        summary = await sj.join_accounts(
            "abc", accounts, delay=0, join_fn=joiner, sleep_fn=lambda _: asyncio.sleep(0)
        )
        self.assertEqual(summary["counts"][sj.SKIPPED], 1)

    async def test_progress_callback(self):
        events = []

        async def joiner(code, token):
            return {"state": sj.JOINED}

        async def progress(done, total, entry):
            events.append((done, total, entry["name"]))

        await sj.join_accounts(
            "abc",
            self._accounts(2),
            delay=0,
            join_fn=joiner,
            sleep_fn=lambda _: asyncio.sleep(0),
            on_progress=progress,
        )
        self.assertEqual(events, [(1, 2, "acc1"), (2, 2, "acc2")])


class SummarizeTests(unittest.TestCase):
    def test_success_line(self):
        summary = {"code": "abc", "counts": {sj.JOINED: 2, sj.ALREADY: 1}, "results": []}
        text = sj.summarize(summary)
        self.assertIn("2/3", text)
        self.assertIn("already member", text)

    def test_problems_are_listed(self):
        summary = {
            "code": "abc",
            "counts": {sj.JOINED: 1, sj.VERIFICATION_REQUIRED: 1},
            "results": [
                {"name": "acc1", "state": sj.JOINED, "detail": ""},
                {"name": "acc2", "state": sj.VERIFICATION_REQUIRED, "detail": "phone"},
            ],
        }
        text = sj.summarize(summary)
        self.assertIn("phone verification", text)
        self.assertIn("acc2", text)
        self.assertNotIn("acc1", text)

    def test_more_than_limit(self):
        results = [
            {"name": f"acc{i}", "state": sj.FAILED, "detail": "x"} for i in range(10)
        ]
        summary = {"code": "abc", "counts": {sj.FAILED: 10}, "results": results}
        self.assertIn("+4 more", sj.summarize(summary, limit=6))


class TokenHelperTests(unittest.TestCase):
    def test_extracts_only_token_like_strings(self):
        raw = "hello\n" + USER_AGENT_TOKEN + "\nnot-a-token\n"
        self.assertEqual(sj.tokens_from_raw(raw), [USER_AGENT_TOKEN])

    def test_dedupes(self):
        raw = f"{USER_AGENT_TOKEN}\n{USER_AGENT_TOKEN}"
        self.assertEqual(len(sj.tokens_from_raw(raw)), 1)


class BotWiringTests(unittest.TestCase):
    def test_modal_has_invite_field_and_short_labels(self):
        import bot as bot_module

        # discord needs a running loop only for interactions; constructing a modal
        # with a stub bot is enough to check the schema Discord will validate.
        class _StubAccounts:
            def get_default_channels(self):
                return ["123"]

            def counts(self):
                return (1, 1)

        stub = type("B", (), {"accounts_mgr": _StubAccounts()})()
        modal = bot_module.AddAccountsModal(stub)
        labels = [child.label for child in modal.children]
        self.assertTrue(any("invite" in label.lower() for label in labels))
        self.assertLessEqual(len(modal.children), 5)  # Discord hard limit
        for label in labels:
            self.assertLessEqual(len(label), 45)

    def test_join_button_exists_without_clear(self):
        import bot as bot_module

        class _StubAccounts:
            def load_accounts(self):
                return [{"name": "acc1", "token": "t", "enabled": True}]

        stub = type("B", (), {"accounts_mgr": _StubAccounts()})()
        view = bot_module.AccountVaultView(stub)
        labels = [item.label.lower() for item in view.children if getattr(item, "label", None)]
        self.assertTrue(any("join" in label for label in labels))
        self.assertFalse(any("clear" in label for label in labels))


if __name__ == "__main__":
    unittest.main()
