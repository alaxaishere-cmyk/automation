# This file is part of blue-toolkit.
# blue-toolkit is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.

"""Give-confirm flow: OwO ka prompt detect ho aur ✅ Confirm khud click ho."""

import json
import os
import sys
import time
import unittest

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)

import cogs.cowoncy_ops as ops  # noqa: E402

PROMPT_TEXT = (
    "you are about to give cowoncy to ~ BLUEX\n"
    "To confirm this transaction, click ✅ Confirm."
)


class FakeButton:
    def __init__(self, label, custom_id):
        self.label = label
        self.custom_id = custom_id
        self.clicked = False

    async def click(self):
        self.clicked = True


class FakeRow:
    def __init__(self, children):
        self.children = children


class FakeMessage:
    def __init__(self, content, components=None):
        self.content = content
        self.components = components or []
        self.id = 123
        self.author = type("A", (), {"id": 408785106942164992})()
        self.channel = type("C", (), {"id": 55})()


class FakeInteractions:
    def __init__(self, ok=True, raw_ok=None, raw_sequence=None):
        self.ok = ok
        self.raw_ok = ok if raw_ok is None else raw_ok
        self.raw_sequence = list(raw_sequence or [])
        self.calls = []
        self.raw_calls = []

    async def click_button(self, custom_id, message):
        self.calls.append(custom_id)
        return self.ok

    async def click_button_raw(self, **kwargs):
        self.raw_calls.append(kwargs)
        if self.raw_sequence:
            return self.raw_sequence.pop(0)
        return self.raw_ok


class FakeHTTP:
    def __init__(self, messages=None):
        self.messages = list(messages or [])
        self.calls = []

    async def logs_from(self, channel_id, limit=8):
        self.calls.append((channel_id, limit))
        return list(self.messages)


class FakeClient:
    def __init__(self, interactions, http=None):
        self.interactions = interactions
        self.http = http
        self.logs = []
        self.base_dir = "."
        self.user = type("U", (), {"id": 4242})()
        self.username = "killer"
        self.channel_id = 55
        self.owo_bot_id = "408785106942164992"

    def log(self, level, message):
        self.logs.append((level, str(message)))


def make_cog(client):
    ops._PROMPTS.clear()
    ops._INBOX.clear()
    cog = object.__new__(ops.CowoncyOps)
    cog.bot = client
    cog.dir = ops.remote_dir(client.base_dir)
    return cog


class ConfirmFlowTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self._wait = (ops.CONFIRM_WAIT_SEC, ops.CONFIRM_RETRY_SEC)
        ops.CONFIRM_WAIT_SEC = 0.3
        ops.CONFIRM_RETRY_SEC = 0.05

    async def asyncTearDown(self):
        ops.CONFIRM_WAIT_SEC, ops.CONFIRM_RETRY_SEC = self._wait
        ops._PROMPTS.clear()

    async def test_prompt_is_clicked(self):
        interactions = FakeInteractions(ok=True)
        client = FakeClient(interactions)
        cog = make_cog(client)
        confirm_btn = FakeButton("✅ Confirm", "give_confirm")
        ops._PROMPTS.append(
            {
                "uid": "4242",
                "at": time.time(),
                "message": FakeMessage(PROMPT_TEXT, [FakeRow([confirm_btn])]),
                "custom_id": "give_confirm",
                "button": confirm_btn,
            }
        )
        state = await cog._confirm_give(client, "4242", time.time() - 1)
        self.assertEqual(state, "clicked")
        self.assertEqual(interactions.calls, ["give_confirm"])
        self.assertFalse(confirm_btn.clicked)  # primary path = interactions API

    async def test_fallback_to_button_click(self):
        interactions = FakeInteractions(ok=False)
        client = FakeClient(interactions)
        cog = make_cog(client)
        confirm_btn = FakeButton("✅ Confirm", "give_confirm")
        ops._PROMPTS.append(
            {
                "uid": "4242",
                "at": time.time(),
                "message": FakeMessage(PROMPT_TEXT, [FakeRow([confirm_btn])]),
                "custom_id": "give_confirm",
                "button": confirm_btn,
            }
        )
        state = await cog._confirm_give(client, "4242", time.time() - 1)
        self.assertEqual(state, "clicked")
        self.assertTrue(confirm_btn.clicked)

    async def test_no_prompt_returns_no_prompt(self):
        client = FakeClient(FakeInteractions())
        cog = make_cog(client)
        state = await cog._confirm_give(client, "4242", time.time())
        self.assertEqual(state, "no_prompt")

    async def test_old_prompt_is_ignored(self):
        client = FakeClient(FakeInteractions())
        cog = make_cog(client)
        ops._PROMPTS.append(
            {
                "uid": "4242",
                "at": time.time() - 60,
                "message": FakeMessage(PROMPT_TEXT),
                "custom_id": "give_confirm",
                "button": None,
            }
        )
        state = await cog._confirm_give(client, "4242", time.time() - 1)
        self.assertEqual(state, "no_prompt")

    async def test_failed_click_is_reported(self):
        interactions = FakeInteractions(ok=False)
        client = FakeClient(interactions)
        cog = make_cog(client)
        ops._PROMPTS.append(
            {
                "uid": "4242",
                "at": time.time(),
                "message": FakeMessage(PROMPT_TEXT),
                "custom_id": "give_confirm",
                "button": None,
            }
        )
        state = await cog._confirm_give(client, "4242", time.time() - 1)
        self.assertEqual(state, "failed")

    async def test_listener_records_prompt(self):
        client = FakeClient(FakeInteractions())
        cog = make_cog(client)
        msg = FakeMessage(PROMPT_TEXT, [FakeRow([FakeButton("✅ Confirm", "give_confirm")])])
        await cog.on_message(msg)
        self.assertEqual(len(ops._PROMPTS), 1)
        self.assertEqual(ops._PROMPTS[0]["custom_id"], "give_confirm")

    async def test_listener_ignores_normal_give_reply(self):
        client = FakeClient(FakeInteractions())
        cog = make_cog(client)
        msg = FakeMessage("**killer** gave **100** cowoncy to **BLUEX**!")
        await cog.on_message(msg)
        self.assertEqual(len(ops._PROMPTS), 0)
        self.assertEqual(len(ops._INBOX), 1)


def v2_payload(text, buttons, *, message_id=987, channel_id=55, flags=0, event="MESSAGE_CREATE"):
    """OwO ka Components V2 prompt: container → text_display + action_row → buttons."""
    return json.dumps(
        {
            "t": event,
            "d": {
                "id": str(message_id),
                "channel_id": str(channel_id),
                "guild_id": "111222333",
                "author": {"id": "408785106942164992"},
                "flags": flags,
                "content": "",
                "components": [
                    {
                        "type": 17,
                        "accent_color": None,
                        "components": [
                            {"type": 10, "content": text},
                            {
                                "type": 1,
                                "components": [
                                    {"type": 2, "style": 3, "label": label, "custom_id": cid}
                                    for label, cid in buttons
                                ],
                            },
                        ],
                    }
                ],
            },
        }
    )


V2_BUTTONS = [("✅ Confirm", "give_confirm"), ("❌ Cancel", "give_cancel")]


def snowflake_at(when):
    """``time.time()`` value → us waqt ka Discord snowflake (string)."""
    return str((int((when - 1420070400) * 1000) << 22))


class V2PromptTests(unittest.IsolatedAsyncioTestCase):
    """Components V2 prompt (container ke andar) — raw gateway path."""

    async def asyncSetUp(self):
        self._wait = (ops.CONFIRM_WAIT_SEC, ops.CONFIRM_RETRY_SEC)
        ops.CONFIRM_WAIT_SEC = 0.3
        ops.CONFIRM_RETRY_SEC = 0.05
        ops._PROMPTS.clear()
        ops._INBOX.clear()
        ops._SEEN_PROMPTS.clear()

    async def asyncTearDown(self):
        ops.CONFIRM_WAIT_SEC, ops.CONFIRM_RETRY_SEC = self._wait
        ops._PROMPTS.clear()
        ops._SEEN_PROMPTS.clear()

    async def test_finder_picks_confirm_not_cancel(self):
        from component_v2_neura import parse_v2_message

        data = json.loads(v2_payload(PROMPT_TEXT, V2_BUTTONS))["d"]
        found = ops.find_confirm_button_v2(parse_v2_message(data))
        self.assertEqual(found["custom_id"], "give_confirm")
        self.assertEqual(found["label"], "✅ Confirm")

    async def test_finder_cancel_only_gives_nothing(self):
        from component_v2_neura import parse_v2_message

        data = json.loads(v2_payload(PROMPT_TEXT, [("❌ Cancel", "give_cancel")]))["d"]
        self.assertEqual(ops.find_confirm_button_v2(parse_v2_message(data)), {})

    async def test_raw_listener_records_v2_prompt(self):
        client = FakeClient(FakeInteractions())
        cog = make_cog(client)
        await cog.on_socket_raw_receive(v2_payload(PROMPT_TEXT, V2_BUTTONS))
        self.assertEqual(len(ops._PROMPTS), 1)
        prompt = ops._PROMPTS[0]
        self.assertEqual(prompt["custom_id"], "give_confirm")
        self.assertEqual(prompt["source"], "raw")
        self.assertIsNone(prompt["message"])
        self.assertEqual(prompt["message_id"], "987")
        self.assertEqual(prompt["channel_id"], "55")
        self.assertEqual(prompt["guild_id"], "111222333")

    async def test_raw_listener_dedupes_repeat_events(self):
        client = FakeClient(FakeInteractions())
        cog = make_cog(client)
        payload = v2_payload(PROMPT_TEXT, V2_BUTTONS)
        await cog.on_socket_raw_receive(payload)
        await cog.on_socket_raw_receive(payload)
        self.assertEqual(len(ops._PROMPTS), 1)

    async def test_message_update_adds_missing_button(self):
        client = FakeClient(FakeInteractions())
        cog = make_cog(client)
        # pehle text-only (button nahi), phir wahi message edit hokar buttons ke saath
        await cog.on_socket_raw_receive(v2_payload(PROMPT_TEXT, []))
        self.assertEqual(len(ops._PROMPTS), 0)
        await cog.on_socket_raw_receive(
            v2_payload(PROMPT_TEXT, V2_BUTTONS, event="MESSAGE_UPDATE")
        )
        self.assertEqual(len(ops._PROMPTS), 1)
        self.assertEqual(ops._PROMPTS[0]["custom_id"], "give_confirm")

    async def test_raw_listener_ignores_other_messages(self):
        client = FakeClient(FakeInteractions())
        cog = make_cog(client)
        payload = json.loads(v2_payload("**killer** gave **100** cowoncy to **BLUEX**!", V2_BUTTONS))
        payload["d"]["author"]["id"] = "12345"  # koi aur bot/user
        await cog.on_socket_raw_receive(json.dumps(payload))
        self.assertEqual(len(ops._PROMPTS), 0)

    async def test_raw_listener_logs_missing_button(self):
        client = FakeClient(FakeInteractions())
        cog = make_cog(client)
        payload = json.loads(v2_payload(PROMPT_TEXT, []))
        await cog.on_socket_raw_receive(json.dumps(payload))
        self.assertEqual(len(ops._PROMPTS), 0)
        self.assertTrue(any("no button" in text for _, text in client.logs))

    async def test_confirm_clicks_v2_prompt_without_message_object(self):
        interactions = FakeInteractions(ok=False, raw_ok=True)
        client = FakeClient(interactions)
        cog = make_cog(client)
        await cog.on_socket_raw_receive(v2_payload(PROMPT_TEXT, V2_BUTTONS))
        state = await cog._confirm_give(client, "4242", time.time() - 1)
        self.assertEqual(state, "clicked")
        self.assertEqual(interactions.calls, [])  # message path nahi chala
        self.assertEqual(len(interactions.raw_calls), 1)
        call = interactions.raw_calls[0]
        self.assertEqual(call["custom_id"], "give_confirm")
        self.assertEqual(call["message_id"], "987")
        self.assertEqual(call["channel_id"], "55")
        self.assertEqual(call["guild_id"], "111222333")
        self.assertEqual(call["author_id"], "408785106942164992")

    def _v2_message(self, message_id):
        data = json.loads(v2_payload(PROMPT_TEXT, V2_BUTTONS, message_id=message_id))["d"]
        return data

    async def test_http_fetch_fallback_finds_prompt(self):
        # Socket event miss ho gaya — HTTP recent messages se prompt mile.
        now = time.time()
        msg = self._v2_message(snowflake_at(now))
        http = FakeHTTP([msg])
        interactions = FakeInteractions()
        client = FakeClient(interactions, http=http)
        cog = make_cog(client)
        state = await cog._confirm_give(client, "4242", now - 5, channel_id=55)
        self.assertEqual(state, "clicked")
        # limit 12: give ke baad channel me kai messages aa sakti hain
        self.assertEqual(http.calls, [(55, 12)])
        self.assertEqual(interactions.raw_calls[0]["custom_id"], "give_confirm")
        self.assertEqual(interactions.raw_calls[0]["message_id"], msg["id"])
        self.assertTrue(any("confirm prompt fetched" in t for _, t in client.logs))

    async def test_http_fetch_ignores_old_prompt(self):
        now = time.time()
        msg = self._v2_message(snowflake_at(now - 3600))
        interactions = FakeInteractions()
        client = FakeClient(interactions, http=FakeHTTP([msg]))
        cog = make_cog(client)
        state = await cog._confirm_give(client, "4242", now - 5, channel_id=55)
        self.assertEqual(state, "no_prompt")
        self.assertEqual(interactions.raw_calls, [])

    async def test_v2_raw_click_retried_once(self):
        # pehla POST fail, dusra (retry) pass — 2 second ka window.
        interactions = FakeInteractions(ok=False, raw_sequence=[False, True])
        client = FakeClient(interactions)
        cog = make_cog(client)
        await cog.on_socket_raw_receive(v2_payload(PROMPT_TEXT, V2_BUTTONS))
        state = await cog._confirm_give(client, "4242", time.time() - 1)
        self.assertEqual(state, "clicked")
        self.assertEqual(len(interactions.raw_calls), 2)
        self.assertTrue(any("retry" in text for _, text in client.logs))

    async def test_v2_raw_click_failure_reports_failed(self):
        interactions = FakeInteractions(ok=False, raw_ok=False)
        client = FakeClient(interactions)
        cog = make_cog(client)
        await cog.on_socket_raw_receive(v2_payload(PROMPT_TEXT, V2_BUTTONS))
        state = await cog._confirm_give(client, "4242", time.time() - 1)
        self.assertEqual(state, "failed")
        self.assertTrue(any("give confirm" in text for _, text in client.logs))


if __name__ == "__main__":
    unittest.main()
