# This file is part of blue-toolkit.
"""Regression tests: captcha solve wiring (page_url) + captchaly token parsing.

Do real bugs ka guard:
  1) ``cogs/security.py`` teeno jagah ``auto_verify()`` bina ``page_url`` call
     karta tha, isliye solver root ``https://owobot.com/captcha`` kholta tha
     (asli link ``/captcha/<id>`` hota hai) aur OwO token reject kar deta tha.
  2) ``CaptchalyService._extract_token`` ``@staticmethod`` tha par
     ``self.last_error`` use karta tha -> non-dict response par NameError.
"""

import ast
import os
import sys
import unittest

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)

from modules.services.captchaly import CaptchalyService  # noqa: E402

SECURITY = os.path.join(BASE_DIR, "cogs", "security.py")


class SecurityAutoVerifyWiringTests(unittest.TestCase):
    """Har auto_verify() call asli captcha URL pass kare."""

    def setUp(self):
        with open(SECURITY, encoding="utf-8") as handle:
            self.tree = ast.parse(handle.read(), SECURITY)

    def _auto_verify_calls(self):
        for node in ast.walk(self.tree):
            if not isinstance(node, ast.Call):
                continue
            func = node.func
            if isinstance(func, ast.Attribute) and func.attr == "auto_verify":
                yield node

    def test_every_auto_verify_passes_page_url(self):
        calls = list(self._auto_verify_calls())
        self.assertGreaterEqual(len(calls), 3)
        for call in calls:
            keywords = {kw.arg for kw in call.keywords}
            self.assertIn(
                "page_url",
                keywords,
                msg=f"cogs/security.py:{call.lineno} auto_verify() bina page_url — "
                "solver root URL khol dega aur OwO token reject karega",
            )

    def test_page_url_is_the_captcha_url_variable(self):
        for call in self._auto_verify_calls():
            kw = next(kw for kw in call.keywords if kw.arg == "page_url")
            self.assertIsInstance(kw.value, ast.Name)
            self.assertEqual(kw.value.id, "captcha_url")


class CaptchalyExtractTokenTests(unittest.TestCase):
    class _Bot:
        def __init__(self):
            self.lines = []

        def log(self, kind, message):
            self.lines.append((kind, message))

    def setUp(self):
        self.bot = self._Bot()
        self.service = CaptchalyService(self.bot, "key", "sitekey")

    def test_extract_token_is_instance_method(self):
        self.assertNotIsInstance(
            vars(CaptchalyService)["_extract_token"], staticmethod
        )

    def test_non_dict_payload_does_not_crash(self):
        # Pehle yahan NameError('self') aata tha.
        self.assertIsNone(self.service._extract_token("<html>error</html>"))
        self.assertEqual(self.service.last_error, "no_token")

    def test_token_from_flat_field(self):
        token = "x" * 40
        self.assertEqual(self.service._extract_token({"token": token}), token)

    def test_token_from_nested_field(self):
        token = "y" * 40
        payload = {"solution": {"token": token}}
        self.assertEqual(self.service._extract_token(payload), token)

    def test_missing_token_returns_none(self):
        self.assertIsNone(self.service._extract_token({"error": "nope"}))


if __name__ == "__main__":
    unittest.main()
