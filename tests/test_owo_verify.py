"""Tests for OwO's new click-verify flow (no captcha service needed)."""

import asyncio
import json
import os
import shutil
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BT = ROOT / "blue-toolkit"
for path in (str(ROOT), str(BT)):
    if path not in sys.path:
        sys.path.insert(0, path)

from modules.owo_verify import (  # noqa: E402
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
