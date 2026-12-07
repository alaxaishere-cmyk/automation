import io
import time
from functools import lru_cache
from pathlib import Path
from typing import Optional, Tuple

import psutil
from PIL import Image, ImageDraw, ImageFont

from accounts_manager import NeuraAccountsManager
from captchaly_manager import CaptchalyConfigManager, mask_api_key
from process_manager import VPSProcessManager

APP_ROOT = Path(__file__).resolve().parent
BG_PATH = APP_ROOT / "assets" / "nexcord_glass_bg.png"
LOGO_PATH = APP_ROOT / "assets" / "nexcord_logo.png"

CANVAS_W = 1280
CANVAS_H = 720

# Luxury Obsidian, Champagne Gold & Platinum Color System
GOLD_PRIMARY = (218, 180, 78)
GOLD_BRIGHT = (245, 215, 130)
GOLD_MUTED = (182, 152, 78)
PLATINUM = (226, 232, 240)
SLATE_TEXT = (148, 163, 184)
SLATE_DIM = (100, 116, 139)
PURE_WHITE = (255, 255, 255)

EMERALD = (52, 211, 153)
AMBER = (251, 191, 36)
RUBY = (248, 113, 113)

FONT_CANDIDATES_BOLD = [
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    "/usr/share/fonts/truetype/liberation2/LiberationSans-Bold.ttf",
    "/usr/share/fonts/TTF/DejaVuSans-Bold.ttf",
]
FONT_CANDIDATES_REG = [
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    "/usr/share/fonts/truetype/liberation2/LiberationSans-Regular.ttf",
    "/usr/share/fonts/TTF/DejaVuSans.ttf",
]
FONT_CANDIDATES_MONO = [
    "/usr/share/fonts/truetype/dejavu/DejaVuSansMono-Bold.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf",
    "/usr/share/fonts/TTF/DejaVuSansMono-Bold.ttf",
]


@lru_cache(maxsize=32)
def _load_font(kind: str, size: int) -> ImageFont.FreeTypeFont:
    candidates = (
        FONT_CANDIDATES_BOLD
        if kind == "bold"
        else (FONT_CANDIDATES_MONO if kind == "mono" else FONT_CANDIDATES_REG)
    )
    for path in candidates:
        if Path(path).is_file():
            try:
                return ImageFont.truetype(path, size)
            except Exception:
                continue
    return ImageFont.load_default(size=size)


def _draw_tracked_text(
    draw: ImageDraw.ImageDraw,
    xy: Tuple[float, float],
    text: str,
    font: ImageFont.FreeTypeFont,
    fill: Tuple[int, ...],
    tracking: float = 2.5,
) -> float:
    """Draw luxury wide-tracked uppercase typography and return total width."""
    x, y = xy
    start_x = x
    for idx, ch in enumerate(text):
        draw.text((x, y), ch, font=font, fill=fill)
        x += draw.textlength(ch, font=font)
        if idx < len(text) - 1:
            x += tracking
    return x - start_x


def _measure_tracked_text(
    draw: ImageDraw.ImageDraw,
    text: str,
    font: ImageFont.FreeTypeFont,
    tracking: float = 2.5,
) -> float:
    if not text:
        return 0.0
    total = sum(draw.textlength(ch, font=font) for ch in text)
    return total + tracking * max(0, len(text) - 1)


@lru_cache(maxsize=1)
def _build_static_chrome() -> Image.Image:
    """
    Pre-composite the brushed titanium-gold backdrop + 2x supersampled frosted
    dark-obsidian Bento glass cards so live renders stay under ~25ms.
    """
    if BG_PATH.is_file():
        base = Image.open(BG_PATH).convert("RGBA").resize(
            (CANVAS_W, CANVAS_H), Image.Resampling.LANCZOS
        )
    else:
        base = Image.new("RGBA", (CANVAS_W, CANVAS_H), (9, 11, 16, 255))

    # Draw glass cards at 2x resolution for sub-pixel silky-smooth rounded borders
    scale = 2
    hi = Image.new("RGBA", (CANVAS_W * scale, CANVAS_H * scale), (0, 0, 0, 0))
    hd = ImageDraw.Draw(hi)

    # Subtle outer luxury card frame
    hd.rounded_rectangle(
        (2 * scale, 2 * scale, (CANVAS_W - 3) * scale, (CANVAS_H - 3) * scale),
        radius=28 * scale,
        outline=(218, 180, 78, 78),
        width=2 * scale,
    )

    # Header hairline divider (x=48..1232, y=132)
    hd.line(
        (48 * scale, 132 * scale, 1232 * scale, 132 * scale),
        fill=(218, 180, 78, 55),
        width=1 * scale,
    )

    # 4 Bento Frosted Obsidian-Glass Cards:
    # Row 1: Runtime (48, 156, 624, 418) | Captchaly Vault (656, 156, 1232, 418)
    # Row 2: CPU Gauge (48, 444, 624, 650) | Memory Gauge (656, 444, 1232, 650)
    bento_boxes = [
        (48, 156, 624, 418, (255, 255, 255, 36)),
        (656, 156, 1232, 418, (218, 180, 78, 82)),  # Highlighted gold rim on Vault card
        (48, 444, 624, 650, (255, 255, 255, 34)),
        (656, 444, 1232, 650, (255, 255, 255, 34)),
    ]

    for x1, y1, x2, y2, rim_col in bento_boxes:
        box_hi = (x1 * scale, y1 * scale, x2 * scale, y2 * scale)
        # Deep frosted obsidian fill
        hd.rounded_rectangle(
            box_hi,
            radius=22 * scale,
            fill=(11, 13, 19, 212),
            outline=rim_col,
            width=1 * scale + 1,
        )
        # Subtle top specular inner highlight strip
        hd.line(
            ((x1 + 24) * scale, (y1 + 1) * scale, (x2 - 24) * scale, (y1 + 1) * scale),
            fill=(255, 245, 215, 58),
            width=1 * scale,
        )

    glass_layer = hi.resize((CANVAS_W, CANVAS_H), Image.Resampling.LANCZOS)
    composed = Image.alpha_composite(base, glass_layer)

    # Paste rounded Nexcord Platinum-Gold 'N' crest in top-left header
    if LOGO_PATH.is_file():
        logo_size = 64
        logo_img = Image.open(LOGO_PATH).convert("RGBA").resize(
            (logo_size, logo_size), Image.Resampling.LANCZOS
        )
        mask_hi = Image.new("L", (logo_size * 2, logo_size * 2), 0)
        ImageDraw.Draw(mask_hi).rounded_rectangle(
            (0, 0, logo_size * 2 - 1, logo_size * 2 - 1), radius=16 * 2, fill=255
        )
        mask = mask_hi.resize((logo_size, logo_size), Image.Resampling.LANCZOS)
        composed.paste(logo_img, (48, 38), mask)

        # Gold border around crest
        crest_overlay = Image.new("RGBA", (CANVAS_W, CANVAS_H), (0, 0, 0, 0))
        cd = ImageDraw.Draw(crest_overlay)
        cd.rounded_rectangle(
            (48, 38, 48 + logo_size, 38 + logo_size),
            radius=16,
            outline=(218, 180, 78, 120),
            width=1,
        )
        composed = Image.alpha_composite(composed, crest_overlay)

    # Static Brand Typography
    draw = ImageDraw.Draw(composed)
    f_brand = _load_font("bold", 24)
    f_sub = _load_font("bold", 12)
    f_card_hdr = _load_font("bold", 13)
    f_footer = _load_font("bold", 12)

    _draw_tracked_text(
        draw,
        (130, 44),
        "NEXCORD DIGITAL SERVICE",
        f_brand,
        PURE_WHITE,
        tracking=3.0,
    )
    _draw_tracked_text(
        draw,
        (131, 78),
        "ENTERPRISE CLOUD SUITE  •  BLACK EDITION",
        f_sub,
        GOLD_MUTED,
        tracking=2.2,
    )

    # Card Headers
    _draw_tracked_text(draw, (78, 182), "CLOUD RUNTIME", f_card_hdr, SLATE_TEXT, tracking=2.4)
    _draw_tracked_text(draw, (686, 182), "CAPTCHALY VAULT", f_card_hdr, GOLD_PRIMARY, tracking=2.4)
    _draw_tracked_text(draw, (218, 474), "PROCESSOR ENGINE", f_card_hdr, SLATE_TEXT, tracking=2.2)
    _draw_tracked_text(draw, (826, 474), "MEMORY ALLOCATION", f_card_hdr, SLATE_TEXT, tracking=2.2)

    # Bottom Signature Bar
    _draw_tracked_text(
        draw,
        (50, 678),
        "NEXCORD VIP INFRASTRUCTURE",
        f_footer,
        SLATE_DIM,
        tracking=2.0,
    )

    # Pre- apply outer rounded corner mask so image corners look sleek in Discord chat
    outer_mask_hi = Image.new("L", (CANVAS_W * 2, CANVAS_H * 2), 0)
    ImageDraw.Draw(outer_mask_hi).rounded_rectangle(
        (0, 0, CANVAS_W * 2 - 1, CANVAS_H * 2 - 1), radius=28 * 2, fill=255
    )
    outer_mask = outer_mask_hi.resize((CANVAS_W, CANVAS_H), Image.Resampling.LANCZOS)
    final_static = Image.new("RGBA", (CANVAS_W, CANVAS_H), (0, 0, 0, 0))
    final_static.paste(composed, (0, 0), outer_mask)
    return final_static


def _draw_ring_gauge(
    target: Image.Image,
    center: Tuple[int, int],
    radius: int,
    percent: float,
    arc_color: Tuple[int, int, int],
) -> None:
    """Draw a 2x supersampled circular ring gauge with centered percentage."""
    clamped = max(0.0, min(100.0, percent))
    size = (radius + 14) * 2
    hi = Image.new("RGBA", (size * 2, size * 2), (0, 0, 0, 0))
    hd = ImageDraw.Draw(hi)

    pad = 14 * 2
    bbox = (pad, pad, size * 2 - pad, size * 2 - pad)
    stroke = 11 * 2

    # Background circular track
    hd.arc(bbox, start=135, end=405, fill=(38, 44, 58, 230), width=stroke)

    # Active progress sweep (270-degree sweep from 135 deg to 405 deg)
    if clamped > 0.5:
        sweep = max(6.0, (clamped / 100.0) * 270.0)
        hd.arc(
            bbox,
            start=135,
            end=135 + sweep,
            fill=(*arc_color, 255),
            width=stroke,
        )

    smooth_ring = hi.resize((size, size), Image.Resampling.LANCZOS)
    cx, cy = center
    target.alpha_composite(smooth_ring, (cx - size // 2, cy - size // 2))

    draw = ImageDraw.Draw(target)
    f_pct = _load_font("bold", 25)
    pct_txt = f"{clamped:.0f}%"
    tw = draw.textlength(pct_txt, font=f_pct)
    draw.text((cx - tw / 2, cy - 15), pct_txt, font=f_pct, fill=PURE_WHITE)


def _draw_pill(
    overlay_hi: ImageDraw.ImageDraw,
    scale: int,
    box: Tuple[int, int, int, int],
    fill: Tuple[int, int, int, int],
    outline: Tuple[int, int, int, int],
    radius: int = 14,
) -> None:
    x1, y1, x2, y2 = box
    overlay_hi.rounded_rectangle(
        (x1 * scale, y1 * scale, x2 * scale, y2 * scale),
        radius=radius * scale,
        fill=fill,
        outline=outline,
        width=1 * scale + 1,
    )


def _format_hms_parts(manager: VPSProcessManager) -> Tuple[str, str, str]:
    if manager.started_at is None or not manager.is_running:
        if manager.started_at is not None and manager.ended_at is not None:
            elapsed = max(0, int(manager.ended_at - manager.started_at))
        else:
            elapsed = 0
    else:
        elapsed = max(0, int(time.time() - manager.started_at))

    h, rem = divmod(elapsed, 3600)
    m, s = divmod(rem, 60)
    return f"{h:02d}", f"{m:02d}", f"{s:02d}"


def render_dashboard_png_bytes(
    manager: VPSProcessManager,
    captchaly: Optional[CaptchalyConfigManager] = None,
    restarting: bool = False,
    accounts_mgr: Optional[NeuraAccountsManager] = None,
) -> bytes:
    """Render the live Retina Bento-Glass Nexcord Dashboard to PNG bytes."""
    frame = _build_static_chrome().copy()

    # Dynamic vector layer at 2x supersampling for crisp pills & progress bars
    scale = 2
    vec_hi = Image.new("RGBA", (CANVAS_W * scale, CANVAS_H * scale), (0, 0, 0, 0))
    vd = ImageDraw.Draw(vec_hi)
    measure_draw = ImageDraw.Draw(frame)

    # 1. Determine Live System State
    if restarting:
        state_label = "CYCLING RUNTIME"
        state_rgb = AMBER
        state_bg = (251, 191, 36, 30)
        state_border = (251, 191, 36, 135)
    elif manager.is_running:
        state_label = "SYSTEM OPERATIONAL"
        state_rgb = EMERALD
        state_bg = (16, 185, 129, 30)
        state_border = (52, 211, 153, 145)
    elif manager.stopped_by_user:
        state_label = "INSTANCE OFFLINE"
        state_rgb = RUBY
        state_bg = (239, 68, 68, 30)
        state_border = (248, 113, 113, 135)
    elif manager.exit_code is not None and manager.exit_code != 0:
        state_label = f"HALTED  •  EXIT {manager.exit_code}"
        state_rgb = RUBY
        state_bg = (239, 68, 68, 30)
        state_border = (248, 113, 113, 135)
    else:
        state_label = "STANDBY  •  ARMED"
        state_rgb = GOLD_BRIGHT
        state_bg = (218, 180, 78, 28)
        state_border = (218, 180, 78, 130)

    f_status = _load_font("bold", 13)
    label_w = _measure_tracked_text(measure_draw, state_label, f_status, tracking=2.0)
    pill_w = int(label_w + 58)
    pill_x1 = 1232 - pill_w
    pill_y1, pill_x2, pill_y2 = 48, 1232, 92
    _draw_pill(vd, scale, (pill_x1, pill_y1, pill_x2, pill_y2), state_bg, state_border, radius=22)

    # Status dot with outer halo
    dot_cx, dot_cy = pill_x1 + 24, 70
    vd.ellipse(
        ((dot_cx - 9) * scale, (dot_cy - 9) * scale, (dot_cx + 9) * scale, (dot_cy + 9) * scale),
        fill=(*state_rgb, 55),
    )
    vd.ellipse(
        ((dot_cx - 5) * scale, (dot_cy - 5) * scale, (dot_cx + 5) * scale, (dot_cy + 5) * scale),
        fill=(*state_rgb, 255),
    )

    # 2. PID / Node Pill on Runtime Card (top-right of Left Card)
    f_badge = _load_font("bold", 12)
    pid_txt = f"PID #{manager.pid}" if (manager.is_running and manager.pid) else "NODE READY"
    pid_w = int(measure_draw.textlength(pid_txt, font=f_badge) + 28)
    _draw_pill(
        vd,
        scale,
        (594 - pid_w, 176, 594, 206),
        (255, 255, 255, 16),
        (255, 255, 255, 42),
        radius=10,
    )

    # Bottom sub-pills inside Runtime Card
    _draw_pill(
        vd,
        scale,
        (78, 356, 326, 392),
        (218, 180, 78, 22),
        (218, 180, 78, 72),
        radius=11,
    )
    _draw_pill(
        vd,
        scale,
        (340, 356, 594, 392),
        (52, 211, 153, 18),
        (52, 211, 153, 68),
        radius=11,
    )

    # 3. Captchaly Vault Card Pills & Progress Bar (Right Card)
    pool_count = len(captchaly.pool) if captchaly else 0
    total_usd = captchaly.total_pool_credits() if captchaly else 0.0
    active_entry = captchaly.get_active_entry() if captchaly else None

    vault_badge_txt = f"{pool_count} ACTIVE KEYS  •  UNLIMITED" if pool_count != 1 else "1 ACTIVE KEY  •  UNLIMITED"
    vb_w = int(measure_draw.textlength(vault_badge_txt, font=f_badge) + 28)
    _draw_pill(
        vd,
        scale,
        (1202 - vb_w, 176, 1202, 206),
        (218, 180, 78, 26),
        (218, 180, 78, 95),
        radius=10,
    )

    # Active key credit progress bar (x=686..1202, y=372..388)
    bar_x1, bar_y1, bar_x2, bar_y2 = 686, 372, 1202, 388
    vd.rounded_rectangle(
        (bar_x1 * scale, bar_y1 * scale, bar_x2 * scale, bar_y2 * scale),
        radius=8 * scale,
        fill=(32, 37, 49, 235),
    )
    if active_entry is not None:
        key_bal = active_entry.balance if active_entry.balance is not None else 0.10
        # Normalize against $0.10 standard free credit grant (clamped 5%..100% when funded)
        ratio = max(0.06, min(1.0, key_bal / 0.10))
        fill_x2 = int(bar_x1 + (bar_x2 - bar_x1) * ratio)
        vd.rounded_rectangle(
            (bar_x1 * scale, bar_y1 * scale, fill_x2 * scale, bar_y2 * scale),
            radius=8 * scale,
            fill=(*GOLD_PRIMARY, 255),
        )

    # Composite supersampled vector pills & bars onto frame
    frame.alpha_composite(vec_hi.resize((CANVAS_W, CANVAS_H), Image.Resampling.LANCZOS))

    # 4. Hardware Telemetry Readings + Circular Ring Gauges
    try:
        cpu_pct = psutil.cpu_percent(interval=None)
        cores = psutil.cpu_count(logical=True) or 1
    except Exception:
        cpu_pct, cores = 4.0, 1

    try:
        mem = psutil.virtual_memory()
        mem_pct = mem.percent
        used_gb = mem.used / (1024 ** 3)
        total_gb = mem.total / (1024 ** 3)
    except Exception:
        mem_pct, used_gb, total_gb = 25.0, 1.0, 4.0

    _draw_ring_gauge(frame, center=(132, 547), radius=56, percent=cpu_pct, arc_color=GOLD_PRIMARY)
    _draw_ring_gauge(frame, center=(740, 547), radius=56, percent=mem_pct, arc_color=EMERALD)

    # 5. Draw Crisp Dynamic Typography
    draw = ImageDraw.Draw(frame)
    _draw_tracked_text(
        draw,
        (pill_x1 + 40, 62),
        state_label,
        f_status,
        state_rgb,
        tracking=2.0,
    )

    # PID badge text
    draw.text((594 - pid_w + 14, 183), pid_txt, font=f_badge, fill=PLATINUM)

    # Giant Tabular Uptime Clock (Left Hero Card)
    hh, mm, ss = _format_hms_parts(manager)
    f_clock = _load_font("mono", 54)
    f_unit = _load_font("bold", 11)
    clock_str = f"{hh} : {mm} : {ss}"
    draw.text((78, 240), clock_str, font=f_clock, fill=PURE_WHITE)
    _draw_tracked_text(draw, (86, 312), "HOURS", f_unit, SLATE_DIM, tracking=2.0)
    _draw_tracked_text(draw, (242, 312), "MINUTES", f_unit, SLATE_DIM, tracking=2.0)
    _draw_tracked_text(draw, (414, 312), "SECONDS", f_unit, SLATE_DIM, tracking=2.0)

    # Runtime sub-pills text (dead-centered inside each pill)
    f_pill = _load_font("bold", 13)
    if accounts_mgr is not None:
        en_cnt, tot_cnt = accounts_mgr.counts()
        if tot_cnt == 0:
            p1_txt = "Accounts: 0 IDs Added"
        elif en_cnt == tot_cnt:
            p1_txt = f"Accounts: {en_cnt} Active IDs" if en_cnt != 1 else "Accounts: 1 Active ID"
        else:
            p1_txt = f"Accounts: {en_cnt} / {tot_cnt} Active"
    else:
        p1_txt = "Smart-Pilot: n / Enter"
    p1_w = draw.textlength(p1_txt, font=f_pill)
    draw.text((78 + (248 - p1_w) / 2, 366), p1_txt, font=f_pill, fill=GOLD_BRIGHT)

    p2_txt = "1m Balance Check: ON"
    p2_w = draw.textlength(p2_txt, font=f_pill)
    draw.text((340 + (254 - p2_w) / 2, 366), p2_txt, font=f_pill, fill=EMERALD)

    # Captchaly Vault Card Text (Right Hero Card)
    draw.text((1202 - vb_w + 14, 183), vault_badge_txt, font=f_badge, fill=GOLD_BRIGHT)

    f_vault_big = _load_font("bold", 52)
    f_vault_sub = _load_font("bold", 16)
    f_vault_sm = _load_font("bold", 13)

    if pool_count == 0:
        draw.text((686, 244), "$0.00", font=f_vault_big, fill=SLATE_TEXT)
        draw.text((870, 268), "•  0 Solves Queued", font=f_vault_sub, fill=SLATE_DIM)
        draw.text(
            (686, 342),
            "Vault Empty — Click 'API Keys' below to add unlimited keys",
            font=f_vault_sm,
            fill=SLATE_TEXT,
        )
    else:
        est_solves = int(round(total_usd / 0.001))
        usd_str = f"${total_usd:.2f}"
        draw.text((686, 242), usd_str, font=f_vault_big, fill=PURE_WHITE)
        usd_w = draw.textlength(usd_str, font=f_vault_big)
        draw.text(
            (686 + usd_w + 20, 268),
            f"•  ~{est_solves:,} Solves Queued",
            font=f_vault_sub,
            fill=GOLD_BRIGHT,
        )

        act_mask = mask_api_key(active_entry.key) if active_entry else "NONE"
        act_bal_str = (
            f"${active_entry.balance:.2f} / $0.10"
            if (active_entry and active_entry.balance is not None)
            else "Verified Active"
        )
        draw.text(
            (686, 342),
            f"Active Key: {act_mask}",
            font=f_vault_sm,
            fill=PLATINUM,
        )
        ab_w = draw.textlength(act_bal_str, font=f_vault_sm)
        draw.text((1202 - ab_w, 342), act_bal_str, font=f_vault_sm, fill=GOLD_BRIGHT)

    # Row 2: Processor Card Text
    f_hw_big = _load_font("bold", 30)
    f_hw_sub = _load_font("reg", 15)
    core_word = "1 vCPU Core" if cores == 1 else f"{cores} vCPU Cores"
    draw.text((218, 506), core_word, font=f_hw_big, fill=PURE_WHITE)
    cpu_health = "Optimal Load" if cpu_pct < 75 else "High Compute Load"
    draw.text(
        (218, 554),
        f"Dedicated Cloud Node  •  {cpu_health}",
        font=f_hw_sub,
        fill=SLATE_TEXT,
    )

    # Row 2: Memory Card Text
    draw.text(
        (826, 506),
        f"{used_gb:.1f} / {total_gb:.1f} GB",
        font=f_hw_big,
        fill=PURE_WHITE,
    )
    mem_health = "Healthy Headroom" if mem_pct < 80 else "High Allocation"
    draw.text(
        (826, 554),
        f"Allocated Cloud RAM  •  {mem_health}",
        font=f_hw_sub,
        fill=SLATE_TEXT,
    )

    # Bottom right timestamp & auto-pilot/auto-purge indicator
    f_foot = _load_font("bold", 12)
    right_foot = (
        f"SMART-PILOT: ON  •  AUTO-PURGE $0.00: ON  •  {time.strftime('%H:%M:%S UTC', time.gmtime())}"
    )
    rf_w = _measure_tracked_text(draw, right_foot, f_foot, tracking=1.6)
    _draw_tracked_text(
        draw,
        (1230 - rf_w, 678),
        right_foot,
        f_foot,
        SLATE_DIM,
        tracking=1.6,
    )

    buf = io.BytesIO()
    frame.save(buf, format="PNG", compress_level=1)
    return buf.getvalue()
