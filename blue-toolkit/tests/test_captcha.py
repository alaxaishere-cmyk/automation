# This file is part of blue-toolkit.
# blue-toolkit is a fork of NeuraSelf-UwU by Routo.
# Copyright (c) 2025-Present Routo (NeuraSelf-UwU)
# Copyright (c) 2025-Present blue (blue-toolkit)
#
# blue-toolkit is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.
#
# You should have received a copy of the GNU General Public License
# along with blue-toolkit. If not, see <https://www.gnu.org/licenses/>.

"""Unit tests for the blue-toolkit captcha stack.

Run from the blue-toolkit folder:
    python -m unittest discover -s tests -v
"""

import base64
import io
import os
import random
import re
import sys
import unittest

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)

try:
    import numpy as np
    from PIL import Image
    HAVE_IMAGE_DEPS = True
except ImportError:  # pragma: no cover
    HAVE_IMAGE_DEPS = False

try:
    from modules.nhuntbotsolver import NeuraSolver
except Exception:  # pragma: no cover
    NeuraSolver = None


class DummyBot:
    base_dir = BASE_DIR

    def __init__(self):
        self.messages = []

    def log(self, level, message):
        self.messages.append((level, message))


def build_captcha(letters, background=(33, 33, 33)):
    """Compose a captcha out of the official glyph masks (what OwO sends)."""
    glyphs = {
        char: Image.open(io.BytesIO(base64.b64decode(mask))).convert("RGBA")
        for char, mask in NeuraSolver.MASKS.items()
    }
    images = [glyphs[c] for c in letters]
    width = sum(img.width for img in images) + 8 * len(images)
    height = max(img.height for img in images) + 8
    canvas = Image.new("RGBA", (width, height), background + (255,))
    x = 4
    for img in images:
        canvas.alpha_composite(img, (x, (height - img.height) // 2))
        x += img.width + 8
    return canvas.convert("RGB")


@unittest.skipUnless(HAVE_IMAGE_DEPS and NeuraSolver is not None, "numpy/pillow required")
class TestTemplateSolver(unittest.TestCase):
    def test_exact_match_100_percent(self):
        solver = NeuraSolver()
        random.seed(1234)
        hits = 0
        total = 15
        for _ in range(total):
            letters = "".join(random.choice("abcdefghijklmnopqrstuvwxyz") for _ in range(5))
            answer = solver.solve_sync(build_captcha(letters), letter_count=5)
            hits += 1 if answer == letters else 0
        self.assertEqual(hits, total, f"template engine solved {hits}/{total}")

    def test_fuzzy_match_survives_rescale(self):
        solver = NeuraSolver()
        letters = "kemub"
        image = build_captcha(letters)
        scaled = image.resize((image.width * 2, image.height * 2), Image.BILINEAR)
        answer = solver.solve_sync(scaled, fuzzy=True, letter_count=5)
        self.assertEqual(len(answer), 5)
        self.assertGreaterEqual(sum(a == b for a, b in zip(answer, letters)), 3)


@unittest.skipUnless(HAVE_IMAGE_DEPS, "numpy/pillow required")
class TestCascadeSolver(unittest.TestCase):
    def setUp(self):
        from modules.captcha_solver import CaptchaSolver
        self.solver = CaptchaSolver(DummyBot())

    def test_cascade_returns_candidates(self):
        random.seed(99)
        letters = "".join(random.choice("abcdefghijklmnopqrstuvwxyz") for _ in range(5))
        candidates = self.solver.solve_pil_candidates(build_captcha(letters), 5)
        self.assertTrue(candidates)
        self.assertEqual(candidates[0][0], letters)

    def test_fast_path_matches_full_cascade(self):
        """FAST_PATH must never change the winning answer, only the time."""
        from modules.captcha_solver import CaptchaSolver

        random.seed(4242)
        images = []
        for _ in range(4):
            letters = "".join(
                random.choice("abcdefghijklmnopqrstuvwxyz") for _ in range(5)
            )
            images.append((letters, build_captcha(letters)))
        try:
            CaptchaSolver.FAST_PATH = True
            fast = [self.solver.solve_pil_candidates(img, 5) for _, img in images]
            CaptchaSolver.FAST_PATH = False
            full = [self.solver.solve_pil_candidates(img, 5) for _, img in images]
        finally:
            CaptchaSolver.FAST_PATH = True
        for (letters, _), fast_res, full_res in zip(images, fast, full):
            self.assertTrue(fast_res)
            self.assertEqual(fast_res[0][0], letters)
            self.assertEqual(fast_res[0][0], full_res[0][0])

    def test_letter_count_is_clamped(self):
        candidates = self.solver.solve_pil_candidates(build_captcha("abcde"), 999)
        self.assertTrue(candidates)

    def test_decode_six_column_output(self):
        # x1, y1, x2, y2, conf, cls  (what models/best.onnx actually returns)
        dets = np.array([[[
            10, 10, 30, 30, 0.91, 0,
        ], [
            60, 10, 80, 30, 0.88, 1,
        ], [
            5, 5, 9, 9, 0.05, 2,
        ]]], dtype=np.float32)
        boxes = self.solver._decode_output(dets, 0.25)
        self.assertEqual(len(boxes), 2)
        self.assertEqual([b["cls"] for b in boxes], [0, 1])

    def test_decode_raw_yolo_transposed_output(self):
        # [1, 4 + classes, N] raw format: cx, cy, w, h, then class scores
        raw = np.zeros((1, 6, 2), dtype=np.float32)
        raw[0, :4, 0] = [50, 50, 20, 20]
        raw[0, 4, 0] = 0.9
        raw[0, :4, 1] = [90, 50, 20, 20]
        raw[0, 5, 1] = 0.8
        boxes = self.solver._decode_output(raw, 0.25)
        self.assertEqual(len(boxes), 2)
        self.assertEqual(boxes[0]["cls"], 0)
        self.assertEqual(boxes[1]["cls"], 1)

    def test_iou_dedupe_keeps_repeated_letters(self):
        boxes = [
            {"x1": 0, "y1": 0, "x2": 20, "y2": 20, "conf": 0.9, "cls": 0},
            {"x1": 1, "y1": 1, "x2": 21, "y2": 21, "conf": 0.8, "cls": 0},  # dupe
            {"x1": 30, "y1": 0, "x2": 50, "y2": 20, "conf": 0.7, "cls": 0},  # same letter, elsewhere
        ]
        kept = self.solver._dedupe(boxes)
        self.assertEqual(len(kept), 2)

    def test_self_test_report(self):
        report = self.solver.self_test()
        self.assertIn("template", report["engines"])
        self.assertTrue(report["model_found"])


class TestWebSolverConfig(unittest.TestCase):
    def test_sitekey_patterns(self):
        patterns = (
            r'data-sitekey=["\']([0-9a-fA-F-]{30,40})["\']',
            r'sitekey["\']?\s*[:=]\s*["\']([0-9a-fA-F-]{30,40})["\']',
        )
        html = '<div class="h-captcha" data-sitekey="a6a1d5ce-612d-472d-8e37-7601408fbc09"></div>'
        found = None
        for pattern in patterns:
            match = re.search(pattern, html)
            if match:
                found = match.group(1)
                break
        self.assertEqual(found, "a6a1d5ce-612d-472d-8e37-7601408fbc09")

    def test_sitekey_patterns_js_variant(self):
        html = "hcaptcha.render('x', {'sitekey': 'bb12a5de-612d-472d-8e37-7601408fbc99'});"
        match = re.search(r'sitekey["\']?\s*[:=]\s*["\']([0-9a-fA-F-]{30,40})["\']', html)
        self.assertIsNotNone(match)
        self.assertEqual(match.group(1), "bb12a5de-612d-472d-8e37-7601408fbc99")


class TestCaptchalyTokenExtraction(unittest.TestCase):
    def test_extract_token_variants(self):
        try:
            from modules.services.captchaly import CaptchalyService
        except Exception as exc:  # pragma: no cover
            self.skipTest(f"aiohttp missing: {exc}")
        long_token = "P1_" + "a" * 60
        svc = CaptchalyService(None, "key", "sitekey")  # _extract_token instance method hai
        self.assertEqual(svc._extract_token({"token": long_token}), long_token)
        self.assertEqual(svc._extract_token({"solution": long_token}), long_token)
        self.assertEqual(
            svc._extract_token({"data": 1, "gRecaptchaResponse": long_token}), long_token
        )
        self.assertIsNone(svc._extract_token({"error": "no funds"}))
        self.assertIsNone(svc._extract_token("nope"))


if __name__ == "__main__":
    unittest.main()
