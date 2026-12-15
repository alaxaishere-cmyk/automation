"""Tests for the Verify Guard (NeuraSelf detection + controller DM feed)."""

import asyncio
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "blue-toolkit"))

from bot import create_bot_from_env  # noqa: E402
from owo_logger import read_dm_events  # noqa: E402
from verify_guard_feed import (  # noqa: E402
    VerifyGuardStore,
    event_key,
    normalise_event,
)

from modules.verify_guard import (  # noqa: E402
    VerifyGuardConfig,
    collect_urls,
    compact,
    emit_event,
    is_ban_notice,
    is_verified_notice,
    is_verify_prompt,
    parse_warning_counter,
    pick_verify_url,
    prompt_id,
    strip_invisible,
)

# The exact wording OwO used on the live server, invisible characters included.
LIVE_PROMPT = (
    "<@1344685549176225912>, ar\u200be y\u200bou a\u200b rea\u200bl human\u200b? "
    "Pleas\u200be us\u200be t\u200bhe lin\u200bk be\u200blow s\u200bo I\u200b ca\u200bn c\u200bheck!\n"
    "<:blank:427371936482328596> **|** Plea\u200bse com\u200bplete th\u200bis w\u200bithin 1\u200b0 "
    "minute\u200bs o\u200br i\u200bt ma\u200by res\u200bult i\u200bn a\u200b ban!"
)


class _Author:
    id = 408785106942164992


class _Component:
    def __init__(self, url):
        self.url = url
        self.children = []


class _Message:
    def __init__(self, content="", components=None, embeds=None):
        self.content = content
        self.components = components or []
        self.embeds = embeds or []


class VerifyGuardDetectionTests(unittest.TestCase):
    def test_zero_width_prompt_detected(self):
        self.assertTrue(is_verify_prompt(LIVE_PROMPT))
        # Proves the old plain-text match would have failed.
        self.assertNotIn("are you a real human", LIVE_PROMPT)

    def test_second_wording_variant_detected(self):
        # Live wording on #bluearmy4 (has a Verify button → has_url=True).
        live = "⚠️ | @Annoying 😊 ! Please complete your captcha to verify that you are human! (2/5)"
        self.assertTrue(is_verify_prompt(live))
        self.assertTrue(is_verify_prompt(live, has_url=True))
        self.assertEqual(parse_warning_counter(live), (2, 5))

    def test_generic_link_plus_captcha_rule(self):
        # Unknown future wording but OwO ships a Verify link and mentions captcha.
        self.assertTrue(
            is_verify_prompt("please finish the check to prove you are a person", has_url=True)
            is False
        )
        self.assertTrue(
            is_verify_prompt("complete the captcha so we can verify you", has_url=True)
        )
        # Same text without a link must not trigger (avoid false positives).
        self.assertFalse(is_verify_prompt("complete the captcha so we can verify you"))

    def test_warning_counter_absent(self):
        self.assertIsNone(parse_warning_counter("are you a real human?"))
        self.assertIsNone(parse_warning_counter("(0/5)"))
        self.assertIsNone(parse_warning_counter(None))

    def test_plain_and_partial_prompts(self):
        self.assertTrue(is_verify_prompt("are you a real human? Please use the link below"))
        self.assertTrue(is_verify_prompt("Please complete this within 10 minutes"))
        self.assertTrue(is_verify_prompt("AR E YOU A REAL HUMAN"))

    def test_unrelated_messages_ignored(self):
        for text in ("owo cash", "owo send @x 100", "", None, "you currently have 284,137 cowoncy"):
            self.assertFalse(is_verify_prompt(text))

    def test_verified_and_ban_notices(self):
        self.assertTrue(is_verified_notice("You have been successfully verified!"))
        self.assertTrue(is_verified_notice("Verification complete, have fun"))
        self.assertFalse(is_verified_notice("are you a real human?"))
        self.assertTrue(is_ban_notice("You have been banned for 1H for macros or botting!"))
        self.assertTrue(is_ban_notice("temporarily banned"))
        self.assertFalse(is_ban_notice("owo cash"))

    def test_strip_and_compact(self):
        self.assertEqual(strip_invisible("a\u200bb\u00adc\ufeffd"), "abcd")
        self.assertEqual(compact("Ar\u200be You A Real Human?"), "areyouarealhuman")

    def test_collect_urls_prefers_owobot(self):
        message = _Message(
            content="Verify <https://example.com/x>",
            components=[_Component("https://owobot.com/verify?token=abc")],
        )
        urls = collect_urls(message)
        self.assertIn("https://owobot.com/verify?token=abc", urls)
        self.assertEqual(
            pick_verify_url(urls), "https://owobot.com/verify?token=abc"
        )
        self.assertEqual(pick_verify_url([]), "https://owobot.com/captcha")

    def test_prompt_id_survives_restart(self):
        # crc32 based: must not depend on the process hash seed.
        import subprocess

        code = (
            "import sys; sys.path.insert(0, %r);"
            "from modules.verify_guard import prompt_id;"
            "print(prompt_id('acc', 'https://owobot.com/x', ts=1000.0))"
            % str(ROOT / "blue-toolkit")
        )
        out1 = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True)
        out2 = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True)
        self.assertEqual(out1.stdout.strip(), out2.stdout.strip())
        self.assertTrue(out1.stdout.strip().startswith("acc:"))

    def test_prompt_id_is_stable_within_window(self):
        a = prompt_id("acc_1", "https://owobot.com/x", ts=1000.0)
        b = prompt_id("acc_1", "https://owobot.com/x", ts=1100.0)
        c = prompt_id("acc_1", "https://owobot.com/x", ts=5000.0)
        self.assertEqual(a, b)
        self.assertNotEqual(a, c)


class VerifyGuardConfigTests(unittest.TestCase):
    def test_config_roundtrip_and_shared_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            cfg = VerifyGuardConfig(base)
            self.assertTrue(cfg["enabled"])
            cfg.set("enabled", False)
            cfg.set("retry_sec", 15)

            # The controller reads/writes the very same file.
            store = VerifyGuardStore(base)
            self.assertFalse(store["enabled"])
            self.assertEqual(store["retry_sec"], 15)
            store.set("enabled", True)
            self.assertTrue(VerifyGuardConfig(base)["enabled"])

    def test_event_feed_roundtrip(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            emit_event(base, {"event": "detected", "account": "acc_1", "url": "u"})
            emit_event(base, {"event": "solved", "account": "acc_1", "attempt": 2})
            path = base / "data" / "verify_events.jsonl"
            events, _ = read_dm_events(path, 0)
            self.assertEqual([e["event"] for e in events], ["detected", "solved"])
            normalised = [normalise_event(e) for e in events]
            self.assertEqual(normalised[0]["account"], "acc_1")
            self.assertNotEqual(event_key(normalised[0]), event_key(normalised[1]))

    def test_counters_live_in_their_own_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            store = VerifyGuardStore(base)
            store.set("enabled", False)
            store.record("detected", ts=1700000000.0)
            store.record("solved", ts=1700000100.0)

            settings = json.loads((base / "config" / "verifyguard.json").read_text())
            stats = json.loads((base / "config" / "verifyguard_stats.json").read_text())
            # Saving a counter must never rewrite the settings the NeuraSelf side reads.
            self.assertNotIn("detected_count", settings)
            self.assertFalse(settings["enabled"])
            self.assertEqual(stats["detected_count"], 1)
            self.assertEqual(stats["solved_count"], 1)

            fresh = VerifyGuardStore(base)
            self.assertFalse(fresh["enabled"])
            self.assertEqual(fresh["last_event_ts"], 1700000100.0)
            self.assertEqual(VerifyGuardConfig(base)["enabled"], False)

    def test_normalise_rejects_unknown_events(self):
        self.assertIsNone(normalise_event({"event": "weird", "ts": 1.0}))
        self.assertIsNone(normalise_event({"event": "detected"}))
        self.assertEqual(normalise_event({"event": "ban", "ts": 1.0})["account"], "account")


class VerifyGuardControllerTests(unittest.TestCase):
    def _make_bot(self, tmp):
        old = os.environ.get("TARGET_COMMAND")
        os.environ["TARGET_COMMAND"] = f"cd {tmp} && python3 -c pass"
        try:
            return create_bot_from_env(enable_message_content=False)
        finally:
            if old is None:
                os.environ.pop("TARGET_COMMAND", None)
            else:
                os.environ["TARGET_COMMAND"] = old

    def test_each_stage_sends_one_dm(self):
        async def runner():
            with tempfile.TemporaryDirectory() as tmp:
                bot = self._make_bot(tmp)
                try:
                    sent = []

                    class _FakeUser:
                        async def send(self, embed=None, **kwargs):
                            sent.append(embed)

                    bot.get_user = lambda uid: _FakeUser()
                    bot.vguard.set("enabled", True)

                    for event in (
                        {"event": "detected", "account": "acc_1", "url": "https://owobot.com/captcha"},
                        {"event": "escalate", "account": "acc_1", "attempt": 7, "minutes_left": 7},
                        {"event": "solved", "account": "acc_1", "attempt": 2},
                        {"event": "failed", "account": "acc_1"},
                        {"event": "ban", "account": "acc_1", "text": "banned for 1H"},
                    ):
                        await bot.send_verify_dm(event)

                    self.assertEqual(len(sent), 5)
                    titles = [e.title for e in sent]
                    self.assertIn("⚠️ Real-Human Check Detected", titles[0])
                    self.assertIn("❗ Still Unsolved", titles[1])
                    self.assertIn("✅ Verified Automatically", titles[2])
                    self.assertIn("❌ Verification Failed", titles[3])
                    self.assertIn("⛔ OwO Ban Notice", titles[4])

                    # Warning counter surfaces in the DM.
                    await bot.send_verify_dm(
                        {"event": "detected", "account": "acc_1", "warning": 3, "warning_max": 5}
                    )
                    warn_embed = sent[-1]
                    self.assertTrue(
                        any("3/5" in field.value for field in warn_embed.fields)
                    )
                    # A verify link is always reachable from the DM.
                    self.assertTrue(sent[0].fields[3].value.startswith("[Open link]"))
                finally:
                    await bot.close()

        asyncio.run(runner())

    def test_disabled_guard_sends_nothing_but_test_works(self):
        async def runner():
            with tempfile.TemporaryDirectory() as tmp:
                bot = self._make_bot(tmp)
                try:
                    sent = []

                    class _FakeUser:
                        async def send(self, embed=None, **kwargs):
                            sent.append(embed)

                    bot.get_user = lambda uid: _FakeUser()
                    bot.vguard.set("enabled", False)
                    self.assertFalse(
                        await bot.send_verify_dm({"event": "detected", "account": "a"})
                    )
                    self.assertTrue(
                        await bot.send_verify_dm({"event": "detected", "account": "a"}, test=True)
                    )
                    self.assertEqual(len(sent), 1)
                    self.assertIn("Test", sent[0].title)
                finally:
                    await bot.close()

        asyncio.run(runner())

    def test_toggle_writes_shared_config(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            store = VerifyGuardStore(base)
            store.set("enabled", False)
            self.assertFalse(VerifyGuardConfig(base)["enabled"])
            self.assertGreater(store["max_attempts"], 0)
            self.assertEqual(store.dm_user_id, 1556361490456649798)


class VerifyGuardCogTests(unittest.TestCase):
    """The NeuraSelf-side cog: retry until solved, never stop the process."""

    def test_retries_until_solved_and_emits_events(self):
        import importlib.util

        spec = importlib.util.spec_from_file_location(
            "verify_guard_cog",
            ROOT / "blue-toolkit" / "cogs" / "verify_guard.py",
        )
        cog_module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cog_module)

        class _FakeSolver:
            def __init__(self):
                self.calls = 0

            async def auto_verify(self, tries=1, page_url=None):
                self.calls += 1
                self.last_page = page_url
                return self.calls >= 4

        class _FakeBot:
            username = "acc_1"

            class _User:
                id = 999

            user = _User()

            def __init__(self, base):
                self.base_dir = str(base)
                self.config = {"core": {"monitor_bot_id": "408785106942164992"}}
                self.web_solver = _FakeSolver()
                self.logs = []
                self.stopped = False

            def log(self, level, message):
                self.logs.append((level, message))

            async def stop(self):  # must never be called by the guard
                self.stopped = True

        async def runner():
            with tempfile.TemporaryDirectory() as tmp:
                base = Path(tmp)
                cfg = VerifyGuardConfig(base)
                cfg.set("retry_sec", 1)
                cfg.set("deadline_sec", 4)
                cfg.set("max_attempts", 10)

                bot = _FakeBot(base)
                cog = cog_module.VerifyGuard(bot)

                msg = _Message(content=LIVE_PROMPT, components=[_Component("https://owobot.com/verify?t=1")])
                msg.author = _Author()
                msg.created_at = None
                msg.channel = type("C", (), {"name": "bluearmy1"})()

                await cog.on_message(msg)
                for _ in range(40):
                    if cog._task is not None and cog._task.done():
                        break
                    await asyncio.sleep(0.2)

                events, _ = read_dm_events(base / "data" / "verify_events.jsonl", 0)
                kinds = [e["event"] for e in events]
                self.assertIn("detected", kinds)
                self.assertIn("escalate", kinds)
                self.assertIn("solved", kinds)
                self.assertEqual(bot.web_solver.last_page, "https://owobot.com/verify?t=1")
                self.assertGreaterEqual(bot.web_solver.calls, 4)
                self.assertFalse(bot.stopped)

                # Same challenge twice -> no duplicate work.
                calls_before = bot.web_solver.calls
                await cog.on_message(msg)
                self.assertEqual(bot.web_solver.calls, calls_before)

        asyncio.run(runner())

    def test_second_wording_triggers_guard(self):
        import importlib.util

        spec = importlib.util.spec_from_file_location(
            "verify_guard_cog3",
            ROOT / "blue-toolkit" / "cogs" / "verify_guard.py",
        )
        cog_module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cog_module)

        class _FakeSolver:
            calls = 0

            async def auto_verify(self, tries=2, page_url=None):
                _FakeSolver.calls += 1
                return True

        class _FakeBot:
            username = "acc_1"

            def __init__(self, base):
                self.base_dir = str(base)
                self.config = {"core": {"monitor_bot_id": "408785106942164992"}}
                self.web_solver = _FakeSolver()
                self.logs = []

            def log(self, level, message):
                self.logs.append((level, message))

        async def runner():
            with tempfile.TemporaryDirectory() as tmp:
                base = Path(tmp)
                cfg = VerifyGuardConfig(base)
                cfg.set("retry_sec", 1)

                bot = _FakeBot(base)
                cog = cog_module.VerifyGuard(bot)
                msg = _Message(
                    content="⚠️ | @Annoying ! Please complete your captcha to verify that you are human! (2/5)",
                    components=[_Component("https://owobot.com/verify?t=2")],
                )
                msg.author = _Author()
                msg.created_at = None
                msg.channel = type("C", (), {"name": "bluearmy4"})()

                await cog.on_message(msg)
                for _ in range(30):
                    if cog._task is not None and cog._task.done():
                        break
                    await asyncio.sleep(0.1)

                events, _ = read_dm_events(base / "data" / "verify_events.jsonl", 0)
                detected = [e for e in events if e["event"] == "detected"][0]
                self.assertEqual(detected["warning"], 2)
                self.assertEqual(detected["warning_max"], 5)
                self.assertEqual(_FakeSolver.calls, 1)
                self.assertIn("solved", [e["event"] for e in events])

        asyncio.run(runner())

    def test_deadline_stops_the_loop(self):
        import importlib.util

        spec = importlib.util.spec_from_file_location(
            "verify_guard_cog_dl",
            ROOT / "blue-toolkit" / "cogs" / "verify_guard.py",
        )
        cog_module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cog_module)

        class _NeverSolves:
            calls = 0

            async def auto_verify(self, tries=1, page_url=None):
                _NeverSolves.calls += 1
                self.last_tries = tries
                return False

        class _FakeBot:
            username = "acc_1"

            def __init__(self, base):
                self.base_dir = str(base)
                self.config = {"core": {"monitor_bot_id": "408785106942164992"}}
                self.web_solver = _NeverSolves()
                self.logs = []

            def log(self, level, message):
                self.logs.append((level, message))

        async def runner():
            with tempfile.TemporaryDirectory() as tmp:
                base = Path(tmp)
                cfg = VerifyGuardConfig(base)
                cfg.set("retry_sec", 1)
                cfg.set("deadline_sec", 2)  # smallest allowed window
                cfg.set("max_attempts", 40)

                bot = _FakeBot(base)
                cog = cog_module.VerifyGuard(bot)
                msg = _Message(content=LIVE_PROMPT, components=[_Component("https://owobot.com/verify?t=dl")])
                msg.author = _Author()
                msg.created_at = None
                msg.channel = type("C", (), {"name": "bluearmy4"})()

                await cog.on_message(msg)
                for _ in range(80):
                    if cog._task is not None and cog._task.done():
                        break
                    await asyncio.sleep(0.1)

                events, _ = read_dm_events(base / "data" / "verify_events.jsonl", 0)
                kinds = [e["event"] for e in events]
                self.assertIn("failed", kinds)
                self.assertIsNone(cog._active_prompt)  # reset for the next challenge
                # tries=1 per cycle keeps our 25s cadence in control.
                self.assertEqual(bot.web_solver.last_tries, 1)

        asyncio.run(runner())

    def test_new_challenge_restarts_the_loop(self):
        import importlib.util

        spec = importlib.util.spec_from_file_location(
            "verify_guard_cog_new",
            ROOT / "blue-toolkit" / "cogs" / "verify_guard.py",
        )
        cog_module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cog_module)

        class _Solver:
            def __init__(self):
                self.urls = []

            async def auto_verify(self, tries=1, page_url=None):
                self.urls.append(page_url)
                return "second" in (page_url or "")

        class _FakeBot:
            username = "acc_1"

            def __init__(self, base):
                self.base_dir = str(base)
                self.config = {"core": {"monitor_bot_id": "408785106942164992"}}
                self.web_solver = _Solver()
                self.logs = []

            def log(self, level, message):
                self.logs.append((level, message))

        async def runner():
            with tempfile.TemporaryDirectory() as tmp:
                base = Path(tmp)
                cfg = VerifyGuardConfig(base)
                cfg.set("retry_sec", 1)
                cfg.set("deadline_sec", 30)

                bot = _FakeBot(base)
                cog = cog_module.VerifyGuard(bot)

                def make(url):
                    msg = _Message(content=LIVE_PROMPT, components=[_Component(url)])
                    msg.author = _Author()
                    msg.created_at = None
                    msg.channel = type("C", (), {"name": "ch"})()
                    return msg

                await cog.on_message(make("https://owobot.com/verify?first"))
                await asyncio.sleep(0.3)  # first loop is now sleeping between attempts
                first_task = cog._task
                await cog.on_message(make("https://owobot.com/verify?second"))

                for _ in range(60):
                    if cog._task is not None and cog._task.done():
                        break
                    await asyncio.sleep(0.1)

                self.assertNotEqual(first_task, cog._task)
                self.assertTrue(cog._solved)
                self.assertIn("https://owobot.com/verify?second", bot.web_solver.urls)

                events, _ = read_dm_events(base / "data" / "verify_events.jsonl", 0)
                kinds = [e["event"] for e in events]
                self.assertEqual(kinds.count("detected"), 2)
                self.assertIn("solved", kinds)

        asyncio.run(runner())

    def test_hard_failure_alerts_early_with_reason(self):
        import importlib.util

        spec = importlib.util.spec_from_file_location(
            "verify_guard_cog_hard",
            ROOT / "blue-toolkit" / "cogs" / "verify_guard.py",
        )
        cog_module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cog_module)

        class _NoChallenge:
            calls = 0

            async def auto_verify(self, tries=1, page_url=None):
                _NoChallenge.calls += 1
                self.last_solve_error = "no_challenge"
                return False

        class _FakeBot:
            username = "acc_1"

            def __init__(self, base):
                self.base_dir = str(base)
                self.config = {"core": {"monitor_bot_id": "408785106942164992"}}
                self.web_solver = _NoChallenge()
                self.logs = []

            def log(self, level, message):
                self.logs.append((level, message))

        async def runner():
            with tempfile.TemporaryDirectory() as tmp:
                base = Path(tmp)
                cfg = VerifyGuardConfig(base)
                cfg.set("retry_sec", 1)
                cfg.set("deadline_sec", 540)  # long window; must NOT be used up

                bot = _FakeBot(base)
                cog = cog_module.VerifyGuard(bot)
                msg = _Message(content=LIVE_PROMPT, components=[_Component("https://owobot.com/captcha")])
                msg.author = _Author()
                msg.created_at = None
                msg.channel = type("C", (), {"name": "ch"})()

                started = __import__("time").monotonic()
                await cog.on_message(msg)
                for _ in range(80):
                    if cog._task is not None and cog._task.done():
                        break
                    await asyncio.sleep(0.1)
                elapsed = __import__("time").monotonic() - started

                events, _ = read_dm_events(base / "data" / "verify_events.jsonl", 0)
                kinds = [e["event"] for e in events]
                self.assertIn("error", kinds)
                self.assertIn("failed", kinds)
                reason = next(e for e in events if e["event"] == "error").get("reason")
                self.assertEqual(reason, "no_challenge")
                # Two quick attempts, not the full 9 minutes.
                self.assertLess(elapsed, 20)
                self.assertLessEqual(_NoChallenge.calls, 3)

        asyncio.run(runner())

    def test_ban_notice_emits_alert(self):
        import importlib.util

        spec = importlib.util.spec_from_file_location(
            "verify_guard_cog2",
            ROOT / "blue-toolkit" / "cogs" / "verify_guard.py",
        )
        cog_module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cog_module)

        class _FakeBot:
            username = "acc_1"

            def __init__(self, base):
                self.base_dir = str(base)
                self.config = {"core": {"monitor_bot_id": "408785106942164992"}}
                self.logs = []

            def log(self, level, message):
                self.logs.append((level, message))

        async def runner():
            with tempfile.TemporaryDirectory() as tmp:
                base = Path(tmp)
                bot = _FakeBot(base)
                cog = cog_module.VerifyGuard(bot)
                msg = _Message(content="You have been banned for 1H for macros or botting!")
                msg.author = _Author()
                msg.channel = type("C", (), {"name": "bluearmy1"})()
                await cog.on_message(msg)
                events, _ = read_dm_events(base / "data" / "verify_events.jsonl", 0)
                kinds = [e["event"] for e in events]
                self.assertEqual(kinds[0], "ban")
                self.assertIn("paused", kinds)
                from modules.verify_guard import PauseStore

                self.assertTrue(PauseStore(base).is_paused("acc_1"))

        asyncio.run(runner())


if __name__ == "__main__":
    unittest.main()


class StrikeTrackingTests(unittest.TestCase):
    def test_parse_strikes_counts_only_failures(self):
        from modules.verify_guard import parse_strikes

        text = "Captchas failed to solve within 10 minutes: ❌❌▫️"
        self.assertEqual(parse_strikes(text), 2)
        self.assertEqual(parse_strikes("Captchas failed to solve within 10 minutes: ❌❌❌"), 3)
        self.assertIsNone(parse_strikes("I have verified that you are human! Thank you! :3"))

    def test_strike_store_persists_and_takes_max(self):
        import tempfile
        from pathlib import Path

        from modules.verify_guard import StrikeStore

        tmp = tempfile.mkdtemp()
        store = StrikeStore(Path(tmp))
        self.assertEqual(store.record("acc", 1), 1)
        self.assertEqual(store.record("acc", 2), 2)
        self.assertEqual(store.record("acc", 0), 2)  # never decreases silently
        self.assertEqual(store.get("acc"), 2)
        again = StrikeStore(Path(tmp))
        self.assertEqual(again.get("acc"), 2)
        self.assertEqual(again.summary(), {"acc": 2})

    def test_config_has_selfheal_and_strike_defaults(self):
        from modules.verify_guard import VerifyGuardConfig

        self.assertTrue(VerifyGuardConfig.DEFAULTS["selfheal"])
        self.assertEqual(VerifyGuardConfig.DEFAULTS["strike_alert_at"], 2)
        self.assertEqual(VerifyGuardConfig.DEFAULTS["strike_ban_at"], 3)


class BanVictimParsingTests(unittest.TestCase):
    def test_live_ban_text_names_the_victim(self):
        from modules.verify_guard import parse_ban_victim

        live = (
            "**\u2620 | vivek001321**!  You have been banned for **1H** for macros or "
            "botting!\n**<:blank:427371936482328596> |** If you believe it was a mistake, "
            "please let us know in our server: https://discord.com/invite/owo"
        )
        self.assertTrue(is_ban_notice(live))
        self.assertEqual(parse_ban_victim(live), "vivek001321")

    def test_no_victim_when_text_has_no_name(self):
        from modules.verify_guard import parse_ban_victim

        self.assertEqual(parse_ban_victim("You have been banned for 1H!"), "")
        self.assertEqual(parse_ban_victim(""), "")


class _GuardBot:
    """Minimal bot stand-in for guard cog tests (name + logs + base dir)."""

    def __init__(self, base, username="acc_1"):
        self.base_dir = str(base)
        self.username = username
        self.config = {"core": {"monitor_bot_id": "408785106942164992"}}
        self.logs = []

    def log(self, level, message):
        self.logs.append((level, message))


def _load_cog():
    import importlib.util

    spec = importlib.util.spec_from_file_location(
        "verify_guard_cog_ban", ROOT / "blue-toolkit" / "cogs" / "verify_guard.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class BanDedupeTests(unittest.TestCase):
    """One OwO ban notice must produce exactly one alert (not 9)."""

    LIVE_BAN = (
        "**\u2620 | vivek001321**!  You have been banned for **1H** for macros or botting!"
    )

    def test_other_accounts_suppress_the_notice(self):
        import asyncio

        cog_module = _load_cog()

        async def runner():
            with tempfile.TemporaryDirectory() as tmp:
                base = Path(tmp)
                bot = _GuardBot(base, username="bluex_006")
                cog = cog_module.VerifyGuard(bot)
                msg = _Message(content=self.LIVE_BAN)
                msg.author = _Author()
                msg.id = 111
                msg.channel = type("C", (), {"name": "bluearmy1"})()
                await cog.on_message(msg)
                events, _ = read_dm_events(base / "data" / "verify_events.jsonl", 0)
                self.assertEqual(events, [])  # vivek001321 banned, not bluex_006

        asyncio.run(runner())

    def test_same_message_never_alerts_twice(self):
        import asyncio

        cog_module = _load_cog()

        async def runner():
            with tempfile.TemporaryDirectory() as tmp:
                base = Path(tmp)
                bot = _GuardBot(base, username="vivek001321")
                cog = cog_module.VerifyGuard(bot)
                for _ in range(3):
                    msg = _Message(content=self.LIVE_BAN)
                    msg.author = _Author()
                    msg.id = 222  # same Discord message seen by every client
                    msg.channel = type("C", (), {"name": "bluearmy1"})()
                    await cog.on_message(msg)
                events, _ = read_dm_events(base / "data" / "verify_events.jsonl", 0)
                bans = [e for e in events if e["event"] == "ban"]
                self.assertEqual(len(bans), 1)
                self.assertEqual(bans[0].get("victim"), "vivek001321")

        asyncio.run(runner())


class SeenStoreTests(unittest.TestCase):
    def test_mark_is_cross_process_and_ttl_aware(self):
        import tempfile

        from modules.verify_guard import SeenStore

        tmp = tempfile.mkdtemp()
        store = SeenStore(Path(tmp))
        self.assertTrue(store.mark("ban:1"))
        self.assertFalse(store.mark("ban:1"))
        # A second process (fresh instance) must see the same marker.
        again = SeenStore(Path(tmp))
        self.assertFalse(again.mark("ban:1"))
        # Expired markers are allowed again (TTL is honoured).
        import time as _time

        self.assertFalse(again.mark("ban:1", ttl=0.01))
        _time.sleep(1.1)  # mark() clamps tiny TTLs to 1s
        self.assertTrue(again.mark("ban:1", ttl=0.01))
        self.assertTrue(again.mark(""))


class WarningPauseTests(unittest.TestCase):
    def test_warning_5_of_5_pauses_the_account(self):
        import asyncio

        from modules.verify_guard import PauseStore

        cog_module = _load_cog()
        prompt = (
            "\u26a0\ufe0f | <@1551836632217550878> ! Please complete your captcha to verify "
            "that you are human! (5/5)"
        )

        async def runner():
            with tempfile.TemporaryDirectory() as tmp:
                base = Path(tmp)
                bot = _GuardBot(base, username="bluex_001")
                cog = cog_module.VerifyGuard(bot)
                msg = _Message(content=prompt, components=[_Component("https://owobot.com/captcha")])
                msg.author = _Author()
                msg.channel = type("C", (), {"name": "bluearmy1"})()
                await cog.on_message(msg)
                info = PauseStore(base).info("bluex_001")
                self.assertTrue(info["paused"])
                self.assertEqual(info["reason"], "warning_5of5")
                if cog._task is not None and not cog._task.done():
                    cog._task.cancel()
                    await asyncio.gather(cog._task, return_exceptions=True)

        asyncio.run(runner())

    def test_pause_store_expiry_and_resume(self):
        import tempfile

        from modules.verify_guard import PauseStore

        tmp = tempfile.mkdtemp()
        store = PauseStore(Path(tmp))
        self.assertFalse(store.is_paused("acc"))
        store.pause("acc", 3, "manual")
        self.assertGreaterEqual(store.remaining("acc"), 1)
        self.assertTrue(store.is_paused("acc"))
        # Persisted for the grind loop in another process.
        self.assertTrue(PauseStore(Path(tmp)).is_paused("acc"))
        self.assertTrue(store.resume("acc"))
        self.assertFalse(store.is_paused("acc"))
        # Already-expired entries are not pauses.
        store.pause("acc", 0.01, "manual", ts=0)
        self.assertFalse(store.is_paused("acc"))


class GuardPauseDefaultsTests(unittest.TestCase):
    def test_new_safety_defaults_exist(self):
        from modules.verify_guard import VerifyGuardConfig

        self.assertTrue(VerifyGuardConfig.DEFAULTS["pause_on_warning_max"])
        self.assertEqual(VerifyGuardConfig.DEFAULTS["warning_pause_sec"], 21600)
        self.assertTrue(VerifyGuardConfig.DEFAULTS["ban_dedupe"])
        self.assertEqual(VerifyGuardConfig.DEFAULTS["ban_dedupe_sec"], 86400)


class BanDurationTests(unittest.TestCase):
    def test_ban_duration_parsed(self):
        from modules.verify_guard import parse_ban_seconds

        self.assertEqual(
            parse_ban_seconds("**\u2620 | x**!  You have been banned for **1H** for macros"), 3600
        )
        self.assertEqual(parse_ban_seconds("You have been banned for **1D** for botting"), 86400)
        self.assertEqual(parse_ban_seconds("banned for 30 minutes"), 1800)
        self.assertEqual(parse_ban_seconds("you have been banned"), 0)

    def test_ban_pause_matches_the_ban_length(self):
        import asyncio

        from modules.verify_guard import PauseStore

        cog_module = _load_cog()

        async def runner():
            with tempfile.TemporaryDirectory() as tmp:
                base = Path(tmp)
                bot = _GuardBot(base, username="manishh0406")
                cog = cog_module.VerifyGuard(bot)
                msg = _Message(
                    content="**\u2620 | manishh0406**!  You have been banned for **1H** "
                    "for macros or botting!"
                )
                msg.author = _Author()
                msg.id = 999
                msg.channel = type("C", (), {"name": "bluearmy1"})()
                await cog.on_message(msg)
                info = PauseStore(base).info("manishh0406")
                self.assertTrue(info["paused"])
                # 1H ban + 5 min buffer -- not the 6 h warning default.
                self.assertLessEqual(info["remaining"], 3900 + 5)
                self.assertGreater(info["remaining"], 3500)

        asyncio.run(runner())
