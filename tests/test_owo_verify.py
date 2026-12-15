"""Tests for OwO's new click-verify flow (no captcha service needed)."""

import asyncio
import json
import os
import shutil
import sys
import tempfile
import time
import unittest
from unittest.mock import AsyncMock, patch
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BT = ROOT / "blue-toolkit"
for path in (str(ROOT), str(BT)):
    if path not in sys.path:
        sys.path.insert(0, path)

from modules.owo_verify import (
    AUTH_CHECK_URL,
    VERIFY_URL,  # noqa: E402
    OwOVerifier,
    acquire_solve_slot,
    jitter,
)

CHALLENGE = "2d50ddd7-62e5-43c2-9c01-64ee116949aa"
PAGE_HTML = f"""
<div class="card">
  <h1>I've been looking for you vivek001321#0!</h1>
  <p>Please click the button below to verify that you're a human.</p>
  <button>I have verified that you're a human!</button>
  <small>{CHALLENGE}</small>
</div>
"""


class _Resp:
    def __init__(self, status: int, body: str = ""):
        self.status = status
        self._body = body

    async def text(self):
        return self._body

    async def json(self, content_type=None):
        return json.loads(self._body or "{}")

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False


class _StubSession:
    """Minimal aiohttp session stand-in for unit tests."""

    def __init__(self, get_routes=None, post_routes=None):
        self.get_routes = get_routes or {}
        self.post_routes = post_routes or {}
        self.calls = []

    def get(self, url, headers=None, **_):
        self.calls.append(("GET", url))
        route = self.get_routes.get(url, (404, ""))
        return _Resp(*route)

    def post(self, url, json=None, headers=None, **_):
        self.calls.append(("POST", url, json))
        route = self.post_routes.get(url, (404, ""))
        return _Resp(*route)


class ParsingTests(unittest.TestCase):
    def test_extract_challenge_from_page(self):
        self.assertEqual(OwOVerifier.extract_challenge(PAGE_HTML), CHALLENGE)

    def test_extract_challenge_missing(self):
        self.assertIsNone(OwOVerifier.extract_challenge("<div>no id here</div>"))

    def test_hcaptcha_page_detection(self):
        self.assertTrue(OwOVerifier.looks_like_hcaptcha("<div class='h-captcha'></div>"))
        self.assertFalse(OwOVerifier.looks_like_hcaptcha(PAGE_HTML))

    def test_looks_verified(self):
        self.assertTrue(OwOVerifier._looks_verified(""))
        self.assertTrue(OwOVerifier._looks_verified('{"success":true}'))
        self.assertFalse(OwOVerifier._looks_verified('{"success":false}'))

    def test_jitter_is_bounded(self):
        for _ in range(20):
            self.assertLessEqual(jitter(4), 4.0)


class SlotTests(unittest.TestCase):
    def test_slots_are_limited_and_expire(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            self.assertTrue(acquire_solve_slot(base, max_concurrent=2))
            self.assertTrue(acquire_solve_slot(base, max_concurrent=2))
            self.assertFalse(acquire_solve_slot(base, max_concurrent=2))
            # stale slots are ignored -> free again
            self.assertTrue(acquire_solve_slot(base, max_concurrent=2, ttl=0.0001))


class ChallengeFetchTests(unittest.TestCase):
    def test_challenge_from_spa_api(self):
        session = _StubSession(
            get_routes={
                "https://owobot.com/captcha": (200, "<html>owo-site</html>"),
                "https://owobot.com/api/captcha": (200, json.dumps({"token": CHALLENGE})),
            }
        )

        async def run():
            return await OwOVerifier("token")._challenge(session)

        challenge, html, is_hcaptcha = asyncio.run(run())
        self.assertEqual(challenge, CHALLENGE)
        self.assertFalse(is_hcaptcha)
        self.assertIn("owo-site", html)

    def test_hcaptcha_page_is_flagged(self):
        session = _StubSession(
            get_routes={"https://owobot.com/captcha": (200, "<div class='h-captcha'></div>")}
        )

        async def run():
            return await OwOVerifier("token")._challenge(session)

        challenge, _, is_hcaptcha = asyncio.run(run())
        self.assertIsNone(challenge)
        self.assertTrue(is_hcaptcha)


class TokenAndStateTests(unittest.TestCase):
    def test_uid_decoded_from_discord_token(self):
        import base64 as b64

        uid = "1344685549176225912"
        seg = b64.b64encode(uid.encode()).decode().rstrip("=")
        token = f"{seg}.Gh1234.abcdefghijklmnopqrstuvwxyz012345"
        self.assertEqual(OwOVerifier.uid_from_token(token), uid)

    def test_uid_decode_garbage(self):
        self.assertEqual(OwOVerifier.uid_from_token("not-a-token"), "")

    def test_state_comes_from_api_auth(self):
        verifier = OwOVerifier("t")
        session = _StubSession(
            get_routes={
                "https://owobot.com/api/auth": (
                    200,
                    json.dumps({"username": "acc", "captcha": {"active": True, "uuid": CHALLENGE}}),
                )
            }
        )

        async def run():
            return await verifier.get_state(session)

        state = asyncio.run(run())
        self.assertEqual(state["captcha"]["uuid"], CHALLENGE)

    def test_headers_never_leak_discord_token(self):
        headers = OwOVerifier("secret-token")._headers()
        self.assertNotIn("Authorization", headers)


class ProviderPageTests(unittest.TestCase):
    # web_solver imports core.state (sqlite at ./data) -> isolate the CWD.
    def setUp(self):
        self._cwd = os.getcwd()
        self._workdir = tempfile.mkdtemp()
        os.makedirs(os.path.join(self._workdir, "data"), exist_ok=True)
        os.chdir(self._workdir)

    def tearDown(self):
        os.chdir(self._cwd)
        shutil.rmtree(self._workdir, ignore_errors=True)

    def test_solver_passes_captcha_page_to_captchaly(self):
        from modules.web_solver import WebSolver

        class _Bot:
            base_dir = "/tmp"
            token = "tok"
            username = "acc"
            user = type("U", (), {"id": 1})()

            def __init__(self):
                self.config = {"security": {"captcha_solver": {"service": "captchaly",
                                                              "captchaly_api_key": "k"}}}
                self.logs = []

            def log(self, level, msg):
                self.logs.append((level, msg))

        async def run():
            solver = WebSolver(_Bot())
            seen = {}

            class _Svc:
                api_key = "k"
                site_key = ""
                last_error = None

                async def solve_hcaptcha(self, retries=1, page_url=None):
                    seen["page"] = page_url
                    seen["sitekey"] = self.site_key
                    return "P1_token"

            solver._build_service = lambda name: setattr(solver, "service", _Svc())
            solver.service = _Svc()
            token = await solver._captchaly_token("site-key", "https://owobot.com/captcha")
            return token, seen

        token, seen = asyncio.run(run())
        self.assertEqual(token, "P1_token")
        self.assertEqual(seen["page"], "https://owobot.com/captcha")
        self.assertEqual(seen["sitekey"], "site-key")


class RealEndpointTests(unittest.TestCase):
    """Endpoints confirmed from OwO's live bundle."""

    def test_get_user_reads_captcha_state(self):
        verifier = OwOVerifier("MTM0ND token", user_id="123456789012345678")
        session = _StubSession(
            get_routes={
                "https://owobot.com/api/util/get-user/123456789012345678": (
                    200,
                    json.dumps({"user": {"id": "1", "captcha": {"active": True, "uuid": CHALLENGE}}}),
                )
            }
        )

        async def run():
            return await verifier.get_user(session)

        user = asyncio.run(run())
        self.assertEqual(user["captcha"]["uuid"], CHALLENGE)
        self.assertTrue(user["captcha"]["active"])

    def test_post_verify_uses_real_endpoint(self):
        session = _StubSession(
            post_routes={"https://owobot.com/api/captcha/verify": (200, '{"success":true}')}
        )

        async def run():
            return await OwOVerifier("t").post_verify(session, CHALLENGE)

        ok, reason = asyncio.run(run())
        self.assertTrue(ok)
        self.assertEqual(reason, "ok")
        posts = [c for c in session.calls if c[0] == "POST"]
        self.assertEqual(posts[0][1], "https://owobot.com/api/captcha/verify")
        self.assertEqual(posts[0][2], {"token": CHALLENGE})

    def test_post_verify_reports_unauthorized(self):
        session = _StubSession(
            post_routes={"https://owobot.com/api/captcha/verify": (401, '{"msg":"Unauthorized"}')}
        )

        async def run():
            return await OwOVerifier("t").post_verify(session, CHALLENGE)

        ok, reason = asyncio.run(run())
        self.assertFalse(ok)
        self.assertEqual(reason, "verify_unauthorized")


class SubmitTests(unittest.TestCase):
    def test_submit_tries_endpoints_until_success(self):
        session = _StubSession(
            post_routes={
                "https://owobot.com/api/captcha/verify": (200, '{"success":true}'),
            }
        )

        async def run():
            return await OwOVerifier("token")._submit(session, CHALLENGE)

        ok, reason = asyncio.run(run())
        self.assertTrue(ok)
        self.assertEqual(reason, "ok")
        posts = [c for c in session.calls if c[0] == "POST"]
        self.assertEqual(posts[0][1], "https://owobot.com/api/captcha/verify")

    def test_submit_reports_failure(self):
        session = _StubSession()  # everything 404

        async def run():
            return await OwOVerifier("token")._submit(session, CHALLENGE)

        ok, reason = asyncio.run(run())
        self.assertFalse(ok)
        self.assertEqual(reason, "verify_failed")


class LoginTests(unittest.TestCase):
    def test_login_fails_without_redirect(self):
        session = _StubSession(
            get_routes={"https://owobot.com": (200, "")},
            post_routes={},  # authorize 404
        )

        async def run():
            return await OwOVerifier("token")._login(session)

        ok, reason = asyncio.run(run())
        self.assertFalse(ok)
        self.assertTrue(reason.startswith("oauth_"))

    def test_login_succeeds_with_session(self):
        urls = [
            "https://discord.com/api/v9/oauth2/authorize?client_id=408785106942164992"
            "&response_type=code&redirect_uri=https://owobot.com/api/auth/discord/redirect"
            "&scope=identify guilds",
            "https://discord.com/api/v10/oauth2/authorize?client_id=408785106942164992"
            "&response_type=code&redirect_uri=https://owobot.com/api/auth/discord/redirect"
            "&scope=identify guilds",
        ]
        session = _StubSession(
            get_routes={
                "https://owobot.com": (200, ""),
                "https://owobot.com/api/auth/discord/redirect?code=abc": (200, "ok"),
                "https://owobot.com/api/auth": (200, '{"user":"vivek001321"}'),
            },
            post_routes={urls[0]: (200, json.dumps({"location": 
                          "https://owobot.com/api/auth/discord/redirect?code=abc"}))},
        )

        async def run():
            return await OwOVerifier("token")._login(session)

        ok, reason = asyncio.run(run())
        self.assertTrue(ok)
        self.assertEqual(reason, "ok")


class SolverIntegrationTests(unittest.TestCase):
    # web_solver imports core.state, which opens ``data/neura_history.db``
    # relative to the CWD -> run inside a throwaway working dir.
    def setUp(self):
        self._cwd = os.getcwd()
        self._workdir = tempfile.mkdtemp()
        os.makedirs(os.path.join(self._workdir, "data"), exist_ok=True)
        os.chdir(self._workdir)

    def tearDown(self):
        os.chdir(self._cwd)
        shutil.rmtree(self._workdir, ignore_errors=True)

    def test_web_solver_uses_click_verify_first(self):
        from modules.web_solver import WebSolver

        class _Bot:
            base_dir = "/tmp"
            token = "tok"
            username = "acc"
            user = type("U", (), {"id": 1})()

            def __init__(self):
                self.config = {"security": {"captcha_solver": {"service": "captchaly"}}}
                self.logs = []

            def log(self, level, msg):
                self.logs.append((level, msg))

        async def run():
            bot = _Bot()
            solver = WebSolver(bot)
            calls = []

            async def fake_click(wait_for_slot=True):
                calls.append("click")
                return {"ok": True, "reason": "ok"}

            solver.click_verify = fake_click
            ok = await solver.auto_verify(1, page_url="https://owobot.com/captcha")
            return ok, calls, solver.last_solve_error

        ok, calls, err = asyncio.run(run())
        self.assertTrue(ok)
        self.assertEqual(calls, ["click"])
        self.assertEqual(err, "ok")

    def test_hard_failure_stops_captcha_fallback(self):
        from modules.web_solver import WebSolver

        class _Bot:
            base_dir = "/tmp"
            token = "tok"
            username = "acc"
            user = type("U", (), {"id": 1})()

            def __init__(self):
                self.config = {"security": {"captcha_solver": {"service": "captchaly"}}}
                self.logs = []

            def log(self, level, msg):
                self.logs.append((level, msg))

        async def run():
            bot = _Bot()
            solver = WebSolver(bot)

            async def fake_click(wait_for_slot=True):
                return {"ok": False, "reason": "no_challenge", "steps": ["page 200 len 5829"]}

            solver.click_verify = fake_click
            ok = await solver.auto_verify(1, page_url="https://owobot.com/captcha")
            return ok, solver.last_solve_error

        ok, err = asyncio.run(run())
        self.assertFalse(ok)
        self.assertEqual(err, "no_challenge")


if __name__ == "__main__":
    unittest.main()


class _QueueSession(_StubSession):
    """Session whose ``/api/auth`` answers come from a queue (state changes)."""

    def __init__(self, auth_states, verify_status=200):
        super().__init__()
        self.auth_states = list(auth_states)
        self.verify_status = verify_status
        self.post_bodies = []

    def get(self, url, headers=None, **_):
        self.calls.append(("GET", url))
        if url == AUTH_CHECK_URL and self.auth_states:
            body = json.dumps(self.auth_states.pop(0))
            return _Resp(200, body)
        return _Resp(404, "")

    def post(self, url, json=None, headers=None, **_):
        self.calls.append(("POST", url, json))
        if url == VERIFY_URL:
            self.post_bodies.append(json)
            return _Resp(self.verify_status, '{"success":true}')
        return _Resp(404, "")


class _SessionFactory:
    """Async context manager that hands back a stubbed session."""

    def __init__(self, session):
        self.session = session

    async def __aenter__(self):
        return self.session

    async def __aexit__(self, *_exc):
        return False


class VerifyConfirmationTests(unittest.TestCase):
    """HTTP 200 is not proof — the challenge must actually disappear."""

    def _solve(self, session, uuid=CHALLENGE):
        verifier = OwOVerifier("token")

        async def run():
            with patch.object(
                OwOVerifier, "_login", new=AsyncMock(return_value=(True, "ok"))
            ), patch.object(OwOVerifier, "_seed_cookie", new=lambda *a, **k: None), patch(
                "aiohttp.ClientSession", new=lambda *a, **k: _SessionFactory(session)
            ):
                # These cases cover the paid hCaptcha flow specifically.
                return await verifier.solve(token_provider=_provider, click_first=False)

        async def _provider(sitekey, page_url):
            return "hcaptcha-token-value"

        return asyncio.run(run())

    def test_confirmed_when_challenge_disappears(self):
        session = _QueueSession(
            [
                {"captcha": {"active": True, "uuid": CHALLENGE}},   # before
                {"captcha": {"active": False}},                      # after
            ]
        )
        result = self._solve(session)
        self.assertTrue(result["ok"])
        self.assertTrue(result.get("confirmed"))

    def test_retries_with_uuid_when_still_active(self):
        session = _QueueSession(
            [
                {"captcha": {"active": True, "uuid": CHALLENGE}},    # before
                {"captcha": {"active": True, "uuid": CHALLENGE}},    # still pending
                {"captcha": {"active": False}},                      # uuid retry cleared it
            ]
        )
        result = self._solve(session)
        self.assertTrue(result["ok"])
        self.assertEqual(result.get("via"), "hcaptcha+uuid")
        bodies = [b for b in session.post_bodies if b]
        self.assertTrue(any("uuid" in b for b in bodies))

    def test_not_cleared_when_still_pending(self):
        session = _QueueSession(
            [
                {"captcha": {"active": True, "uuid": CHALLENGE}},
                {"captcha": {"active": True, "uuid": CHALLENGE}},
                {"captcha": {"active": True, "uuid": CHALLENGE}},
            ]
        )
        result = self._solve(session)
        self.assertFalse(result["ok"])
        self.assertEqual(result["reason"], "not_cleared")

    def test_new_challenge_id_counts_as_cleared(self):
        session = _QueueSession(
            [
                {"captcha": {"active": True, "uuid": CHALLENGE}},
                {"captcha": {"active": True, "uuid": "ffffffff-0000-0000-0000-000000000000"}},
            ]
        )
        result = self._solve(session)
        self.assertTrue(result["ok"])


class OAuthCooldownTests(unittest.TestCase):
    """Discord 429 on /oauth2/authorize must never become a retry storm."""

    def _verifier(self, tmp):
        return OwOVerifier(
            "token.part.hmac", "", logger=lambda *a: None, user_id="123",
            state_dir=tmp, oauth_cooldown_sec=240,
        )

    def test_first_429_sets_cooldown_and_escalates(self):
        tmp = tempfile.mkdtemp()
        try:
            v = self._verifier(tmp)
            self.assertEqual(v.oauth_cooldown_remaining(), 0)
            secs1 = v._extend_cooldown()
            self.assertEqual(secs1, 240)
            self.assertGreater(v.oauth_cooldown_remaining(), 200)
            path = Path(tmp) / "data" / "owo_oauth_cooldown.json"
            self.assertTrue(path.is_file())
            self.assertEqual(json.loads(path.read_text())["hits"], 1)
            secs2 = v._extend_cooldown()
            self.assertEqual(secs2, 480)  # escalated
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_login_short_circuits_while_cooldown_active(self):
        tmp = tempfile.mkdtemp()
        try:
            v = self._verifier(tmp)
            v._extend_cooldown()
            session = AsyncMock()
            ok, reason = asyncio.run(v._login(session))
            self.assertFalse(ok)
            self.assertEqual(reason, "oauth_cooldown")
            session.post.assert_not_called()
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_cookie_cache_roundtrip_and_forget(self):
        tmp = tempfile.mkdtemp()
        try:
            v = self._verifier(tmp)

            class _Jar:
                def __iter__(self_inner):
                    class _M:
                        key = "connect.sid"
                        value = "abc123"
                    yield _M()

            class _Sess:
                cookie_jar = _Jar()

            v._store_cookie(_Sess())
            path = Path(tmp) / "data" / "owo_cookies.json"
            self.assertTrue(path.is_file())
            self.assertEqual(v._load_cookie(), "connect.sid=abc123")
            v._forget_cookie()
            self.assertEqual(v._load_cookie(), "")
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_expired_cookie_is_ignored(self):
        tmp = tempfile.mkdtemp()
        try:
            v = self._verifier(tmp)
            path = Path(tmp) / "data" / "owo_cookies.json"
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps({"123": {"cookie": "connect.sid=old", "saved_at": time.time() - 99999}}))
            self.assertEqual(v._load_cookie(), "")
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


class ClickFirstTests(unittest.TestCase):
    """Free button-only path must run before any paid captcha service."""

    def _solve(self, session, provider=None, click_first=True):
        verifier = OwOVerifier("token")

        async def run():
            with patch.object(
                OwOVerifier, "_login", new=AsyncMock(return_value=(True, "ok"))
            ), patch.object(OwOVerifier, "_seed_cookie", new=lambda *a, **k: None), patch(
                "aiohttp.ClientSession", new=lambda *a, **k: _SessionFactory(session)
            ):
                return await verifier.solve(
                    token_provider=provider, click_first=click_first
                )

        return asyncio.run(run())

    def test_click_clears_without_any_captcha_token(self):
        session = _QueueSession(
            [
                {"captcha": {"active": True, "uuid": CHALLENGE}},
                {"captcha": {"active": False}},
            ]
        )
        provider = AsyncMock(return_value="should-not-be-used")
        result = self._solve(session, provider)
        self.assertTrue(result["ok"])
        self.assertEqual(result.get("via"), "click")
        provider.assert_not_called()
        self.assertEqual(session.post_bodies[0], {"token": CHALLENGE})

    def test_click_unauthorized_stops_immediately(self):
        session = _QueueSession(
            [{"captcha": {"active": True, "uuid": CHALLENGE}}], verify_status=401
        )
        result = self._solve(session, AsyncMock(return_value="tok"))
        self.assertFalse(result["ok"])
        self.assertEqual(result["reason"], "verify_unauthorized")
        self.assertEqual(len(session.post_bodies), 1)  # no payload fishing on 401

    def test_click_first_can_be_disabled(self):
        session = _QueueSession(
            [
                {"captcha": {"active": True, "uuid": CHALLENGE}},
                {"captcha": {"active": False}},
            ]
        )

        async def provider(sitekey, page_url):
            return "hcaptcha-token"

        result = self._solve(session, provider, click_first=False)
        self.assertTrue(result["ok"])
        self.assertEqual(result.get("via"), "hcaptcha")


class EnsureSessionTests(unittest.TestCase):
    def test_ensure_session_respects_fleet_cooldown(self):
        tmp = tempfile.mkdtemp()
        try:
            v = OwOVerifier("token", state_dir=tmp, user_id="42")
            v._extend_cooldown()
            result = asyncio.run(v.ensure_session())
            self.assertFalse(result["ok"])
            self.assertEqual(result["reason"], "oauth_cooldown")
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_retry_after_wins_over_base_cooldown(self):
        tmp = tempfile.mkdtemp()
        try:
            v = OwOVerifier("token", state_dir=tmp, user_id="42", oauth_cooldown_sec=240)
            self.assertEqual(v._extend_cooldown(900), 900)
            self.assertGreater(v.oauth_cooldown_remaining(), 800)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


class BackupHygieneTests(unittest.TestCase):
    def test_live_session_files_never_enter_backup(self):
        import backup_manager

        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            (base / "data").mkdir(parents=True)
            (base / "data" / "owo_cookies.json").write_text("{}")
            (base / "data" / "owo_oauth_cooldown.json").write_text("{}")
            (base / "data" / "verifyguard_pause.json").write_text("{}")
            (base / "data" / "verify_seen.json").write_text("{}")
            (base / "data" / "verify_events.jsonl").write_text("")
            (base / "data" / "keep_me.json").write_text("{}")
            names = [name for name, _ in backup_manager._collect_backup_files(base)]
            self.assertNotIn("data/owo_cookies.json", names)
            self.assertNotIn("data/owo_oauth_cooldown.json", names)
            self.assertNotIn("data/verifyguard_pause.json", names)
            self.assertNotIn("data/verify_seen.json", names)
            self.assertIn("data/keep_me.json", names)
