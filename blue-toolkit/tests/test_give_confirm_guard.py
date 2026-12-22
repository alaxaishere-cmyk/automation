"""Give: confirm miss hone par jhootha "moved" na aaye, aur HTTP se confirm ho.

Live bug (Dec 2026): `owo give` gaya, OwO ka prompt aaya, par bot ne click nahi
kiya (`confirm: no_prompt`) — aur balance ka 15/20 ka farak "moved 15/20 ✅"
ban gaya. Do cheezein test hoti hain:

* confirm na ho to state ``unconfirmed`` (kabhi ``ok`` nahi)
* balance fallback sirf tab jab delta **exactly** amount ho
* HTTP polling se prompt mil kar click ho jaye (gateway event miss ho jaye to bhi)
"""

import asyncio
import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)

import core.state as state  # noqa: E402
import cogs.cowoncy_ops as ops  # noqa: E402
from modules.cowoncy_ops import component_dump, find_confirm_button_v2  # noqa: E402

OWO = "408785106942164992"
UID = "4242"
TARGET = "999"

PROMPT_TEXT = (
    "KILLER, you are about to give cowoncy to Bhavesh\n"
    "To confirm this transaction, click Confirm."
)


def snowflake_at(when: float) -> str:
    return str(int((when - 1420070400) * 1000) << 22)


def v2_payload(custom_ids=("owo_give_1", "owo_give_cancel"), message_id=None):
    """OwO ka V2 prompt (buttons ka custom_id me 'confirm' nahi hota)."""
    return {
        "id": message_id or snowflake_at(time.time()),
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
                            {"type": 2, "style": 3, "label": "Confirm", "custom_id": custom_ids[0]},
                            {"type": 2, "style": 4, "label": "Cancel", "custom_id": custom_ids[1]},
                        ],
                    },
                ],
            }
        ],
    }


class FakeHTTP:
    def __init__(self, messages):
        self.messages = messages
        self.calls = []

    async def logs_from(self, channel, limit=10):
        self.calls.append((channel, limit))
        return list(self.messages)


class FakeInteractions:
    def __init__(self, ok=True):
        self.ok = ok
        self.raw_calls = []

    async def click_button(self, custom_id, message):
        return False

    async def click_button_raw(self, **kwargs):
        self.raw_calls.append(kwargs)
        return self.ok


class FakeClient:
    def __init__(self, *, http=None, interactions=None, prompt=None, cash=(5000, 4980)):
        self.user = type("U", (), {"id": int(UID)})()
        self.username = "killer"
        self.channel_id = 55
        self.owo_bot_id = OWO
        self.http = http
        self.interactions = interactions or FakeInteractions()
        self.logs = []
        self.sent = []
        self.prompt = prompt
        self.cash = list(cash)
        self._cash_calls = 0
        self._cog = None
        self.base_dir = "."

    async def send_message(self, content, target_channel_id=None):
        self.sent.append((content, target_channel_id))
        if str(content).startswith("owo give"):
            if self.prompt is not None:
                payload = json.dumps(
                    {"t": "MESSAGE_CREATE", "d": self.prompt(message_id=snowflake_at(time.time()))}
                )
                asyncio.get_event_loop().create_task(
                    self._cog.on_socket_raw_receive(payload)
                )
        elif str(content).strip() == "owo cash":
            self._cash_calls += 1
            index = min(self._cash_calls - 1, len(self.cash) - 1) if self.cash else -1
            if index >= 0:
                value = self.cash[index]
                text = f"🌱 | **killer** currently has **{value:,}** cowoncy!"
                ops._INBOX.append({"uid": UID, "at": time.time(), "text": text})
        return True

    def log(self, level, message):
        self.logs.append((level, str(message)))


def make_cog(client):
    cog = object.__new__(ops.CowoncyOps)
    cog.bot = client
    cog.dir = ops.remote_dir(client.base_dir)
    client._cog = cog
    return cog


class GiveHonestyTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self._consts = (
            ops.CONFIRM_WAIT_SEC,
            ops.CONFIRM_POLL_SEC,
            ops.CONFIRM_SETTLE_SEC,
            ops.CONFIRM_RETRY_SEC,
            ops.CONFIRM_ATTEMPTS,
            ops.GIVE_REPLY_WAIT,
            ops.CASH_REFRESH_WAIT,
            ops.GIVE_POLL_SEC,
        )
        ops.CONFIRM_WAIT_SEC = 1.0
        ops.CONFIRM_POLL_SEC = 0.05
        ops.CONFIRM_SETTLE_SEC = 0.05
        ops.CONFIRM_RETRY_SEC = 0.05
        ops.CONFIRM_ATTEMPTS = 2
        ops.GIVE_REPLY_WAIT = 0.4
        ops.CASH_REFRESH_WAIT = 0.6
        ops.GIVE_POLL_SEC = 0.02
        ops._PROMPTS.clear()
        ops._INBOX.clear()
        ops._SEEN_PROMPTS.clear()
        ops._GIVE_WINDOW["until"] = 0.0
        self._orig_stats = state.account_stats
        state.account_stats = {UID: {"current_cash": 5000}}
        self._save = mock.patch.object(state, "save_account_stats", lambda: None)
        self._save.start()

    async def asyncTearDown(self):
        (
            ops.CONFIRM_WAIT_SEC,
            ops.CONFIRM_POLL_SEC,
            ops.CONFIRM_SETTLE_SEC,
            ops.CONFIRM_RETRY_SEC,
            ops.CONFIRM_ATTEMPTS,
            ops.GIVE_REPLY_WAIT,
            ops.CASH_REFRESH_WAIT,
            ops.GIVE_POLL_SEC,
        ) = self._consts
        state.account_stats = self._orig_stats
        self._save.stop()
        self.tmp.cleanup()

    def client(self, **kwargs):
        client = FakeClient(**kwargs)
        client.base_dir = str(self.base)
        state.bot_instances = [client]
        return client

    async def run_give(self, cog, amount=100):
        return await asyncio.wait_for(
            cog._action_give(
                {
                    "target": TARGET,
                    "channel_id": "888",
                    "guild_id": "777",
                    "steps": [{"uid": UID, "name": "killer", "amount": amount}],
                }
            ),
            timeout=20,
        )

    async def test_missing_confirm_is_never_reported_as_success(self):
        # Live bug: prompt nahi mila + balance 20 gira → "moved 20 ✅"
        client = self.client(prompt=None, cash=(5000, 4980))
        cog = make_cog(client)
        result = await self.run_give(cog)
        row = result["results"][0]
        self.assertEqual(row["confirm"], "no_prompt")
        self.assertEqual(row["state"], "unconfirmed")
        self.assertNotIn("moved", row)
        self.assertEqual(result["moved_total"], 0)

    async def test_balance_fallback_needs_exact_amount(self):
        # Confirm click hua, reply nahi aayi, par delta sirf 20 (100 nahi).
        client = self.client(prompt=v2_payload, cash=(5000, 4980))
        cog = make_cog(client)
        result = await self.run_give(cog, 100)
        row = result["results"][0]
        self.assertEqual(row["confirm"], "clicked")
        self.assertNotEqual(row["state"], "ok")
        self.assertEqual(result["moved_total"], 0)

    async def test_balance_fallback_accepts_exact_amount(self):
        client = self.client(prompt=v2_payload, cash=(5000, 4900))
        cog = make_cog(client)
        result = await self.run_give(cog, 100)
        row = result["results"][0]
        self.assertEqual(row["state"], "ok")
        self.assertEqual(row["moved"], 100)
        self.assertEqual(row["verified"], "balance")
        self.assertEqual(result["moved_total"], 100)

    async def test_http_poll_finds_and_clicks_prompt(self):
        # Gateway event kabhi nahi aaya — sirf HTTP logs_from se prompt mila.
        now = time.time()
        msg = v2_payload(message_id=snowflake_at(now))
        http = FakeHTTP([msg])
        interactions = FakeInteractions()
        client = self.client(prompt=None, http=http, interactions=interactions, cash=(5000, 4900))
        cog = make_cog(client)
        state_ = await cog._confirm_give(client, UID, now - 3, channel_id=888)
        self.assertEqual(state_, "clicked")
        self.assertEqual(http.calls[0], (888, 12))
        self.assertEqual(interactions.raw_calls[0]["custom_id"], "owo_give_1")
        self.assertEqual(interactions.raw_calls[0]["message_id"], msg["id"])

    async def test_debug_dump_written_only_inside_give_window(self):
        client = self.client(prompt=None)
        cog = make_cog(client)
        cog._dump_prompt_candidate(UID, "raw", PROMPT_TEXT, [])
        self.assertFalse(cog._debug_path().is_file(), "window ke bahar dump nahi hona chahiye")

        ops._GIVE_WINDOW["until"] = time.time() + 60
        cog._dump_prompt_candidate(UID, "raw", PROMPT_TEXT, [])
        ops._GIVE_WINDOW["until"] = 0.0
        self.assertTrue(cog._debug_path().is_file())
        doc = json.loads(cog._debug_path().read_text().strip().splitlines()[-1])
        self.assertEqual(doc["uid"], UID)
        self.assertIn("components", doc)


OWO_ERROR = "❌ | KILLER, there was an error sending cowoncy! Please try again later."
SENT_OK = "**💳 | KILLER** sent **100 cowoncy** to **Bhavesh**!"


class ScriptedGiveClient(FakeClient):
    """Har ``owo give`` par scripted reply (prompt / OwO error / success / cash)."""

    def __init__(self, script, start_cash=5000, **kwargs):
        kwargs.setdefault("cash", [])  # cash replies script se aate hain
        super().__init__(**kwargs)
        self.start_cash = start_cash
        self.script = list(script)
        self.give_calls = 0

    def _push(self, text):
        ops._INBOX.append({"uid": UID, "at": time.time(), "text": text})

    def _step(self):
        if self.give_calls <= 0:
            return {"cash": self.start_cash}  # give se pehle wala balance
        return self.script[min(self.give_calls - 1, len(self.script) - 1)]

    async def send_message(self, content, target_channel_id=None):
        if str(content).strip() == "owo cash":
            # Asli flow: cash reply `owo cash` ke baad aati hai.
            step = self._step()
            if step.get("cash") is not None:
                self._push(
                    f"🌱 | **killer** currently has **{step['cash']:,}** cowoncy!"
                )
            return True
        if not str(content).startswith("owo give"):
            return await super().send_message(content, target_channel_id)
        self.give_calls += 1
        self.sent.append((content, target_channel_id))
        step = self.script[min(self.give_calls - 1, len(self.script) - 1)]
        if step.get("prompt", True):
            payload = json.dumps(
                {
                    "t": "MESSAGE_CREATE",
                    "d": self.prompt(message_id=snowflake_at(time.time() + self.give_calls)),
                }
            )
            asyncio.get_event_loop().create_task(self._cog.on_socket_raw_receive(payload))
        for text in step.get("texts", []):
            self._push(text)
        return True


class OwoErrorTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self._consts = (
            ops.CONFIRM_WAIT_SEC,
            ops.CONFIRM_POLL_SEC,
            ops.CONFIRM_SETTLE_SEC,
            ops.CONFIRM_RETRY_SEC,
            ops.CONFIRM_ATTEMPTS,
            ops.GIVE_REPLY_WAIT,
            ops.CASH_REFRESH_WAIT,
            ops.GIVE_POLL_SEC,
            ops.GIVE_OWO_RETRIES,
            ops.GIVE_RETRY_DELAY_SEC,
        )
        ops.CONFIRM_WAIT_SEC = 1.0
        ops.CONFIRM_POLL_SEC = 0.05
        ops.CONFIRM_SETTLE_SEC = 0.05
        ops.CONFIRM_RETRY_SEC = 0.05
        ops.CONFIRM_ATTEMPTS = 2
        ops.GIVE_REPLY_WAIT = 0.4
        ops.CASH_REFRESH_WAIT = 0.5
        ops.GIVE_POLL_SEC = 0.02
        ops.GIVE_OWO_RETRIES = 1
        ops.GIVE_RETRY_DELAY_SEC = 0.05
        ops._PROMPTS.clear()
        ops._INBOX.clear()
        ops._SEEN_PROMPTS.clear()
        ops._GIVE_WINDOW["until"] = 0.0
        self._orig_stats = state.account_stats
        state.account_stats = {UID: {"current_cash": 5000}}
        self._save = mock.patch.object(state, "save_account_stats", lambda: None)
        self._save.start()

    async def asyncTearDown(self):
        (
            ops.CONFIRM_WAIT_SEC,
            ops.CONFIRM_POLL_SEC,
            ops.CONFIRM_SETTLE_SEC,
            ops.CONFIRM_RETRY_SEC,
            ops.CONFIRM_ATTEMPTS,
            ops.GIVE_REPLY_WAIT,
            ops.CASH_REFRESH_WAIT,
            ops.GIVE_POLL_SEC,
            ops.GIVE_OWO_RETRIES,
            ops.GIVE_RETRY_DELAY_SEC,
        ) = self._consts
        state.account_stats = self._orig_stats
        self._save.stop()
        self.tmp.cleanup()

    def client(self, script):
        client = ScriptedGiveClient(script, prompt=v2_payload)
        client.base_dir = str(self.base)
        state.bot_instances = [client]
        return client

    async def run_give(self, cog, amount=100):
        return await asyncio.wait_for(
            cog._action_give(
                {
                    "target": TARGET,
                    "channel_id": "888",
                    "guild_id": "777",
                    "steps": [{"uid": UID, "name": "killer", "amount": amount}],
                }
            ),
            timeout=30,
        )

    async def test_owo_error_is_retried_once_and_then_succeeds(self):
        client = self.client(
            [
                {"prompt": True, "texts": [OWO_ERROR], "cash": 5000},
                {"prompt": True, "texts": [SENT_OK], "cash": 4900},
            ]
        )
        cog = make_cog(client)
        result = await self.run_give(cog)
        row = result["results"][0]
        self.assertEqual(client.give_calls, 2)
        self.assertEqual(row["retries"], 1)
        self.assertEqual(row["state"], "ok")
        self.assertEqual(row["moved"], 100)
        self.assertEqual(row["verified"], "reply")
        self.assertEqual(result["moved_total"], 100)

    async def test_owo_error_without_balance_move_never_reports_success(self):
        client = self.client(
            [
                {"prompt": True, "texts": [OWO_ERROR], "cash": 5000},
                {"prompt": True, "texts": [OWO_ERROR], "cash": 5000},
            ]
        )
        cog = make_cog(client)
        result = await self.run_give(cog)
        row = result["results"][0]
        self.assertEqual(client.give_calls, 2)  # 1 retry, phir ruk gaya
        self.assertEqual(row["state"], "owo_error")
        self.assertNotIn("moved", row)
        self.assertEqual(result["moved_total"], 0)
        self.assertIn("error", (row.get("detail") or "").lower())

    async def test_no_retry_when_balance_already_moved_exactly(self):
        # OwO ne error diya par paisa sach me gaya → retry nahi (double-spend nahi).
        client = self.client(
            [{"prompt": True, "texts": [OWO_ERROR], "cash": 4900}]
        )
        cog = make_cog(client)
        result = await self.run_give(cog)
        row = result["results"][0]
        self.assertEqual(client.give_calls, 1)
        self.assertEqual(row["state"], "ok")
        self.assertEqual(row["verified"], "balance")
        self.assertEqual(result["moved_total"], 100)

    async def test_owo_error_logged_with_raw_text(self):
        client = self.client(
            [
                {"prompt": True, "texts": [OWO_ERROR], "cash": 5000},
                {"prompt": True, "texts": [OWO_ERROR], "cash": 5000},
            ]
        )
        cog = make_cog(client)
        await self.run_give(cog)
        logs = "\n".join(text for _, text in client.logs)
        self.assertIn("give reply owo_error", logs)
        self.assertIn("error sending cowoncy", logs)
        self.assertIn("retry 1/1", logs)


class ParseGiveTests(unittest.TestCase):
    def test_owo_error_text(self):
        from modules.cowoncy_ops import parse_give

        self.assertEqual(parse_give(OWO_ERROR)["state"], "owo_error")

    def test_real_success_text(self):
        from modules.cowoncy_ops import parse_give

        parsed = parse_give(SENT_OK)
        self.assertEqual(parsed["state"], "ok")
        self.assertEqual(parsed["amount"], 100)

    def test_cash_text_is_not_a_reply(self):
        from modules.cowoncy_ops import parse_give

        parsed = parse_give("🌱 | **killer** currently has **4,900** cowoncy!")
        self.assertEqual(parsed["state"], "unknown")


class ConfirmButtonFinderTests(unittest.TestCase):
    def test_confirm_label_without_keyword_custom_id(self):
        payload = v2_payload()
        from component_v2_neura import parse_v2_message

        comps = parse_v2_message(payload)
        found = find_confirm_button_v2(comps, PROMPT_TEXT)
        self.assertEqual(found["custom_id"], "owo_give_1")

    def test_fallback_used_when_no_hint_anywhere(self):
        payload = v2_payload(custom_ids=("btn_a", "btn_b"))
        payload["components"][0]["components"][1]["components"][0]["label"] = "Okay go"
        payload["components"][0]["components"][1]["components"][1]["label"] = "Nope"
        from component_v2_neura import parse_v2_message

        comps = parse_v2_message(payload)
        # Cancel ("Nope" → 'no') skip hota hai, fallback "Okay go".
        found = find_confirm_button_v2(comps, "you are about to give cowoncy")
        self.assertEqual(found["custom_id"], "btn_a")

    def test_component_dump_is_json_safe(self):
        from component_v2_neura import parse_v2_message

        rows = component_dump(parse_v2_message(v2_payload()))
        json.dumps(rows)
        self.assertTrue(any(row.get("custom_id") == "owo_give_1" for row in rows))


class EngineLogTests(unittest.TestCase):
    def test_write_and_tail(self):
        from modules import engine_log

        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(engine_log.tail(tmp), "")
            engine_log.write(tmp, "REMOTE", "give confirm (4242): clicked/raw", "killer")
            engine_log.write(tmp, "ERROR", "boom")
            text = engine_log.tail(tmp, lines=5)
            self.assertIn("give confirm (4242): clicked/raw", text)
            self.assertIn("[REMOTE] killer", text)
            self.assertIn("boom", text)
