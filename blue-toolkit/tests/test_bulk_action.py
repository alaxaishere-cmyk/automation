# This file is part of blue-toolkit.
# blue-toolkit is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.

"""`_action_bulk` ka end-to-end test — fake clients, koi Discord nahi."""

import asyncio
import os
import sys
import time
import unittest

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)

import core.state as state  # noqa: E402
from cogs import cowoncy_ops as cogmod  # noqa: E402


class FakeUser:
    def __init__(self, uid):
        self.id = int(uid)


class FakeClient:
    """Itna hi jitna `_action_bulk` use karta hai."""

    def __init__(self, uid, name, channel, reply):
        self.user = FakeUser(uid)
        self.username = name
        self.channel_id = channel
        self._reply = reply
        self.sent = []

    def __getattr__(self, item):  # pragma: no cover - safety
        raise AttributeError(item)

    async def send_message(self, content, target_channel_id=None):
        self.sent.append((content, target_channel_id))
        if self._reply:
            cogmod._INBOX.append(
                {"uid": str(self.user.id), "at": time.time(), "text": self._reply}
            )


class FakeBot:
    base_dir = "."

    def log(self, level, text):
        pass


def _cog():
    cog = object.__new__(cogmod.CowoncyOps)
    cog.bot = FakeBot()
    cog.dir = None
    return cog


class BulkActionTests(unittest.TestCase):
    def setUp(self):
        self._saved = list(state.bot_instances)
        cogmod._INBOX.clear()
        self.cog = _cog()

    def tearDown(self):
        state.bot_instances[:] = self._saved
        cogmod._INBOX.clear()

    def _run(self, request):
        return asyncio.run(self.cog._action_bulk(request))

    def test_sell_all_runs_on_every_account(self):
        a = FakeClient("1", "acc_one", "111", "you sold **24** animals for **1,240** cowoncy")
        b = FakeClient("2", "acc_two", "222", "you sold **6** animals for **300** cowoncy")
        state.bot_instances[:] = [a, b]

        result = self._run({"action": "bulk", "what": "sell", "gap_sec": 3})

        self.assertTrue(result["ok"])
        self.assertEqual(result["cmd"], "owo sell all")
        self.assertEqual([c for c, _ in a.sent], ["owo sell all"])
        self.assertEqual(a.sent[0][1], "111")
        rows = {row["uid"]: row for row in result["accounts"]}
        self.assertEqual(rows["1"]["count"], 24)
        self.assertEqual(rows["1"]["cowoncy"], 1240)
        self.assertEqual(rows["2"]["count"], 6)
        self.assertEqual(result["engine"], cogmod.BULK_ENGINE)

    def test_lootbox_and_crate_commands(self):
        a = FakeClient("1", "acc_one", "111", "you opened **5** lootboxes")
        state.bot_instances[:] = [a]
        result = self._run({"action": "bulk", "what": "lb", "gap_sec": 3})
        self.assertEqual(result["cmd"], "owo lootbox all")
        self.assertEqual(result["accounts"][0]["count"], 5)

        cogmod._INBOX.clear()
        b = FakeClient("2", "acc_two", "222", "you opened **2** weapon crates")
        state.bot_instances[:] = [b]
        result = self._run({"action": "bulk", "what": "wc", "gap_sec": 3})
        self.assertEqual(result["cmd"], "owo crate all")
        self.assertEqual(result["accounts"][0]["count"], 2)

    def test_empty_account_marked(self):
        a = FakeClient("1", "acc_one", "111", "you don't have any animals to sell")
        state.bot_instances[:] = [a]
        row = self._run({"action": "bulk", "what": "sell", "gap_sec": 3})["accounts"][0]
        self.assertTrue(row["empty"])
        self.assertEqual(row["count"], 0)

    def test_unknown_kind_rejected(self):
        state.bot_instances[:] = [FakeClient("1", "a", "111", "x")]
        result = self._run({"action": "bulk", "what": "nuke"})
        self.assertFalse(result["ok"])
        self.assertIn("unknown bulk kind", result["error"])

    def test_no_clients(self):
        state.bot_instances[:] = []
        result = self._run({"action": "bulk", "what": "sell"})
        self.assertFalse(result["ok"])

    def test_missing_channel_is_reported(self):
        a = FakeClient("1", "acc_one", None, "")
        state.bot_instances[:] = [a]
        row = self._run({"action": "bulk", "what": "sell"})["accounts"][0]
        self.assertIn("channel", row["error"])

    def test_uids_filter(self):
        a = FakeClient("1", "acc_one", "111", "you opened **1** lootboxes")
        b = FakeClient("2", "acc_two", "222", "you opened **9** lootboxes")
        state.bot_instances[:] = [a, b]
        result = self._run({"action": "bulk", "what": "lb", "uids": ["2"], "gap_sec": 3})
        self.assertEqual([row["uid"] for row in result["accounts"]], ["2"])
        self.assertEqual(a.sent, [])


class CaptureWindowTests(unittest.TestCase):
    """Live bug: "opens 12 weapon crates" keyword filter me drop ho raha tha."""

    def tearDown(self):
        cogmod._CAPTURE.clear()

    def test_capture_window_accepts_any_reply(self):
        cogmod._CAPTURE.clear()
        odd = "random owobot chatter about nothing"
        self.assertFalse(cogmod.inbox_keep("42", odd))
        cogmod.capture_open("42", 30)
        self.assertTrue(cogmod.inbox_keep("42", odd))
        self.assertFalse(cogmod.inbox_keep("7", odd))

    def test_capture_expires(self):
        cogmod._CAPTURE.clear()
        cogmod.capture_open("42", 30)
        self.assertTrue(cogmod.capture_active("42", now=time.time() + 10))
        self.assertFalse(cogmod.capture_active("42", now=time.time() + 100))

    def test_keywords_still_work_outside_capture(self):
        cogmod._CAPTURE.clear()
        self.assertTrue(cogmod.inbox_keep("42", "you sold 12 animals for 540 cowoncy"))
        self.assertTrue(cogmod.inbox_keep("42", "you opened 3 lootboxes"))
        self.assertFalse(cogmod.inbox_keep("42", "hello world"))

    def test_bulk_opens_and_closes_window(self):
        cogmod._CAPTURE.clear()
        client = FakeClient("1", "acc", "111", "you sold **2** animals for **20** cowoncy")
        state.bot_instances[:] = [client]
        try:
            asyncio.run(cogmod.CowoncyOps.__dict__["_action_bulk"](
                _cog(), {"action": "bulk", "what": "sell", "gap_sec": 3}
            ))
        finally:
            state.bot_instances[:] = []
        self.assertEqual(cogmod._CAPTURE, {})


class ZooActionTests(unittest.TestCase):
    def setUp(self):
        self._saved = list(state.bot_instances)
        cogmod._INBOX.clear()
        cogmod._CAPTURE.clear()
        self.cog = _cog()

    def tearDown(self):
        state.bot_instances[:] = self._saved
        cogmod._INBOX.clear()
        cogmod._CAPTURE.clear()

    def test_zoo_parses_animals(self):
        client = FakeClient(
            "1", "acc", "111", "**acc's zoo!**\n**Bee** ×3 **Wolf** ×1"
        )
        state.bot_instances[:] = [client]
        result = asyncio.run(
            self.cog._action_zoo({"action": "zoo", "gap_sec": 2, "wait_sec": 8})
        )
        self.assertTrue(result["ok"])
        self.assertEqual(result["engine"], cogmod.ZOO_ENGINE)
        row = result["accounts"][0]
        self.assertEqual(row["total"], 4)
        self.assertEqual({a["name"] for a in row["animals"]}, {"bee", "wolf"})
        self.assertEqual(client.sent[0][0], "owo zoo")

    def test_zoo_unparsed_returns_raw(self):
        client = FakeClient("1", "acc", "111", "some weird zoo layout")
        state.bot_instances[:] = [client]
        row = asyncio.run(
            self.cog._action_zoo({"action": "zoo", "gap_sec": 2, "wait_sec": 8})
        )["accounts"][0]
        self.assertIn("error", row)
        self.assertIn("weird zoo", row["raw"])


if __name__ == "__main__":
    unittest.main()
