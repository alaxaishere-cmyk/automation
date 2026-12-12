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
"""


import numpy as np
import io
from PIL import Image
import base64


# priorty and encoded images(avoiding I-O for speed) idea taken from owo-dusk

class NeuraSolver:
    PRIORITY_LEVELS = [
        list("abdegkmpqstvwxyz"),
        list("fho"),              
        list("cnru"),           
        list("jl"),              
        list("i"),                
    ]

    MASKS = {
        "a": "iVBORw0KGgoAAAANSUhEUgAAAA0AAAANCAYAAABy6+R8AAAARElEQVQoFWN0mv3/PwOJgIlE9WDlZGliJNYmZG+QZxOyCcTaSpZNZGliQXbSvlRGnAGD7A2ybGJENgHZVnxssmwiSxMARF4PhclsgWMAAAAASUVORK5CYII=",
        "b": "iVBORw0KGgoAAAANSUhEUgAAAA0AAAASCAYAAACAa1QyAAAAO0lEQVQoFWN0mv3/PwMU7EtlZISx8dFM+CRxyQ1yTYzIAYHLD+ji9PMTC7LV+OIJ2Rv0c95wtGmQpwgAPGAN2uSjSi0AAAAASUVORK5CYII=",
        "c": "iVBORw0KGgoAAAANSUhEUgAAAA0AAAANCAYAAABy6+R8AAAALklEQVQoFWN0mv3/PwOJgIlE9WDlZGliQbZpXyojIzIfF5ssm0Y1QYOTcXCnCADdtQb2r0ES3wAAAABJRU5ErkJggg==",
        "d": "iVBORw0KGgoAAAANSUhEUgAAAA0AAAASCAYAAACAa1QyAAAAOUlEQVQoFWNkIBI4zf7/H6aUCcYghR7kmhiRPUisv+jnJxZkJ+1LZWRE5iOzkb1BP+cNR5sGeYoAAJVGDLX7Igd2AAAAAElFTkSuQmCC",
        "e": "iVBORw0KGgoAAAANSUhEUgAAAA0AAAANCAYAAABy6+R8AAAAP0lEQVQoFWN0mv3/PwOJgIlE9WDlZGliQbZpXyojIzIfmY3sDbJsYkQ2AdlkfGyybCJLE9EBgexcsmwa5AEBAB/ZDdI5nuFXAAAAAElFTkSuQmCC",
        "f": "iVBORw0KGgoAAAANSUhEUgAAAA0AAAANCAYAAABy6+R8AAAAMUlEQVQoFWN0mv3/PwOJgIlE9WDlZGliQbZpXyojIzIfF5ssmxhHAwISnmSFHv00AQDzrwgdUIeJDgAAAABJRU5ErkJggg==",
        "g": "iVBORw0KGgoAAAANSUhEUgAAAA0AAAANCAYAAABy6+R8AAAAR0lEQVQoFWN0mv3/PwOJgIlE9WDlZGliQbZpXyojIzIfF5tym2AmEwocsmwiSxNKQMCchy1AkJ1Mlk2MyCbAbCJEk2UTWZoA7Z4N1XlVX20AAAAASUVORK5CYII=",
        "h": "iVBORw0KGgoAAAANSUhEUgAAAA0AAAASCAYAAACAa1QyAAAAPUlEQVQoFWN0mv3/PwMU7EtlZISx8dFM+CRxyQ1yTYzIAYHLD+ji9PMTC7LV+OIJ2Rv0c96oTdD4oV9AAAB/TQsAYy1MLwAAAABJRU5ErkJggg==",
        "i": "iVBORw0KGgoAAAANSUhEUgAAAAkAAAANCAYAAAB7AEQGAAAAIklEQVQYGWNkQAJOs///h3H3pTIywthMMAY+elQRw2AMAgBW+wQa/q56owAAAABJRU5ErkJggg==",
        "j": "iVBORw0KGgoAAAANSUhEUgAAAA0AAAANCAYAAABy6+R8AAAAN0lEQVQoFWNkIBI4zf7/H6aUCcYghR7VBA0tsgKCBTn896UyMhIT9GTZxIhsEzG2gNSQZRNZmgAmfgnRpvfItgAAAABJRU5ErkJggg==",
        "k": "iVBORw0KGgoAAAANSUhEUgAAAAwAAAANCAYAAACdKY9CAAAAaklEQVQoFYWR0Q3AIAhES0frLp2qu3Q1zSW95rhA8EeU94BoXM9ax7feO4Kx7+ROT1RnwsiNgsKj4DBGbjtUcNuhg0vBYUC60kgTDDEJWkljLVQKeA3/RErBgBU7kPnUwWFAfvcLnmBFlzY0ejHPkHfW8AAAAABJRU5ErkJggg==",
        "l": "iVBORw0KGgoAAAANSUhEUgAAAA0AAAANCAYAAABy6+R8AAAAL0lEQVQoFWN0mv3/PwMU7EtlZISx8dFM+CRxyY1qgobMIA8IRuQUgSsy0cXp5ycAj5sG9B8JGsEAAAAASUVORK5CYII=",
        "m": "iVBORw0KGgoAAAANSUhEUgAAAA0AAAANCAYAAABy6+R8AAAAMElEQVQoFWN0mv3/PwOJgIlE9WDllGval8rICMLItmMTo9wmZBvwsUdtgoYO/QICANPkB4nFxDDlAAAAAElFTkSuQmCC",
        "n": "iVBORw0KGgoAAAANSUhEUgAAAA0AAAANCAYAAABy6+R8AAAAL0lEQVQoFWN0mv3/PwOJgIlE9WDlZGliQbZpXyojIzIfmY3sDbJsGtUEDc5BHhAAj7kG91sA1sEAAAAASUVORK5CYII=",
        "o": "iVBORw0KGgoAAAANSUhEUgAAAA0AAAANCAYAAABy6+R8AAAAN0lEQVQoFWN0mv3/PwOJgIlE9WDlZGliQbZpXyojIzIfmY3sDbJsGtUEDU5G5KBEDmJ8bPqFHgBMzAnR80GexgAAAABJRU5ErkJggg==",
        "p": "iVBORw0KGgoAAAANSUhEUgAAAA0AAAASCAYAAACAa1QyAAAAQklEQVQoFWN0mv3/PwOJgIlE9WDlZGliQbZpXyojIzIfmY3sDbJsGtUEDU5G5KBEDmJ8bPqFHtEpAtm59HMe/WwCAJ8UCwJWTpYsAAAAAElFTkSuQmCC",
        "q": "iVBORw0KGgoAAAANSUhEUgAAAA0AAAASCAYAAACAa1QyAAAATUlEQVQoFWN0mv3/PwOJgIlE9WDlZGliQbZpXyojIzIfmY3sDbJsGtUEDU5G5KBEDmJ8bPqFHtYUgOxkbKmELOcRtAkWIMg2kmUTWZoAQwMR2VhDl78AAAAASUVORK5CYII=",
        "r": "iVBORw0KGgoAAAANSUhEUgAAAA0AAAANCAYAAABy6+R8AAAALUlEQVQoFWN0mv3/PwOJgIlE9WDlZGliQbZpXyojIzIfF5ssm0Y1QYNzkAcEACCxBBxWW3qwAAAAAElFTkSuQmCC",
        "s": "iVBORw0KGgoAAAANSUhEUgAAAA0AAAANCAYAAABy6+R8AAAANElEQVQoFWN0mv3/PwOJgIlE9WDlZGliQbZpXyojIzIfF5ssmxgHd0AQ5XFQgCB7YzgGBAAHzQyqIIdwIAAAAABJRU5ErkJggg==",
        "t": "iVBORw0KGgoAAAANSUhEUgAAAA0AAAANCAYAAABy6+R8AAAALUlEQVQoFWN0mv3/PwOJgIlE9WDlZGlixGYTspP3pTJiqCHLplFN0KAe5AEBAKu7BvTrMd81AAAAAElFTkSuQmCC",
        "u": "iVBORw0KGgoAAAANSUhEUgAAAA0AAAANCAYAAABy6+R8AAAAMUlEQVQoFWN0mv3/PwMU7EtlZISx0WlkdUzoksTwRzVBQ2mQBwQjckwTE7EgNfTzEwDExgnPrPJ4NwAAAABJRU5ErkJggg==",
        "v": "iVBORw0KGgoAAAANSUhEUgAAAAwAAAANCAYAAACdKY9CAAAAd0lEQVQoFYWQAQ6AIAwDGfFl/sVX+Re+htSkpBssLDE09tqhpYy5397xQGdD3ygAtsdsF1CmKqCGvldds1ZCWgLWbQCkgGoW/IHTFsBkLib13DXTd38lA9mO0PINbMpOtwFQ3KLt8JcNEQCkswTUPIUnG681jSE+XwMvgvKD3yEAAAAASUVORK5CYII=",
        "w": "iVBORw0KGgoAAAANSUhEUgAAAA0AAAANCAYAAABy6+R8AAAALUlEQVQoFWN0mv3/PwMU7EtlZAQxCYkxwTSQQo9qgobWIA8IRuTYJzaC6ecnACGvDc/Z7HB/AAAAAElFTkSuQmCC",
        "x": "iVBORw0KGgoAAAANSUhEUgAAAAwAAAANCAYAAACdKY9CAAAAgklEQVQoFZWSiw2AIAxEi6PpKm6lqzgbesRnygVNJMGW3gcaG7XWmLfre8WvDacoiXsdaxTyHJc9Hs70BlDPZNUmd82EnGPQbnARoEfxihpljRzBMO0EAl0EEeH/plG6M3XFjLUbcgGiPwVO9+NGZIhgXQ8qurOf2/xoPJiVt3kCPwGLgnhJFhDySgAAAABJRU5ErkJggg==",
        "y": "iVBORw0KGgoAAAANSUhEUgAAAA0AAAASCAYAAACAa1QyAAAAPklEQVQoFWN0mv3/PwMU7EtlZISx0WlkdUzoksTwRzVBQ2mQBwQjckwTE7EgNfTzE9YEiuxkbImYfs6jn00ArlAN2LER5EoAAAAASUVORK5CYII=",
        "z": "iVBORw0KGgoAAAANSUhEUgAAAA0AAAANCAYAAABy6+R8AAAAT0lEQVQoFWN0mv3/PwOJgIlE9WDlZGliJGQTuvP3pTIy4tWETQPIEpyacGnAqQmfBqyaCGnA0ESMBhRNxGqAa0LXAJLABxhJ1QAyjKwUAQA6fySifLwVygAAAABJRU5ErkJggg=="
    }

    def __init__(self):
        self.check_data = []
        self._initialize_masks()

    def _initialize_masks(self):
        for group in self.PRIORITY_LEVELS:
            for char in group:
                if char in self.MASKS:
                    img = Image.open(io.BytesIO(base64.b64decode(self.MASKS[char])))
                    mask = np.array(img)
                    self.check_data.append((mask, mask.shape[:2], char))

    # ------------------------------------------------------------------
    # Exact match (fast path) - the glyphs inside OwO's "letterword" captcha
    # are pixel identical to the masks above.
    # ------------------------------------------------------------------
    def _exact_match(self, large_array):
        """Pixel-exact glyph search.

        Fast version: instead of sliding every mask over every pixel (26 masks ×
        height × width comparisons ≈ 250 ms), we first look for the mask's
        anchor pixel (a distinctive opaque pixel) with a vectorised colour
        comparison, then verify only those few candidate positions.
        Same results as the brute-force version, ~10-20× faster.
        """
        if large_array is None or large_array.ndim != 3:
            return ""
        img = large_array.astype(np.int16, copy=False)
        img_h, img_w = img.shape[0], img.shape[1]
        matches = []
        for mask_array, (h, w), char in self.check_data:
            if h > img_h or w > img_w:
                continue
            alpha_mask = mask_array[:, :, 3] > 0
            if not alpha_mask.any():
                continue
            ys, xs = np.nonzero(alpha_mask)
            # pick up to 3 anchor pixels, keep the one with the fewest hits
            best_hits = None
            for idx in (0, len(ys) // 2, len(ys) - 1):
                ay, ax = int(ys[idx]), int(xs[idx])
                color = mask_array[ay, ax, :4].astype(np.int16)
                hits = np.nonzero(np.all(img[:, :, :4] == color, axis=2))
                if hits[0].size == 0:
                    best_hits = hits
                    break
                if best_hits is None or hits[0].size < best_hits[0].size:
                    best_hits = (hits[0], hits[1], ay, ax)
            if best_hits is None:
                continue
            if len(best_hits) == 4:
                cand_y, cand_x, ay, ax = best_hits
            else:
                cand_y, cand_x = best_hits
                ay, ax = int(ys[0]), int(xs[0])
            ref = mask_array[alpha_mask]
            for cy, cx in zip(cand_y, cand_x):
                y, x = int(cy) - ay, int(cx) - ax
                if y < 0 or x < 0 or y + h > img_h or x + w > img_w:
                    continue
                segment = img[y:y + h, x:x + w]
                if np.array_equal(segment[alpha_mask], ref):
                    if not any(
                        (m[0] - w < x < m[0] + w) and (m[1] - h < y < m[1] + h)
                        for m in matches
                    ):
                        matches.append((x, y, char))
        matches.sort(key=lambda m: m[0])
        return "".join(m[2] for m in matches)

    # ------------------------------------------------------------------
    # Fuzzy match (robust path) - used when the captcha image was rescaled,
    # re-compressed or lightly recoloured, which breaks exact matching.
    # Letters are separated by scanning ink columns, then every glyph is
    # normalised to 16x16 and compared against every mask.
    # ------------------------------------------------------------------
    @staticmethod
    def _ink_columns(alpha, threshold=None):
        if threshold is None:
            threshold = max(30.0, 0.35 * float(alpha.max() if alpha.size else 0.0))
        col_has_ink = (alpha > threshold).any(axis=0)
        spans, start = [], None
        for idx, has_ink in enumerate(col_has_ink):
            if has_ink and start is None:
                start = idx
            elif not has_ink and start is not None:
                spans.append((start, idx))
                start = None
        if start is not None:
            spans.append((start, len(col_has_ink)))
        # merge spans separated by a single empty column (anti-aliasing gaps)
        merged = []
        for span in spans:
            if merged and span[0] - merged[-1][1] <= 1:
                merged[-1] = (merged[-1][0], span[1])
            else:
                merged.append(span)
        return merged

    @staticmethod
    def _normalised_glyph(alpha_crop, size=18):
        """Crop to the ink bounding box, then pad+resize to a square so that
        thin letters ('i', 'l') are not stretched into fat blobs."""
        if alpha_crop is None or alpha_crop.size == 0:
            return None
        threshold = max(30.0, 0.35 * float(alpha_crop.max() if alpha_crop.size else 0.0))
        rows = np.where((alpha_crop > threshold).any(axis=1))[0]
        cols = np.where((alpha_crop > threshold).any(axis=0))[0]
        if not len(rows) or not len(cols):
            return None
        crop = alpha_crop[rows[0]:rows[-1] + 1, cols[0]:cols[-1] + 1]
        if crop.size == 0:
            return None
        img = Image.fromarray(crop.astype(np.uint8), mode="L")
        scale = min(size / max(1, img.width), size / max(1, img.height))
        new_size = (max(1, int(img.width * scale)), max(1, int(img.height * scale)))
        img = img.resize(new_size, Image.BILINEAR)
        canvas = Image.new("L", (size, size), 0)
        canvas.paste(img, ((size - new_size[0]) // 2, (size - new_size[1]) // 2))
        arr = np.array(canvas, dtype=np.float32) / 255.0
        return (arr > 0.35).astype(np.float32)

    def _template_glyphs(self, size=18):
        glyphs = []
        for mask_array, (h, w), char in self.check_data:
            alpha = mask_array[:, :, 3].astype(np.float32)
            norm = self._normalised_glyph(alpha, size)
            if norm is not None:
                glyphs.append((char, norm))
        return glyphs

    @staticmethod
    def _cluster_spans(spans, letter_count):
        """Merge the closest column spans until exactly `letter_count` groups
        remain - letters like 'i' or 'j' can be split into several spans."""
        spans = [list(s) for s in spans]
        while letter_count and len(spans) > letter_count and len(spans) > 1:
            gaps = [spans[i + 1][0] - spans[i][1] for i in range(len(spans) - 1)]
            idx = int(np.argmin(gaps))
            spans[idx] = [spans[idx][0], spans[idx + 1][1]]
            del spans[idx + 1]
        return [tuple(s) for s in spans]

    def _fuzzy_match(self, large_array, letter_count=None):
        """Scale/colour tolerant matcher (works on rescaled or re-compressed
        captcha images where exact pixel matching cannot match)."""
        try:
            rgb = large_array[:, :, :3].astype(np.float32)
        except Exception:
            return ""
        gray = rgb.mean(axis=2)
        glyphs = self._template_glyphs()
        if not glyphs:
            return ""

        best_answer, best_score = "", 0.0
        for raw_ink in (gray, 255.0 - gray):  # light glyphs on dark bg / dark on light
            low, high = float(raw_ink.min()), float(raw_ink.max())
            if high - low < 12:  # flat image -> nothing to match
                continue
            ink = (raw_ink - low) * (255.0 / (high - low))
            spans = self._ink_columns(ink)
            if not spans:
                continue
            if letter_count:
                if len(spans) < letter_count:
                    continue
                spans = self._cluster_spans(spans, letter_count)
            answer, total = "", 0.0
            for start, end in spans:
                norm = self._normalised_glyph(ink[:, start:end])
                if norm is None:
                    answer += "?"
                    total += 0.0
                    continue
                best_char, best_similarity = "?", 0.0
                for char, glyph in glyphs:
                    similarity = 1.0 - float(np.abs(glyph - norm).mean())
                    if similarity > best_similarity:
                        best_char, best_similarity = char, similarity
                answer += best_char
                total += best_similarity
            average = total / max(1, len(spans))
            if "?" not in answer and average > best_score:
                best_answer, best_score = answer, average
        return best_answer if best_score >= 0.66 else ""

    # ------------------------------------------------------------------
    def solve_sync(self, image_input, fuzzy=False, letter_count=None):
        """Synchronous solve used by the captcha cascade."""
        try:
            if isinstance(image_input, str):
                captcha_img = Image.open(image_input)
            elif isinstance(image_input, Image.Image):
                captcha_img = image_input
            else:
                captcha_img = Image.open(image_input)
            captcha_img = captcha_img.convert("RGBA")
            large_array = np.array(captcha_img)

            answer = self._exact_match(large_array)
            if answer and (not letter_count or len(answer) == letter_count):
                return answer
            if fuzzy or not answer:
                fuzzy_answer = self._fuzzy_match(large_array, letter_count)
                if fuzzy_answer:
                    return fuzzy_answer
            return answer
        except Exception:
            return ""

    async def solve(self, image_input, session=None, confidence=0.95):
        try:
            if isinstance(image_input, str) and image_input.startswith("http"):
                if not session:
                    return ""
                async with session.get(image_input) as resp:
                    if resp.status == 200:
                        image_data = await resp.read()
                        captcha_img = Image.open(io.BytesIO(image_data))
                    else:
                        return ""
            else:
                captcha_img = image_input if isinstance(image_input, Image.Image) else Image.open(image_input)
            return self.solve_sync(captcha_img, fuzzy=True)
        except Exception:
            return ""

async def solveHbCaptcha(captcha_url, session):
    solver = NeuraSolver()
    return await solver.solve(captcha_url, session)
