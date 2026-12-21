# This file is part of blue-toolkit.
# blue-toolkit is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.

"""``action: "info"`` — har account ka asli give channel + guild.

Panel ko ye chahiye kyunki ``!give`` kisi doosre server me chalti ho sakti hai;
membership check aur invite usi server me hone chahiye jahan ``owo give`` jayegi.
"""

import os
import sys
import unittest

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)

import core.state as state  # noqa: E402
import cogs.cowoncy_ops as ops  # noqa: E402


class FakeGuild:
    def __init__(self, gid):
        self.id = gid


class FakeChannel:
    def __init__(self, gid=None):
        if gid is not None:
            self.guild = FakeGuild(gid)


class FakeClient:
    def __init__(self, uid, channel_id, guild_id=None, raise_on_get=False):
        self.user = type("U", (), {"id": int(uid)})()
        self.username = f"acc{uid}"
        self.channel_id = channel_id
        self.guild_id = guild_id
        self.raise_on_get = raise_on_get

    def get_channel(self, cid):
        if self.raise_on_get:
            raise RuntimeError("not cached")
        return FakeChannel(self.guild_id)


class InfoActionTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self._orig = getattr(state, "bot_instances", [])

    async def asyncTearDown(self):
        state.bot_instances = self._orig

    def make(self, clients):
        state.bot_instances = clients
        cog = object.__new__(ops.CowoncyOps)
        cog.bot = clients[0]
        return cog

    async def test_info_returns_channel_and_guild(self):
        cog = self.make(
            [
                FakeClient("4242", "55", "111"),
                FakeClient("777", "88", "222"),
            ]
        )
        result = await cog._handle({"action": "info"})
        self.assertTrue(result["ok"])
        rows = {row["uid"]: row for row in result["accounts"]}
        self.assertEqual(rows["4242"]["channel_id"], "55")
        self.assertEqual(rows["4242"]["guild_id"], "111")
        self.assertEqual(rows["777"]["guild_id"], "222")

    async def test_info_filters_by_uid(self):
        cog = self.make(
            [FakeClient("4242", "55", "111"), FakeClient("777", "88", "222")]
        )
        result = await cog._handle({"action": "info", "uids": ["777"]})
        self.assertEqual([row["uid"] for row in result["accounts"]], ["777"])

    async def test_info_without_cached_channel(self):
        cog = self.make([FakeClient("4242", "55", "111", raise_on_get=True)])
        result = await cog._handle({"action": "info"})
        self.assertEqual(result["accounts"][0]["channel_id"], "55")
        self.assertEqual(result["accounts"][0]["guild_id"], "")

    async def test_info_without_channel(self):
        cog = self.make([FakeClient("4242", "", None)])
        result = await cog._handle({"action": "info"})
        self.assertEqual(result["accounts"][0]["channel_id"], "")
        self.assertEqual(result["accounts"][0]["guild_id"], "")


if __name__ == "__main__":
    unittest.main()
