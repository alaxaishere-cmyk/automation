"""YesCaptcha: hCaptcha task me asli page URL jana chahiye (root nahi)."""

import unittest
import unittest.mock
from types import SimpleNamespace

import modules.services.yescaptcha as ys

CAPTCHA_PAGE = "https://owobot.com/captcha/abc-123"


class FakeResp:
    def __init__(self, data, status=200):
        self.data = data
        self.status = status

    async def json(self, *a, **k):
        return self.data

    async def text(self):
        return ""

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False


class FakeSession:
    payloads = []
    create_response = None

    def __init__(self, *a, **k):
        pass

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    def post(self, url, json=None, timeout=None):
        FakeSession.payloads.append((url, json))
        if url.endswith("createTask"):
            return FakeResp(FakeSession.create_response or {"errorId": 0, "taskId": "t1"})
        if url.endswith("getTaskResult"):
            return FakeResp(
                {"errorId": 0, "status": "ready", "solution": {"gRecaptchaResponse": "TOKEN-1"}}
            )
        return FakeResp({"errorId": 0})


def bot_stub():
    return SimpleNamespace(log=lambda *a, **k: None)


class TestYesCaptchaPageUrl(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        FakeSession.payloads = []
        FakeSession.create_response = None
        self.patch = unittest.mock.patch.object(ys.aiohttp, "ClientSession", FakeSession)
        self.patch.start()
        self.addCleanup(self.patch.stop)

    async def test_explicit_page_url_is_sent(self):
        service = ys.YesCaptchaService(bot_stub(), "key123", "sitekey")
        token = await service.solve_hcaptcha(1, page_url=CAPTCHA_PAGE)
        self.assertEqual(token, "TOKEN-1")
        create = [p for p in FakeSession.payloads if p[0].endswith("createTask")][0]
        self.assertEqual(create[1]["task"]["websiteURL"], CAPTCHA_PAGE)
        self.assertEqual(create[1]["task"]["websiteKey"], "sitekey")

    async def test_default_page_is_captcha_page_not_root(self):
        service = ys.YesCaptchaService(bot_stub(), "key123", "sitekey")
        await service.solve_hcaptcha(1)
        create = [p for p in FakeSession.payloads if p[0].endswith("createTask")][0]
        self.assertEqual(create[1]["task"]["websiteURL"], ys.YesCaptchaService.DEFAULT_PAGE)
        self.assertNotEqual(create[1]["task"]["websiteURL"], "https://owobot.com")

    async def test_page_url_attribute_is_used(self):
        service = ys.YesCaptchaService(bot_stub(), "key123", "sitekey")
        service.page_url = CAPTCHA_PAGE
        await service.solve_hcaptcha(1)
        create = [p for p in FakeSession.payloads if p[0].endswith("createTask")][0]
        self.assertEqual(create[1]["task"]["websiteURL"], CAPTCHA_PAGE)

    async def test_balance_error_is_mapped_for_gate(self):
        FakeSession.create_response = {
            "errorId": 1,
            "errorCode": "ERROR_ZERO_BALANCE",
            "errorDescription": "ERROR_ZERO_BALANCE: insufficient balance",
        }
        service = ys.YesCaptchaService(bot_stub(), "key123", "sitekey")
        token = await service.solve_hcaptcha(1, page_url=CAPTCHA_PAGE)
        self.assertIsNone(token)
        self.assertEqual(service.last_error, "insufficient")
