# This file is part of blue-toolkit.
# blue-toolkit is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.

"""Give-confirm flow: OwO ka prompt detect ho aur ✅ Confirm khud click ho."""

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
    def __init__(self, ok=True):
        self.ok = ok
        self.calls = []

    async def click_button(self, custom_id, message):
        self.calls.append(custom_id)
        return self.ok


class FakeClient:
    def __init__(self, interactions):
        self.interactions = interactions
        self.logs = []
        self.base_dir = "."
        self.user = type("U", (), {"id": 4242})()
        self.username = "killer"
        self.channel_id = 55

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
        self._wait = ops.CONFIRM_WAIT_SEC
        ops.CONFIRM_WAIT_SEC = 0.3

    async def asyncTearDown(self):
        ops.CONFIRM_WAIT_SEC = self._wait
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


if __name__ == "__main__":
    unittest.main()
