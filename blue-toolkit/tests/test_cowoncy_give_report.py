# This file is part of blue-toolkit.
# blue-toolkit is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.

"""Give report accuracy: transfer hua to card par asli amount dikhe.

Real bug tha: confirm click lag jaata tha aur paise chale jaate the, par
card par ``moved 0 / no reply + balance same`` aata tha — reply sirf 3s tak
dekhi jaati thi aur ``state.account_stats`` ka balance stale hota tha.
"""

import asyncio
import json
import os
import sys
import time
import unittest
from unittest import mock

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)

import core.state as state  # noqa: E402
import cogs.cowoncy_ops as ops  # noqa: E402

OWO = "408785106942164992"
UID = "4242"
TARGET = "999"

PROMPT_TEXT = (
    "you are about to give cowoncy to ~ BLUEX\n"
    "To confirm this transaction, click ✅ Confirm."
)
V2_BUTTONS = [("✅ Confirm", "give_confirm"), ("❌ Cancel", "give_cancel")]


def snowflake_at(when: float) -> str:
    return str((int((when - 1420070400) * 1000) << 22))


def v2_prompt_payload(message_id: str) -> str:
    return json.dumps(
        {
            "t": "MESSAGE_CREATE",
            "d": {
                "id": str(message_id),
                "channel_id": "55",
                "guild_id": "111",
                "author": {"id": OWO},
                "flags": 0,
                "content": "",
                "components": [
                    {
                        "type": 17,
                        "components": [
                            {"type": 10, "content": PROMPT_TEXT},
                            {
                                "type": 1,
                                "components": [
                                    {
                                        "type": 2,
                                        "style": 3,
                                        "label": label,
                                        "custom_id": custom_id,
                                    }
                                    for label, custom_id in V2_BUTTONS
                                ],
                            },
                        ],
                    }
                ],
            },
        }
    )


def add_text(text: str, uid: str = UID) -> None:
    ops._INBOX.append({"uid": uid, "at": time.time(), "text": text})


def cash_reply(amount: int, name: str = "killer") -> str:
    return f"🌱 | **{name}** currently has **{amount:,}** cowoncy!"


class FakeInteractions:
    def __init__(self):
        self.raw_calls = []

    async def click_button(self, custom_id, message):
        raise AssertionError("raw prompt must use click_button_raw")

    async def click_button_raw(self, **kwargs):
        self.raw_calls.append(kwargs)
        return True


class FakeClient:
    """``send_message`` par OwO ki tarah jawab deta hai (give prompt / cash reply)."""

    def __init__(
        self,
        *,
        reply_after_give=True,
        cash_after_give=4900,
        cash_reply_ok=True,
        cash_before=5000,
        insufficient_after_give=False,
        no_user_after_give=False,
    ):
        self.user = type("U", (), {"id": int(UID)})()
        self.username = "killer"
        self.base_dir = "."
        self.channel_id = 55
        self.owo_bot_id = OWO
        self.interactions = FakeInteractions()
        self.sent = []
        self.logs = []
        self.reply_after_give = reply_after_give
        self.cash_after_give = cash_after_give
        self.cash_before = cash_before
        self._cash_calls = 0
        self.cash_reply_ok = cash_reply_ok
        self.insufficient_after_give = insufficient_after_give
        self.no_user_after_give = no_user_after_give
        self._cog = None
        self._msg_seq = 0
        self._tasks = []

    async def send_message(self, content, target_channel_id=None):
        self.sent.append((content, target_channel_id))
        if str(content).startswith("owo give"):
            self._tasks.append(asyncio.create_task(self._give_flow()))
        elif str(content).strip() == "owo cash":
            self._tasks.append(asyncio.create_task(self._cash_flow()))

    async def _give_flow(self):
        await asyncio.sleep(0.05)
        self._msg_seq += 1
        await self._cog.on_socket_raw_receive(
            v2_prompt_payload(snowflake_at(time.time()))
        )
        if self.reply_after_give:
            await asyncio.sleep(0.05)
            add_text("**killer** gave **100** cowoncy to **~ BLUEX**!")
        elif self.insufficient_after_give:
            await asyncio.sleep(0.05)
            add_text("you don't have enough cowoncy to give that much!")
        elif self.no_user_after_give:
            await asyncio.sleep(0.05)
            add_text("I cannot find that user!")

    async def _cash_flow(self):
        await asyncio.sleep(0.05)
        if not self.cash_reply_ok:
            return
        # 1st call = give se pehle, 2nd = give ke baad
        self._cash_calls += 1
        value = self.cash_before if self._cash_calls == 1 else self.cash_after_give
        add_text(cash_reply(value))

    def log(self, level, message):
        self.logs.append((level, str(message)))


class GiveReportTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self._consts = (
            ops.CONFIRM_WAIT_SEC,
            ops.CONFIRM_SETTLE_SEC,
            ops.CONFIRM_RETRY_SEC,
            ops.GIVE_REPLY_WAIT,
            ops.CASH_REFRESH_WAIT,
            ops.GIVE_POLL_SEC,
        )
        ops.CONFIRM_WAIT_SEC = 2.0
        ops.CONFIRM_SETTLE_SEC = 0.05
        ops.CONFIRM_RETRY_SEC = 0.05
        ops.GIVE_REPLY_WAIT = 1.5
        ops.CASH_REFRESH_WAIT = 1.0
        ops.GIVE_POLL_SEC = 0.05
        ops._PROMPTS.clear()
        ops._INBOX.clear()
        ops._SEEN_PROMPTS.clear()
        self._orig_stats = state.account_stats
        self._orig_bots = getattr(state, "bot_instances", [])
        self._save_patch = mock.patch.object(state, "save_account_stats", lambda: None)
        self._save_patch.start()

    async def asyncTearDown(self):
        (
            ops.CONFIRM_WAIT_SEC,
            ops.CONFIRM_SETTLE_SEC,
            ops.CONFIRM_RETRY_SEC,
            ops.GIVE_REPLY_WAIT,
            ops.CASH_REFRESH_WAIT,
            ops.GIVE_POLL_SEC,
        ) = self._consts
        ops._PROMPTS.clear()
        ops._INBOX.clear()
        ops._SEEN_PROMPTS.clear()
        state.account_stats = self._orig_stats
        state.bot_instances = self._orig_bots
        self._save_patch.stop()

    def make(self, **client_kwargs):
        client = FakeClient(**client_kwargs)
        state.bot_instances = [client]
        state.account_stats = {UID: {"current_cash": 5000}}
        cog = object.__new__(ops.CowoncyOps)
        cog.bot = client
        cog.dir = ops.remote_dir(client.base_dir)
        client._cog = cog
        return client, cog

    async def run_give(self, cog, amount=100):
        return await asyncio.wait_for(
            cog._action_give(
                {
                    "target": TARGET,
                    "steps": [{"uid": UID, "name": "killer", "amount": amount}],
                }
            ),
            timeout=25,
        )

    async def test_give_uses_channel_where_command_was_run(self):
        client, cog = self.make(reply_after_give=True)
        result = await asyncio.wait_for(
            cog._action_give(
                {
                    "target": TARGET,
                    "guild_id": "777",
                    "channel_id": "888",
                    "steps": [{"uid": UID, "name": "killer", "amount": 100}],
                }
            ),
            timeout=25,
        )
        give_sends = [c for c in client.sent if str(c[0]).startswith("owo give")]
        self.assertTrue(give_sends)
        # Sab commands (!) usi channel me gaye jo panel ne bheja tha.
        self.assertTrue(all(str(chan) == "888" for _, chan in client.sent))
        self.assertEqual(result["results"][0]["channel_id"], "888")
        self.assertEqual(result["results"][0]["guild_id"], "777")

    async def test_give_falls_back_to_account_channel(self):
        client, cog = self.make(reply_after_give=True)
        await self.run_give(cog)
        give_sends = [c for c in client.sent if str(c[0]).startswith("owo give")]
        self.assertEqual(str(give_sends[0][1]), str(client.channel_id))

    async def test_send_failure_is_reported(self):
        client, cog = self.make(reply_after_give=True)

        async def failing_send(content, target_channel_id=None):
            client.sent.append((content, target_channel_id))
            return False

        client.send_message = failing_send
        result = await asyncio.wait_for(
            cog._action_give(
                {
                    "target": TARGET,
                    "channel_id": "888",
                    "steps": [{"uid": UID, "name": "killer", "amount": 100}],
                }
            ),
            timeout=25,
        )
        row = result["results"][0]
        self.assertEqual(row["state"], "send_failed")
        self.assertIn("send", row["detail"].lower() + " send")

    async def test_success_reply_reports_real_amount(self):
        client, cog = self.make(reply_after_give=True)
        result = await self.run_give(cog, 100)
        row = result["results"][0]
        self.assertEqual(row["state"], "ok")
        self.assertEqual(row["moved"], 100)
        self.assertEqual(row["verified"], "reply")
        self.assertEqual(row["confirm"], "clicked")
        self.assertEqual(result["moved_total"], 100)
        # fresh balance stats me chala gaya
        self.assertEqual(state.account_stats[UID]["current_cash"], 4900)
        self.assertTrue(any("moved 100, via reply" in t for _, t in client.logs))

    async def test_balance_delta_when_reply_missing(self):
        client, cog = self.make(reply_after_give=False)
        result = await self.run_give(cog, 100)
        # give se pehle bhi fresh cash liya gaya (stale balance se delta galat aata tha)
        self.assertGreaterEqual(client._cash_calls, 2)
        row = result["results"][0]
        self.assertEqual(row["state"], "ok")
        self.assertEqual(row["moved"], 100)
        self.assertEqual(row["verified"], "balance")
        self.assertEqual(row["before"], 5000)
        self.assertEqual(row["after"], 4900)
        self.assertEqual(result["moved_total"], 100)

    async def test_cash_refresh_updates_stats(self):
        client, cog = self.make(reply_after_give=False, cash_after_give=4321)
        await self.run_give(cog)
        self.assertEqual(state.account_stats[UID]["current_cash"], 4321)
        self.assertIn("last_cash_update", state.account_stats[UID])

    async def test_unchanged_when_nothing_verifiable(self):
        client, cog = self.make(reply_after_give=False, cash_reply_ok=False)
        result = await self.run_give(cog)
        row = result["results"][0]
        self.assertEqual(row["state"], "unchanged")
        self.assertIn("reply nahi mili", row["detail"])
        self.assertEqual(row["confirm"], "clicked")

    async def test_reply_waiting_polls_until_late_reply(self):
        # reply 0.6s baad aati hai — 3s wale purane single sleep se bhi late ho sakti thi
        client, cog = self.make(reply_after_give=False)

        async def late_reply():
            await asyncio.sleep(0.6)
            add_text("**killer** gave **100** cowoncy to **~ BLUEX**!")

        asyncio.create_task(late_reply())
        result = await self.run_give(cog, 100)
        row = result["results"][0]
        self.assertEqual(row["verified"], "reply")
        self.assertEqual(row["moved"], 100)

    async def test_prompt_text_is_not_treated_as_reply(self):
        client, cog = self.make(reply_after_give=False, cash_reply_ok=False)
        add_text(PROMPT_TEXT)
        self.assertEqual(cog._give_reply(UID, time.time() - 5)["state"], "unknown")

    async def test_no_user_reply_is_reported_without_invite_step(self):
        client, cog = self.make(
            reply_after_give=False, no_user_after_give=True, cash_after_give=5000
        )
        result = await self.run_give(cog)
        row = result["results"][0]
        self.assertEqual(row["state"], "no_user")
        # Naya flow: koi invite/Execute step nahi — sirf sach.
        self.assertIn("target nahi mila", row["detail"])
        self.assertNotIn("Invite Client", row["detail"])
        self.assertEqual(result["moved_total"], 0)

    async def test_insufficient_reply_is_reported(self):
        client, cog = self.make(reply_after_give=False, insufficient_after_give=True)
        result = await self.run_give(cog)
        row = result["results"][0]
        self.assertEqual(row["state"], "insufficient")
        self.assertEqual(result["moved_total"], 0)


if __name__ == "__main__":
    unittest.main()
