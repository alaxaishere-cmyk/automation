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


"""
Author: blue (fork of Routo's NeuraSelf-UwU)
blue-toolkit - https://github.com/alaxaishere-cmyk/blue-toolkit

Letterword captcha solver (OwO "N letterword" image captcha).

blue-toolkit solves these captchas with a *cascade* of independent engines and
then votes on the result, so a single weak engine can never silently fail:

  1. TEMPLATE engine  - exact / fuzzy pixel template match against the official
                        glyph masks (100% deterministic, works even when
                        onnxruntime or the model file is missing).
  2. ONNX engine      - local YOLO letter detector ("models/best.onnx") with
                        proper IoU de-duplication, multi threshold + multi
                        scale passes and confidence voting.
  3. CONSENSUS        - all candidate answers are scored, and the best agreed
                        answer (length == requested letter count) wins.

Public API is unchanged (`CaptchaSolver.solve_image(url, letter_count)`), so
existing cogs keep working.
"""


import io
import os
import asyncio
import logging

try:
    import numpy as np
except ImportError:  # pragma: no cover - numpy is installed by the installer
    np = None

try:
    from PIL import Image, ImageOps
except ImportError:  # pragma: no cover
    Image = None
    ImageOps = None

try:
    import aiohttp
except ImportError:  # pragma: no cover
    aiohttp = None

try:
    import onnxruntime
except ImportError:
    onnxruntime = None

from modules.nhuntbotsolver import NeuraSolver

_log = logging.getLogger(__name__)

DOWNLOAD_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36"
    )
}


class CaptchaSolver:
    """Multi engine 'letterword' captcha solver."""

    LETTERS = "abcdefghijklmnopqrstuvwxyz"
    # thresholds used as independent passes (highest first = most strict)
    CONF_PASSES = (0.35, 0.20, 0.10)
    SCALE_PASSES = (1.0, 1.25)

    # ── speed knobs ──────────────────────────────────────────────────────
    # FAST_PATH=1 : template match / confident single ONNX pass answer is
    # returned immediately instead of running the whole pass matrix
    # (~0.8s → ~0.05-0.15s). Set CAPTCHA_FAST_PATH=0 to force the slow but
    # exhaustive cascade.
    FAST_PATH = os.getenv("CAPTCHA_FAST_PATH", "1").strip().lower() not in (
        "0",
        "false",
        "no",
        "off",
    )
    # Minimum ONNX score (avg box confidence × 1.25) accepted on the fast pass.
    FAST_SCORE = 1.1
    # Template exact match scores 3.0+ and is deterministic → always trusted.
    TEMPLATE_TRUST_SCORE = 2.9
    ORT_THREADS = max(1, min((os.cpu_count() or 2), 4))

    def __init__(self, bot):
        self.bot = bot
        self.base_dir = getattr(bot, "base_dir", os.getcwd())
        self.model_path = os.path.join(self.base_dir, "models", "best.onnx")
        self.img_size = 384
        self.conf_threshold = 0.25
        self.onnx_session = None
        self._template_solver = None
        self._onnx_disabled = False
        self._template_disabled = False

        if np is None or Image is None:
            self._onnx_disabled = True
            self._template_disabled = True
            self._log("ERROR", "numpy/Pillow missing - install them (pip install numpy pillow).")
        else:
            self._init_templates()
            if onnxruntime is None:
                self._onnx_disabled = True
                self._log("WARN", "onnxruntime not installed - AI engine disabled, template engine active.")
            else:
                self._load_model()

    # ------------------------------------------------------------------ utils
    def _log(self, level, message):
        try:
            self.bot.log(level, message)
        except Exception:
            _log.info("[%s] %s", level, message)

    def _init_templates(self):
        try:
            self._template_solver = NeuraSolver()
            self._log("SYS", "Template engine ready (exact + fuzzy glyph matching).")
        except Exception as exc:
            self._template_disabled = True
            self._template_solver = None
            self._log("WARN", f"Template engine unavailable: {exc}")

    def _load_model(self):
        if not os.path.exists(self.model_path):
            self._onnx_disabled = True
            self._log("ERROR", f"AI model not found at {self.model_path} - template engine only.")
            return
        try:
            options = onnxruntime.SessionOptions()
            options.graph_optimization_level = (
                onnxruntime.GraphOptimizationLevel.ORT_ENABLE_ALL
            )
            options.execution_mode = onnxruntime.ExecutionMode.ORT_SEQUENTIAL
            options.intra_op_num_threads = self.ORT_THREADS
            options.inter_op_num_threads = 1
            self.onnx_session = onnxruntime.InferenceSession(
                self.model_path,
                sess_options=options,
                providers=["CPUExecutionProvider"],
            )
            self._warmup()
            self._log(
                "SYS",
                "AI Captcha Solver initialized "
                f"({self.ORT_THREADS} threads, fast path "
                f"{'on' if self.FAST_PATH else 'off'}).",
            )
        except Exception as exc:
            self._onnx_disabled = True
            self._log("ERROR", f"Failed to load AI model: {exc} - template engine only.")

    def _warmup(self) -> None:
        """Prime the ORT graph so the first real captcha is not slow."""
        if np is None or self.onnx_session is None:
            return
        try:
            dummy = np.zeros((1, 3, self.img_size, self.img_size), dtype=np.float32)
            name = self.onnx_session.get_inputs()[0].name
            self.onnx_session.run(None, {name: dummy})
        except Exception:
            pass

    @property
    def engines(self):
        active = []
        if not self._template_disabled and self._template_solver is not None:
            active.append("template")
        if not self._onnx_disabled and self.onnx_session is not None:
            active.append("onnx")
        return active

    # --------------------------------------------------------------- download
    def _http_session(self):
        """Reuse one keep-alive session (saves a TLS handshake per captcha)."""
        if aiohttp is None:
            return None
        session = getattr(self, "_shared_session", None)
        if session is not None and not session.closed:
            return session
        try:
            self._shared_session = aiohttp.ClientSession(
                headers=DOWNLOAD_HEADERS,
                timeout=aiohttp.ClientTimeout(total=20),
                connector=aiohttp.TCPConnector(limit=8, ttl_dns_cache=300),
            )
        except Exception:
            self._shared_session = None
        return self._shared_session

    async def _download(self, url, tries=3):
        if aiohttp is None:
            return None
        last_error = None
        for attempt in range(1, tries + 1):
            try:
                session = self._http_session()
                if session is None:
                    return None
                async with session.get(url) as resp:
                    if resp.status == 200:
                        data = await resp.read()
                        if data:
                            return data
                    else:
                        last_error = f"HTTP {resp.status}"
            except Exception as exc:  # network hiccup -> retry
                last_error = str(exc)
            if attempt < tries:
                await asyncio.sleep(1.5 * attempt)
        self._log("ERROR", f"Failed to download captcha image: {last_error}")
        return None

    # ------------------------------------------------------------- templates
    def _template_answer(self, image, letter_count):
        """Exact match first, fuzzy match as a fallback."""
        if self._template_solver is None:
            return None, 0.0
        try:
            exact = self._template_solver.solve_sync(image)
        except Exception as exc:
            self._log("WARN", f"Template exact match failed: {exc}")
            exact = ""

        if exact and (letter_count <= 0 or len(exact) == letter_count):
            return exact, 3.0 + 0.02 * len(exact)
        if exact:
            return exact, 1.4

        try:
            fuzzy = self._template_solver.solve_sync(image, fuzzy=True)
        except Exception as exc:
            self._log("WARN", f"Template fuzzy match failed: {exc}")
            fuzzy = ""
        if fuzzy and (letter_count <= 0 or len(fuzzy) == letter_count):
            return fuzzy, 2.0
        if fuzzy:
            return fuzzy, 1.0
        return None, 0.0

    # ------------------------------------------------------------------ onnx
    @staticmethod
    def _iou(box_a, box_b):
        ax1, ay1, ax2, ay2 = box_a
        bx1, by1, bx2, by2 = box_b
        inter_x1, inter_y1 = max(ax1, bx1), max(ay1, by1)
        inter_x2, inter_y2 = min(ax2, bx2), min(ay2, by2)
        inter_w, inter_h = max(0.0, inter_x2 - inter_x1), max(0.0, inter_y2 - inter_y1)
        inter = inter_w * inter_h
        if inter <= 0:
            return 0.0
        area_a = max(0.0, ax2 - ax1) * max(0.0, ay2 - ay1)
        area_b = max(0.0, bx2 - bx1) * max(0.0, by2 - by1)
        union = area_a + area_b - inter
        return inter / union if union > 0 else 0.0

    def _letterbox(self, image, new_size=384, color=(114, 114, 114)):
        """Resize keeping aspect ratio and pad to a square (no distortion)."""
        img = image.convert("RGB")
        w, h = img.size
        scale = min(new_size / w, new_size / h)
        nw, nh = max(1, int(w * scale)), max(1, int(h * scale))
        resized = img.resize((nw, nh), Image.BILINEAR)
        canvas = Image.new("RGB", (new_size, new_size), color)
        canvas.paste(resized, ((new_size - nw) // 2, (new_size - nh) // 2))
        return canvas

    def _decode_output(self, dets, conf_threshold):
        """Decode both `[N, 6]` (already NMS'd x1,y1,x2,y2,conf,cls) and raw
        YOLO `[4+nc, N]` / `[N, 4+nc]` tensors into a list of boxes."""
        boxes = []
        if dets is None or len(dets) == 0:
            return boxes
        arr = np.asarray(dets, dtype=np.float32)
        if arr.ndim == 3:
            arr = arr[0]
        if not arr.size:
            return boxes

        if arr.shape[1] == 6:  # x1, y1, x2, y2, conf, cls
            for row in arr:
                x1, y1, x2, y2, conf, cls_id = [float(v) for v in row[:6]]
                if conf < conf_threshold:
                    continue
                boxes.append({
                    "x1": min(x1, x2), "y1": min(y1, y2),
                    "x2": max(x1, x2), "y2": max(y1, y2),
                    "conf": conf, "cls": int(cls_id),
                })
        else:  # raw yolo: cx, cy, w, h, cls_scores...
            candidates = []
            for raw in (arr, arr.T):
                if raw.shape[1] < 6:
                    continue
                decoded = []
                for row in raw:
                    cx, cy, w, h = [float(v) for v in row[:4]]
                    scores = row[4:]
                    cls_id = int(np.argmax(scores))
                    conf = float(scores[cls_id])
                    if conf < conf_threshold:
                        continue
                    decoded.append({
                        "x1": cx - w / 2, "y1": cy - h / 2,
                        "x2": cx + w / 2, "y2": cy + h / 2,
                        "conf": conf, "cls": cls_id,
                    })
                candidates.append(decoded)
            if candidates:
                boxes = max(candidates, key=len)
        return boxes

    @staticmethod
    def _dedupe(boxes, iou_threshold=0.45):
        """IoU non-max suppression - keeps repeated letters, drops duplicates."""
        kept = []
        for box in sorted(boxes, key=lambda b: b["conf"], reverse=True):
            if all(
                CaptchaSolver._iou(
                    (box["x1"], box["y1"], box["x2"], box["y2"]),
                    (k["x1"], k["y1"], k["x2"], k["y2"]),
                ) < iou_threshold
                for k in kept
            ):
                kept.append(box)
        return kept

    def _onnx_pass(self, image, letter_count, conf_threshold, scale=1.0):
        canvas = self._letterbox(image, self.img_size)
        if scale != 1.0:
            size = int(self.img_size * scale)
            canvas = canvas.resize((size, size), Image.BILINEAR)

        arr = np.asarray(canvas).astype(np.float32) / 255.0
        arr = np.transpose(arr, (2, 0, 1))[None, ...]
        input_name = self.onnx_session.get_inputs()[0].name
        outputs = self.onnx_session.run(None, {input_name: arr})[0]

        boxes = self._dedupe(self._decode_output(outputs, conf_threshold))
        if not boxes:
            return None, 0.0

        if len(boxes) > letter_count:
            boxes = sorted(boxes, key=lambda b: b["conf"], reverse=True)[:letter_count]
        boxes.sort(key=lambda b: (b["x1"] + b["x2"]) / 2)

        chars = []
        for box in boxes:
            cls_id = box["cls"]
            chars.append(self.LETTERS[cls_id] if 0 <= cls_id < len(self.LETTERS) else "?")
        answer = "".join(chars)
        if not answer or "?" in answer:
            return None, 0.0
        confidence = sum(b["conf"] for b in boxes) / len(boxes)
        score = confidence * (1.0 + (0.25 if len(boxes) == letter_count else 0.0))
        return answer, score

    # -------------------------------------------------------------- consensus
    async def solve_image_candidates(self, url, letter_count=5):
        """Return a scored list of candidate answers (best first)."""
        data = await self._download(url)
        if not data:
            return []
        return self.solve_bytes_candidates(data, letter_count)

    def solve_bytes_candidates(self, data, letter_count=5):
        if np is None or Image is None:
            return []
        try:
            image = Image.open(io.BytesIO(data)).convert("RGB")
        except Exception as exc:
            self._log("ERROR", f"Captcha image decode failed: {exc}")
            return []
        return self.solve_pil_candidates(image, letter_count)

    def solve_pil_candidates(self, image, letter_count=5):
        try:
            letter_count = int(letter_count or 5)
        except (TypeError, ValueError):
            letter_count = 5
        letter_count = max(1, min(letter_count, 12))

        scores = {}

        def add(answer, score, source):
            if not answer:
                return
            answer = answer.strip().lower()
            if not answer:
                return
            current = scores.get(answer)
            if current is None or score > current[0]:
                scores[answer] = (score, source)

        # 1) template engine (deterministic pixel match)
        answer, score = self._template_answer(image, letter_count)
        add(answer, score, "template")

        length_ok = lambda text: letter_count <= 0 or len(text) == letter_count  # noqa: E731
        confident = False

        # FAST PATH A — exact glyph match: deterministic, nothing beats it.
        if (
            self.FAST_PATH
            and answer
            and score >= self.TEMPLATE_TRUST_SCORE
            and length_ok(answer)
        ):
            self._log("SECURITY", f"Captcha solved (template, instant): {answer}")
            return [(answer, round(score, 3))]

        # FAST PATH B — a single ONNX pass with strong confidence.
        if not self._onnx_disabled and self.onnx_session is not None:
            if self.FAST_PATH:
                try:
                    ans, sc = self._onnx_pass(
                        image, letter_count, self.CONF_PASSES[0], 1.0
                    )
                except Exception as exc:
                    ans, sc = None, 0.0
                    self._log("WARN", f"AI fast pass failed: {exc}")
                if ans:
                    add(ans, sc, "onnx-fast")
                    # Only shortcut when the template engine does not disagree.
                    template_disagrees = bool(answer) and answer != ans
                    if (
                        sc >= self.FAST_SCORE
                        and length_ok(ans)
                        and not template_disagrees
                    ):
                        confident = True
                        self._log(
                            "SECURITY",
                            f"Captcha solved (AI fast pass, score {sc:.2f}): {ans}",
                        )

        # 2) onnx engine, several independent passes (only when unsure)
        if not confident and not self._onnx_disabled and self.onnx_session is not None:
            for scale in self.SCALE_PASSES:
                for threshold in self.CONF_PASSES:
                    try:
                        ans, sc = self._onnx_pass(image, letter_count, threshold, scale)
                    except Exception as exc:
                        self._log("WARN", f"AI pass failed (scale={scale}, conf={threshold}): {exc}")
                        continue
                    if ans:
                        add(ans, sc, f"onnx@{threshold:.2f}x{scale}")

            # 2b) inverted / high contrast variants help on noisy backgrounds
            try:
                gray = ImageOps.grayscale(image)
                boosted = ImageOps.autocontrast(gray).convert("RGB")
                ans, sc = self._onnx_pass(boosted, letter_count, self.CONF_PASSES[1], 1.0)
                add(ans, sc * 0.95, "onnx-autocontrast")
            except Exception:
                pass

        if not scores:
            self._log("ERROR", "All captcha engines returned nothing.")
            return []

        ranked = []
        for answer, (score, source) in scores.items():
            if len(answer) == letter_count:
                score += 1.0  # strongly prefer answers with the right length
            if answer.isalpha() and answer.islower():
                score += 0.2
            ranked.append((answer, round(score, 3), source))
        ranked.sort(key=lambda item: item[1], reverse=True)

        top = ranked[0]
        self._log(
            "SECURITY",
            f"Captcha candidates: " + ", ".join(f"{a} ({s}, {src})" for a, s, src in ranked[:4]),
        )
        return [(a, s) for a, s, _ in ranked]

    async def solve_image(self, url, letter_count=5):
        """Solve a captcha image URL and return the best answer (or None)."""
        candidates = await self.solve_image_candidates(url, letter_count)
        if not candidates:
            return None
        answer = candidates[0][0]
        self._log("SUCCESS", f"Captcha solved: {answer}")
        return answer

    async def solve_bytes(self, data, letter_count=5):
        candidates = self.solve_bytes_candidates(data, letter_count)
        if not candidates:
            return None
        answer = candidates[0][0]
        self._log("SUCCESS", f"Captcha solved: {answer}")
        return answer

    def self_test(self):
        """Quick engine status report (used by captcha_doctor.py)."""
        report = {
            "engines": self.engines,
            "onnxruntime": bool(onnxruntime) and not self._onnx_disabled,
            "model_path": self.model_path,
            "model_found": os.path.exists(self.model_path),
            "templates": self._template_solver is not None,
        }
        if self.onnx_session is not None:
            try:
                report["input_shape"] = str(self.onnx_session.get_inputs()[0].shape)
                report["output_shape"] = str(self.onnx_session.get_outputs()[0].shape)
            except Exception:
                pass
        return report


def setup_solver(bot):
    return CaptchaSolver(bot)
