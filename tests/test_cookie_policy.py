"""Cookie expiry DM → Accept/Reject policy tests.

Three layers are covered:

* ``owo_cookies`` (panel side): policy store, expiring detection, prompt dedupe,
  and the per-account grind pause the guard already understands.
* ``modules.owo_verify.OwOVerifier`` (guard side): the verifier must honour the
  operator's decision — ``stop`` does nothing, ``oauth`` skips the cookie.
* wire format: the pause file we write must be readable by NeuraSelf's
  ``PauseStore`` so ``Reject`` really stops the grind for that account.
"""

import json
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

ROOT = Path(__file__).resolve().parents[1]
BT = ROOT / "blue-toolkit"
for path in (str(ROOT), str(BT)):
    if path not in sys.path:
        sys.path.insert(0, path)

import owo_cookies as vault  # noqa: E402
from modules.owo_verify import OwOVerifier  # noqa: E402
from modules.verify_guard import PauseStore  # noqa: E402

ACCOUNTS = {
    "1551836000000000001": {"name": "killer1", "id": "1551836000000000001", "token": "t1"},
    "1551836000000000002": {"name": "bluex_001", "id": "1551836000000000002", "token": "t2"},
    "1551836000000000003": {"name": "manishh0406", "id": "1551836000000000003", "token": "t3"},
}
UID = "1551836000000000001"


def _make_base() -> Path:
    base = Path(tempfile.mkdtemp(prefix="cookiepolicy_"))
    (base / "config").mkdir(parents=True, exist_ok=True)
    (base / "data").mkdir(parents=True, exist_ok=True)
    (base / "config" / "accounts.json").write_text(json.dumps(ACCOUNTS), encoding="utf-8")
    return base


def _age_cookie(base: Path, uid: str, age_sec: float) -> None:
    """Back-date a saved cookie so its TTL is predictable."""
    path = base / "data" / "owo_cookies.json"
    doc = json.loads(path.read_text(encoding="utf-8"))
    doc[uid]["saved_at"] = time.time() - age_sec
    path.write_text(json.dumps(doc), encoding="utf-8")



def _in_loop(factory):
    """discord.py>=2.4 ``View`` ko running event loop chahiye; test mein loop ke andar banao."""
    import asyncio

    async def _build():
        return factory()

    return asyncio.run(_build())


class PolicyStoreTests(unittest.TestCase):
    def test_set_and_read_mode(self):
        base = _make_base()
        result = vault.set_policy(base, "killer1", "stop", by=111)
        self.assertTrue(result["ok"])
        self.assertEqual(result["uid"], UID)
        self.assertEqual(vault.policy_for_uid(base, UID)["mode"], "stop")
        # Fetched from disk, not from memory: the guard runs in another process.
        self.assertEqual(vault.load_policy(base)[UID]["mode"], "stop")
        self.assertEqual(vault.load_policy(base)[UID]["by"], "111")

    def test_invalid_mode_and_unknown_account(self):
        base = _make_base()
        self.assertFalse(vault.set_policy(base, "killer1", "explode")["ok"])
        self.assertFalse(vault.set_policy(base, "nobody", "stop")["ok"])

    def test_auto_clears_entry(self):
        base = _make_base()
        vault.set_policy(base, "killer1", "oauth")
        vault.set_policy(base, "killer1", "auto")
        self.assertEqual(vault.load_policy(base), {})
        self.assertEqual(vault.policy_for_uid(base, UID)["mode"], "auto")

    def test_stale_decision_falls_back_to_auto(self):
        base = _make_base()
        vault.set_policy(base, "killer1", "stop")
        later = time.time() + vault.POLICY_MAX_AGE_SEC + 60
        self.assertEqual(vault.policy_for_uid(base, UID, now=later)["mode"], "auto")
        self.assertEqual(vault.policy_for_uid(base, UID)["mode"], "stop")

    def test_summary_and_clear(self):
        base = _make_base()
        vault.set_policy(base, "killer1", "stop")
        vault.set_policy(base, "bluex_001", "oauth")
        summary = {item["account"]: item["mode"] for item in vault.policy_summary(base)}
        self.assertEqual(summary, {"killer1": "stop", "bluex_001": "oauth"})
        self.assertTrue(vault.clear_policy(base, "killer1")["ok"])
        self.assertFalse(vault.clear_policy(base, "killer1")["ok"])
        self.assertEqual(len(vault.policy_summary(base)), 1)


class ExpiringAccountTests(unittest.TestCase):
    def setUp(self):
        self.base = _make_base()
        vault.set_cookie(self.base, "killer1", "connect.sid=abc")
        vault.set_cookie(self.base, "bluex_001", "connect.sid=def")

    def test_fresh_cookie_is_not_reported(self):
        rows = vault.expiring_accounts(self.base, 1800)
        # sirf wo account jo cookie ke bina hai (paste job)
        self.assertEqual([row["name"] for row in rows], ["manishh0406"])
        self.assertEqual(rows[0]["state"], "none")

    def test_expiring_cookie_is_reported_with_ttl(self):
        _age_cookie(self.base, UID, vault.COOKIE_MAX_AGE_SEC - 600)  # 10 min left
        rows = {row["name"]: row for row in vault.expiring_accounts(self.base, 1800)}
        self.assertEqual(rows["killer1"]["state"], "live")
        self.assertLessEqual(rows["killer1"]["ttl"], 600)
        self.assertGreater(rows["killer1"]["ttl"], 0)

    def test_expired_cookie_is_reported(self):
        _age_cookie(self.base, UID, vault.COOKIE_MAX_AGE_SEC + 120)
        rows = {row["name"]: row for row in vault.expiring_accounts(self.base, 1800)}
        self.assertEqual(rows["killer1"]["state"], "expired")
        self.assertEqual(rows["killer1"]["ttl"], 0)

    def test_decided_accounts_are_skipped(self):
        _age_cookie(self.base, UID, vault.COOKIE_MAX_AGE_SEC - 300)
        vault.set_policy(self.base, "killer1", "stop")
        names = [row["name"] for row in vault.expiring_accounts(self.base, 1800)]
        self.assertNotIn("killer1", names)

    def test_account_without_cookie_is_reported_as_none(self):
        # manishh0406 never had a cookie — usko paste karna hai, isliye DM jaata hai.
        rows = {row["name"]: row for row in vault.expiring_accounts(self.base, 10 ** 6)}
        self.assertEqual(rows["manishh0406"]["state"], "none")
        self.assertEqual(rows["manishh0406"]["ttl"], 0)

    def test_missing_cookies_can_be_skipped(self):
        names = [
            row["name"]
            for row in vault.expiring_accounts(self.base, 10 ** 6, include_missing=False)
        ]
        self.assertNotIn("manishh0406", names)


class PromptDedupeTests(unittest.TestCase):
    def test_first_prompt(self):
        self.assertTrue(vault.needs_prompt(None, 1000.0, 1000.0))

    def test_same_cookie_no_repeat(self):
        state = {"prompted_for": 1000.0, "last_at": 1000.0}
        self.assertFalse(vault.needs_prompt(state, 1000.0, 1000.0 + 60, 3 * 3600))

    def test_reminder_after_window(self):
        state = {"prompted_for": 1000.0, "last_at": 1000.0}
        self.assertTrue(vault.needs_prompt(state, 1000.0, 1000.0 + 3 * 3600 + 1, 3 * 3600))

    def test_new_cookie_asks_again(self):
        state = {"prompted_for": 1000.0, "last_at": 1000.0}
        self.assertTrue(vault.needs_prompt(state, 5000.0, 1000.0 + 60, 3 * 3600))

    def test_state_roundtrip(self):
        base = _make_base()
        vault.save_prompt_state(base, {UID: {"account": "killer1", "prompted_for": 1.0}})
        loaded = vault.load_prompt_state(base)
        self.assertEqual(loaded[UID]["account"], "killer1")


class GrindPauseTests(unittest.TestCase):
    """``Reject`` must be understood by NeuraSelf's own PauseStore."""

    def test_pause_file_is_read_by_guard(self):
        base = _make_base()
        self.assertTrue(vault.pause_account(base, "killer1", 3600, "operator")["ok"])
        info = PauseStore(base).info("killer1")
        self.assertTrue(info["paused"])
        self.assertEqual(info["reason"], "operator")
        self.assertGreater(info["remaining"], 3000)

    def test_pause_keeps_other_accounts(self):
        base = _make_base()
        PauseStore(base).pause("bluex_001", 600, "warning_5of5")
        vault.pause_account(base, "killer1", 3600, "operator")
        store = PauseStore(base)
        self.assertTrue(store.info("killer1")["paused"])
        self.assertTrue(store.info("bluex_001")["paused"])

    def test_resume_clears_only_this_account(self):
        base = _make_base()
        PauseStore(base).pause("bluex_001", 600, "warning_5of5")
        vault.pause_account(base, "killer1", 3600, "operator")
        self.assertTrue(vault.resume_account(base, "killer1")["resumed"])
        store = PauseStore(base)
        self.assertFalse(store.info("killer1")["paused"])
        self.assertTrue(store.info("bluex_001")["paused"])

    def test_resume_when_not_paused(self):
        base = _make_base()
        result = vault.resume_account(base, "killer1")
        self.assertTrue(result["ok"])
        self.assertFalse(result["resumed"])


class VerifierPolicyTests(unittest.TestCase):
    def setUp(self):
        self.base = _make_base()
        self._cookie_tmp = tempfile.mkdtemp(prefix="cookies_")
        self._orig = vault.__dict__.get("COOKIE_FILENAME")
        self.verifier = OwOVerifier(
            "tok", user_id=UID, state_dir=self.base, cookie_cache=True
        )

    def _write_policy(self, mode: str, age: float = 0.0):
        path = self.base / "data" / "owo_cookie_policy.json"
        path.write_text(
            json.dumps({UID: {"mode": mode, "set_at": time.time() - age}}),
            encoding="utf-8",
        )

    def test_default_is_auto(self):
        self.assertEqual(self.verifier.cookie_policy_mode(), "auto")

    def test_modes_are_read(self):
        self._write_policy("stop")
        self.assertEqual(self.verifier.cookie_policy_mode(), "stop")
        self._write_policy("oauth")
        self.assertEqual(self.verifier.cookie_policy_mode(), "oauth")

    def test_stale_decision_is_ignored(self):
        self._write_policy("stop", age=13 * 3600)
        self.assertEqual(self.verifier.cookie_policy_mode(), "auto")

    def test_garbage_file_is_safe(self):
        (self.base / "data" / "owo_cookie_policy.json").write_text("{oops", encoding="utf-8")
        self.assertEqual(self.verifier.cookie_policy_mode(), "auto")

    def test_stop_short_circuits_both_entrypoints(self):
        self._write_policy("stop")
        with patch.object(OwOVerifier, "_login", new=AsyncMock(return_value=(True, "ok"))) as login:
            import asyncio

            solve = asyncio.run(self.verifier.solve())
            session = asyncio.run(self.verifier.ensure_session())
        self.assertEqual(solve["reason"], "user_stopped")
        self.assertEqual(session["reason"], "user_stopped")
        login.assert_not_called()

    def test_oauth_mode_skips_the_cached_cookie(self):
        self._write_policy("oauth")
        # A live cookie exists, but Accept must still force a real login.
        vault.set_cookie(self.base, "killer1", "connect.sid=live")
        with patch.object(
            OwOVerifier, "_login", new=AsyncMock(return_value=(False, "oauth_429"))
        ) as login, patch.object(
            OwOVerifier, "_load_cookie", wraps=self.verifier._load_cookie
        ) as loader:
            import asyncio

            session = asyncio.run(self.verifier.ensure_session())
        self.assertEqual(session["reason"], "oauth_429")
        login.assert_awaited()
        loader.assert_not_called()

    def test_auto_mode_still_uses_the_cookie(self):
        vault.set_cookie(self.base, "killer1", "connect.sid=live")
        self.assertEqual(self.verifier._load_cookie(), "connect.sid=live")
        self.assertEqual(self.verifier.cookie_policy_mode(), "auto")


if __name__ == "__main__":
    unittest.main()


class DMWatchTests(unittest.IsolatedAsyncioTestCase):
    """The controller loop: one DM per cookie generation, reminder later."""

    def _fake_bot(self, base: Path):
        import types

        import bot as bot_module

        sent = []

        async def _send(row):
            sent.append(row["name"])
            return True

        fake = types.SimpleNamespace(_send_cookie_prompt=_send)
        fake.sent = sent
        self._dir_patch = patch.object(bot_module, "owo_cookie_dir", return_value=base)
        self._dir_patch.start()
        self.addCleanup(self._dir_patch.stop)
        return fake, bot_module

    async def test_one_dm_per_cookie_generation(self):
        base = _make_base()
        vault.set_cookie(base, "killer1", "connect.sid=abc")
        _age_cookie(base, UID, vault.COOKIE_MAX_AGE_SEC - 900)  # 15 min left
        fake, bot_module = self._fake_bot(base)

        first = await bot_module.VPSControllerBot._check_cookie_expiry(fake)
        second = await bot_module.VPSControllerBot._check_cookie_expiry(fake)
        self.assertEqual(fake.sent.count("killer1"), 1)  # dedupe
        self.assertGreaterEqual(first, 1)
        self.assertEqual(second, 0)

    async def test_naya_cookie_prompts_again(self):
        base = _make_base()
        vault.set_cookie(base, "killer1", "connect.sid=abc")
        _age_cookie(base, UID, vault.COOKIE_MAX_AGE_SEC - 900)
        fake, bot_module = self._fake_bot(base)
        await bot_module.VPSControllerBot._check_cookie_expiry(fake)

        vault.set_cookie(base, "killer1", "connect.sid=new")  # fresh cookie
        _age_cookie(base, UID, vault.COOKIE_MAX_AGE_SEC - 600)  # naya saved_at
        again = await bot_module.VPSControllerBot._check_cookie_expiry(fake)
        self.assertEqual(again, 1)
        self.assertEqual(fake.sent.count("killer1"), 2)

    async def test_decision_stops_future_dms(self):
        base = _make_base()
        vault.set_cookie(base, "killer1", "connect.sid=abc")
        _age_cookie(base, UID, vault.COOKIE_MAX_AGE_SEC - 900)
        fake, bot_module = self._fake_bot(base)
        vault.set_policy(base, "killer1", "stop")
        await bot_module.VPSControllerBot._check_cookie_expiry(fake)
        self.assertNotIn("killer1", fake.sent)

    async def test_dm_failure_is_not_recorded(self):
        base = _make_base()
        vault.set_cookie(base, "killer1", "connect.sid=abc")
        _age_cookie(base, UID, vault.COOKIE_MAX_AGE_SEC - 900)
        fake, bot_module = self._fake_bot(base)

        async def _fail(row):
            return False

        fake._send_cookie_prompt = _fail
        self.assertEqual(await bot_module.VPSControllerBot._check_cookie_expiry(fake), 0)
        self.assertEqual(vault.load_prompt_state(base), {})

    async def test_at_most_three_dms_per_cycle(self):
        base = _make_base()
        for name in ("killer1", "bluex_001", "manishh0406"):
            vault.set_cookie(base, name, f"connect.sid={name}")
            _age_cookie(base, vault.find_account(vault.load_accounts(base), name)["id"],
                        vault.COOKIE_MAX_AGE_SEC - 300)
        fake, bot_module = self._fake_bot(base)
        first = await bot_module.VPSControllerBot._check_cookie_expiry(fake)
        self.assertEqual(first, bot_module.COOKIE_PROMPT_MAX_PER_CYCLE)
        again = await bot_module.VPSControllerBot._check_cookie_expiry(fake)
        self.assertEqual(first + again, 3)
        self.assertEqual(sorted(fake.sent), ["bluex_001", "killer1", "manishh0406"])


class PromptViewTests(unittest.TestCase):
    def test_buttons_are_account_scoped_and_persistent(self):
        import bot as bot_module

        view = _in_loop(lambda: bot_module.CookieExpiryPromptView(None, UID, "killer1"))
        self.assertIsNone(view.timeout)  # restart ke baad bhi chalein
        ids = {item.custom_id for item in view.children}
        self.assertEqual(
            ids,
            {
                f"cookieexp:accept:{UID}",
                f"cookieexp:stop:{UID}",
                f"cookieexp:paste:{UID}",
            },
        )
        self.assertTrue(all(len(one) <= 100 for one in ids))

    def test_labels_fit_discords_limit(self):
        import bot as bot_module

        view = _in_loop(lambda: bot_module.CookieExpiryPromptView(None, UID, "killer1"))
        for item in view.children:
            self.assertLessEqual(len(item.label or ""), 80)

    def test_embed_mentions_the_account_and_options(self):
        import bot as bot_module

        live = bot_module.cookie_prompt_embed(
            {"name": "killer1", "uid": UID, "ttl": 1500, "state": "live"}
        )
        self.assertIn("killer1", live.description)
        self.assertIn("Accept", live.description)
        self.assertIn("Reject", live.description)
        self.assertIn("25 min", live.description)

        dead = bot_module.cookie_prompt_embed(
            {"name": "killer1", "uid": UID, "ttl": 0, "state": "expired"}
        )
        self.assertIn("expire ho gayi", dead.description)


if __name__ == "__main__":
    unittest.main()
