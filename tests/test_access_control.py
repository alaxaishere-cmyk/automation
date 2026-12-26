"""Owner-only access control: gates, denial cards, audit log, guild-join guard."""

import asyncio
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

from bot import DEFAULT_OWNER_IDS, VPSControllerBot

OWNER_A = 1556361490456649798
OWNER_B = 696807438820835369
STRANGER = 424242424242424242


def _bot(tmpdir: str, *, strict: bool = True) -> VPSControllerBot:
    """Bare instance: only the attributes the gate touches."""
    bot = object.__new__(VPSControllerBot)
    bot.owner_ids = set(DEFAULT_OWNER_IDS)
    bot.allowed_user_ids = set()
    bot._cached_owner_ids = set()
    bot._known_operator_ids = set()
    bot.strict_owner_only = strict
    bot.auto_leave_unauthorized = False
    bot._deny_notify_at = {}
    bot._access_denied_log = Path(tmpdir) / "data" / "access_denied.jsonl"
    bot._connection = MagicMock(user=MagicMock(id=999))
    bot.is_owner = AsyncMock(return_value=False)
    bot.allow_app_owner = False
    bot._record_operator = MagicMock()
    return bot


def _user(uid: int, *, admin: bool = False):
    user = MagicMock()
    user.id = uid
    user.name = f"user{uid}"
    user.display_name = f"user{uid}"
    # discord.Member isinstance check in the non-strict branch
    user.__class__ = type("FakeMember", (), {}) if admin else type("FakeUser", (), {})
    return user


class OwnerGateTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.bot = _bot(self.tmp)

    def _check(self, user):
        return asyncio.run(self.bot.is_user_authorized(user))

    def test_both_configured_owners_allowed(self):
        self.assertTrue(self._check(_user(OWNER_A)))
        self.assertTrue(self._check(_user(OWNER_B)))

    def test_stranger_denied(self):
        self.assertFalse(self._check(_user(STRANGER)))

    def test_app_owner_denied_by_default(self):
        """App owner/team member bhi OWNER_IDS me na ho to andar nahi aayega."""
        self.bot.is_owner = AsyncMock(return_value=True)
        self.assertFalse(self._check(_user(STRANGER)))
        self.assertEqual(self.bot._cached_owner_ids, set())

    def test_app_owner_allowed_when_flag_on(self):
        self.bot.allow_app_owner = True
        self.bot.is_owner = AsyncMock(return_value=True)
        self.assertTrue(self._check(_user(STRANGER)))
        self.assertIn(STRANGER, self.bot._cached_owner_ids)

    def test_grant_via_app_owner_is_audited(self):
        self.bot.allow_app_owner = True
        self.bot.is_owner = AsyncMock(return_value=True)
        self.assertTrue(self._check(_user(STRANGER)))
        lines = self.bot._access_denied_log.read_text(encoding="utf-8").strip().splitlines()
        entry = json.loads(lines[-1])
        self.assertEqual(entry["granted_via"], "app_owner_or_team")
        self.assertEqual(entry["user_id"], STRANGER)

    def test_known_operator_no_longer_grants_access(self):
        self.bot._known_operator_ids.add(STRANGER)
        self.assertFalse(self._check(_user(STRANGER)))

    def test_extra_allowed_ids_respected(self):
        self.bot.allowed_user_ids.add(STRANGER)
        self.assertTrue(self._check(_user(STRANGER)))

    def test_app_owner_allowed_only_with_flag(self):
        """Purana behaviour (hamesha allow) ab opt-in hai — ALLOW_APP_OWNER=1."""
        self.bot.is_owner = AsyncMock(return_value=True)
        self.assertFalse(self._check(_user(STRANGER)))
        self.bot.allow_app_owner = True
        self.assertTrue(self._check(_user(STRANGER)))

    def test_denied_attempt_is_logged(self):
        user = _user(STRANGER)
        self.bot._log_denied(user, surface="slash command", detail="guild=X")
        rows = self.bot.read_denied_log(5)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["user_id"], STRANGER)
        self.assertEqual(rows[0]["surface"], "slash command")

    def test_denied_card_is_premium_and_hides_ids(self):
        embed = self.bot.build_access_denied_embed(
            context="slash command", guild_name="Some Server"
        )
        self.assertIn("OWNER-ONLY", embed.title)
        blob = json.dumps(embed.to_dict())
        self.assertIn("Secure Node", blob)
        self.assertIn("Some Server", blob)
        self.assertNotIn(str(OWNER_A), blob)

    def test_notify_owners_is_rate_limited(self):
        self.bot._notify_owners = VPSControllerBot._notify_owners.__get__(self.bot)
        self.bot.get_user = MagicMock(return_value=None)
        self.bot.fetch_user = AsyncMock(side_effect=Exception("no dm"))
        asyncio.run(self.bot._notify_owners("x", bucket="deny:1", cooldown=300))
        first = self.bot._deny_notify_at["deny:1"]
        asyncio.run(self.bot._notify_owners("x", bucket="deny:1", cooldown=300))
        self.assertEqual(first, self.bot._deny_notify_at["deny:1"])


class PrefixGateTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.bot = _bot(self.tmp)

    def test_prefix_gate_allows_owner_and_blocks_stranger(self):
        owner_ctx = MagicMock()
        owner_ctx.author = _user(OWNER_A)
        self.assertTrue(asyncio.run(self.bot._prefix_gate(owner_ctx)))

        stranger_ctx = MagicMock()
        stranger_ctx.author = _user(STRANGER)
        stranger_ctx.message.content = "!start"
        self.assertFalse(asyncio.run(self.bot._prefix_gate(stranger_ctx)))
        rows = self.bot.read_denied_log(5)
        self.assertEqual(rows[-1]["surface"], "prefix command")


class GuildJoinTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.bot = _bot(self.tmp)
        self.bot._notify_owners = AsyncMock()
        self.bot._log_denied = MagicMock()

    def _guild(self, inviter, name="Rando Server"):
        guild = MagicMock()
        guild.id = 123456789
        guild.name = name
        guild.me = MagicMock(display_name="Nexcord Digital Service")
        guild.me.edit = AsyncMock()
        guild.owner = inviter
        guild.leave = AsyncMock()

        async def _audit_logs(**_kwargs):
            yield  # empty audit log -> fall back to guild.owner

        guild.audit_logs = _audit_logs
        return guild

    def test_non_owner_invite_gets_denial_dm_and_owner_alert(self):
        inviter = _user(STRANGER)
        inviter.send = AsyncMock()
        guild = self._guild(inviter)
        asyncio.run(self.bot.on_guild_join(guild))
        inviter.send.assert_awaited_once()
        embed = inviter.send.await_args.kwargs["embed"]
        self.assertIn("OWNER-ONLY", embed.title)
        self.bot._notify_owners.assert_awaited_once()
        self.bot._log_denied.assert_called_once()

    def test_owner_invite_is_silent(self):
        inviter = _user(OWNER_A)
        inviter.send = AsyncMock()
        guild = self._guild(inviter)
        asyncio.run(self.bot.on_guild_join(guild))
        inviter.send.assert_not_awaited()
        self.bot._notify_owners.assert_not_awaited()

    def test_auto_leave_when_enabled(self):
        inviter = _user(STRANGER)
        inviter.send = AsyncMock()
        guild = self._guild(inviter)
        self.bot.auto_leave_unauthorized = True
        guild.leave = AsyncMock()
        with unittest.mock.patch("bot.asyncio.sleep", new=AsyncMock()):
            asyncio.run(self.bot.on_guild_join(guild))
        guild.leave.assert_awaited_once()


if __name__ == "__main__":
    unittest.main()
