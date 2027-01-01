"""Regression: OwO ne verify kar diya, phir bhi extra token submit / naya paid solve.

Production log (31 Dec):
    Verified detected in DM ... Resuming...
    Creating YesCaptcha task ...            <- verify ke 1s baad naya paid solve
    Verification failed (HTTP 401)          <- already-verified challenge par submit
Fix: verify ke baad (grace window) naya paid solve skip; solve ke beech verify
ho jaye to token submit skip. Genuine naya challenge (grace ke baad) solve hota hai.
"""

import os
import sys
import time
import unittest

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)

from modules import web_solver  # noqa: E402


class VerifiedSinceTests(unittest.TestCase):
    def setUp(self):
        web_solver.WebSolver._verified_at.clear()

    def test_not_verified_returns_false(self):
        self.assertFalse(web_solver.WebSolver._verified_since("111", 0))

    def test_mark_then_since_returns_true(self):
        before = time.time()
        web_solver.WebSolver.mark_verification_done("111")
        self.assertTrue(web_solver.WebSolver._verified_since("111", before - 1))

    def test_verify_before_attempt_start_is_ignored(self):
        web_solver.WebSolver.mark_verification_done("111")
        later = time.time() + 5
        self.assertFalse(web_solver.WebSolver._verified_since("111", later))

    def test_grace_window_constant(self):
        self.assertGreaterEqual(web_solver.WebSolver.RECENT_VERIFY_GRACE_SEC, 10)


if __name__ == "__main__":
    unittest.main()
