# This file is part of blue-toolkit.
"""Regression tests: OAuth fallback crash + headless VPS browser open.

Real bugs (25 Dec production log):
    [WARN]  OAuth redirect returned HTTP 500 (continuing).
    [ERROR] Auto-verification crashed: name 'page_url' is not defined
    [ERROR] Yescaptcha auto-solve failed! (reason: keys_exhausted)   <- stale
aur VPS par har manual solve par "Opened URL using xdg-open" (display nahi hai).
"""

import inspect
import os
import sys
import unittest

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)

from modules import web_solver  # noqa: E402


class AttemptSolveSignatureTests(unittest.TestCase):
    def test_attempt_solve_accepts_page_url(self):
        params = inspect.signature(web_solver.WebSolver._attempt_solve).parameters
        self.assertIn("page_url", params)
        self.assertIsNone(params["page_url"].default)

    def test_auto_verify_accepts_page_url(self):
        params = inspect.signature(web_solver.WebSolver.auto_verify).parameters
        self.assertIn("page_url", params)


class HeadlessTests(unittest.TestCase):
    def setUp(self):
        self._saved = {k: os.environ.get(k) for k in ("DISPLAY", "WAYLAND_DISPLAY")}

    def tearDown(self):
        for key, value in self._saved.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value

    def test_headless_when_no_display(self):
        os.environ.pop("DISPLAY", None)
        os.environ.pop("WAYLAND_DISPLAY", None)
        if os.name == "nt" or sys.platform == "darwin":
            self.assertFalse(web_solver._headless_host())
        else:
            self.assertTrue(web_solver._headless_host())

    def test_not_headless_with_display(self):
        os.environ["DISPLAY"] = ":0"
        self.assertFalse(web_solver._headless_host())

    def test_headless_logs_link_instead_of_opening(self):
        os.environ.pop("DISPLAY", None)
        os.environ.pop("WAYLAND_DISPLAY", None)
        if os.name == "nt" or sys.platform == "darwin":
            self.skipTest("headless check sirf linux par")

        class _Bot:
            is_mobile = False
            username = "tester"

            def __init__(self):
                self.lines = []

            def log(self, kind, msg):
                self.lines.append((kind, msg))

        bot = _Bot()
        web_solver._open_url("https://owobot.com/captcha/abc", bot)
        joined = " ".join(msg for _, msg in bot.lines)
        self.assertIn("https://owobot.com/captcha/abc", joined)
        self.assertTrue(any("headless" in msg.lower() for _, msg in bot.lines))
        self.assertFalse(any("xdg-open" in msg for _, msg in bot.lines))


if __name__ == "__main__":
    unittest.main()
