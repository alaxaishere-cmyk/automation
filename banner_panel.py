"""Blueodes banner panel — deep, rich pink×blue dashboard.

Four big stats only (Accounts · API Credits · CPU · RAM) under a dark header
banner with a diagonal light streak. Four themes: ``abyss`` (deep navy, the
default), ``aurora`` (dark lilac), ``candy`` (light pastel), ``neon``
(near-black). Pink is an accent only (~10% of the pixels) — the base is navy.
Rendered with PIL, no new dependencies, 2x supersampled.
"""

from __future__ import annotations

import hashlib
import math
import os
import random
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

from PIL import Image, ImageDraw, ImageFilter, ImageFont

CANVAS_W = 1280
CANVAS_H = 560
UPTIME_H = 584
SCALE = 2

RGBA = Tuple[int, int, int, int]

_FONT_SANS_BOLD = [
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    "/usr/share/fonts/truetype/liberation2/LiberationSans-Bold.ttf",
    "/usr/share/fonts/TTF/DejaVuSans-Bold.ttf",
]
_FONT_SANS = [
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    "/usr/share/fonts/truetype/liberation2/LiberationSans-Regular.ttf",
    "/usr/share/fonts/TTF/DejaVuSans.ttf",
]
_FONT_MONO = [
    "/usr/share/fonts/truetype/dejavu/DejaVuSansMono-Bold.ttf",
    "/usr/share/fonts/TTF/DejaVuSansMono-Bold.ttf",
]

THEMES: Dict[str, Dict[str, Any]] = {
    "aurora": {
        "bg": ((15, 12, 28), (27, 19, 48)),
        "glows": [
            (250, 110, 430, (255, 122, 200, 150)),
            (1040, 170, 470, (111, 180, 255, 140)),
            (660, 600, 520, (180, 140, 255, 90)),
        ],
        "card_fill": (255, 255, 255, 20),
        "card_edge": (255, 255, 255, 46),
        "border": ((255, 158, 196), (127, 179, 255)),
        "pink_num": ((255, 255, 255), (255, 190, 220)),
        "blue_num": ((236, 246, 255), (150, 200, 255)),
        "text": (244, 241, 255),
        "muted": (168, 173, 205),
        "sparkle": (255, 220, 240),
        "track": (255, 255, 255, 26),
        "shadow": True,
        "label_alpha": 255,
        "frost": 0.72,
        "banner": ((22, 18, 42), (34, 24, 62)),
        "streak": 26,
    },
    "candy": {
        "bg": ((255, 246, 251), (238, 245, 255)),
        "glows": [
            (220, 100, 420, (255, 182, 213, 150)),
            (1080, 200, 460, (168, 208, 255, 150)),
            (640, 620, 480, (216, 196, 255, 115)),
        ],
        "card_fill": (255, 255, 255, 238),
        "card_edge": (255, 255, 255, 240),
        "border": ((255, 143, 190), (124, 160, 255)),
        "pink_num": ((255, 111, 181), (255, 158, 205)),
        "blue_num": ((104, 145, 255), (150, 190, 255)),
        "text": (59, 43, 70),
        "muted": (139, 124, 151),
        "sparkle": (255, 170, 210),
        "track": (60, 45, 80, 34),
        "shadow": True,
        "label_alpha": 255,
        "frost": 0.18,
        "banner": ((255, 252, 255), (234, 243, 255)),
        "streak": 34,
    },
    "neon": {
        "bg": ((5, 5, 16), (10, 8, 26)),
        "glows": [
            (200, 80, 380, (255, 64, 160, 165)),
            (1100, 220, 420, (0, 180, 255, 150)),
            (700, 640, 460, (120, 60, 255, 110)),
        ],
        "card_fill": (255, 255, 255, 12),
        "card_edge": (255, 255, 255, 34),
        "border": ((255, 61, 154), (53, 195, 255)),
        "pink_num": ((255, 255, 255), (255, 140, 205)),
        "blue_num": ((255, 255, 255), (130, 220, 255)),
        "text": (255, 255, 255),
        "muted": (147, 160, 192),
        "sparkle": (255, 255, 255),
        "track": (255, 255, 255, 22),
        "shadow": True,
        "label_alpha": 255,
        "frost": 0.62,
        "banner": ((10, 10, 26), (20, 15, 46)),
        "streak": 30,
    },
    # Deep navy node panel — the default. Pink only as a thin accent, cards sit
    # solid on the background (frost ≈ 0.94) so nothing looks washed out.
    "abyss": {
        "bg": ((10, 16, 32), (13, 26, 51)),
        "glows": [
            (1130, 80, 420, (77, 163, 255, 74)),
            (140, 480, 380, (255, 111, 181, 40)),
            (640, 250, 460, (104, 124, 255, 42)),
        ],
        "card_fill": (17, 28, 49, 252),
        "card_edge": (255, 255, 255, 20),
        "border": ((255, 111, 181), (77, 163, 255)),
        "border_alpha": 96,
        "pink_num": ((255, 255, 255), (255, 200, 226)),
        "blue_num": ((255, 255, 255), (170, 220, 255)),
        "text": (236, 242, 255),
        "muted": (158, 174, 204),
        "sparkle": (198, 220, 255),
        "sparkle_count": 6,
        "track": (255, 255, 255, 24),
        "shadow": True,
        "shadow_fill": (3, 7, 18, 185),
        "label_alpha": 245,
        "frost": 0.96,
        "banner": ((20, 31, 56), (33, 52, 92)),
        "streak": 38,
    },
}

DEFAULT_THEME = "abyss"

# Brand shown inside the header banner and the footer strip. The user-facing
# name is ``NEXCORD`` (paths / service names stay as they are).
PANEL_BRAND = (os.getenv("PANEL_BRAND") or "NEXCORD").strip().upper() or "NEXCORD"
PANEL_SUBTITLE = "DIGITAL SERVICE  ·  PRIVATE AUTOMATION NODE"
PANEL_FOOTER = f"{PANEL_BRAND} DIGITAL SERVICE"


# --------------------------------------------------------------------- helpers
def _load_font(paths: Sequence[str], size: int) -> ImageFont.FreeTypeFont:
    for path in paths:
        try:
            return ImageFont.truetype(path, size)
        except Exception:
            continue
    return ImageFont.load_default(size=size)


def _font(kind: str, size: int) -> ImageFont.FreeTypeFont:
    return _load_font(
        _FONT_MONO if kind == "mono" else (_FONT_SANS_BOLD if kind == "bold" else _FONT_SANS),
        size,
    )


def _tracked(
    draw: ImageDraw.ImageDraw,
    xy: Tuple[float, float],
    text: str,
    font: ImageFont.FreeTypeFont,
    fill: RGBA,
    tracking: float = 2.0,
) -> float:
    x, y = xy
    for char in text:
        draw.text((x, y), char, font=font, fill=fill)
        x += draw.textlength(char, font=font) + tracking
    return x - tracking


def _tracked_width(
    text: str, font: ImageFont.FreeTypeFont, tracking: float = 2.0
) -> float:
    probe = ImageDraw.Draw(Image.new("L", (8, 8)))
    return sum(probe.textlength(c, font=font) + tracking for c in text) - tracking


def _linear_gradient(size: Tuple[int, int], top: RGBA, bottom: RGBA) -> Image.Image:
    width, height = size
    grad = Image.new("RGBA", (width, height))
    draw = ImageDraw.Draw(grad)
    span = max(1, height - 1)
    for y in range(height):
        t = y / span
        draw.line(
            [(0, y), (width, y)],
            fill=(
                int(top[0] + (bottom[0] - top[0]) * t),
                int(top[1] + (bottom[1] - top[1]) * t),
                int(top[2] + (bottom[2] - top[2]) * t),
                int(top[3] + (bottom[3] - top[3]) * t),
            ),
        )
    return grad


def _diag_gradient(
    size: Tuple[int, int], start: RGBA, end: RGBA, angle: float = 35.0
) -> Image.Image:
    width, height = size
    big = int(math.hypot(width, height)) + 4
    grad = _linear_gradient((big, big), start, end).rotate(angle, resample=Image.BICUBIC)
    left = (big - width) // 2
    top = (big - height) // 2
    return grad.crop((left, top, left + width, top + height))


def _gradient_text(
    canvas: Image.Image,
    xy: Tuple[int, int],
    text: str,
    font: ImageFont.FreeTypeFont,
    top: RGBA,
    bottom: RGBA,
) -> None:
    probe = ImageDraw.Draw(Image.new("L", (4, 4)))
    width = int(probe.textlength(text, font=font)) + 6
    ascent, descent = font.getmetrics()
    height = ascent + descent + 6
    mask = Image.new("L", (width, height), 0)
    ImageDraw.Draw(mask).text((0, 0), text, font=font, fill=255)
    canvas.paste(_linear_gradient((width, height), top, bottom), xy, mask)


def _rounded_mask(size: Tuple[int, int], radius: int) -> Image.Image:
    mask = Image.new("L", size, 0)
    ImageDraw.Draw(mask).rounded_rectangle(
        (0, 0, size[0] - 1, size[1] - 1), radius=radius, fill=255
    )
    return mask


def _glass_card(
    canvas: Image.Image,
    box: Tuple[int, int, int, int],
    theme: Dict[str, Any],
    radius: int = 26,
    border_width: int = 2,
    glow_color: Optional[RGBA] = None,
) -> None:
    """Frosted glass card: blurred backdrop + tint + gloss + gradient border."""
    x1, y1, x2, y2 = box
    width, height = x2 - x1, y2 - y1
    mask = _rounded_mask((width, height), radius)

    if theme.get("shadow"):
        shadow = Image.new("RGBA", (width + 60, height + 60), (0, 0, 0, 0))
        ImageDraw.Draw(shadow).rounded_rectangle(
            (30, 34, width + 30, height + 30),
            radius=radius,
            fill=theme.get("shadow_fill", (6, 3, 14, 110)),
        )
        canvas.alpha_composite(
            shadow.filter(ImageFilter.GaussianBlur(18)), (x1 - 30, y1 - 26)
        )

    # frosted backdrop (blurred copy of what is already behind the card)
    frost = canvas.crop((x1, y1, x2, y2)).filter(ImageFilter.GaussianBlur(22))
    frost.putalpha(mask.point(lambda v: int(v * theme.get("frost", 0.7))))
    canvas.alpha_composite(frost, (x1, y1))

    # tint
    fill_rgb = theme["card_fill"][:3]
    fill_alpha = theme["card_fill"][3]
    tint = Image.new("RGBA", (width, height), (*fill_rgb, 255))
    tint.putalpha(mask.point(lambda v: int(v * fill_alpha / 255)))
    canvas.alpha_composite(tint, (x1, y1))

    # top gloss
    gloss_h = max(2, height // 2)
    gloss = _linear_gradient(
        (width, gloss_h), (255, 255, 255, 54), (255, 255, 255, 0)
    )
    gloss_mask = _rounded_mask((width, gloss_h), radius)
    gloss.putalpha(
        Image.composite(gloss.split()[3], Image.new("L", (width, gloss_h), 0), gloss_mask)
    )
    canvas.alpha_composite(gloss, (x1, y1))

    # gradient border
    if border_width > 0:
        edge_alpha = Image.new("L", (width, height), 0)
        ImageDraw.Draw(edge_alpha).rounded_rectangle(
            (0, 0, width - 1, height - 1),
            radius=radius,
            outline=255,
            width=border_width,
        )
        border = _diag_gradient(
            (width, height),
            (*theme["border"][0], int(theme.get("border_alpha", 255))),
            (*theme["border"][1], int(theme.get("border_alpha", 255))),
        )
        border.putalpha(edge_alpha)
        canvas.alpha_composite(border, (x1, y1))

    if glow_color is not None:
        halo = Image.new("RGBA", (width + 36, height + 36), (0, 0, 0, 0))
        ImageDraw.Draw(halo).rounded_rectangle(
            (18, 18, width + 18, height + 18), radius=radius, outline=glow_color, width=3
        )
        canvas.alpha_composite(halo.filter(ImageFilter.GaussianBlur(7)), (x1 - 18, y1 - 18))


def _pill(
    canvas: Image.Image,
    box: Tuple[int, int, int, int],
    fill: RGBA,
    outline: RGBA,
    radius: int,
) -> None:
    layer = Image.new("RGBA", (canvas.width, canvas.height), (0, 0, 0, 0))
    ImageDraw.Draw(layer).rounded_rectangle(box, radius=radius, fill=fill, outline=outline, width=1)
    canvas.alpha_composite(layer)


def _rounded_gradient(
    size: Tuple[int, int], top: RGBA, bottom: RGBA, radius: int
) -> Image.Image:
    """Vertical gradient clipped to a rounded rectangle (banner base)."""
    grad = _linear_gradient(size, top, bottom)
    grad.putalpha(_rounded_mask(size, radius))
    return grad


def _streak_overlay(
    size: Tuple[int, int], alpha: int = 28, angle: float = 26.0
) -> Image.Image:
    """Soft diagonal light band — what makes the header banner look "rich"."""
    width, height = size
    big = int(math.hypot(width, height)) + 10
    band = Image.new("RGBA", (big, big), (0, 0, 0, 0))
    draw = ImageDraw.Draw(band)
    peak = int(big * 0.30)
    spread = max(1.0, big * 0.34)
    for y in range(big):
        fade = max(0.0, 1.0 - abs(y - peak) / spread) ** 2
        if fade <= 0.0:
            continue
        draw.line([(0, y), (big, y)], fill=(255, 255, 255, int(alpha * fade)))
    band = band.rotate(angle, resample=Image.BICUBIC)
    left = (big - width) // 2
    top = (big - height) // 2
    return band.crop((left, top, left + width, top + height))


def _header_banner(
    canvas: Image.Image,
    theme: Dict[str, Any],
    box: Tuple[int, int, int, int],
    title: str,
    subtitle: str,
    pill_label: Optional[str] = None,
    pill_dot: Optional[RGBA] = None,
    crest: str = "",
    radius: int = 24,
) -> None:
    """Dark banner header: gradient panel, diagonal streak, brand + status pill."""
    x1, y1, x2, y2 = box
    width, height = max(1, x2 - x1), max(1, y2 - y1)

    # depth: soft shadow so the banner lifts off the background
    shadow = Image.new("RGBA", (width + 96, height + 96), (0, 0, 0, 0))
    ImageDraw.Draw(shadow).rounded_rectangle(
        (48, 52, width + 48, height + 42),
        radius=radius,
        fill=theme.get("shadow_fill", (3, 7, 18, 170)),
    )
    canvas.alpha_composite(
        shadow.filter(ImageFilter.GaussianBlur(24)), (x1 - 48, y1 - 42)
    )

    top, bottom = theme.get("banner") or theme["bg"]
    panel = _rounded_gradient((width, height), (*top, 255), (*bottom, 255), radius)

    streak = _streak_overlay((width, height), alpha=int(theme.get("streak", 26)))
    streak.putalpha(
        Image.composite(
            streak.split()[3],
            Image.new("L", (width, height), 0),
            _rounded_mask((width, height), radius),
        )
    )
    panel.alpha_composite(streak)

    plate = ImageDraw.Draw(panel)
    plate.line(
        [(radius, 1), (width - radius, 1)], fill=(255, 255, 255, 34), width=1
    )
    plate.line(
        [(radius, height - 2), (width - radius, height - 2)],
        fill=(0, 0, 0, 80),
        width=1,
    )

    outline = Image.new("L", (width, height), 0)
    ImageDraw.Draw(outline).rounded_rectangle(
        (0, 0, width - 1, height - 1), radius=radius, outline=255, width=1
    )
    edge = _diag_gradient(
        (width, height),
        (*theme["border"][0], int(theme.get("border_alpha", 150))),
        (*theme["border"][1], int(theme.get("border_alpha", 150))),
    )
    edge.putalpha(outline)
    panel.alpha_composite(edge)

    canvas.alpha_composite(panel, (x1, y1))

    draw = ImageDraw.Draw(canvas)
    text_rgb = theme["text"]
    muted = theme["muted"]

    tx = x1 + 26
    if crest:
        crest_size = 48
        crest_y = y1 + (height - crest_size) // 2
        halo = Image.new("RGBA", (canvas.width, canvas.height), (0, 0, 0, 0))
        ImageDraw.Draw(halo).ellipse(
            (tx - 4, crest_y - 4, tx + crest_size + 4, crest_y + crest_size + 4),
            fill=(*theme["border"][0], 80),
        )
        canvas.alpha_composite(halo.filter(ImageFilter.GaussianBlur(10)))
        chip = _diag_gradient(
            (crest_size, crest_size), (*theme["border"][1], 255), (*theme["border"][0], 255)
        )
        canvas.paste(chip, (tx, crest_y), _rounded_mask((crest_size, crest_size), 15))
        letter_font = _font("bold", 22)
        letter = crest[:1].upper()
        letter_w = draw.textlength(letter, font=letter_font)
        draw.text(
            (tx + (crest_size - letter_w) / 2, crest_y + 12),
            letter,
            font=letter_font,
            fill=(255, 255, 255, 248),
        )
        tx += crest_size + 18

    f_title = _font("bold", 29)
    f_sub = _font("bold", 9)
    title_y = y1 + int(height * 0.22)
    sub_y = y1 + int(height * 0.60)
    title_w = _tracked(draw, (tx, title_y), title, f_title, (*text_rgb, 252), 2.2)
    _tracked(draw, (tx + 2, sub_y), subtitle, f_sub, (*muted, 232), 0.9)

    rule_w = max(96, int(min(title_w, 240)))
    rule = _diag_gradient(
        (rule_w, 3), (*theme["border"][0], 255), (*theme["border"][1], 255)
    )
    canvas.paste(rule, (tx + 2, y1 + height - 22))

    if pill_label and pill_dot is not None:
        f_pill = _font("bold", 12)
        pill_w = int(_tracked_width(pill_label, f_pill, 1.6) + 62)
        pill_h = 36
        pbox = (
            x2 - 26 - pill_w,
            y1 + (height - pill_h) // 2,
            x2 - 26,
            y1 + (height + pill_h) // 2,
        )
        _pill(canvas, pbox, (255, 255, 255, 26), (*pill_dot, 150), pill_h // 2)
        glow = Image.new("RGBA", (canvas.width, canvas.height), (0, 0, 0, 0))
        ImageDraw.Draw(glow).ellipse(
            (pbox[0] + 16, pbox[1] + 12, pbox[0] + 32, pbox[1] + 28),
            fill=(*pill_dot, 130),
        )
        canvas.alpha_composite(glow.filter(ImageFilter.GaussianBlur(5)))
        ImageDraw.Draw(canvas).ellipse(
            (pbox[0] + 20, pbox[1] + 16, pbox[0] + 28, pbox[1] + 24),
            fill=(*pill_dot, 255),
        )
        _tracked(
            draw, (pbox[0] + 38, pbox[1] + 12), pill_label, f_pill, (*text_rgb, 245), 1.6
        )


def _bar(
    canvas: Image.Image,
    box: Tuple[int, int, int, int],
    ratio: float,
    theme: Dict[str, Any],
    pink: bool = True,
    start: Optional[RGBA] = None,
    end: Optional[RGBA] = None,
) -> None:
    x1, y1, x2, y2 = box
    ratio = max(0.02, min(1.0, float(ratio)))
    _pill(canvas, box, theme["track"], (255, 255, 255, 0), (y2 - y1) // 2)
    fill_x2 = int(x1 + (x2 - x1) * ratio)
    if fill_x2 - x1 < (y2 - y1):
        fill_x2 = x1 + (y2 - y1)
    start = start or (*theme["border"][0], 255)
    end = end or (*theme["border"][1], 255)
    grad = _diag_gradient((fill_x2 - x1, y2 - y1), start, end)
    mask = _rounded_mask((fill_x2 - x1, y2 - y1), (y2 - y1) // 2)
    canvas.paste(grad, (x1, y1), mask)


def _sparkles(canvas: Image.Image, theme: Dict[str, Any], count: int = 14) -> None:
    rng = random.Random(7)
    layer = Image.new("RGBA", (canvas.width, canvas.height), (0, 0, 0, 0))
    draw = ImageDraw.Draw(layer)
    for _ in range(count):
        cx = rng.randint(40, canvas.width - 40)
        cy = rng.randint(30, canvas.height - 30)
        size = rng.choice([3, 4, 5, 6, 8])
        alpha = rng.randint(45, 120)
        colour = (*theme["sparkle"], alpha)
        draw.polygon(
            [
                (cx, cy - size),
                (cx + size * 0.42, cy - size * 0.42),
                (cx + size, cy),
                (cx + size * 0.42, cy + size * 0.42),
                (cx, cy + size),
                (cx - size * 0.42, cy + size * 0.42),
                (cx - size, cy),
                (cx - size * 0.42, cy - size * 0.42),
            ],
            fill=colour,
        )
    canvas.alpha_composite(layer.filter(ImageFilter.GaussianBlur(0.4)))


def _icon_accounts(draw: ImageDraw.ImageDraw, box: Tuple[int, int, int, int], colour: RGBA) -> None:
    x1, y1, x2, y2 = box
    w, h = x2 - x1, y2 - y1
    head_r = int(w * 0.20)
    draw.ellipse(
        (x1 + w * 0.50 - head_r, y1 + h * 0.18, x1 + w * 0.50 + head_r, y1 + h * 0.18 + head_r * 2),
        fill=colour,
    )
    draw.pieslice(
        (x1 + w * 0.16, y1 + h * 0.58, x1 + w * 0.84, y1 + h * 1.30),
        start=180, end=360, fill=colour,
    )


def _icon_key(draw: ImageDraw.ImageDraw, box: Tuple[int, int, int, int], colour: RGBA) -> None:
    x1, y1, x2, y2 = box
    w, h = x2 - x1, y2 - y1
    r = int(min(w, h) * 0.24)
    cx, cy = x1 + w * 0.34, y1 + h * 0.34
    draw.ellipse((cx - r, cy - r, cx + r, cy + r), outline=colour, width=max(2, int(h * 0.09)))
    draw.line(
        [(cx + r * 0.72, cy + r * 0.72), (x2 - w * 0.14, y2 - h * 0.16)],
        fill=colour, width=max(2, int(h * 0.09)),
    )
    draw.line(
        [(x2 - w * 0.34, y2 - h * 0.36), (x2 - w * 0.34, y2 - h * 0.14)],
        fill=colour, width=max(2, int(h * 0.08)),
    )


def _icon_cpu(draw: ImageDraw.ImageDraw, box: Tuple[int, int, int, int], colour: RGBA) -> None:
    x1, y1, x2, y2 = box
    w, h = x2 - x1, y2 - y1
    pad = w * 0.22
    draw.rounded_rectangle(
        (x1 + pad, y1 + pad, x2 - pad, y2 - pad), radius=int(w * 0.14),
        outline=colour, width=max(2, int(w * 0.075)),
    )
    draw.rectangle(
        (x1 + w * 0.40, y1 + h * 0.40, x2 - w * 0.40, y2 - h * 0.40), fill=colour
    )
    for i in range(3):
        off = w * (0.30 + 0.20 * i)
        draw.line([(x1 + off, y1 + h * 0.06), (x1 + off, y1 + pad)], fill=colour, width=2)
        draw.line([(x1 + off, y2 - pad), (x1 + off, y2 - h * 0.06)], fill=colour, width=2)
        draw.line([(x1 + w * 0.06, y1 + off), (x1 + pad, y1 + off)], fill=colour, width=2)
        draw.line([(x2 - pad, y1 + off), (x2 - w * 0.06, y1 + off)], fill=colour, width=2)


def _icon_ram(draw: ImageDraw.ImageDraw, box: Tuple[int, int, int, int], colour: RGBA) -> None:
    x1, y1, x2, y2 = box
    w, h = x2 - x1, y2 - y1
    draw.rounded_rectangle(
        (x1 + w * 0.06, y1 + h * 0.30, x2 - w * 0.06, y2 - h * 0.34),
        radius=int(h * 0.10), outline=colour, width=max(2, int(h * 0.075)),
    )
    for i in range(4):
        off = x1 + w * (0.20 + 0.20 * i)
        draw.rectangle((off, y1 + h * 0.40, off + w * 0.10, y1 + h * 0.62), fill=colour)
    draw.line(
        [(x1 + w * 0.22, y2 - h * 0.34), (x1 + w * 0.22, y2 - h * 0.16)],
        fill=colour, width=3,
    )
    draw.line(
        [(x2 - w * 0.22, y2 - h * 0.34), (x2 - w * 0.22, y2 - h * 0.16)],
        fill=colour, width=3,
    )


ICONS = {
    "accounts": _icon_accounts,
    "key": _icon_key,
    "cpu": _icon_cpu,
    "ram": _icon_ram,
}


def _background(theme: Dict[str, Any], height: int = CANVAS_H) -> Image.Image:
    canvas = Image.new("RGBA", (CANVAS_W * SCALE, height * SCALE), (0, 0, 0, 255))
    top, bottom = theme["bg"]
    canvas.paste(
        _linear_gradient(
            (CANVAS_W * SCALE, height * SCALE),
            (*top, 255),
            (*bottom, 255),
        ),
        (0, 0),
    )
    for cx, cy, radius, colour in theme["glows"]:
        glow = Image.new("RGBA", (CANVAS_W * SCALE, height * SCALE), (0, 0, 0, 0))
        ImageDraw.Draw(glow).ellipse(
            (
                (cx - radius) * SCALE,
                (cy - radius) * SCALE,
                (cx + radius) * SCALE,
                (cy + radius) * SCALE,
            ),
            fill=colour,
        )
        canvas.alpha_composite(glow.filter(ImageFilter.GaussianBlur(120)))
    return canvas.resize((CANVAS_W, height), Image.Resampling.LANCZOS)


def _fmt_credits(value: float) -> str:
    return f"${value:.2f}" if value < 100 else f"${value:,.0f}"


def render_banner_panel(
    *,
    accounts_active: int = 0,
    accounts_total: int = 0,
    credits_usd: float = 0.0,
    key_count: int = 0,
    cpu_percent: float = 0.0,
    ram_percent: float = 0.0,
    ram_used_gb: float = 0.0,
    ram_total_gb: float = 0.0,
    running: bool = False,
    restarting: bool = False,
    runtime_text: str = "—",
    theme: str = DEFAULT_THEME,
    node_id: str = "",
    build: str = "",
) -> bytes:
    """Render the pink×blue banner panel and return PNG bytes."""
    conf = THEMES.get(str(theme or "").lower(), THEMES[DEFAULT_THEME])

    canvas = _background(conf)
    _sparkles(canvas, conf, count=int(conf.get("sparkle_count", 16 if conf is THEMES["candy"] else 14)))
    draw = ImageDraw.Draw(canvas)

    # ── header banner ─────────────────────────────────────────────────────────
    if restarting:
        label, dot = "CYCLING", (251, 191, 36)
    elif running:
        label, dot = f"{accounts_active}/{accounts_total or accounts_active} ONLINE", (52, 211, 153)
    else:
        label, dot = "OFFLINE", (248, 113, 113)
    _header_banner(
        canvas,
        conf,
        (56, 22, CANVAS_W - 56, 136),
        PANEL_BRAND,
        PANEL_SUBTITLE,
        label,
        dot,
        crest=PANEL_BRAND,
    )

    # ── stat cards ────────────────────────────────────────────────────────────
    cards = [
        {
            "icon": "accounts",
            "label": "ACCOUNTS",
            "value": str(accounts_active),
            "sub": f"{accounts_active} of {accounts_total or accounts_active} active",
            "ratio": (accounts_active / accounts_total) if accounts_total else 0.0,
            "pink": True,
        },
        {
            "icon": "key",
            "label": "API CREDITS",
            "value": _fmt_credits(credits_usd),
            "sub": f"{key_count} key(s) · {int(round(credits_usd / 0.0009))} solves",
            "ratio": min(1.0, credits_usd / 0.20) if credits_usd else 0.0,
            "pink": True,
        },
        {
            "icon": "cpu",
            "label": "CPU",
            "value": f"{cpu_percent:.0f}%",
            "sub": "dedicated cloud node",
            "ratio": cpu_percent / 100.0,
            "pink": False,
        },
        {
            "icon": "ram",
            "label": "RAM",
            "value": f"{ram_percent:.0f}%",
            "sub": f"{ram_used_gb:.1f} / {ram_total_gb:.0f} GB used",
            "ratio": ram_percent / 100.0,
            "pink": False,
        },
    ]

    f_label = _font("bold", 11)
    f_sub2 = _font("", 12)
    f_value = _font("bold", 52)

    margin, gap = 56, 20
    card_w = (CANVAS_W - margin * 2 - gap * 3) // 4
    card_h = 244
    top = 158
    for index, card in enumerate(cards):
        x1 = margin + index * (card_w + gap)
        box = (x1, top, x1 + card_w, top + card_h)
        hot = card["ratio"] >= 0.85 and card["icon"] in ("cpu", "ram")
        _glass_card(canvas, box, conf, radius=26, border_width=2)

        # icon chip
        chip = (x1 + 22, top + 22, x1 + 22 + 44, top + 22 + 44)
        _pill(
            canvas,
            chip,
            (255, 255, 255, 26 if conf is not THEMES["candy"] else 200),
            (*conf["border"][index % 2], 170),
            14,
        )
        icon_draw = ImageDraw.Draw(canvas)
        accent = conf["border"][0] if card["pink"] else conf["border"][1]
        ICONS[card["icon"]](
            icon_draw,
            (chip[0] + 10, chip[1] + 10, chip[2] - 10, chip[3] - 10),
            (*accent, 255),
        )

        _tracked(draw, (x1 + 22, top + 84), card["label"], f_label, (*conf["muted"], conf["label_alpha"]), 1.8)

        number_top, number_bottom = (
            conf["pink_num"] if card["pink"] else conf["blue_num"]
        )
        if hot:
            number_top, number_bottom = (255, 108, 138), (255, 60, 90)
        _gradient_text(canvas, (x1 + 20, top + 104), card["value"], f_value, (*number_top, 255), (*number_bottom, 255))

        draw.text((x1 + 22, top + 176), card["sub"], font=f_sub2, fill=(*conf["muted"], 240))

        bar_box = (x1 + 22, top + card_h - 34, x1 + card_w - 22, top + card_h - 26)
        _bar(
            canvas,
            bar_box,
            card["ratio"],
            conf,
            pink=card["pink"],
            start=(
                (255, 111, 181, 255) if card["pink"] else (77, 163, 255, 255)
            ),
            end=(
                (176, 124, 255, 255) if card["pink"] else (88, 225, 255, 255)
            ),
        )
        if hot:
            _pill(canvas, (bar_box[0], bar_box[1] - 1, bar_box[2], bar_box[3] + 1), (0, 0, 0, 0), (255, 108, 138, 220), 6)

    # ── footer strip ──────────────────────────────────────────────────────────
    f_foot = _font("bold", 12)
    f_foot_small = _font("bold", 10)
    strip_top = 418
    strip_box = (margin, strip_top, CANVAS_W - margin, strip_top + 74)
    _glass_card(canvas, strip_box, conf, radius=22, border_width=1)

    chips = [
        ("RUNTIME", runtime_text or "—", conf["pink_num"]),
        ("BALANCE CHECK", "ON · every 1m", conf["blue_num"]),
        ("VERIFY GUARD", "AUTO" if running else "STANDBY", conf["pink_num"]),
        ("MODE", "OWNER-ONLY", conf["blue_num"]),
    ]
    chip_w = (strip_box[2] - strip_box[0]) // len(chips)
    for index, (title, value, colour) in enumerate(chips):
        cx = strip_box[0] + index * chip_w + 26
        _tracked(draw, (cx, strip_top + 18), title, f_foot_small, (*conf["muted"], 220), 1.6)
        draw.text((cx, strip_top + 36), value, font=f_foot, fill=(*colour[1], 255))
        if index:
            draw.line(
                [(strip_box[0] + index * chip_w, strip_top + 16), (strip_box[0] + index * chip_w, strip_top + 58)],
                fill=(*conf["muted"], 60),
                width=1,
            )

    # footer meta
    meta = " · ".join(
        part
        for part in (
            f"NODE {node_id}" if node_id else "",
            f"BUILD {build}" if build else "",
            PANEL_FOOTER,
        )
        if part
    )
    width = _tracked_width(meta, f_foot_small, 1.4)
    _tracked(
        draw,
        ((CANVAS_W - width) / 2, CANVAS_H - 42),
        meta,
        f_foot_small,
        (*conf["muted"], 190),
        1.4,
    )

    return _finalise(canvas)


def _finalise(canvas: Image.Image) -> bytes:
    import io

    out = canvas.convert("RGB")
    buffer = io.BytesIO()
    out.save(buffer, format="PNG", optimize=True)
    return buffer.getvalue()


def render_uptime_card(
    *,
    session_text: str = "0s",
    session_parts: Optional[Dict[str, str]] = None,
    session_started_text: str = "—",
    total_text: str = "0s",
    sessions: int = 0,
    pid: Optional[int] = None,
    running: bool = True,
    restarting: bool = False,
    days: Optional[List[Dict[str, Any]]] = None,
    uptime_pct: float = 0.0,
    theme: str = DEFAULT_THEME,
    node_id: str = "",
    build: str = "",
) -> bytes:
    """Render the `/uptime` card — one big session clock + supporting stats."""
    conf = THEMES.get(str(theme or "").lower(), THEMES[DEFAULT_THEME])
    canvas = _background(conf, UPTIME_H)
    _sparkles(canvas, conf, count=int(conf.get("sparkle_count", 12)))
    draw = ImageDraw.Draw(canvas)

    # ── header banner ────────────────────────────────────────────────────────
    if restarting:
        label, dot = "CYCLING", (251, 191, 36)
    elif running:
        label, dot = "ONLINE", (52, 211, 153)
    else:
        label, dot = "OFFLINE", (248, 113, 113)
    _header_banner(
        canvas,
        conf,
        (56, 22, CANVAS_W - 56, 118),
        PANEL_BRAND,
        "UPTIME  ·  NODE STATUS",
        label,
        dot,
        crest=PANEL_BRAND,
        radius=22,
    )

    # ── hero card: session clock ─────────────────────────────────────────────
    hero = (56, 132, CANVAS_W - 56, 324)
    _glass_card(canvas, hero, conf, radius=28, border_width=2)

    parts = session_parts or {"days": "00", "hours": "00", "minutes": "00", "seconds": "00"}
    blocks = [
        ("DAYS", parts["days"]),
        ("HOURS", parts["hours"]),
        ("MINUTES", parts["minutes"]),
        ("SECONDS", parts["seconds"]),
    ]
    f_big = _font("bold", 62)
    f_unit = _font("bold", 10)
    inner_w = hero[2] - hero[0]
    cell = inner_w // len(blocks)
    for index, (unit, value) in enumerate(blocks):
        cx = hero[0] + index * cell + cell // 2
        value_w = ImageDraw.Draw(Image.new("L", (4, 4))).textlength(value, font=f_big)
        _gradient_text(
            canvas,
            (int(cx - value_w / 2), 160),
            value,
            f_big,
            (*(conf["pink_num"][0] if index % 2 == 0 else conf["blue_num"][0]), 255),
            (*(conf["pink_num"][1] if index % 2 == 0 else conf["blue_num"][1]), 255),
        )
        label_w = _tracked_width(unit, f_unit, 2.0)
        _tracked(
            draw,
            (cx - label_w / 2, 234),
            unit,
            f_unit,
            (*conf["muted"], 235),
            2.0,
        )
        if index:
            divider_x = hero[0] + index * cell
            draw.line(
                [(divider_x, 168), (divider_x, 228)], fill=(*conf["muted"], 55), width=1
            )

    started_line = f"since {session_started_text}"
    started_w = _tracked_width(started_line.upper(), f_unit, 1.8)
    _tracked(
        draw,
        ((hero[0] + hero[2]) / 2 - started_w / 2, 268),
        started_line.upper(),
        f_unit,
        (*conf["muted"], 200),
        1.8,
    )

    # ── three metric cards ───────────────────────────────────────────────────
    f_label = _font("bold", 10)
    f_val = _font("bold", 30)
    metrics = [
        ("TOTAL ONLINE", total_text, conf["pink_num"]),
        ("SESSIONS", str(sessions), conf["blue_num"]),
        ("PID", f"#{pid}" if pid else "—", conf["pink_num"]),
    ]
    gap = 20
    margin = 56
    card_w = (CANVAS_W - margin * 2 - gap * (len(metrics) - 1)) // len(metrics)
    top = 344
    card_h = 112
    for index, (label, value, colours) in enumerate(metrics):
        x1 = margin + index * (card_w + gap)
        box = (x1, top, x1 + card_w, top + card_h)
        _glass_card(canvas, box, conf, radius=22, border_width=1)
        _tracked(draw, (x1 + 20, top + 20), label, f_label, (*conf["muted"], 235), 1.8)
        _gradient_text(
            canvas, (x1 + 18, top + 40), value, f_val, (*colours[0], 255), (*colours[1], 255)
        )

    # ── 7-day dot bar ────────────────────────────────────────────────────────
    strip_top = 474
    strip = (margin, strip_top, CANVAS_W - margin, strip_top + 76)
    _glass_card(canvas, strip, conf, radius=20, border_width=1)
    _tracked(draw, (strip[0] + 20, strip_top + 14), "LAST 7 DAYS", f_label, (*conf["muted"], 235), 1.8)
    pct_text = f"{uptime_pct:.1f}%"
    pct_w = ImageDraw.Draw(Image.new("L", (4, 4))).textlength(pct_text, font=_font("bold", 15))
    draw.text(
        (strip[2] - 20 - pct_w, strip_top + 12), pct_text, font=_font("bold", 15), fill=(*conf["blue_num"][1], 255)
    )

    rows = days or []
    dot_r = 8
    start_x = strip[0] + 30
    spacing = (strip[2] - strip[0] - 170) // max(1, len(rows))
    for index, row in enumerate(rows):
        fraction = float(row.get("fraction") or 0.0)
        cx = start_x + index * spacing + dot_r
        cy = strip_top + 40
        colour = conf["border"][0] if fraction >= 0.5 else (conf["border"][1] if fraction > 0 else conf["muted"])
        alpha = 235 if fraction > 0 else 70
        draw.ellipse((cx - dot_r, cy - dot_r, cx + dot_r, cy + dot_r), fill=(*colour, alpha))
        label = str(row.get("label") or "")
        label_w = _tracked_width(label, f_label, 1.0)
        _tracked(
            draw,
            (cx - label_w / 2, cy + dot_r + 4),
            label,
            f_label,
            (*conf["muted"], 200),
            1.0,
        )

    meta = " · ".join(
        part
        for part in (
            f"NODE {node_id}" if node_id else "",
            f"BUILD {build}" if build else "",
            f"SESSION {session_text}",
        )
        if part
    )
    meta_w = _tracked_width(meta, f_label, 1.4)
    _tracked(
        draw,
        ((CANVAS_W - meta_w) / 2, UPTIME_H - 20),
        meta,
        f_label,
        (*conf["muted"], 190),
        1.4,
    )

    return _finalise(canvas)


def render_preview(theme: str, **kwargs: Any) -> bytes:
    """Convenience wrapper used by the preview/theme picker."""
    return render_banner_panel(theme=theme, **kwargs)


def theme_names() -> List[str]:
    return list(THEMES.keys())


def sample_stats() -> Dict[str, Any]:
    return {
        "accounts_active": 9,
        "accounts_total": 9,
        "credits_usd": 0.19,
        "key_count": 2,
        "cpu_percent": 56.0,
        "ram_percent": 2.0,
        "ram_used_gb": 0.6,
        "ram_total_gb": 24.0,
        "running": True,
        "runtime_text": "12h 48m 11s",
        "node_id": hashlib.sha256(b"nexcord").hexdigest()[:8].upper(),
        "build": "banner-1.0",
    }
