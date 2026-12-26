import asyncio
import hashlib
import io
import json
import logging
import os
import re
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple

import discord
import psutil
from discord import app_commands
from discord.ext import commands
from dotenv import load_dotenv

from accounts_manager import (
    NeuraAccountsManager,
    extract_user_id_from_token,
    mask_discord_token,
)
from backup_manager import BackupBundle, create_backup_zip, restore_backup_zip
from captchaly_manager import (
    CaptchalyConfigManager,
    RotationResult,
    detect_neuraself_dir,
    mask_api_key,
    parse_bulk_keys,
)
from banner_panel import DEFAULT_THEME as DEFAULT_PANEL_THEME
from banner_panel import THEMES as BANNER_THEMES
from banner_panel import render_banner_panel
from banner_panel import render_uptime_card
from dashboard_renderer import render_dashboard_png_bytes
from uptime_tracker import UptimeTracker, format_duration
from owo_logger import (
    OWO_BOT_ID,
    OwologsStore,
    normalise_dm_event,
    parse_transfer,
    read_dm_events,
)
from process_manager import (
    DEFAULT_TARGET_COMMAND,
    VPSProcessManager,
    ANSI_ESCAPE_RE,
)
from verify_guard_feed import (
    EVENT_LABELS,
    VerifyGuardStore,
    event_key,
    normalise_event,
)
import cowoncy_client
import animal_prices
import bulk_ops
import panel_ui
import web_tunnel
import captcha_providers
import owo_cookies

load_dotenv()

# Prime psutil CPU counter so subsequent non-blocking calls return instant readings
psutil.cpu_percent(interval=None)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger("nexcord_bot")

# Brand Identity — Nexcord Digital Service
BRAND_NAME = "Nexcord Digital Service"
PANEL_BUILD = "banner-1.1"
# Public name of the grind engine. Filesystem paths and the systemd unit keep
# their original names on purpose (renaming them would break existing VPSes).
ENGINE_BRAND = os.getenv("ENGINE_BRAND", "Blueodes")
APP_ROOT = Path(__file__).resolve().parent
LOCAL_LOGO_PATH = APP_ROOT / "assets" / "nexcord_logo.png"
AVATAR_HASH_FILE = APP_ROOT / ".nexcord_avatar.sha256"
DASHBOARD_FILENAME = "nexcord_suite.png"

NEXCORD_LOGO_URL = (
    "https://raw.githubusercontent.com/alaxaishere-cmyk/automation/main/assets/nexcord_logo.png?v=2"
)
NEXCORD_BANNER_URL = (
    "https://raw.githubusercontent.com/alaxaishere-cmyk/automation/main/assets/nexcord_banner.png?v=2"
)

# Check active Captchaly API key balance every 60 seconds (1 minute)
POOL_CHECK_INTERVAL_SEC = 60.0
# Refresh graphical dashboard image smoothly every 45s while running (instant on state/key change)
PANEL_IMAGE_REFRESH_SEC = 45.0
# Periodic Auto-DM Backup check interval (every 6 hours when vault data changes)
AUTO_BACKUP_INTERVAL_SEC = 6 * 3600.0

# Minimalist Black-Card Luxury Palette (Brushed Champagne Gold, Platinum, Velvet Ruby)
COLOR_ONLINE = 0xD4AF37      # Brushed Champagne Gold
COLOR_RESTARTING = 0xF59E0B  # Warm Royal Amber
COLOR_STOPPED = 0xDC2626     # Deep Velvet Ruby
COLOR_STANDBY = 0xA1A1AA     # Brushed Titanium Platinum
COLOR_COMPLETED = 0xD4AF37   # Brushed Champagne Gold

# ── Captcha solve → private DM notifier ──────────────────────────────────────
CAPTCHA_DM_DEFAULT_USER_ID = 1556361490456649798
CAPTCHA_DM_POLL_SEC = 2.0
CAPTCHA_DM_DEDUPE_SEC = 4.0
CAPTCHA_DM_MAX_PER_BATCH = 6

# ── Cookie expiry → Accept / Reject DM ──────────────────────────────────────
# Guard/panel ke beech decision: data/owo_cookie_policy.json (owo_cookies.py).
COOKIE_WATCH_SEC = 300          # har 5 min TTL check


def _int_env(name: str, default: int) -> int:
    try:
        return int(str(os.getenv(name, "") or default).strip())
    except (TypeError, ValueError):
        return default


# Sliding TTL keep-alive: cookie ko har N minute probe karke zinda rakho
# (0 = band). Isse cookie apni asli OwO validity tak chalti hai.
COOKIE_KEEPALIVE_MIN = _int_env("COOKIE_KEEPALIVE_MIN", 60)
WEB_PORT = _int_env("WEB_PORT", 8000)
WEB_URL_TTL_MIN = _int_env("WEB_URL_TTL_MIN", 55)
WEB_TUNNEL_CMD = os.getenv("WEB_TUNNEL_CMD", "").strip()
# Bulk OwO actions (`!sell all` / `!lb all` / `!wc all`)
BULK_TIMEOUT_SEC = _int_env("BULK_TIMEOUT_SEC", 900)
BULK_GAP_SEC = float(os.getenv("BULK_GAP_SEC", "6") or 6)
ZOO_TIMEOUT_SEC = _int_env("ZOO_TIMEOUT_SEC", 600)
# `!stock`: kitne ghante purana data stale mana jaye, aur stale hone par khud live fetch
STOCK_STALE_HOURS = float(os.getenv("STOCK_STALE_HOURS", "6") or 6)
STOCK_AUTO_LIVE = str(os.getenv("STOCK_AUTO_LIVE", "1")).strip().lower() not in (
    "0", "false", "no", "off",
)
COOKIE_PROMPT_TTL_SEC = 1800    # 30 min bache to DM
COOKIE_PROMPT_RESEND_SEC = 3 * 3600  # ek hi cookie ke liye reminder gap
COOKIE_PROMPT_MAX_PER_CYCLE = 3      # ek baar mei itne se zyada DM nahi

# ── Cowoncy (!stock / !give) ────────────────────────────────────────────────
GIVE_RESERVE = int(os.getenv("GIVE_RESERVE", "1000") or 1000)          # per account
GIVE_MAX_TOTAL = int(os.getenv("GIVE_MAX_TOTAL", "5000000") or 5_000_000)
GIVE_MIN = int(os.getenv("GIVE_MIN", "10") or 10)
GIVE_TIMEOUT_SEC = int(os.getenv("GIVE_TIMEOUT_SEC", "900") or 900)
STOCK_TIMEOUT_SEC = int(os.getenv("STOCK_TIMEOUT_SEC", "75") or 75)

# Lines NeuraSelf / blue-toolkit print the instant a captcha is solved.
IMAGE_SOLVE_RE = re.compile(
    # "Captcha solved: abcde" / "AI Solver Answer: abcde" (colon or dash required)
    r"(?:captcha\s+solved|ai\s+solver\s+answer)\s*[:\-]\s*([a-zA-Z]{3,14})"
    # "Captcha solved abcde" — bare 5-letter answer only, so words like
    # "successfully" are never mistaken for a captcha code.
    r"|captcha\s+solved\s+([a-zA-Z]{5})\b",
    re.IGNORECASE,
)
LINK_SOLVE_RE = re.compile(
    r"captcha\s+verified\s+successfully"
    r"|captchaly\s+solved"
    r"|hcaptcha\s+solved\s+successfully"
    r"|captcha\s+solved\s+successfully"
    r"|verified\s+detected\s+in\s+dm",
    re.IGNORECASE,
)
# Lines that contain "captcha solved" as part of a summary/stat, not a real solve.
CAPTCHA_NOISE_RE = re.compile(
    r"total\s+solved|solved\s+captchas\s*[:=]|success\s+rate|accuracy|\d+\s*/\s*\d+",
    re.IGNORECASE,
)


def strip_ansi(text: str) -> str:
    """Remove ANSI/OSC escape sequences and carriage returns from log text."""
    return ANSI_ESCAPE_RE.sub("", str(text or "")).replace("\r", "")


def extract_captcha_events(lines: List[str]) -> List[dict]:
    """Turn raw terminal lines into captcha-solve events.

    Returns a list of dicts: {"kind": "image"|"link", "code": str|None, "line": str}.
    Pure function so it can be unit-tested without a live process.
    """
    events: List[dict] = []
    for raw in lines or []:
        line = strip_ansi(raw or "").strip()
        if not line or len(line) > 400:
            continue
        if CAPTCHA_NOISE_RE.search(line):
            continue
        m = IMAGE_SOLVE_RE.search(line)
        if m:
            code = (m.group(1) or m.group(2) or "").lower()
            events.append({"kind": "image", "code": code, "line": line})
            continue
        if LINK_SOLVE_RE.search(line):
            events.append({"kind": "link", "code": None, "line": line})
    return events


def _parse_allowed_users(raw: str) -> Set[int]:
    result: Set[int] = set()
    for part in (raw or "").split(","):
        part = part.strip()
        if part.isdigit():
            result.add(int(part))
    return result


# ── owner-only access ───────────────────────────────────────────────────────
# The Discord accounts that own this node. Override with OWNER_IDS in .env
# (comma separated). The Discord *application* owner is always allowed too.
DEFAULT_OWNER_IDS: Set[int] = {1556361490456649798, 696807438820835369, 1413976491439554631}
DENIED_LOG_FILENAME = "access_denied.jsonl"


def _parse_bool(raw: Optional[str], default: bool = True) -> bool:
    if raw is None or raw.strip() == "":
        return default
    return raw.strip().lower() in ("1", "true", "yes", "y", "on")


def _format_clock_uptime(manager: VPSProcessManager) -> str:
    if manager.started_at is None or not manager.is_running:
        if manager.started_at is not None and manager.ended_at is not None:
            elapsed = max(0, int(manager.ended_at - manager.started_at))
            h, rem = divmod(elapsed, 3600)
            m, s = divmod(rem, 60)
            return f"{h:02d}h {m:02d}m {s:02d}s"
        return "00h 00m 00s"

    elapsed = max(0, int(time.time() - manager.started_at))
    h, rem = divmod(elapsed, 3600)
    m, s = divmod(rem, 60)
    return f"{h:02d}h {m:02d}m {s:02d}s"


def _get_vps_telemetry() -> tuple[str, str]:
    try:
        cpu_pct = psutil.cpu_percent(interval=None)
        cores = psutil.cpu_count(logical=True) or 1
        cpu_str = f"`{cpu_pct:.0f}% · {cores} vCPU`"
    except Exception:
        cpu_str = "`— · vCPU`"

    try:
        mem = psutil.virtual_memory()
        used_gb = mem.used / (1024 ** 3)
        total_gb = mem.total / (1024 ** 3)
        mem_str = f"`{used_gb:.1f} / {total_gb:.1f} GB`"
    except Exception:
        mem_str = "`— / — GB`"

    return cpu_str, mem_str


def build_toast_embed(title: str, description: str, color: int) -> discord.Embed:
    embed = discord.Embed(
        title=title,
        description=description,
        color=discord.Color(color),
    )
    embed.set_author(
        name="NEXCORD DIGITAL SERVICE",
        icon_url=NEXCORD_LOGO_URL,
    )
    return embed


def build_backup_embed(bundle: BackupBundle, auto_dm: bool = False) -> discord.Embed:
    tag = "Auto-Saved Cloud Snapshot" if auto_dm else "Portable Cloud Migration Snapshot"
    desc = (
        f"**{tag}**\n"
        f"• Discord Accounts: **`{bundle.accounts_enabled}/{bundle.accounts_total} Active IDs`**\n"
        f"• Captchaly Vault: **`{bundle.captchaly_keys_count} Key(s)`** (`${bundle.captchaly_total_usd:.2f}`)\n"
        f"• Config & Settings Files: **`{bundle.file_count} File(s)`**\n\n"
        "**How to Restore on Any New VPS in 5 Seconds:**\n"
        "1. Run `/restore` and upload this `.zip` file — **OR**\n"
        "2. Simply **Reply `!restore`** directly to this backup message!"
    )
    return build_toast_embed("Nexcord Cloud Backup Ready", desc, COLOR_ONLINE)


def build_accounts_status_embed(
    accounts_mgr: NeuraAccountsManager,
    headline_note: Optional[str] = None,
) -> discord.Embed:
    accounts = accounts_mgr.load_accounts()
    total = len(accounts)
    enabled = sum(1 for a in accounts if a.get("enabled", True))
    default_chans = accounts_mgr.get_default_channels()

    if total == 0:
        parts = []
        if headline_note:
            parts.append(headline_note)
        parts.append(
            "No Discord IDs / Tokens are currently saved in `accounts.json`.\n"
            "Click **➕ Add IDs / Tokens** below to paste 1 or 20+ tokens — or run **`/restore`** if migrating from an old VPS!"
        )
        return build_toast_embed(
            "Nexcord Account Vault  •  0 IDs Saved",
            "\n\n".join(parts),
            COLOR_STANDBY,
        )

    preview_limit = 20
    rows = []
    for idx, acc in enumerate(accounts[:preview_limit], start=1):
        name = str(acc.get("name") or f"acc{idx}")[:11]
        masked_tok = mask_discord_token(str(acc.get("token", "")))
        chans = acc.get("channels") or []
        ch_count = len(chans) if isinstance(chans, list) else 0
        ch_txt = f"{ch_count} ch" if ch_count > 0 else "no-ch"
        status_txt = "● ON " if acc.get("enabled", True) else "○ OFF"
        rows.append(f"#{idx:02d}  {name:<11}  {masked_tok:<12}  {ch_txt:<5}  {status_txt}")

    if total > preview_limit:
        rows.append(f"...  +{total - preview_limit} more account(s) saved")

    table_block = "```text\n" + "\n".join(rows) + "\n```"
    chan_preview = (
        ", ".join(f"`{c}`" for c in default_chans[:3])
        + (f" *(+{len(default_chans) - 3} more)*" if len(default_chans) > 3 else "")
        if default_chans
        else "`Not set yet — click Set Channels`"
    )
    summary_line = (
        f"Saved IDs: **`{enabled} Active / {total} Total`**  ·  "
        f"Auto-DM Backup: **`ON`**\n"
        f"Default Grind Channel(s): {chan_preview}"
    )

    sections = []
    if headline_note:
        sections.append(headline_note)
    sections.append(summary_line)
    sections.append(table_block)

    return build_toast_embed(
        f"Nexcord Account Vault  •  {enabled}/{total} Active ID(s)",
        "\n\n".join(sections),
        COLOR_ONLINE,
    )


def build_pool_status_embed(
    captchaly: CaptchalyConfigManager,
    headline_note: Optional[str] = None,
) -> discord.Embed:
    entries = captchaly.pool
    total = len(entries)
    total_usd = captchaly.total_pool_credits()
    est_solves = int(round(total_usd / 0.001))

    if total == 0:
        desc_parts = []
        if headline_note:
            desc_parts.append(headline_note)
        desc_parts.append(
            "No active Captchaly API keys are currently queued in the vault.\n"
            "Click **➕ Add Unlimited Keys** below to paste as many `$0.10` API keys as you want "
            "(checked every 1m — `$0.00` keys auto-remove themselves automatically)."
        )
        return build_toast_embed(
            "Captchaly Unlimited Vault  •  0 Keys Queued",
            "\n\n".join(desc_parts),
            COLOR_STANDBY,
        )

    preview_limit = 20
    rows = []
    for idx, entry in enumerate(entries[:preview_limit], start=1):
        masked = mask_api_key(entry.key)
        bal_txt = f"${entry.balance:.2f}" if entry.balance is not None else "  —  "
        badge = "● ACTIVE" if entry.status == "active" else "○ QUEUED"
        rows.append(f"#{idx:02d}  {masked:<10}  {bal_txt:>6}   {badge}")

    if total > preview_limit:
        rows.append(f"...  +{total - preview_limit} more funded key(s) queued")

    table_block = "```text\n" + "\n".join(rows) + "\n```"
    summary_line = (
        f"Active Queue: **`{total} Key(s)`** *(Unlimited)*  ·  "
        f"Total Credits: **`${total_usd:.2f}`** *(~{est_solves:,} solves)*\n"
        f"Auto-Check: **`Every 1m`**  ·  Empty (`$0.00`) Keys: **`Auto-Removed`**"
    )

    desc_sections = []
    if headline_note:
        desc_sections.append(headline_note)
    desc_sections.append(summary_line)
    desc_sections.append(table_block)

    return build_toast_embed(
        f"Captchaly Unlimited Vault  •  {total} Active Key(s)",
        "\n\n".join(desc_sections),
        COLOR_ONLINE,
    )


def build_panel_embed(
    manager: VPSProcessManager,
    captchaly: Optional[CaptchalyConfigManager] = None,
    bot_user: Optional[discord.ClientUser] = None,
    restarting: bool = False,
) -> discord.Embed:
    """Fallback clean embed if graphical renderer is ever bypassed."""
    if restarting:
        status_line = "🟡 **Rebooting**  ·  Cycling Cloud Runtime"
        status_pill = "`REBOOTING`"
        color = COLOR_RESTARTING
    elif manager.is_running:
        status_line = "🟢 **Operational**  ·  1m Balance Watchdog Active"
        status_pill = "`ONLINE`"
        color = COLOR_ONLINE
    elif manager.stopped_by_user:
        status_line = "🔴 **Offline**  ·  Instance Halted Cleanly"
        status_pill = "`OFFLINE`"
        color = COLOR_STOPPED
    elif manager.exit_code is not None and manager.exit_code != 0:
        status_line = f"🔴 **Halted (Code {manager.exit_code})**  ·  Press Restart Below"
        status_pill = f"`EXIT {manager.exit_code}`"
        color = COLOR_STOPPED
    else:
        status_line = "⚪ **Standby**  ·  Ready for Instant Launch"
        status_pill = "`STANDBY`"
        color = COLOR_STANDBY

    embed = discord.Embed(
        title="Cloud Control Suite",
        description=status_line,
        color=discord.Color(color),
        timestamp=datetime.now(timezone.utc),
    )
    embed.set_author(name="NEXCORD DIGITAL SERVICE", icon_url=NEXCORD_LOGO_URL)
    embed.set_image(url=NEXCORD_BANNER_URL)

    cpu_str, mem_str = _get_vps_telemetry()
    uptime_str = f"`{_format_clock_uptime(manager)}`"
    captchaly_str = captchaly.format_panel_pill() if captchaly is not None else "`ACTIVE`"
    runtime_str = f"`PID #{manager.pid}`" if (manager.is_running and manager.pid) else "`READY`"

    embed.add_field(name="Status", value=status_pill, inline=True)
    embed.add_field(name="Uptime", value=uptime_str, inline=True)
    embed.add_field(name="Captchaly", value=captchaly_str, inline=True)
    embed.add_field(name="Processor", value=cpu_str, inline=True)
    embed.add_field(name="Memory", value=mem_str, inline=True)
    embed.add_field(name="Runtime", value=runtime_str, inline=True)
    embed.set_footer(text="Nexcord Digital Service  •  VIP Cloud", icon_url=NEXCORD_LOGO_URL)
    return embed


async def _process_bulk_accounts_submission(
    bot: "VPSControllerBot",
    raw_tokens: str,
    default_channels_raw: str = "",
    name_prefix: str = "acc",
) -> discord.Embed:
    res = await bot.accounts_mgr.add_accounts_bulk(
        raw_tokens_text=raw_tokens,
        default_channels_raw=default_channels_raw,
        name_prefix=name_prefix,
        active_captchaly_key=bot.captchaly.active_key,
    )

    if res.added == 0 and res.updated == 0:
        return build_toast_embed(
            "No Valid Discord Tokens Found",
            (
                "Please paste valid Discord account token(s) — one per line.\n"
                "*(Make sure you paste Account Tokens here, and Captchaly `CP_...` keys in **🔑 API Keys**.)*"
            ),
            COLOR_STOPPED,
        )

    notes = []
    if res.added > 0:
        notes.append(f"✅ Added **{res.added}** new Discord ID(s) to `accounts.json`.")
    if res.updated > 0:
        notes.append(f"🔁 Updated **{res.updated}** existing Discord ID(s) in-place.")
    if res.provisioned_settings > 0:
        notes.append(
            f"⚙️ Auto-created **{res.provisioned_settings}** personal `settings_<id>.json` config(s) with active Captchaly key."
        )
    if res.inherited_channels:
        notes.append(
            f"📡 Auto-applied existing grind channel(s): `{', '.join(res.inherited_channels[:2])}`."
        )
    if res.skipped_invalid > 0:
        notes.append(f"⚠️ Skipped **{res.skipped_invalid}** invalid line(s).")

    if bot.manager.is_running:
        await bot.reload_running_node_for_new_key()
        notes.append("🔄 **Live Applied**: Cloud node reloaded so all active IDs are now online.")

    bot.schedule_auto_dm_backup()
    await bot.update_active_panel_once()
    return build_accounts_status_embed(bot.accounts_mgr, headline_note="\n".join(notes))


def looks_like_captchaly(key: str) -> bool:
    """Captchaly keys ``CP_...`` hoti hain."""
    return str(key or "").strip().upper().startswith("CP_")


def key_section_hint(keys: Sequence[str], provider: str) -> str:
    """Galat vault me key paste ho to saaf hint (chupchap discard band)."""
    keys = [str(k or "").strip() for k in keys if str(k or "").strip()]
    if not keys:
        return ""
    if provider == "captchaly":
        wrong = [k for k in keys if not looks_like_captchaly(k)]
        if wrong:
            return (
                f"⚠️ **{len(wrong)}** key(s) Captchaly format (`CP_...`) ki nahi lag rahi. "
                "Agar wo YesCaptcha ki hai to **🔑 API Keys → YesCaptcha** me daalo."
            )
        return ""
    wrong = [k for k in keys if looks_like_captchaly(k)]
    if wrong:
        return (
            f"⚠️ **{len(wrong)}** key(s) `CP_...` hain — wo **Captchaly** vault ki hain, "
            "yahan YesCaptcha vault me nahi lagengi."
        )
    return ""


async def _process_bulk_keys_submission(
    bot: "VPSControllerBot", raw_keys: Sequence[str], extra_note: str = ""
) -> discord.Embed:
    if not raw_keys:
        return build_toast_embed(
            "No API Keys Detected",
            "Please paste one or more Captchaly API keys (one per line — unlimited keys supported).",
            COLOR_STOPPED,
        )

    res = await bot.captchaly.add_keys_bulk(raw_keys)
    if res.funded_count > 0:
        bot._exhausted_alerted = False

    notes = []
    if res.added_or_updated > 0:
        notes.append(
            f"✅ Added/updated **{res.added_or_updated}** funded key(s) (`{res.total_pool_size}` total active in vault)."
        )
    if res.removed_empty_or_invalid > 0:
        notes.append(
            f"⚡ Auto-discarded **{res.removed_empty_or_invalid}** empty (`$0.00`) or invalid key(s)."
        )

    if res.switched_active and bot.manager.is_running:
        await bot.reload_running_node_for_new_key()
        notes.append(
            "🔄 **Live Applied**: Cloud node automatically reloaded with the active funded key."
        )
    elif res.switched_active and res.updated_settings_files > 0:
        notes.append(
            f"🔑 Synced active key across **{res.updated_settings_files}** account config file(s)."
        )

    if extra_note:
        notes.append(extra_note)

    bot.schedule_auto_dm_backup()
    await bot.update_active_panel_once()
    return build_pool_status_embed(bot.captchaly, headline_note="\n".join(notes))


class AddAccountsModal(discord.ui.Modal, title="Nexcord Account Vault — Add IDs"):
    def __init__(
        self,
        bot: "VPSControllerBot",
        public_panel_message: Optional[discord.Message] = None,
    ) -> None:
        super().__init__()
        self.bot = bot
        self.public_panel_message = public_panel_message

        existing_chans = bot.accounts_mgr.get_default_channels()
        en_cnt, tot_cnt = bot.accounts_mgr.counts()

        tok_placeholder = (
            f"Saved: {en_cnt}/{tot_cnt} IDs. Paste 1 or 20+ tokens (1 per line)\n"
            "Or: TOKEN : CHANNEL_ID  |  NAME : TOKEN"
        )
        chan_placeholder = (
            f"Blank = auto-use {existing_chans[0]} (or enter Channel IDs)"
            if existing_chans
            else "Paste Grind Channel ID(s) (space separated)"
        )

        self.tokens_input = discord.ui.TextInput(
            label="Discord Tokens (1 per line — Unlimited)",
            placeholder=tok_placeholder[:100],
            style=discord.TextStyle.paragraph,
            required=True,
            min_length=20,
            max_length=4000,
        )
        self.channels_input = discord.ui.TextInput(
            label="Grind Channel IDs (Optional / Auto-Copy)",
            placeholder=chan_placeholder[:100],
            style=discord.TextStyle.short,
            required=False,
            max_length=400,
        )
        self.prefix_input = discord.ui.TextInput(
            label="Account Name Prefix (Optional)",
            placeholder="Default: acc (creates acc1, acc2, ...)",
            style=discord.TextStyle.short,
            required=False,
            max_length=20,
        )
        self.add_item(self.tokens_input)
        self.add_item(self.channels_input)
        self.add_item(self.prefix_input)

    async def on_submit(self, interaction: discord.Interaction) -> None:
        if not await self.bot.ensure_authorized(interaction):
            return

        await interaction.response.defer(ephemeral=True)
        embed = await _process_bulk_accounts_submission(
            self.bot,
            raw_tokens=self.tokens_input.value,
            default_channels_raw=self.channels_input.value or "",
            name_prefix=self.prefix_input.value or "acc",
        )

        if self.public_panel_message is not None:
            await self.bot.edit_message_with_dashboard(self.public_panel_message)
            self.bot.set_active_panel(self.public_panel_message)

        await interaction.followup.send(
            embed=embed,
            view=AccountVaultView(self.bot),
            ephemeral=True,
        )


class SetChannelsModal(discord.ui.Modal, title="Update Grind Channel IDs"):
    def __init__(self, bot: "VPSControllerBot") -> None:
        super().__init__()
        self.bot = bot
        current = " ".join(bot.accounts_mgr.get_default_channels()[:3])

        self.channels_input = discord.ui.TextInput(
            label="Grind Channel ID(s) (Space Separated)",
            placeholder=(f"Current: {current}" if current else "e.g. 123456789012345678")[:100],
            style=discord.TextStyle.short,
            required=True,
            min_length=15,
            max_length=400,
        )
        self.target_input = discord.ui.TextInput(
            label="Apply To (all, or numbers like 1,3,5)",
            placeholder="Leave blank or type 'all' to update every saved ID",
            style=discord.TextStyle.short,
            required=False,
            max_length=100,
        )
        self.add_item(self.channels_input)
        self.add_item(self.target_input)

    async def on_submit(self, interaction: discord.Interaction) -> None:
        if not await self.bot.ensure_authorized(interaction):
            return
        await interaction.response.defer(ephemeral=True)

        updated_cnt, chans = await self.bot.accounts_mgr.update_channels(
            raw_channels=self.channels_input.value,
            target_spec=self.target_input.value or "all",
        )
        if not chans:
            await interaction.followup.send(
                embed=build_toast_embed(
                    "Invalid Channel ID",
                    "Please enter valid 17–20 digit Discord Channel ID(s).",
                    COLOR_STOPPED,
                ),
                ephemeral=True,
            )
            return

        self.bot.schedule_auto_dm_backup()
        note = (
            f"📡 Updated grind channel(s) to `{', '.join(chans)}` across **{updated_cnt}** account(s)."
        )
        embed = build_accounts_status_embed(self.bot.accounts_mgr, headline_note=note)
        await interaction.followup.send(
            embed=embed,
            view=AccountVaultView(self.bot),
            ephemeral=True,
        )


class ToggleAccountSelect(discord.ui.Select):
    def __init__(self, vault_view: "AccountVaultView", options: list[discord.SelectOption]) -> None:
        super().__init__(
            placeholder="⏯️  Enable / Disable a Saved Account...",
            min_values=1,
            max_values=1,
            options=options,
            row=1,
        )
        self.vault_view = vault_view

    async def callback(self, interaction: discord.Interaction) -> None:
        bot = self.vault_view.bot
        if not await bot.ensure_authorized(interaction):
            return
        await interaction.response.defer(ephemeral=True)
        idx = int(self.values[0])
        res = await bot.accounts_mgr.toggle_account(idx)
        if res is None:
            note = "⚠️ Could not find that account index."
        else:
            acc_name, is_on = res
            state_str = "ENABLED (● ON)" if is_on else "DISABLED (○ OFF)"
            note = f"⏯️ Account **`{acc_name}`** is now **{state_str}**. *(Click **🔄 Reload Node** when ready to apply.)*"
            bot.schedule_auto_dm_backup()
        await bot.update_active_panel_once()
        new_view = AccountVaultView(bot)
        embed = build_accounts_status_embed(bot.accounts_mgr, headline_note=note)
        await interaction.edit_original_response(embed=embed, view=new_view)


class RemoveAccountSelect(discord.ui.Select):
    def __init__(self, vault_view: "AccountVaultView", options: list[discord.SelectOption]) -> None:
        super().__init__(
            placeholder="➖  Remove a Specific Dead / Old ID...",
            min_values=1,
            max_values=1,
            options=options,
            row=2,
        )
        self.vault_view = vault_view

    async def callback(self, interaction: discord.Interaction) -> None:
        bot = self.vault_view.bot
        if not await bot.ensure_authorized(interaction):
            return
        await interaction.response.defer(ephemeral=True)
        idx = int(self.values[0])
        removed = await bot.accounts_mgr.remove_account(idx)
        if removed is None:
            note = "⚠️ Account was already removed."
        else:
            r_name = str(removed.get("name") or f"acc{idx + 1}")
            r_tok = mask_discord_token(str(removed.get("token", "")))
            reloaded_txt = ""
            if bot.manager.is_running:
                await bot.reload_running_node_for_new_key()
                reloaded_txt = " & reloaded running node"
            note = f"➖ Removed **`{r_name}`** (`{r_tok}`){reloaded_txt}. All other IDs remain untouched."
            bot.schedule_auto_dm_backup()
        await bot.update_active_panel_once()
        new_view = AccountVaultView(bot)
        embed = build_accounts_status_embed(bot.accounts_mgr, headline_note=note)
        await interaction.edit_original_response(embed=embed, view=new_view)


class AccountVaultView(discord.ui.View):
    """
    Private Account / Token Manager for accounts.json.
    Intentionally has NO 'Clear All' button — only targeted single-ID removal!
    """

    def __init__(self, bot: "VPSControllerBot") -> None:
        super().__init__(timeout=300)
        self.bot = bot

        accounts = bot.accounts_mgr.load_accounts()
        if accounts:
            toggle_opts: list[discord.SelectOption] = []
            remove_opts: list[discord.SelectOption] = []
            for idx, acc in enumerate(accounts[:25]):
                name = str(acc.get("name") or f"acc{idx + 1}")[:25]
                masked = mask_discord_token(str(acc.get("token", "")))
                is_on = bool(acc.get("enabled", True))
                uid = extract_user_id_from_token(str(acc.get("token", "")))
                uid_hint = f"ID ..{uid[-5:]}" if uid and len(uid) >= 5 else "Token Saved"

                toggle_opts.append(
                    discord.SelectOption(
                        label=f"#{idx + 1:02d} {name} ({'ON' if is_on else 'OFF'})"[:100],
                        value=str(idx),
                        description=f"{masked} • {uid_hint} — Click to toggle"[:100],
                    )
                )
                remove_opts.append(
                    discord.SelectOption(
                        label=f"Remove #{idx + 1:02d} — {name}"[:100],
                        value=str(idx),
                        description=f"{masked} • Removes only this account"[:100],
                    )
                )

            self.add_item(ToggleAccountSelect(self, toggle_opts))
            self.add_item(RemoveAccountSelect(self, remove_opts))

    @discord.ui.button(
        label="➕  Add IDs / Tokens",
        style=discord.ButtonStyle.success,
        row=0,
    )
    async def add_accounts_btn(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        if not await self.bot.ensure_authorized(interaction):
            return
        await interaction.response.send_modal(AddAccountsModal(self.bot))

    @discord.ui.button(
        label="📡  Set Channels",
        style=discord.ButtonStyle.secondary,
        row=0,
    )
    async def set_channels_btn(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        if not await self.bot.ensure_authorized(interaction):
            return
        await interaction.response.send_modal(SetChannelsModal(self.bot))

    @discord.ui.button(
        label="🔄  Reload Node",
        style=discord.ButtonStyle.secondary,
        row=0,
    )
    async def reload_node_btn(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        if not await self.bot.ensure_authorized(interaction):
            return
        await interaction.response.defer(ephemeral=True)
        if self.bot.manager.is_running:
            await self.bot.reload_running_node_for_new_key()
            note = "🔄 Running cloud node reloaded cleanly with latest saved accounts."
        else:
            note = "ℹ️ Cloud node is currently in Standby — press **▶ Start** on `/panel` to launch."
        await self.bot.update_active_panel_once()
        embed = build_accounts_status_embed(self.bot.accounts_mgr, headline_note=note)
        await interaction.edit_original_response(embed=embed, view=AccountVaultView(self.bot))

    @discord.ui.button(
        label="☁️  Backup to DM",
        style=discord.ButtonStyle.secondary,
        row=0,
    )
    async def backup_btn(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        if not await self.bot.ensure_authorized(interaction):
            return
        await interaction.response.defer(ephemeral=True)
        bundle, dm_ok = await self.bot.create_and_send_backup(target_user=interaction.user)
        dm_note = " & sent to your **Private DM**" if dm_ok else ""
        await interaction.followup.send(
            embed=build_backup_embed(bundle),
            file=discord.File(io.BytesIO(bundle.zip_bytes), filename=bundle.filename),
            content=f"✅ Portable cloud backup generated{dm_note}!",
            ephemeral=True,
        )


# ------------------------------------------------------- captcha providers UI
def provider_engine_dir(bot: "VPSControllerBot") -> Path:
    """Engine base dir (jahan config/settings.json + key pools rehte hain)."""
    return cowoncy_dir(bot)


def build_providers_embed(
    bot: "VPSControllerBot",
    *,
    note: str = "",
    yes_entries: Optional[List[Dict[str, Any]]] = None,
) -> discord.Embed:
    """Dono providers ek card me: keys, balance, order aur auto-pause state."""
    base = provider_engine_dir(bot)
    order = captcha_providers.provider_order(base)
    minimum = captcha_providers.min_credits(base)
    pause = captcha_providers.read_pause_state(base)

    cap_total = float(bot.captchaly.total_pool_credits() or 0.0)
    cap_keys = len(bot.captchaly.pool)
    yes_list = yes_entries if yes_entries is not None else captcha_providers.load_yescaptcha_entries(base)
    yes_total = 0.0
    for entry in yes_list:
        try:
            yes_total += max(0.0, float(entry.get("balance") or 0))
        except (TypeError, ValueError):
            continue

    cap_state = captcha_providers.provider_state(cap_total, "captchaly", minimum)
    yes_state = captcha_providers.provider_state(
        yes_total if yes_list else None, "yescaptcha", minimum
    )
    marks = {"ok": "🟢", "low": "🟡", "empty": "🔴", "unknown": "⚪"}

    def line(name: str, keys: int, total: Optional[float], state: str) -> str:
        amount = captcha_providers.format_amount(total, name)
        left = captcha_providers.solves_left(total, name)
        tail = f" · ~{left} solve" if left is not None else ""
        floor = captcha_providers.credit_floor(name, minimum)
        if state == "low":
            tail += f" · ⏸ floor {captcha_providers.format_amount(floor, name)}"
        return (
            f"{marks.get(state, '•')} **{captcha_providers.display_name(name)}** — "
            f"{keys} key(s) · **{amount}**{tail}"
        )

    rows = [
        line("captchaly", cap_keys, cap_total if cap_keys else None, cap_state),
        line("yescaptcha", len(yes_list), yes_total if yes_list else None, yes_state),
    ]
    active = captcha_providers.display_name(order[0]) if order else "—"
    body = [
        "\n".join(rows),
        "",
        f"Order: **{' → '.join(captcha_providers.display_name(name) for name in order)}**  ·  "
        f"Active: **{active}**",
        f"Auto-pause: **{minimum} solve bache** par  ·  Low-credit switch: **ON**",
    ]
    if pause.get("reason") == "credits":
        body.append("\n⏸ **ENGINE AUTO-PAUSED — credits khatam.** Top-up karke 🔄 Refresh dabao.")
    if note:
        body.append(f"\n{note}")

    color = COLOR_STOPPED if pause.get("reason") == "credits" else (
        COLOR_RESTARTING if "low" in (cap_state, yes_state) else COLOR_ONLINE
    )
    return build_toast_embed("🔑 Captcha Providers — auto switch", "\n".join(body), color)


def build_provider_embeds(
    bot: "VPSControllerBot",
    *,
    note: str = "",
    yes_entries: Optional[List[Dict[str, Any]]] = None,
) -> List[discord.Embed]:
    """Providers card + purana Captchaly vault card (kuch hataya nahi)."""
    return [
        build_providers_embed(bot, note=note, yes_entries=yes_entries),
        build_pool_status_embed(bot.captchaly),
    ]


class PoolManageView(discord.ui.View):
    """
    Ephemeral controls for the Unlimited Captchaly Vault.
    Intentionally has NO 'Clear All' button so saved APIs are never wiped by mistake;
    empty ($0.00) keys remove themselves automatically!
    """

    def __init__(self, bot: "VPSControllerBot") -> None:
        super().__init__(timeout=300)
        self.bot = bot

    @discord.ui.button(
        label="➕  Add Unlimited Keys",
        style=discord.ButtonStyle.success,
        row=0,
    )
    async def add_keys_btn(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        if not await self.bot.ensure_authorized(interaction):
            return
        await interaction.response.send_modal(CaptchalyKeyModal(self.bot))

    @discord.ui.button(
        label="🔄  Refresh Balances",
        style=discord.ButtonStyle.secondary,
        row=0,
    )
    async def refresh_all_btn(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        if not await self.bot.ensure_authorized(interaction):
            return
        await interaction.response.defer(ephemeral=True)
        rot = await self.bot.captchaly.refresh_all_balances()
        yes_entries = []
        try:
            yes_entries = await captcha_providers.refresh_yescaptcha_balances(provider_engine_dir(self.bot))
        except Exception:
            pass
        notes = ["🔄 Live balances refreshed."]
        if rot.removed_count > 0:
            notes.append(f"⚡ Auto-removed **{rot.removed_count}** empty (`$0.00`) key(s).")
        if rot.rotated:
            if self.bot.manager.is_running:
                await self.bot.reload_running_node_for_new_key()
            notes.append(
                f"✅ Switched active key to `{mask_api_key(rot.new_key)}`."
            )
        await self.bot.update_active_panel_once()
        await interaction.edit_original_response(
            embeds=build_provider_embeds(
                self.bot,
                note=" ".join(notes),
                yes_entries=yes_entries or None,
            ),
            view=self,
        )

    @discord.ui.button(
        label="☁️  Backup to DM",
        style=discord.ButtonStyle.secondary,
        row=0,
    )
    async def backup_vault_btn(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        if not await self.bot.ensure_authorized(interaction):
            return
        await interaction.response.defer(ephemeral=True)
        bundle, dm_ok = await self.bot.create_and_send_backup(target_user=interaction.user)
        dm_note = " & sent to your **Private DM**" if dm_ok else ""
        await interaction.followup.send(
            embed=build_backup_embed(bundle),
            file=discord.File(io.BytesIO(bundle.zip_bytes), filename=bundle.filename),
            content=f"✅ Portable cloud backup generated{dm_note}!",
            ephemeral=True,
        )

    # ── provider switch row (Captchaly ⇄ YesCaptcha) ──────────────────────
    @discord.ui.button(
        label="🔑  YesCaptcha Keys",
        style=discord.ButtonStyle.primary,
        row=1,
    )
    async def yescaptcha_btn(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        if not await self.bot.ensure_authorized(interaction):
            return
        await interaction.response.send_modal(YesCaptchaKeyModal(self.bot))

    @discord.ui.button(
        label="🔀  Switch Order",
        style=discord.ButtonStyle.secondary,
        row=1,
    )
    async def switch_order_btn(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        if not await self.bot.ensure_authorized(interaction):
            return
        await interaction.response.defer(ephemeral=True)
        base = provider_engine_dir(self.bot)
        order = captcha_providers.flip_order(base)
        note = (
            "🔀 Order: **"
            + " → ".join(captcha_providers.display_name(name) for name in order)
            + "**"
        )
        await interaction.edit_original_response(
            embeds=build_provider_embeds(self.bot, note=note),
            view=PoolManageView(self.bot),
        )

    @discord.ui.button(
        label="🛟  Min Credits",
        style=discord.ButtonStyle.secondary,
        row=1,
    )
    async def min_credits_btn(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        if not await self.bot.ensure_authorized(interaction):
            return
        await interaction.response.defer(ephemeral=True)
        base = provider_engine_dir(self.bot)
        value = captcha_providers.cycle_min_credits(base)
        note = (
            f"🛟 Auto-pause ab **{value}** solve bache par "
            f"(captchaly {captcha_providers.format_amount(captcha_providers.credit_floor('captchaly', value), 'captchaly')}"
            f" · yescaptcha {captcha_providers.format_amount(captcha_providers.credit_floor('yescaptcha', value), 'yescaptcha')})"
        )
        await interaction.edit_original_response(
            embeds=build_provider_embeds(self.bot, note=note),
            view=PoolManageView(self.bot),
        )


class ApiKeyChooserView(discord.ui.View):
    """🔑 API Keys → pehle **provider** chuno.

    Pehle ye button seedha *Captchaly* modal kholta tha, isliye YesCaptcha ki
    ``clientKey`` wahan paste hone par Captchaly API se verify hokar chupchap
    discard ho jaati thi ("API daali par kaam nahi karta").
    """

    def __init__(self, bot: "VPSControllerBot") -> None:
        super().__init__(timeout=300)
        self.bot = bot

    @discord.ui.button(
        label="Captchaly keys (CP_...)",
        style=discord.ButtonStyle.success,
        custom_id="vps_apikeys:captchaly",
        row=0,
    )
    async def captchaly_btn(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        if not await self.bot.ensure_authorized(interaction):
            return
        await interaction.response.send_modal(CaptchalyKeyModal(self.bot))

    @discord.ui.button(
        label="YesCaptcha keys (clientKey)",
        style=discord.ButtonStyle.primary,
        custom_id="vps_apikeys:yescaptcha",
        row=0,
    )
    async def yescaptcha_btn(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        if not await self.bot.ensure_authorized(interaction):
            return
        await interaction.response.send_modal(YesCaptchaKeyModal(self.bot))


def build_api_key_chooser_embed(bot: "VPSControllerBot") -> discord.Embed:
    base = provider_engine_dir(bot)
    try:
        cap_keys = len(bot.captchaly.pool)
    except Exception:
        cap_keys = 0
    try:
        yes_keys = len(captcha_providers.load_yescaptcha_entries(base))
    except Exception:
        yes_keys = 0
    order = captcha_providers.provider_order(base)
    return build_toast_embed(
        "🔑 API Keys — provider chuno",
        "**Captchaly** keys `CP_...` se shuru hoti hain "
        f"(vault me abhi **{cap_keys}**).\n"
        "**YesCaptcha** keys `clientKey` hoti hain "
        f"(vault me abhi **{yes_keys}**).\n\n"
        f"Neeche sahi provider chuno — galat vault me daalne par key reject ho jati hai.\n"
        f"🔀 Order: **{' → '.join(captcha_providers.display_name(n) for n in order)}**\n"
        f"📁 Engine dir: `{base}`",
        COLOR_ONLINE,
    )


class YesCaptchaKeyModal(discord.ui.Modal, title="YesCaptcha API Keys"):
    """YesCaptcha keys paste karo — balance turant verify hota hai."""

    def __init__(self, bot: "VPSControllerBot") -> None:
        super().__init__()
        self.bot = bot
        try:
            existing = len(captcha_providers.load_yescaptcha_entries(provider_engine_dir(bot)))
        except Exception:
            existing = 0
        self.api_keys_input = discord.ui.TextInput(
            label="YesCaptcha Client Keys (1 per line)",
            placeholder=f"Currently stored: {existing} key(s)\nPaste clientKey (1 per line)",
            style=discord.TextStyle.paragraph,
            required=True,
            min_length=4,
            max_length=4000,
        )
        self.add_item(self.api_keys_input)

    async def on_submit(self, interaction: discord.Interaction) -> None:
        if not await self.bot.ensure_authorized(interaction):
            return
        await interaction.response.defer(ephemeral=True)
        keys = parse_bulk_keys(self.api_keys_input.value)
        base = provider_engine_dir(self.bot)
        checks = await asyncio.gather(
            *(captcha_providers.check_yescaptcha_balance(key) for key in keys),
            return_exceptions=True,
        )
        balances: List[Optional[float]] = []
        for result in checks:
            balances.append(None if isinstance(result, BaseException) else result)
        entries = captcha_providers.add_yescaptcha_keys(base, keys, balances)

        # Keys ko HAR settings file me likho (global + per-account), warna
        # engine ka per-account file nayi key ko mask kar deta hai.
        report = captcha_providers.sync_yescaptcha_report(base)
        files = list(report.get("updated") or [])
        if not files and report.get("verified"):
            files = list(report["verified"])

        good = sum(1 for value in balances if value and float(value) > 0)
        note = f"✅ Added **{len(keys)}** YesCaptcha key(s) · funded: **{good}**"

        # YesCaptcha funded hai aur Captchaly khaali hai to engine ko turant
        # YesCaptcha par switch karo — warna engine khaali provider par hi
        # captcha fail karta rehta hai (live bug: $0.04 vs $0.10 per solve).
        switched: List[str] = []
        if good:
            try:
                cap_credits = float(self.bot.captchaly.total_pool_credits() or 0.0)
            except Exception:
                cap_credits = 0.0
            floor = 0.10 * max(1, captcha_providers.min_credits(base))
            if cap_credits < floor:
                switched = captcha_providers.set_solver_service(base, "yescaptcha")
        if switched:
            note += (
                f"\n🔀 Active provider → **YesCaptcha** "
                f"({len(switched)} file(s); Captchaly balance floor se neeche)."
            )

        if files:
            note += (
                f"\n📝 Settings updated: **{len(files)}** file(s) "
                f"(`{', '.join(files[:4])}{'…' if len(files) > 4 else ''}`) — "
                "engine turant utha lega."
            )
            if self.bot.manager.is_running:
                try:
                    await self.bot.reload_running_node_for_new_key()
                    note += " 🔄 Running node reloaded."
                except Exception:
                    pass
        else:
            error_text = "; ".join(report.get("errors") or []) or "unknown error"
            config_state = "hai" if report.get("config_dir_exists") else "NAHI hai"
            note += (
                f"\n⚠️ Settings update **fail** — engine dir `{report.get('dir')}` "
                f"(config/ {config_state}):\n`{error_text[:300]}`\n"
                "`!diag` chalao — wo asli path/error dikhata hai."
            )
        hint = key_section_hint(keys, "yescaptcha")
        if hint:
            note += f"\n{hint}"
        order = captcha_providers.provider_order(base)
        note += f"\n🔀 Provider order: **{' → '.join(captcha_providers.display_name(n) for n in order)}**"
        await self.bot.update_active_panel_once()
        await interaction.followup.send(
            embeds=build_provider_embeds(self.bot, note=note, yes_entries=entries),
            view=PoolManageView(self.bot),
            ephemeral=True,
        )


class CaptchalyKeyModal(discord.ui.Modal, title="Captchaly Unlimited API Vault"):
    def __init__(
        self,
        bot: "VPSControllerBot",
        panel_message: Optional[discord.Message] = None,
    ) -> None:
        super().__init__()
        self.bot = bot
        self.panel_message = panel_message

        queued = len(bot.captchaly.pool)
        placeholder = (
            f"Currently Queued: {queued} Key(s) (Unlimited)\n"
            "Paste as many $0.10 API keys as you want (1 per line).\n"
            "Empty ($0.00) keys auto-remove themselves!"
        )

        self.api_keys_input = discord.ui.TextInput(
            label="Paste Unlimited API Keys (1 per line)",
            placeholder=placeholder[:100],
            style=discord.TextStyle.paragraph,
            required=True,
            min_length=4,
            max_length=4000,
        )
        self.add_item(self.api_keys_input)

    async def on_submit(self, interaction: discord.Interaction) -> None:
        if not await self.bot.ensure_authorized(interaction):
            return

        await interaction.response.defer(ephemeral=True)
        parsed_keys = parse_bulk_keys(self.api_keys_input.value)
        embed = await _process_bulk_keys_submission(
            self.bot,
            parsed_keys,
            extra_note=key_section_hint(parsed_keys, "captchaly"),
        )

        if self.panel_message is not None:
            await self.bot.edit_message_with_dashboard(self.panel_message)
            self.bot.set_active_panel(self.panel_message)

        await interaction.followup.send(
            embed=embed,
            view=PoolManageView(self.bot),
            ephemeral=True,
        )


# ---------------------------------------------------------------- OwO cookies
def owo_cookie_dir(bot: "VPSControllerBot") -> Path:
    """Directory of the NeuraSelf install (owns config/accounts.json + data/)."""
    base = getattr(getattr(bot, "captchaly", None), "base_dir", None)
    if base:
        return Path(base)
    return detect_neuraself_dir(os.getenv("TARGET_COMMAND", "") or DEFAULT_TARGET_COMMAND)


def cowoncy_dir(bot: "VPSControllerBot") -> Path:
    """Engine ka base dir (jahan data/stats.json aur data/remote/ rehte hain)."""
    return owo_cookie_dir(bot)


def build_stock_embed(
    rows: List[Dict[str, Any]], *, live: bool = False, note: str = ""
) -> discord.Embed:
    total = cowoncy_client.total(rows)
    head = f"📊 Cowoncy Stock — {len(rows)} account(s)"
    if live:
        head += " · live"
    body = "\n".join([cowoncy_client.stock_lines(rows), "", f"**TOTAL: {cowoncy_client.format_amount(total)}** cowoncy"])
    stale = [row for row in rows if row.get("stale")]
    if stale:
        body += f"\n\n⚠️ **{len(stale)}** account se reply nahi aaya — purana figure dikh raha hai."
    if note:
        body += f"\n\n{note}"
    return build_toast_embed(head, body, COLOR_ONLINE if total else COLOR_STANDBY)


def build_give_plan_embed(
    plan: Dict[str, Any], target_uid: str, balances_total: int
) -> discord.Embed:
    steps = plan.get("steps") or []
    lines = [
        f"Target: <@{target_uid}>",
        f"Requested: **{cowoncy_client.format_amount(plan.get('requested'))}**",
        "",
    ]
    if steps:
        for step in steps:
            lines.append(
                f"• `{step['name']}` → **{cowoncy_client.format_amount(step['amount'])}**"
                f"  (balance {cowoncy_client.format_amount(step['balance'])})"
            )
        lines.append("")
        lines.append(f"Total jayega: **{cowoncy_client.format_amount(plan.get('total'))}**")
        if plan.get("shortfall"):
            lines.append(
                f"⚠️ Short by **{cowoncy_client.format_amount(plan['shortfall'])}**"
                " (reserve aur balances ki wajah se)"
            )
        if plan.get("capped"):
            lines.append(f"⚠️ Cap lag gaya: max {cowoncy_client.format_amount(GIVE_MAX_TOTAL)}")
        if plan.get("truncated"):
            lines.append(
                "⚠️ Sirf pehle "
                f"{len(steps)} accounts use ho rahe hain (ek command ki limit)."
            )
        lines.append("")
        lines.append(
            f"Reserve: har account mei {cowoncy_client.format_amount(GIVE_RESERVE)} bacha rahega\n"
            f"Total fleet cash: {cowoncy_client.format_amount(balances_total)}\n"
            "Balances last-known hain — Execute par har step OwO reply se verify hota hai."
        )
        color = COLOR_RESTARTING if plan.get("shortfall") else COLOR_ONLINE
    else:
        lines.append("❌ Kisi account ke paas give karne layak cowoncy nahi hai.")
        color = COLOR_STOPPED
    return build_toast_embed("💸 Give Chal Raha Hai", "\n".join(lines), color)


def _append_give_log(base: Path, doc: Dict[str, Any]) -> None:
    try:
        path = Path(base) / "data" / "give_log.jsonl"
        path.parent.mkdir(parents=True, exist_ok=True)
        record = {"at": datetime.now(timezone.utc).isoformat(), **doc}
        with path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(record, ensure_ascii=False) + "\n")
    except Exception as exc:
        logger.debug("Give log write skipped: %s", exc)


def engine_preflight() -> Tuple[bool, str]:
    """`▶ Start` dabane se pehle engine setup check karo.

    Galat path / missing venv par `manager.start()` chupchaap mar jata tha aur
    operator ko sirf "kuch nahi hua" dikhta tha. Ab exact wajah dikhti hai.
    """
    cmd = os.getenv("TARGET_COMMAND", "").strip() or DEFAULT_TARGET_COMMAND
    problems: List[str] = []
    match = re.search(r"\bcd\s+([^\s&;|]+)", cmd)
    target_dir = match.group(1).strip("\"'") if match else ""
    if not target_dir:
        problems.append("`TARGET_COMMAND` me `cd <engine dir>` nahi mila")
    elif not os.path.isdir(target_dir):
        problems.append(f"engine folder `{target_dir}` nahi mila")
    else:
        if not (
            os.path.isfile(os.path.join(target_dir, "neura.py"))
            or os.path.isfile(os.path.join(target_dir, "neura_setup.py"))
        ):
            problems.append(f"`{target_dir}` me `neura.py` nahi hai")
        if not os.path.isfile(os.path.join(target_dir, "venv", "bin", "python")):
            problems.append("engine venv missing (install block se banao)")
    if not os.getenv("DISCORD_BOT_TOKEN", "").strip():
        problems.append("`.env` me `DISCORD_BOT_TOKEN` nahi")
    if problems:
        return False, "; ".join(problems)
    return True, ""


async def _prepare_give_accounts(
    bot_ref: "VPSControllerBot",
    guild_id: str,
    channel_id: str,
    steps: List[Dict[str, Any]],
) -> str:
    """Hamare give karne wale accounts ko command wale server me pahunchao.

    Client/target ka koi role nahi — har account apne token se join karta hai.
    Returns ek chhoti note (report card me lagegi); fail hone par bhi give
    rukta nahi, OwO khud jawab dega.
    """
    bot_token = os.getenv("DISCORD_BOT_TOKEN", "").strip()
    if not bot_token:
        return "⚠️ `DISCORD_BOT_TOKEN` missing — accounts khud join nahi kar payenge."
    accounts = bot_ref.accounts_mgr.load_accounts()
    tokens_by_uid = {}
    for acc in accounts:
        token = str(acc.get("token") or "").strip()
        if not token:
            continue
        uid = str(acc.get("id") or acc.get("user_id") or "")
        uid = uid or cowoncy_client.uid_from_token(token)
        if uid:
            tokens_by_uid[str(uid)] = token
    uids = [str(step.get("uid") or "") for step in steps]
    try:
        prep = await cowoncy_client.prepare_give_accounts(
            bot_token,
            guild_id,
            channel_id,
            uids,
            tokens_by_uid,
            user_tokens=list(tokens_by_uid.values()),
        )
    except Exception as exc:
        logger.debug("Give account prep failed: %s", exc)
        return ""
    return cowoncy_client.prepare_summary(prep)


def build_cookie_status_embed(bot: "VPSControllerBot") -> discord.Embed:
    base = owo_cookie_dir(bot)
    text, live = owo_cookies.status_text(base)
    try:
        decisions = owo_cookies.policy_summary(base)
    except Exception:
        decisions = []
    if decisions:
        marks = {"oauth": "🔁 OAuth forced", "stop": "⏸ paused"}
        extra = "\n".join(
            f"{marks.get(item['mode'], item['mode'])} — `{item['account']}`"
            for item in decisions
        )
        text = f"{text}\n\n**Operator decisions**\n{extra}"
    return build_toast_embed(
        f"🍪 OwO Cookie Vault — {live} live",
        (
            f"{text}\n\n"
            f"✅ live — OAuth ki zaroorat nahi ({owo_cookies.human_ttl(owo_cookies.cookie_ttl_sec())} sliding TTL)\n"
            "⚪ none — cookie paste karo (`🍪 Cookie` button)\n"
            "💀 dead — OwO ne reject kiya (401/403), turant naya paste karo\n"
            "❌ expired — dobara paste karo\n\n"
            "**Cookie kahan se:** owobot.com → F12 → Network → `api/auth` → "
            "Headers → Request Headers → `cookie` → Copy value"
        ),
        COLOR_ONLINE if live else COLOR_STANDBY,
    )


class OwOCookieModal(discord.ui.Modal, title="OwO Cookie Vault — OAuth-free solve"):
    """Paste one account's owobot.com cookie; it is probed before you're done."""

    account = discord.ui.TextInput(
        label="Account name (ya Discord id)",
        placeholder="bluex_001",
        max_length=64,
        required=True,
    )
    cookie = discord.ui.TextInput(
        label="Cookie (api/auth → cookie header)",
        style=discord.TextStyle.paragraph,
        placeholder="connect.sid=s%3A...; tema=...",
        max_length=4000,
        required=True,
    )

    def __init__(self, bot: "VPSControllerBot", account_hint: str = "") -> None:
        super().__init__()
        self.bot = bot
        if account_hint:
            try:
                self.account.default = str(account_hint)[:64]
            except Exception:
                pass

    async def on_submit(self, interaction: discord.Interaction) -> None:
        await interaction.response.defer(ephemeral=True, thinking=True)
        base = owo_cookie_dir(self.bot)
        name = str(self.account.value or "").strip()
        raw = str(self.cookie.value or "")
        try:
            result = await asyncio.to_thread(
                owo_cookies.paste_and_probe, base, name, raw
            )
        except Exception as exc:  # never leave the operator without an answer
            logger.exception("OwO cookie paste failed")
            await interaction.followup.send(
                embed=build_toast_embed(
                    "Cookie Save Failed", f"Error: `{exc}`", COLOR_STOPPED
                ),
                ephemeral=True,
            )
            return

        if not result.get("ok"):
            await interaction.followup.send(
                embed=build_toast_embed(
                    "Cookie Rejected ⛔",
                    f"{result.get('error', 'unknown error')}\n\n"
                    "Format: `connect.sid=s%3A...; tema=dark` (ya poora cookie header)",
                    COLOR_STOPPED,
                ),
                ephemeral=True,
            )
            return

        probe = result.get("probe") or {}
        # Naya cookie = naya mauka: purana Accept/Reject decision + pause hata do.
        try:
            await asyncio.to_thread(owo_cookies.clear_policy, base, name)
            await asyncio.to_thread(owo_cookies.resume_account, base, name)
            state = await asyncio.to_thread(owo_cookies.load_prompt_state, base)
            if state.pop(str(result.get("uid") or ""), None) is not None:
                await asyncio.to_thread(owo_cookies.save_prompt_state, base, state)
        except Exception as exc:
            logger.debug("Cookie policy reset skipped: %s", exc)
        captcha_txt = "haan (bot isi cookie se solve karega)" if probe.get("captcha_active") else "nahi"
        lines = [
            f"Account: **{result.get('account')}** (`{result.get('uid')}`)",
            f"Cookie: `{result.get('cookie_len')}` chars · {result.get('pairs')} pair(s) · TTL 6h",
            f"owobot login: **OK** ({probe.get('username') or '—'})",
            f"Captcha pending: {captcha_txt}",
        ]
        if result.get("warn"):
            lines.append(f"⚠️ {result['warn']}")
        lines.append("\nAb is account ko OAuth ki zaroorat **nahi** — captcha seedha solve hoga.")
        embed = build_toast_embed("Cookie Saved ✅", "\n".join(lines), COLOR_ONLINE)
        view = CookieVaultView(self.bot)
        await interaction.followup.send(embed=embed, view=view, ephemeral=True)


class CookieVaultView(discord.ui.View):
    """Follow-up buttons after a modal: status list / clear / paste another."""

    def __init__(self, bot: "VPSControllerBot") -> None:
        super().__init__(timeout=300)
        self.bot = bot

    @discord.ui.button(label="📋  Status", style=discord.ButtonStyle.secondary)
    async def status_button(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        if not await self.bot.ensure_authorized(interaction):
            return
        await interaction.response.send_message(
            embed=build_cookie_status_embed(self.bot), ephemeral=True
        )

    @discord.ui.button(label="🍪  Paste another", style=discord.ButtonStyle.primary)
    async def paste_button(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        if not await self.bot.ensure_authorized(interaction):
            return
        await interaction.response.send_modal(OwOCookieModal(self.bot))

    @discord.ui.button(label="🗑  Clear", style=discord.ButtonStyle.danger)
    async def clear_button(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        if not await self.bot.ensure_authorized(interaction):
            return
        await interaction.response.send_modal(OwOCookieClearModal(self.bot))


class OwOCookieClearModal(discord.ui.Modal, title="OwO Cookie Vault — Clear one"):
    account = discord.ui.TextInput(
        label="Account name (ya Discord id)",
        placeholder="bluex_001",
        max_length=64,
        required=True,
    )

    def __init__(self, bot: "VPSControllerBot") -> None:
        super().__init__()
        self.bot = bot

    async def on_submit(self, interaction: discord.Interaction) -> None:
        await interaction.response.defer(ephemeral=True, thinking=True)
        base = owo_cookie_dir(self.bot)
        try:
            result = await asyncio.to_thread(
                owo_cookies.clear_cookie, base, str(self.account.value or "").strip()
            )
        except Exception as exc:
            logger.exception("OwO cookie clear failed")
            await interaction.followup.send(
                embed=build_toast_embed("Clear Failed", f"Error: `{exc}`", COLOR_STOPPED),
                ephemeral=True,
            )
            return
        if not result.get("ok"):
            await interaction.followup.send(
                embed=build_toast_embed(
                    "Nothing Cleared", str(result.get("error") or "unknown"), COLOR_STANDBY
                ),
                ephemeral=True,
            )
            return
        await interaction.followup.send(
            embed=build_toast_embed(
                "Cookie Cleared 🗑",
                f"`{result.get('account')}` ka cached cookie hata diya.\n"
                "Agli baar solve ke liye OAuth/cookie dobara chahiye hoga.",
                COLOR_COMPLETED,
            ),
            ephemeral=True,
        )


class CookieExpiryPromptView(discord.ui.View):
    """DM card: cookie expire ho rahi hai — grind chalu rakhein ya band?

    Buttons are persistent (``timeout=None`` + account-scoped custom_id) so the
    operator can still answer after a controller restart.
    """

    def __init__(self, bot: "VPSControllerBot", uid: str, account: str) -> None:
        super().__init__(timeout=None)
        self.bot = bot
        self.uid = str(uid or "")
        self.account = account or "?"
        self.accept.custom_id = f"cookieexp:accept:{self.uid}"
        self.reject.custom_id = f"cookieexp:stop:{self.uid}"
        self.paste.custom_id = f"cookieexp:paste:{self.uid}"

    async def _decide(self, interaction: discord.Interaction, mode: str) -> None:
        if not await self.bot.ensure_authorized(interaction):
            return
        await interaction.response.defer(ephemeral=True, thinking=True)
        base = owo_cookie_dir(self.bot)
        try:
            result = await asyncio.to_thread(
                owo_cookies.set_policy, base, self.account, mode, interaction.user.id
            )
        except Exception as exc:
            logger.exception("Cookie policy write failed")
            await interaction.followup.send(
                embed=build_toast_embed("Decision Failed", f"Error: `{exc}`", COLOR_STOPPED),
                ephemeral=True,
            )
            return
        if not result.get("ok"):
            await interaction.followup.send(
                embed=build_toast_embed(
                    "Decision Failed",
                    str(result.get("error") or "unknown error"),
                    COLOR_STOPPED,
                ),
                ephemeral=True,
            )
            return

        # NeuraSelf ka apna per-account pause (grind commands band / wapas chalu).
        try:
            if mode == "stop":
                await asyncio.to_thread(
                    owo_cookies.pause_account,
                    base,
                    str(result.get("account") or self.account),
                    24 * 3600,
                    "operator: cookie expired",
                )
            else:
                await asyncio.to_thread(
                    owo_cookies.resume_account,
                    base,
                    str(result.get("account") or self.account),
                )
        except Exception as exc:
            logger.debug("Grind pause toggle skipped: %s", exc)

        if mode == "oauth":
            title = "Grind Chalu ✅"
            body = (
                f"`{result.get('account')}` ab **purane OAuth method** se chalega.\n"
                "Cookie use nahi hogi. Agar Discord 429 de to bot fleet cooldown "
                "ke baad khud retry karega.\n\n"
                "Permanent fix: 🍪 Cookie → naya `connect.sid` paste karo."
            )
            color = COLOR_ONLINE
        else:
            title = "Grind Band ⏸"
            body = (
                f"`{result.get('account')}` ka **grind pause** kar diya (24h).\n"
                "Us account se koi OwO command nahi jayega, isliye 429 storm bhi nahi hogi.\n"
                "Baaki accounts chalte rahenge.\n\n"
                "Wapas chalu karna ho to 🍪 Cookie → naya cookie paste karo "
                "(pause + decision khud clear ho jayenge)."
            )
            color = COLOR_STANDBY

        # Card se buttons hata do — decision ho chuka hai.
        try:
            await interaction.message.edit(view=None)
        except Exception:
            pass
        await interaction.followup.send(
            embed=build_toast_embed(title, body, color), ephemeral=True
        )

    @discord.ui.button(label="✅  Accept — grind chalu", style=discord.ButtonStyle.success)
    async def accept(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:  # noqa: D401
        await self._decide(interaction, "oauth")

    @discord.ui.button(label="⏸  Reject — band karo", style=discord.ButtonStyle.danger)
    async def reject(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:  # noqa: D401
        await self._decide(interaction, "stop")

    @discord.ui.button(label="🔁  Naya cookie paste", style=discord.ButtonStyle.primary)
    async def paste(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:  # noqa: D401
        if not await self.bot.ensure_authorized(interaction):
            return
        await interaction.response.send_modal(OwOCookieModal(self.bot, self.account))


def cookie_prompt_embed(row: Dict[str, Any]) -> discord.Embed:
    """DM body for one expiring account."""
    ttl = int(row.get("ttl") or 0)
    state = str(row.get("state") or "")
    if state == "none":
        headline = (
            f"`{row.get('name')}` ke liye **koi cookie save nahi hai** — "
            "OAuth route 429 de raha hoga."
        )
        color = COLOR_STANDBY
    elif ttl > 0:
        headline = f"`{row.get('name')}` ki cookie **{owo_cookies.human_ttl(ttl)}** mei expire ho rahi hai."
        color = COLOR_RESTARTING
    else:
        headline = f"`{row.get('name')}` ki cookie **expire ho gayi** — OAuth fallback chal raha hai."
        color = COLOR_STOPPED
    body = (
        f"{headline}\n\n"
        "**Grinding chalu rakhni hai?**\n"
        "• ✅ **Accept** — purana OAuth method try karta rahe (429 aa sakta hai)\n"
        "• ⏸ **Reject** — sirf is account ka grind band, baaki chalte rahenge\n"
        "• 🔁 **Naya cookie** — 1 min mei permanent fix (sabse better)\n\n"
        "Jawab na do to bot apne aap purane method se koshish karta rahega."
    )
    embed = discord.Embed(
        title="🍪 Cookie Expiry Alert",
        description=body,
        color=color,
        timestamp=datetime.now(timezone.utc),
    )
    embed.set_author(name="NEXCORD DIGITAL SERVICE", icon_url=NEXCORD_LOGO_URL)
    embed.set_footer(
        text=f"COOKIE WATCH · {row.get('uid') or '—'}", icon_url=NEXCORD_LOGO_URL
    )
    return embed


class StockRefreshView(discord.ui.View):
    """`!stock` card ke saath 🔄 Refresh (live balances via engine)."""

    def __init__(self, bot: "VPSControllerBot") -> None:
        super().__init__(timeout=300)
        self.bot = bot

    @discord.ui.button(label="🔄  Refresh (live)", style=discord.ButtonStyle.primary)
    async def refresh_button(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        if not await self.bot.ensure_authorized(interaction):
            return
        await interaction.response.defer()
        base = cowoncy_dir(self.bot)
        rid = await asyncio.to_thread(
            cowoncy_client.submit_request, base, {"action": "cash"}
        )
        result = await self.bot.await_remote_result(base, rid, STOCK_TIMEOUT_SEC)
        if not result:
            await interaction.followup.send(
                embed=build_toast_embed(
                    "Engine Jawab Nahi Diya",
                    "Engine (blue-toolkit) chal raha hai? Panel se ▶ Start dabao, "
                    "ya 1 min baad dobara try karo.",
                    COLOR_STOPPED,
                )
            )
            return
        names = cowoncy_client.account_names(self.bot.accounts_mgr.load_accounts())
        rows = []
        for row in result.get("accounts") or []:
            uid = str(row.get("uid") or "")
            rows.append(
                {
                    "uid": uid,
                    "name": names.get(uid) or row.get("name") or uid,
                    "cash": int(row.get("cash") or 0),
                    "stale": bool(row.get("stale")),
                }
            )
        rows.sort(key=lambda item: item["cash"], reverse=True)
        await interaction.edit_original_response(
            embed=build_stock_embed(
                rows, live=True, note=f"Live read: {result.get('took', '?')}s"
            ),
            view=StockRefreshView(self.bot),
        )



def env_token_line_count(env_path: Optional[Path] = None) -> int:
    """`.env` me kitni ``DISCORD_BOT_TOKEN=`` lines hain (value print nahi hoti)."""
    path = Path(env_path) if env_path else Path(__file__).resolve().parent / ".env"
    try:
        text = path.read_text(encoding="utf-8", errors="ignore")
    except Exception:
        return 0
    return sum(
        1
        for line in text.splitlines()
        if line.strip().startswith(("DISCORD_BOT_TOKEN=", "export DISCORD_BOT_TOKEN="))
    )


def diag_lines(
    base_dir: Any,
    env_path: Optional[Path] = None,
    *,
    owner_ids: Optional[Set[int]] = None,
    strict_owner_only: bool = True,
    engine_running: bool = False,
    pid: Optional[int] = None,
    captchaly_keys: int = 0,
    captchaly_credits: float = 0.0,
) -> List[str]:
    """`!diag` ka sach — panel kahan se padh raha hai aur kya galat hai.

    Read-only: kuch bhi likhta nahi, sirf batata hai (pehle wala hint
    ``!diag`` command hi nahi tha — live bug).
    """
    base = Path(base_dir)
    config_dir = base / "config"
    settings = captcha_providers.settings_files(base) if config_dir.is_dir() else []
    solver = captcha_providers.solver_settings(base)
    order = captcha_providers.provider_order(base)
    min_credits = captcha_providers.min_credits(base)
    try:
        vault = captcha_providers.load_yescaptcha_entries(base)
    except Exception:
        vault = []
    yes_ready = [e for e in vault if str(e.get("status") or "ready") != "exhausted"]
    yes_balance = sum(float(e.get("balance") or 0.0) for e in yes_ready)
    token_lines = env_token_line_count(env_path)
    managers = sorted(int(uid) for uid in (owner_ids or set()))

    lines = [
        "**🏷 Paths**",
        f"• engine dir: `{base}` (config/ {'✅' if config_dir.is_dir() else '❌ NAHI hai'})",
        f"• settings files: **{len(settings)}**"
        + (f" (`{settings[0].name}` …)" if settings else " — ❌ koi nahi mili"),
        f"• `.env` token lines: **{token_lines}** "
        + ("✅" if token_lines == 1 else "❌ (duplicate/systemd last line lega)"),
        "",
        "**🔐 Access**",
        f"• owners ({len(managers)}): " + (", ".join(f"`{u}`" for u in managers) or "—"),
        f"• strict owner-only: {'on' if strict_owner_only else 'off'}",
        "",
        "**🧩 Captcha solver**",
        f"• active service: **{captcha_providers.display_name(solver.get('service') or '—')}**",
        f"• order: {' → '.join(captcha_providers.display_name(n) for n in order)} "
        f"· min_credits **{min_credits}**",
        f"• yescaptcha key in settings: "
        f"{'✅ SET' if solver.get('yescaptcha_api_key') else '❌ EMPTY'}"
        f" · vault **{len(yes_ready)}** key(s), balance **{yes_balance:.0f}**",
        f"• captchaly: **{captchaly_keys}** key(s) · **${captchaly_credits:.2f}**"
        f" · floor **${0.10 * min_credits:.2f}**",
        "",
        "**⚙️ Engine**",
        f"• {'running ✅ pid ' + str(pid) if engine_running else 'stopped ❌'}",
    ]
    if token_lines > 1:
        lines.append("")
        lines.append("⚠️ `.env` me duplicate token lines — panel ke **🤖 Token** se clean save karo.")
    if config_dir.is_dir() and settings and not solver.get("yescaptcha_api_key") and yes_ready:
        lines.append("⚠️ vault me YesCaptcha key hai par settings me nahi — **🔑 API Keys** se dobara add/sync karo.")
    return lines


def normalize_bot_token(raw: str) -> str:
    """Paste kiye token se CR/LF/quotes/``Bot `` prefix hatao."""
    token = str(raw or "").replace("\r", "").replace("\n", "").strip()
    token = token.strip().strip('"').strip("'").strip()
    if token.lower().startswith("bot "):
        token = token[4:].strip()
    return token


async def validate_bot_token(token: str, timeout_sec: float = 15.0) -> Tuple[bool, str]:
    """Discord REST se token check — `.env` likhne/restart se pehle."""
    key = normalize_bot_token(token)
    if not key:
        return False, "token khaali hai"
    try:
        import aiohttp

        timeout = aiohttp.ClientTimeout(total=timeout_sec)
        headers = {
            "Authorization": f"Bot {key}",
            "User-Agent": "DiscordBot (neuraself-panel, 1.0)",
        }
        async with aiohttp.ClientSession(timeout=timeout) as session:
            async with session.get(
                "https://discord.com/api/v10/users/@me", headers=headers
            ) as resp:
                if resp.status == 200:
                    doc = await resp.json(content_type=None)
                    name = str(doc.get("username") or "")
                    uid = str(doc.get("id") or "")
                    return True, f"{name} ({uid})" if name else "valid token"
                if resp.status == 401:
                    return False, "401 Unauthorized — token invalid / rotate ho gaya"
                return False, f"HTTP {resp.status}"
    except Exception as exc:
        return False, f"network: {exc}"


class BotTokenModal(discord.ui.Modal, title="Discord Bot Token"):
    """Panel se hi bot token badlo — REST validate + clean `.env` + auto restart."""

    def __init__(self, bot: "VPSControllerBot") -> None:
        super().__init__()
        self.bot = bot
        self.token_input = discord.ui.TextInput(
            label="Bot Token (Portal → Bot → Reset)",
            placeholder="Purana token paste karo to bhi chalega — 1 hi line save hogi",
            style=discord.TextStyle.short,
            required=True,
            min_length=40,
            max_length=200,
        )
        self.add_item(self.token_input)

    async def on_submit(self, interaction: discord.Interaction) -> None:
        if not await self.bot.ensure_authorized(interaction):
            return
        await interaction.response.defer(ephemeral=True)
        token = normalize_bot_token(self.token_input.value)
        ok, detail = await validate_bot_token(token)
        if not ok:
            await interaction.followup.send(
                embed=build_toast_embed(
                    "Token Reject",
                    f"`{detail}`\n\n"
                    "Developer Portal → **Bot → Reset Token** se naya token lo, "
                    "phir dobara try karo.",
                    COLOR_STOPPED,
                ),
                ephemeral=True,
            )
            return
        if not self.bot.persist_env("DISCORD_BOT_TOKEN", token):
            await interaction.followup.send(
                embed=build_toast_embed(
                    "Save Fail",
                    "`.env` likhne me dikkat aa gayi — `!diag` / `journalctl -u neuraself-bot` dekho.",
                    COLOR_STOPPED,
                ),
                ephemeral=True,
            )
            return
        await interaction.followup.send(
            embed=build_toast_embed(
                "Token Saved",
                f"✅ `{detail}`\n\n"
                "`.env` me sirf **1** line likhi gayi (duplicate / `\\r` / `export` "
                "sab hata diye).\n"
                "Panel **~5 second me auto restart** hoga — uske baad `!panel` se kholein.",
                COLOR_ONLINE,
            ),
            ephemeral=True,
        )
        asyncio.create_task(self.bot.restart_panel_service_later(5.0))


class ControlPanelView(discord.ui.View):
    """
    Minimalist luxury 5-button control bar beneath the Graphical Bento Dashboard:
    Start, Stop, Restart, Accounts, API Keys.
    Icons stay inside `label` so Discord never rejects button emojis.
    """

    def __init__(self, bot: "VPSControllerBot") -> None:
        super().__init__(timeout=None)
        self.bot = bot

    @discord.ui.button(
        label="▶  Start",
        style=discord.ButtonStyle.success,
        custom_id="vps_panel:start",
        row=0,
    )
    async def start_button(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        if not await self.bot.ensure_authorized(interaction):
            return

        await interaction.response.defer()

        if self.bot.manager.is_running:
            await self.bot.refresh_interaction_panel(interaction)
            await interaction.followup.send(
                embed=build_toast_embed(
                    "Node Already Active",
                    "Your cloud node is currently operational. Use **↻ Restart** to cycle or **⏹ Stop** to halt.",
                    COLOR_ONLINE,
                ),
                ephemeral=True,
            )
            return

        if self.bot.captchaly.pool:
            await self.bot.captchaly.check_and_rotate(force=True)

        # Setup pehle check karo — warna Start "kuch nahi hua" jaisa lagta hai.
        ready, why = engine_preflight()
        if not ready:
            await interaction.followup.send(
                embed=build_toast_embed(
                    "Engine Setup Adhura",
                    f"`{why}`\n\n"
                    "Fix: VPS par install/update block dobara chalao "
                    "(NEURASELF_DIR + TARGET_COMMAND + engine venv wahi set karta hai).\n"
                    "Phir **▶ Start** dabao.",
                    COLOR_STOPPED,
                ),
                ephemeral=True,
            )

        try:
            await self.bot.manager.start()
        except Exception as exc:
            await self.bot.refresh_interaction_panel(interaction)
            await interaction.followup.send(
                embed=build_toast_embed(
                    "Deployment Failed",
                    f"Could not launch cloud instance: `{exc}`",
                    COLOR_STOPPED,
                ),
                ephemeral=True,
            )
            return

        await self.bot.sync_presence()
        await asyncio.sleep(1.5)
        if not self.bot.manager.is_running:
            tail = "\n".join(list(self.bot.manager.buffer.lines)[-4:])[:400]
            await interaction.followup.send(
                embed=build_toast_embed(
                    "Engine Turant Band Ho Gaya",
                    (f"```\n{tail}\n```" if tail else "Koi output nahi aaya.")
                    + "\nCommand fail hui — `journalctl -u neuraself-bot -n 40` dekho.",
                    COLOR_STOPPED,
                ),
                ephemeral=True,
            )
        await asyncio.sleep(0.2)
        msg = await self.bot.refresh_interaction_panel(interaction)
        if msg:
            self.bot.set_active_panel(msg)

    @discord.ui.button(
        label="⏹  Stop",
        style=discord.ButtonStyle.danger,
        custom_id="vps_panel:stop",
        row=0,
    )
    async def stop_button(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        if not await self.bot.ensure_authorized(interaction):
            return

        await interaction.response.defer()

        if not self.bot.manager.is_running:
            await self.bot.refresh_interaction_panel(interaction)
            await interaction.followup.send(
                embed=build_toast_embed(
                    "Node Already Offline",
                    "No active cloud runtime is running. Press **▶ Start** to launch.",
                    COLOR_STANDBY,
                ),
                ephemeral=True,
            )
            return

        await self.bot.manager.stop()
        await self.bot.sync_presence()
        await self.bot.refresh_interaction_panel(interaction)
        await self.bot.update_active_panel_once()

    @discord.ui.button(
        label="↻  Restart",
        style=discord.ButtonStyle.secondary,
        custom_id="vps_panel:restart",
        row=0,
    )
    async def restart_button(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        if not await self.bot.ensure_authorized(interaction):
            return

        await interaction.response.defer()

        await self.bot.refresh_interaction_panel(interaction, restarting=True)

        if self.bot.manager.is_running:
            await self.bot.manager.stop()
            await asyncio.sleep(0.3)

        if self.bot.captchaly.pool:
            await self.bot.captchaly.check_and_rotate(force=True)

        try:
            await self.bot.manager.start()
        except Exception as exc:
            await self.bot.refresh_interaction_panel(interaction)
            await interaction.followup.send(
                embed=build_toast_embed(
                    "Reboot Failed",
                    f"Could not restart cloud instance: `{exc}`",
                    COLOR_STOPPED,
                ),
                ephemeral=True,
            )
            return

        await self.bot.sync_presence()
        await asyncio.sleep(0.2)
        msg = await self.bot.refresh_interaction_panel(interaction)
        if msg:
            self.bot.set_active_panel(msg)

    @discord.ui.button(
        label="👤  Accounts",
        style=discord.ButtonStyle.secondary,
        custom_id="vps_panel:accounts",
        row=0,
    )
    async def accounts_button(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        if not await self.bot.ensure_authorized(interaction):
            return

        _, total_cnt = self.bot.accounts_mgr.counts()
        if total_cnt == 0:
            await interaction.response.send_modal(
                AddAccountsModal(self.bot, public_panel_message=interaction.message)
            )
            return

        if interaction.message is not None:
            self.bot.set_active_panel(interaction.message)

        embed = build_accounts_status_embed(self.bot.accounts_mgr)
        await interaction.response.send_message(
            embed=embed,
            view=AccountVaultView(self.bot),
            ephemeral=True,
        )

    @discord.ui.button(
        label="🔑  API Keys",
        style=discord.ButtonStyle.secondary,
        custom_id="vps_panel:apikey",
        row=0,
    )
    async def api_key_button(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        if not await self.bot.ensure_authorized(interaction):
            return

        await interaction.response.send_message(
            embed=build_api_key_chooser_embed(self.bot),
            view=ApiKeyChooserView(self.bot),
            ephemeral=True,
        )

    @discord.ui.button(
        label="🤖  Token",
        style=discord.ButtonStyle.secondary,
        custom_id="vps_panel:token",
        row=2,
    )
    async def token_button(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        """Bot token badlo — `.env` dedupe + validate + auto restart."""
        if not await self.bot.ensure_authorized(interaction):
            return
        await interaction.response.send_modal(BotTokenModal(self.bot))

    @discord.ui.button(
        label="🍪  Cookie",
        style=discord.ButtonStyle.secondary,
        custom_id="vps_panel:cookie",
        row=1,
    )
    async def cookie_button(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        """Paste an owobot.com cookie — captcha solving without Discord OAuth."""
        if not await self.bot.ensure_authorized(interaction):
            return
        await interaction.response.send_modal(OwOCookieModal(self.bot))


class VPSControllerBot(commands.Bot):
    def __init__(
        self,
        *,
        manager: VPSProcessManager,
        captchaly: CaptchalyConfigManager,
        accounts_mgr: NeuraAccountsManager,
        allowed_user_ids: Set[int],
        auto_channel_id: Optional[int] = None,
        command_prefix: str = "!",
        enable_message_content: bool = True,
    ) -> None:
        intents = discord.Intents.default()
        intents.message_content = enable_message_content

        super().__init__(
            command_prefix=commands.when_mentioned_or(command_prefix),
            intents=intents,
            help_command=None,
        )
        self.manager = manager
        self.captchaly = captchaly
        self.accounts_mgr = accounts_mgr
        self.allowed_user_ids = allowed_user_ids
        # Owner-only mode: exactly these IDs (plus the Discord app owner) may
        # drive the node. Guild admins get nothing — see is_user_authorized().
        raw_owner_ids = _parse_allowed_users(os.getenv("OWNER_IDS", ""))
        self.owner_ids: Set[int] = raw_owner_ids or set(DEFAULT_OWNER_IDS)
        self.strict_owner_only = _parse_bool(os.getenv("STRICT_OWNER_ONLY"), default=True)
        # Discord application ka owner + uske team members ko bhi andar aane dena
        # ya nahi. Default OFF: warna app team ka koi bhi member bina OWNER_IDS
        # me hone ke bawajood poora node chala leta tha (aur cache ho jata tha).
        self.allow_app_owner = _parse_bool(os.getenv("ALLOW_APP_OWNER"), default=False)
        self.auto_leave_unauthorized = _parse_bool(
            os.getenv("AUTO_LEAVE_UNAUTHORIZED"), default=False
        )
        self._deny_notify_at: Dict[str, float] = {}
        self._access_denied_log = Path(self.captchaly.base_dir) / "data" / DENIED_LOG_FILENAME
        self.uptime = UptimeTracker(self.captchaly.base_dir)
        self.panel_style = (os.getenv("PANEL_STYLE") or "banner").strip().lower()
        theme = (os.getenv("PANEL_THEME") or DEFAULT_PANEL_THEME).strip().lower()
        self.panel_theme = theme if theme in BANNER_THEMES else DEFAULT_PANEL_THEME
        self.auto_channel_id = auto_channel_id
        self.active_panel_message: Optional[discord.Message] = None
        self._ui_updater_task: Optional[asyncio.Task] = None
        self._pool_watchdog_task: Optional[asyncio.Task] = None
        self._auto_backup_task: Optional[asyncio.Task] = None
        self._debounced_backup_task: Optional[asyncio.Task] = None
        self._reload_lock = asyncio.Lock()
        self._synced_once: bool = False
        self.auto_start = _parse_bool(os.getenv("AUTO_START"), default=True)
        self._target_task: Optional[asyncio.Task] = None
        self._target_alerts = 0
        self._branding_checked: bool = False
        self._exhausted_alerted: bool = False
        self._cached_owner_ids: Set[int] = set()
        self._known_operator_ids: Set[int] = set()
        self._backup_meta_file = self.captchaly.base_dir / ".nexcord_backup_meta.json"
        self._load_backup_meta()

        # Captcha solve → DM notifier
        raw_dm_user = os.getenv("CAPTCHA_DM_USER_ID", "").strip()
        self.captcha_dm_user_id: int = (
            int(raw_dm_user) if raw_dm_user.isdigit() else CAPTCHA_DM_DEFAULT_USER_ID
        )
        self.captcha_dm_enabled: bool = _parse_bool(
            os.getenv("CAPTCHA_DM_NOTIFY"), default=True
        )
        self._captcha_dm_task: Optional[asyncio.Task] = None
        self._captcha_log_cursor: int = 0
        self._captcha_dm_recent: dict = {}
        self.captcha_dm_total: int = 0

        # OwO cowoncy transfer logger
        self.owologs = OwologsStore(self.captchaly.base_dir)
        self._owo_feed_task: Optional[asyncio.Task] = None
        self._owo_seen: dict = {}
        self._owo_recent_msgs: list = []

        # Verify Guard (real-human challenge feed)
        self.vguard = VerifyGuardStore(self.captchaly.base_dir)
        self._vguard_task: Optional[asyncio.Task] = None
        self._vguard_seen: dict = {}
        self.vguard_dm_total: int = 0
        self._owo_ids_cache: Set[str] = set()
        self._owo_ids_ts: float = 0.0

    # ── Verify Guard (OwO "are you a real human?") ──────────────────────────
    def _captcha_pool_summary(self) -> dict:
        """Best-effort read of the shared key pool (for status + DMs)."""
        try:
            base = detect_neuraself_dir(os.getenv("TARGET_COMMAND", "") or DEFAULT_TARGET_COMMAND)
            path = Path(base) / "config" / "captchaly_keys.json"
            if not path.is_file():
                return {}
            doc = json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            return {}
        keys = doc.get("keys") or []
        usable, total_bal = [], 0.0
        for entry in keys:
            if not isinstance(entry, dict):
                continue
            if entry.get("status") in ("exhausted", "invalid"):
                continue
            try:
                bal = float(entry.get("balance") or 0)
            except (TypeError, ValueError):
                bal = 0.0
            if entry.get("balance") is None or bal > 0.0015:
                usable.append(entry)
                total_bal += bal
        active = next(
            (e for e in usable if e.get("key") == doc.get("active")),
            usable[0] if usable else {},
        )
        return {
            "total_keys": len(keys),
            "usable_keys": len(usable),
            "active_email": active.get("email") or "",
            "active_balance": active.get("balance"),
            "total_balance": round(total_bal, 4),
            "solves_left": int(total_bal / 0.0027) if total_bal else 0,
        }

    def _build_verify_embed(self, event: dict) -> discord.Embed:
        kind = event.get("event") or "detected"
        account = str(event.get("account") or "account")[:40]
        url = str(event.get("url") or "")
        attempt = event.get("attempt")
        try:
            warning = int(event.get("warning")) if event.get("warning") else None
            warning_max = int(event.get("warning_max")) if event.get("warning_max") else None
        except (TypeError, ValueError):
            warning, warning_max = None, None
        warn_txt = (
            f"**Warning {warning}/{warning_max}**"
            if warning and warning_max
            else "`—`"
        )

        if kind == "detected":
            title = "⚠️ Real-Human Check Detected"
            color = COLOR_STANDBY
            if event.get("enabled") is False or event.get("auto") is False:
                desc = (
                    f"**{account}** par OwO ka verify challenge aaya hai aur "
                    "**auto-solve OFF** hai.\n"
                    "Turant link kholo aur solve karo — 10 minute ke andar, "
                    "warna ban lagega."
                )
            else:
                providers = [str(p) for p in (event.get("providers") or []) if str(p or "").strip()]
                provider_line = (
                    f"\nProvider(s): `{'`, `'.join(providers)}`" if providers else ""
                )
                desc = (
                    f"**{account}** par OwO ka verify challenge aaya.\n"
                    "Guard **khud solve kar raha hai** (funded provider — Captchaly "
                    "ya YesCaptcha, 25 sec retry) — tumhe kuch karne ki zarurat nahi.\n"
                    f"{provider_line}\n"
                    "_Sirf tab kuch karna jab neeche `❌ Failed` ya "
                    "`❗ Still unsolved` aaye._"
                )
        elif kind == "escalate":
            title = "❗ Still Unsolved — Your Help Needed"
            color = COLOR_RESTARTING
            minutes = event.get("minutes_left")
            desc = (
                f"**{account}** ka verify challenge abhi tak solve nahi hua "
                f"({attempt} attempts).\n"
                + (f"**~{minutes} minute bache hain.**\n" if minutes else "")
                + "Ab link khol ke khud solve kar do, warna ban ho sakta hai."
            )
        elif kind == "solved":
            title = "✅ Verified Automatically"
            color = COLOR_COMPLETED
            desc = (
                f"**{account}** ka real-human check pass ho gaya"
                + (f" (attempt {attempt})." if attempt else ".")
                + "\nGrind chalu hai, kuch karne ki zarurat nahi."
            )
        elif kind == "failed":
            title = "❌ Verification Failed — Act Now"
            color = COLOR_STOPPED
            desc = (
                f"**{account}** ka verify challenge solve **nahi** ho paya.\n"
                "**Turant** link khol ke manually solve karo (10 min window), "
                "warna OwO ban kar dega."
            )
        elif kind == "error":
            title = "⚠️ Verify Guard — Solve Failed"
            color = COLOR_RESTARTING
            reason = str(event.get("reason") or "unknown")
            hints = {
                "no_challenge": "OwO page par challenge id nahi mila — page ka structure badla hai.",
                "hcaptcha_page": "Purana hCaptcha page mila — fallback captcha service use hoga.",
                "auth_unauthorized": "OwO session nahi bana (OAuth callback fail) — cookie paste karo.",
                "oauth_500": "OwO ka login callback 500 de raha hai — retry ho raha hai.",
                "verify_failed": "Verify request bheja par OwO ne accept nahi kiya.",
                "verify_unauthorized": "Verify ke liye login chahiye (session expired).",
                "no_account_token": "Account token missing.",
                "keys_exhausted": "Saari captcha keys khatam.",
                "no_captcha_token": "Captchaly se hCaptcha token nahi mila (key/balance/page URL dekho).",
                "no_active_challenge": "OwO kehta hai koi pending challenge nahi (already solved/expired).",
                "verify_rejected": "OwO ne verify token reject kiya (sitekey/shape galat).",
                "not_cleared": "POST verify ne 200 diya par challenge clear nahi hua — OwO ne token accept nahi kiya (uuid+token bhi try hua).",
                "oauth_429": "Discord ne OAuth login **rate-limit (429)** kar diya — ye captcha ka issue nahi. Bot 4 min tak login nahi karega; link **mobile data/VPN** se manually solve karo.",
                "oauth_cooldown": "OAuth cooldown chal raha hai (429 ke baad) — guard jaan-boojh kar login nahi kar raha taaki block gehri na ho. Link mobile data se manually solve karo.",
            }
            desc = (
                f"**{account}** ka auto-solve fail hua.\n"
                f"Reason: `{reason}`\n"
                + (hints.get(reason, "Log me detail dekho.") + "\n")
                + "Us account ka challenge **manually** solve karna padega "
                "(link neeche)."
            )
        elif kind == "guard_off":
            title = "⚠️ Guard OFF tha — Challenge Aa Gaya"
            color = COLOR_RESTARTING
            desc = (
                f"**{account}** par OwO challenge aaya aur guard ka flag "
                "**OFF** tha.\n"
                "Self-heal ne use **auto ON** kar diya hai (agar enabled tha).\n"
                "Agar ye message baar-baar aaye to `/verifyguard auto on` "
                "chala kar confirm karo."
            )
        elif kind == "strikes":
            total = int(event.get("strikes") or 0)
            ban_at = int(event.get("ban_at") or 3)
            alert_at = int(event.get("alert_at") or 2)
            title = (
                "🚨 OwO Strike Limit — Account Ban Risk"
                if total >= alert_at
                else "⚠️ OwO Strike Counter"
            )
            color = COLOR_STOPPED if total >= alert_at else COLOR_RESTARTING
            desc = (
                f"**{account}** par OwO strikes: **{total}/{ban_at}**\n"
                + (
                    f"**{ban_at} par account BAN ho jayega.**\n"
                    "Is account ka grind turant pause karo (panel → Accounts → "
                    "disable) aur manually verify karo."
                    if total >= alert_at
                    else "Abhi safe hai — guard solve kar raha hai."
                )
            )
        elif kind == "keys_exhausted":
            title = "💰 Captchaly Keys Khatam — Add Karein"
            color = COLOR_STOPPED
            total = event.get("total_keys")
            usable = event.get("usable_keys")
            desc = (
                "**Saari Captchaly API keys ka balance khatam** ho gaya hai, "
                "isliye auto-solve nahi ho payega.\n"
                f"Keys: `{usable if usable is not None else '?'}` usable / "
                f"`{total if total is not None else '?'}` total\n"
                "**Panel → 🔑 API Keys** me nayi key paste karo (free $0.10 = "
                "~35 solves).\n"
                "Agar koi account abhi challenge par hai to link khol ke "
                "**manually solve** kar do."
            )
        else:  # ban
            title = "⛔ OwO Ban Notice"
            color = COLOR_STOPPED
            desc = (
                f"**{account}** ke liye OwO ne ban notice bheja hai.\n"
                "Us account par commands bhejna band karo (auto-pause recommended) "
                "— ban escalate hota hai."
            )
            raw = str(event.get("text") or "")
            if raw:
                desc += f"\n\n> {raw[:200]}"

        embed = discord.Embed(
            title=title,
            description=desc,
            color=color,
            timestamp=datetime.now(timezone.utc),
        )
        embed.set_author(name="NEXCORD DIGITAL SERVICE", icon_url=NEXCORD_LOGO_URL)
        embed.add_field(name="Account", value=f"`{account}`", inline=True)
        embed.add_field(
            name="Attempt",
            value=f"`{attempt}`" if attempt else "`—`",
            inline=True,
        )
        embed.add_field(
            name="Mode",
            value="`auto-solve ON`" if self.vguard["enabled"] and self.vguard["auto_solve"] else "`auto-solve OFF`",
            inline=True,
        )
        if warning:
            embed.add_field(name="Warning", value=warn_txt, inline=True)
        if kind == "keys_exhausted":
            try:
                summary = self._captcha_pool_summary()
            except Exception:
                summary = {}
            if summary:
                embed.add_field(
                    name="Pool",
                    value=(
                        f"`{summary.get('usable_keys', 0)}` usable / "
                        f"`{summary.get('total_keys', 0)}` total · "
                        f"~`{summary.get('solves_left', 0)}` solves left"
                    ),
                    inline=False,
                )
        if url:
            embed.add_field(name="Verify Link", value=f"[Open link]({url})"[:1000], inline=False)
        embed.set_footer(text="VERIFY GUARD · NEXCORD VAULT", icon_url=NEXCORD_LOGO_URL)
        return embed

    async def send_verify_dm(self, event: dict, test: bool = False) -> bool:
        """DM the operator about one verify-guard stage."""
        if not self.vguard["enabled"] and not test:
            return False
        embed = self._build_verify_embed(event)
        if test:
            embed.title = "🧪 Verify Guard Test"
            embed.description = (
                "Aisa DM har baar aayega jab kisi bhi account par OwO ka "
                "real-human check aayega, solve hone par, ya fail hone par."
            )
        try:
            target = self.get_user(self.vguard.dm_user_id)
            if target is None:
                target = await self.fetch_user(self.vguard.dm_user_id)
            await target.send(embed=embed)
        except Exception as exc:
            logger.warning("Verify guard DM failed: %s", exc)
            return False
        if not test and event.get("event") != "escalate":
            self.vguard_dm_total += 1
        return True

    async def _verify_guard_loop(self) -> None:
        """Tail data/verify_events.jsonl written by the NeuraSelf Verify Guard."""
        try:
            await asyncio.sleep(4.0)
            # Restart ke baad bhi "instant" rahe: feed shuru se padho par sirf
            # pichhle 10 minute ke events DM karo (dedupe already laga hua hai).
            offset = 0
            replay_after = time.time() - 600.0
            while not self.is_closed():
                await asyncio.sleep(3.0)
                events, offset = read_dm_events(self.vguard.feed_path, offset)
                if not events:
                    continue
                for doc in events:
                    event = normalise_event(doc)
                    if not event:
                        continue
                    if float(event.get("ts") or 0) < replay_after:
                        continue
                    key = event_key(event)
                    if key in self._vguard_seen:
                        continue
                    self._vguard_seen[key] = time.time()
                    if len(self._vguard_seen) > 500:
                        cutoff = time.time() - 7200.0
                        self._vguard_seen = {
                            k: v for k, v in self._vguard_seen.items() if v >= cutoff
                        }
                    self.vguard.record(event["event"], event.get("ts"))
                    await self.send_verify_dm(event)
        except asyncio.CancelledError:
            pass
        except Exception:
            logger.exception("Verify guard feed watcher crashed")

    # ── OwO cowoncy transfer logger ─────────────────────────────────────────
    def _our_account_ids(self) -> Set[str]:
        """Discord user ids of every account stored in the vault (60s cache)."""
        now = time.time()
        if self._owo_ids_ts and (now - self._owo_ids_ts) < 60.0:
            return self._owo_ids_cache
        ids: Set[str] = set()
        try:
            for acc in self.accounts_mgr.load_accounts():
                raw_id = acc.get("id") or acc.get("user_id")
                if raw_id and str(raw_id).isdigit():
                    ids.add(str(raw_id))
                uid = extract_user_id_from_token(str(acc.get("token") or ""))
                if uid:
                    ids.add(str(uid))
        except Exception:
            pass
        self._owo_ids_cache = ids
        self._owo_ids_ts = now
        return ids

    def _our_account_names(self) -> Set[str]:
        names: Set[str] = set()
        try:
            for acc in self.accounts_mgr.load_accounts():
                name = str(acc.get("name") or "").strip().lower()
                if name:
                    names.add(name)
        except Exception:
            pass
        return names

    @staticmethod
    def _resolve_party(message: Optional[discord.Message], name: str) -> tuple:
        """Best-effort (display_name, user_id) for a name OwO printed."""
        guild = getattr(message, "guild", None) if message is not None else None
        if guild is not None:
            try:
                member = guild.get_member_named(name) or discord.utils.find(
                    lambda m: m.name.lower() == name.lower()
                    or (m.display_name or "").lower() == name.lower(),
                    guild.members,
                )
            except Exception:
                member = None
            if member is not None:
                return member.display_name or member.name, str(member.id)
        return name, None

    def _owo_direction(
        self, sender: str, target: str, sender_id: Optional[str], target_id: Optional[str]
    ) -> str:
        ours = self._our_account_ids()
        our_names = self._our_account_names()
        sender_ours = (sender_id is not None and str(sender_id) in ours) or (
            sender.lower() in our_names
        )
        target_ours = (target_id is not None and str(target_id) in ours) or (
            target.lower() in our_names
        )
        if sender_ours and target_ours:
            return "internal"
        if sender_ours:
            return "sent"
        if target_ours:
            return "received"
        return "other"

    OWO_TITLES = {
        "sent": ("📤 Cowoncy Sent", COLOR_ONLINE),
        "received": ("📥 Cowoncy Received", COLOR_COMPLETED),
        "internal": ("🔁 Internal Transfer", COLOR_RESTARTING),
        "other": ("👀 OwO Transfer", COLOR_STANDBY),
        "test": ("🧪 OwO Logs Test", COLOR_ONLINE),
    }

    def _build_owo_embed(self, event: dict, direction: str) -> discord.Embed:
        title, color = self.OWO_TITLES.get(direction, self.OWO_TITLES["other"])
        sender = str(event.get("sender") or "unknown")
        target = str(event.get("target") or "unknown")
        amount = int(event.get("amount") or 0)
        source = str(event.get("source") or "channel")

        embed = discord.Embed(
            title=title,
            color=color,
            timestamp=datetime.now(timezone.utc),
        )
        embed.set_author(name="NEXCORD DIGITAL SERVICE", icon_url=NEXCORD_LOGO_URL)
        embed.add_field(name="From", value=f"`{sender[:60]}`", inline=True)
        embed.add_field(name="To", value=f"`{target[:60]}`", inline=True)
        embed.add_field(name="Amount", value=f"**{amount:,}** cowoncy", inline=True)
        if source == "dm":
            where = "OwO DM (account feed)"
        else:
            channel_name = event.get("channel") or "channel"
            guild_name = event.get("guild") or ""
            where = f"#{channel_name}" + (f" · {guild_name}" if guild_name else "")
        embed.add_field(name="Where", value=f"`{where[:90]}`", inline=False)
        embed.set_footer(text="OWO LOGS · NEXCORD VAULT", icon_url=NEXCORD_LOGO_URL)
        return embed

    async def _dispatch_owo_event(self, event: dict) -> bool:
        """Post one transfer event into the configured channel."""
        store = self.owologs
        if not store.enabled or not store.channel_id:
            return False
        sender = str(event.get("sender") or "")
        target = str(event.get("target") or "")
        direction = event.get("direction") or self._owo_direction(
            sender,
            target,
            event.get("sender_id"),
            event.get("target_id"),
        )
        if store.mode == "mine" and direction == "other":
            return False

        channel = self.get_channel(int(store.channel_id))
        if channel is None:
            try:
                channel = await self.fetch_channel(int(store.channel_id))
            except Exception as exc:
                logger.warning("OwO logs channel %s not reachable: %s", store.channel_id, exc)
                return False
        if channel is None:
            return False

        try:
            await channel.send(embed=self._build_owo_embed(event, direction))
        except Exception as exc:
            logger.warning("OwO log post failed: %s", exc)
            return False

        store.record_event()
        return True

    @staticmethod
    def _member_display_name(message: Optional[discord.Message], user_id) -> Optional[str]:
        guild = getattr(message, "guild", None) if message is not None else None
        if guild is None or not user_id:
            return None
        try:
            member = guild.get_member(int(user_id))
        except (TypeError, ValueError, AttributeError):
            return None
        if member is None:
            return None
        return member.display_name or member.name

    async def handle_owo_transfer_message(self, message: discord.Message) -> None:
        """Mirror OwO's public transfer confirmations into the log channel."""
        author = getattr(message, "author", None)
        if author is None or author.id != OWO_BOT_ID:
            return

        text = message.content or ""
        try:
            self._owo_recent_msgs.append(
                {
                    "channel": getattr(message.channel, "name", "dm"),
                    "text": text.replace("\n", " ")[:120],
                    "ts": datetime.now(timezone.utc).strftime("%H:%M"),
                }
            )
            del self._owo_recent_msgs[:-6]
        except Exception:
            pass

        if not self.owologs.enabled or not self.owologs.channel_id:
            return
        event = parse_transfer(text)
        if not event:
            return

        key = f"msg:{message.id}"
        now = time.time()
        if key in self._owo_seen:
            return
        self._owo_seen[key] = now
        if len(self._owo_seen) > 600:
            cutoff = now - 3600.0
            self._owo_seen = {k: v for k, v in self._owo_seen.items() if v >= cutoff}

        sender_id = event.get("sender_id")
        target_id = event.get("target_id")
        sender_name = self._member_display_name(message, sender_id)
        target_name = self._member_display_name(message, target_id)
        if sender_name is None:
            sender_name, sender_id = self._resolve_party(message, event["sender"])
        if target_name is None:
            target_name, target_id = self._resolve_party(message, event["target"])
        channel_name = getattr(message.channel, "name", "channel")
        guild_name = getattr(getattr(message, "guild", None), "name", "")

        await self._dispatch_owo_event(
            {
                **event,
                "sender": sender_name,
                "target": target_name,
                "sender_id": sender_id,
                "target_id": target_id,
                "source": "channel",
                "channel": channel_name,
                "guild": guild_name,
                "event_id": key,
            }
        )

    async def _owo_feed_loop(self) -> None:
        """Tail data/owo_transfers.jsonl so DM transfers reach the log channel."""
        try:
            await asyncio.sleep(4.0)
            path = self.owologs.dm_feed_path
            offset = path.stat().st_size if path.is_file() else 0
            while not self.is_closed():
                await asyncio.sleep(3.0)
                events, offset = read_dm_events(self.owologs.dm_feed_path, offset)
                if not events or not self.owologs.enabled:
                    continue
                for doc in events:
                    event = normalise_dm_event(doc)
                    if not event:
                        continue
                    key = str(event.get("event_id") or "")
                    if key and key in self._owo_seen:
                        continue
                    if key:
                        self._owo_seen[key] = time.time()
                    await self._dispatch_owo_event(event)
        except asyncio.CancelledError:
            pass
        except Exception:
            logger.exception("OwO DM feed watcher crashed")

    # ── Captcha solve → private DM ──────────────────────────────────────────
    async def send_captcha_dm(
        self,
        *,
        kind: str = "image",
        code: Optional[str] = None,
        raw_line: str = "",
        test: bool = False,
    ) -> bool:
        """Send exactly one private DM about a captcha solve to the operator."""
        if not self.captcha_dm_enabled and not test:
            return False
        if kind == "link":
            title = "Captcha Solved · Link"
            desc = (
                "hCaptcha verified successfully on the target server.\n"
                "Continuing to grind automatically."
            )
        else:
            title = "Captcha Solved · Image"
            desc = (
                f"Captcha answer: `{(code or '------').upper()}`\n"
                "Submitted automatically, resuming grind."
            )
        if test:
            title = "Captcha DM Test"
            desc = "Notifier is working. Every captcha solve will arrive here instantly."

        embed = discord.Embed(
            title=f"✅ {title}",
            description=desc,
            color=COLOR_COMPLETED,
            timestamp=datetime.now(timezone.utc),
        )
        embed.add_field(
            name="Node",
            value=f"`{ENGINE_BRAND}`",
            inline=True,
        )
        embed.add_field(
            name="Total Solves", value=f"`{self.captcha_dm_total + (0 if test else 1)}`",
            inline=True,
        )
        if raw_line and not test:
            embed.set_footer(
                text=strip_ansi(raw_line)[:180], icon_url=NEXCORD_LOGO_URL
            )
        else:
            embed.set_footer(text="NEXCORD DIGITAL SERVICE", icon_url=NEXCORD_LOGO_URL)

        try:
            target = self.get_user(self.captcha_dm_user_id)
            if target is None:
                target = await self.fetch_user(self.captcha_dm_user_id)
            await target.send(embed=embed)
        except Exception as exc:
            logger.warning("Captcha DM to %s failed: %s", self.captcha_dm_user_id, exc)
            return False

        if not test:
            self.captcha_dm_total += 1
        return True

    async def _captcha_dm_loop(self) -> None:
        """Watch live target-process logs and DM the operator after every solve."""
        try:
            await asyncio.sleep(2.0)
            while not self.is_closed():
                await asyncio.sleep(CAPTCHA_DM_POLL_SEC)
                if not self.captcha_dm_enabled:
                    continue
                try:
                    new_lines, self._captcha_log_cursor = self.manager.buffer.get_new_lines(
                        self._captcha_log_cursor
                    )
                except Exception:
                    continue
                if not new_lines:
                    continue

                now = time.time()
                sent = 0
                for event in extract_captcha_events(new_lines):
                    dedupe_key = (event["kind"], event["code"])
                    last = self._captcha_dm_recent.get(dedupe_key, 0.0)
                    if now - last < CAPTCHA_DM_DEDUPE_SEC:
                        continue
                    self._captcha_dm_recent[dedupe_key] = now
                    if await self.send_captcha_dm(
                        kind=event["kind"],
                        code=event["code"],
                        raw_line=event["line"],
                    ):
                        sent += 1
                    if sent >= CAPTCHA_DM_MAX_PER_BATCH:
                        break

                if len(self._captcha_dm_recent) > 200:
                    cutoff = now - 120.0
                    self._captcha_dm_recent = {
                        k: v for k, v in self._captcha_dm_recent.items() if v >= cutoff
                    }
        except asyncio.CancelledError:
            pass
        except Exception:
            logger.exception("Captcha DM watcher crashed")

    def _load_backup_meta(self) -> None:
        self._last_backup_fingerprint: str = ""
        if not self._backup_meta_file.is_file():
            return
        try:
            doc = json.loads(self._backup_meta_file.read_text(encoding="utf-8"))
            if isinstance(doc, dict):
                self._last_backup_fingerprint = str(doc.get("last_fingerprint") or "")
                for uid in doc.get("operator_ids", []):
                    if isinstance(uid, int) or (isinstance(uid, str) and uid.isdigit()):
                        self._known_operator_ids.add(int(uid))
        except Exception:
            pass

    def _save_backup_meta(self) -> None:
        if not self.captchaly.base_dir.exists():
            return
        try:
            payload = {
                "last_fingerprint": self._last_backup_fingerprint,
                "operator_ids": sorted(self._known_operator_ids),
            }
            self._backup_meta_file.write_text(
                json.dumps(payload, indent=2) + "\n", encoding="utf-8"
            )
        except Exception:
            pass

    def render_embed(self, restarting: bool = False) -> discord.Embed:
        return build_panel_embed(
            self.manager,
            captchaly=self.captchaly,
            bot_user=self.user,
            restarting=restarting,
        )

    def banner_panel_kwargs(self, restarting: bool = False) -> Dict[str, Any]:
        """Live stats for the pink×blue banner panel."""
        try:
            accounts_active, accounts_total = self.accounts_mgr.counts()
        except Exception:
            accounts_active, accounts_total = 0, 0
        try:
            credits = float(self.captchaly.total_pool_credits())
            key_count = len(self.captchaly.pool)
        except Exception:
            credits, key_count = 0.0, 0
        try:
            cpu_percent = psutil.cpu_percent(interval=None)
        except Exception:
            cpu_percent = 0.0
        try:
            mem = psutil.virtual_memory()
            ram_percent = float(mem.percent)
            ram_used = mem.used / (1024 ** 3)
            ram_total = mem.total / (1024 ** 3)
        except Exception:
            ram_percent, ram_used, ram_total = 0.0, 0.0, 0.0
        try:
            runtime_text = self.manager.get_uptime_str()
        except Exception:
            runtime_text = "—"
        return {
            "accounts_active": accounts_active,
            "accounts_total": accounts_total,
            "credits_usd": credits,
            "key_count": key_count,
            "cpu_percent": cpu_percent,
            "ram_percent": ram_percent,
            "ram_used_gb": ram_used,
            "ram_total_gb": ram_total,
            "running": bool(self.manager.is_running) and not restarting,
            "restarting": restarting,
            "runtime_text": runtime_text,
            "theme": self.panel_theme,
            "node_id": self.node_fingerprint,
            "build": PANEL_BUILD,
        }

    async def render_dashboard_file(self, restarting: bool = False) -> discord.File:
        if self.panel_style != "classic":
            png_bytes = await asyncio.to_thread(
                lambda: render_banner_panel(**self.banner_panel_kwargs(restarting))
            )
        else:
            png_bytes = await asyncio.to_thread(
                render_dashboard_png_bytes,
                self.manager,
                self.captchaly,
                restarting,
                self.accounts_mgr,
            )
        return discord.File(io.BytesIO(png_bytes), filename=DASHBOARD_FILENAME)

    @staticmethod
    def persist_env(key: str, value: str, env_path: Optional[Path] = None) -> bool:
        """``KEY=value`` ko `.env` me **single line** ke roop me likho.

        Duplicate lines systemd ``EnvironmentFile`` me aakhri wali jeetati hain —
        isi wajah se purana token chalta reh jata tha aur bot ``401 Improper
        token`` deta tha. Yahan duplicates + ``export KEY=`` form + CR sab hata
        kar hi ek line likhi jati hai (aur file ``0600`` ho jati hai).
        """
        try:
            env_path = Path(env_path) if env_path else Path(__file__).resolve().parent / ".env"
            clean = str(value).replace("\r", "").replace("\n", "").strip()
            lines: List[str] = []
            if env_path.is_file():
                lines = env_path.read_text(encoding="utf-8", errors="ignore").splitlines()
            out: List[str] = []
            replaced = False
            plain = f"{key}="
            exported = f"export {key}="
            for line in lines:
                stripped = line.strip()
                if stripped.startswith(plain) or stripped.startswith(exported):
                    if not replaced:
                        out.append(f"{key}={clean}")
                        replaced = True
                    continue  # duplicate / export form: chhod do
                out.append(line.rstrip("\r"))
            if not replaced:
                out.append(f"{key}={clean}")
            tmp = env_path.with_suffix(".env.tmp")
            tmp.write_text("\n".join(out).rstrip("\n") + "\n", encoding="utf-8")
            try:
                os.chmod(tmp, 0o600)
            except OSError:
                pass
            os.replace(tmp, env_path)
            return True
        except Exception as exc:
            logger.debug("Could not persist %s: %s", key, exc)
            return False

    async def restart_panel_service_later(
        self, delay: float = 5.0, service: str = ""
    ) -> None:
        """Token badalne ke baad panel service restart — naya `.env` load ho jaye."""
        await asyncio.sleep(max(1.0, float(delay)))
        name = service or os.getenv("NEURASELF_SERVICE", "neuraself-bot")
        try:
            proc = await asyncio.create_subprocess_exec(
                "systemctl",
                "restart",
                name,
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.DEVNULL,
            )
            await proc.wait()
        except Exception as exc:
            logger.warning("Panel service restart (%s) failed: %s", name, exc)

    def uptime_payload(self) -> Dict[str, Any]:
        """Everything the `/uptime` card needs."""
        manager = self.manager
        running = bool(getattr(manager, "is_running", False))
        started_at = getattr(manager, "started_at", None)
        ended_at = getattr(manager, "ended_at", None)
        if started_at:
            end = ended_at if (ended_at and not running) else time.time()
            session_seconds = max(0.0, float(end) - float(started_at))
        else:
            session_seconds = 0.0
        return self.uptime.snapshot(
            session_seconds=session_seconds,
            session_started_at=started_at,
            pid=getattr(manager, "pid", None),
            running=running,
            restarting=False,
            node_id=self.node_fingerprint,
            build=PANEL_BUILD,
        )

    def render_uptime_png(self) -> bytes:
        payload = self.uptime_payload()
        return render_uptime_card(
            session_text=payload["session_text"],
            session_parts=payload["session_parts"],
            session_started_text=payload["started_text"],
            total_text=payload["total_text"],
            sessions=payload["sessions"],
            pid=payload["pid"],
            running=payload["running"],
            restarting=payload["restarting"],
            days=payload["days"],
            uptime_pct=payload["uptime_pct"],
            theme=self.panel_theme,
            node_id=payload["node_id"],
            build=payload["build"],
        )

    def apply_panel_theme(self, theme: str, env_path: Optional[Path] = None) -> bool:
        """Switch style/theme and persist it so it survives restarts."""
        choice = (theme or "").strip().lower()
        if choice == "classic":
            self.panel_style = "classic"
            self.persist_env("PANEL_STYLE", "classic", env_path)
            return True
        if choice not in BANNER_THEMES:
            return False
        self.panel_style = "banner"
        self.panel_theme = choice
        self.persist_env("PANEL_STYLE", "banner", env_path)
        self.persist_env("PANEL_THEME", choice, env_path)
        return True

    async def send_dashboard_panel(
        self, destination: discord.abc.Messageable, restarting: bool = False
    ) -> discord.Message:
        view = ControlPanelView(self)
        try:
            file = await self.render_dashboard_file(restarting=restarting)
            msg = await destination.send(file=file, view=view)
        except Exception as exc:
            logger.warning("Graphical dashboard fallback to embed: %s", exc)
            msg = await destination.send(
                embed=self.render_embed(restarting=restarting),
                view=view,
            )
        self.set_active_panel(msg)
        return msg

    async def edit_message_with_dashboard(
        self, message: discord.Message, restarting: bool = False
    ) -> None:
        view = ControlPanelView(self)
        try:
            file = await self.render_dashboard_file(restarting=restarting)
            await message.edit(
                content=None,
                embeds=[],
                attachments=[file],
                view=view,
            )
        except discord.NotFound:
            if self.active_panel_message and self.active_panel_message.id == message.id:
                self.active_panel_message = None
        except Exception as exc:
            logger.debug("Graphical panel edit fallback/warning: %s", exc)

    async def create_and_send_backup(
        self,
        target_user: Optional[discord.abc.User] = None,
        auto_dm: bool = False,
        only_if_changed: bool = False,
    ) -> tuple[BackupBundle, bool]:
        bundle = await asyncio.to_thread(create_backup_zip, self.captchaly.base_dir)
        if only_if_changed and bundle.fingerprint == self._last_backup_fingerprint:
            return bundle, False

        recipients: list[int] = []
        if target_user is not None:
            recipients.append(target_user.id)
        else:
            for uid in (*self._known_operator_ids, *self.allowed_user_ids, *self._cached_owner_ids):
                if uid not in recipients:
                    recipients.append(uid)

        dm_sent = False
        embed = build_backup_embed(bundle, auto_dm=auto_dm)
        for uid in recipients[:3]:
            try:
                user_obj = self.get_user(uid) or await self.fetch_user(uid)
                if user_obj is not None:
                    await user_obj.send(
                        embed=embed,
                        file=discord.File(
                            io.BytesIO(bundle.zip_bytes), filename=bundle.filename
                        ),
                    )
                    dm_sent = True
            except Exception as exc:
                logger.debug("Could not send DM backup to %s: %s", uid, exc)

        if dm_sent:
            self._last_backup_fingerprint = bundle.fingerprint
            self._save_backup_meta()

        return bundle, dm_sent

    def schedule_auto_dm_backup(self, delay_sec: float = 12.0) -> None:
        """Send an updated cloud backup to the owner's DM shortly after vault changes."""
        if not self.is_ready():
            return
        if self._debounced_backup_task and not self._debounced_backup_task.done():
            self._debounced_backup_task.cancel()

        async def _delayed() -> None:
            try:
                await asyncio.sleep(delay_sec)
                await self.create_and_send_backup(auto_dm=True, only_if_changed=True)
            except asyncio.CancelledError:
                pass
            except Exception as exc:
                logger.debug("Auto-DM backup skipped: %s", exc)

        self._debounced_backup_task = asyncio.create_task(_delayed())

    async def apply_restore_zip_bytes(self, zip_bytes: bytes) -> discord.Embed:
        report = await asyncio.to_thread(
            restore_backup_zip, self.captchaly.base_dir, zip_bytes
        )
        self.captchaly.reload_from_disk()
        self._exhausted_alerted = False

        reloaded_str = ""
        if self.manager.is_running:
            await self.reload_running_node_for_new_key()
            reloaded_str = "\n🔄 **Running Cloud Node Reloaded Automatically!**"
        else:
            reloaded_str = "\n🚀 **Ready**: Open `/panel` and press **▶ Start** to launch all restored IDs!"

        await self.update_active_panel_once()

        desc = (
            f"All portable vault data has been restored to `{self.captchaly.base_dir}`:\n"
            f"• Restored Accounts: **`{report.accounts_enabled}/{report.accounts_total} Active IDs`**\n"
            f"• Restored Captchaly Vault: **`{report.captchaly_keys} Key(s)`**\n"
            f"• Restored Configs & Data: **`{report.restored_files} File(s)`** (`{report.settings_files}` settings synced)"
            f"{reloaded_str}"
        )
        return build_toast_embed("Nexcord Cloud Restore Complete", desc, COLOR_ONLINE)

    async def reload_running_node_for_new_key(self) -> None:
        async with self._reload_lock:
            if not self.manager.is_running:
                return
            await self.manager.stop()
            await asyncio.sleep(0.4)
            await self.manager.start()
            await self.sync_presence()
            await asyncio.sleep(0.2)

    async def handle_rotation_event(self, rot: RotationResult) -> None:
        if rot.rotated:
            self._exhausted_alerted = False
            reloaded = False
            if self.manager.is_running:
                await self.reload_running_node_for_new_key()
                reloaded = True

            self.schedule_auto_dm_backup(delay_sec=20.0)
            await self.update_active_panel_once()

            if self.active_panel_message is not None:
                bal_str = f"${rot.new_balance:.2f}" if rot.new_balance is not None else "OK"
                reload_note = " & reloaded running accounts" if reloaded else ""
                notice = build_toast_embed(
                    "Captchaly API Auto-Switched",
                    (
                        f"Exhausted key (`{mask_api_key(rot.previous_key)}`) reached `$0.00` and was **auto-removed**.\n"
                        f"Activated **`{mask_api_key(rot.new_key)}`** (`{bal_str}`){reload_note}. "
                        f"Active keys remaining in vault: **`{rot.remaining_keys}`**."
                    ),
                    COLOR_ONLINE,
                )
                try:
                    await self.active_panel_message.channel.send(
                        embed=notice, delete_after=120
                    )
                except Exception:
                    pass
        elif rot.all_exhausted and not self._exhausted_alerted:
            self._exhausted_alerted = True
            await self.update_active_panel_once()
            if self.active_panel_message is not None:
                alert = build_toast_embed(
                    "Captchaly Vault Empty",
                    (
                        "All queued Captchaly API keys finished their credits (`$0.00`) and were auto-removed.\n"
                        "Click **🔑 API Keys** on `/panel` to paste fresh `$0.10` keys."
                    ),
                    COLOR_STOPPED,
                )
                try:
                    await self.active_panel_message.channel.send(embed=alert)
                except Exception:
                    pass

    async def _auto_backup_loop(self) -> None:
        """Periodically backs up vault to owner's Private DM whenever data changes."""
        try:
            await asyncio.sleep(30.0)
            while not self.is_closed():
                _, total_accs = self.accounts_mgr.counts()
                if total_accs > 0 or len(self.captchaly.pool) > 0:
                    try:
                        await self.create_and_send_backup(
                            auto_dm=True, only_if_changed=True
                        )
                    except Exception as exc:
                        logger.debug("Periodic auto-backup check skipped: %s", exc)
                await asyncio.sleep(AUTO_BACKUP_INTERVAL_SEC)
        except asyncio.CancelledError:
            pass

    async def _captchaly_watchdog_loop(self) -> None:
        """
        24/7 Background API Credit Watchdog:
        - Checks active Captchaly API key balance every 60 seconds (1 minute).
        - Automatically removes any $0.00 key and switches to the next queued key.
        - Also watches live process logs every 3 seconds for 'Not Enough Funds' /
          'Captchaly balance too low' for instant zero-wait failover.
        """
        last_minute_check = 0.0
        last_log_trigger = 0.0

        try:
            while not self.is_closed():
                await asyncio.sleep(3.0)
                if not self.captchaly.pool:
                    continue

                now = time.time()
                due_minute_check = (now - last_minute_check) >= POOL_CHECK_INTERVAL_SEC

                instant_log_hit = False
                if self.manager.is_running and (now - last_log_trigger) >= 25.0:
                    recent_tail = self.manager.buffer.get_tail(
                        max_chars=1500, max_lines=20
                    )
                    if any(
                        phrase in recent_tail
                        for phrase in (
                            "Captchaly: Not Enough Funds",
                            "Captchaly balance too low",
                            "Captchaly API key missing",
                        )
                    ):
                        instant_log_hit = True
                        last_log_trigger = now

                if not due_minute_check and not instant_log_hit:
                    continue

                last_minute_check = now
                try:
                    rot = await self.captchaly.check_and_rotate(force=True)
                    if rot.rotated or rot.all_exhausted:
                        await self.handle_rotation_event(rot)
                    else:
                        await self.update_active_panel_once()
                except Exception as exc:
                    logger.warning("Captchaly watchdog check error: %s", exc)
        except asyncio.CancelledError:
            pass

    async def _sync_bot_branding(self) -> None:
        if self._branding_checked or self.user is None:
            return
        self._branding_checked = True

        edit_kwargs = {}
        current_logo_hash: Optional[str] = None

        if LOCAL_LOGO_PATH.is_file():
            logo_bytes = LOCAL_LOGO_PATH.read_bytes()
            current_logo_hash = hashlib.sha256(logo_bytes).hexdigest()
            saved_hash = (
                AVATAR_HASH_FILE.read_text(encoding="utf-8").strip()
                if AVATAR_HASH_FILE.is_file()
                else ""
            )
            if self.user.avatar is None or saved_hash != current_logo_hash:
                edit_kwargs["avatar"] = logo_bytes

        if self.user.name != BRAND_NAME:
            edit_kwargs["username"] = BRAND_NAME

        if edit_kwargs:
            try:
                await self.user.edit(**edit_kwargs)
                if "avatar" in edit_kwargs and current_logo_hash:
                    AVATAR_HASH_FILE.write_text(current_logo_hash, encoding="utf-8")
                logger.info(
                    "Applied Nexcord Digital Service profile branding (%s).",
                    ", ".join(edit_kwargs.keys()),
                )
            except Exception as exc:
                logger.debug("Combined profile update skipped: %s", exc)
                if "avatar" in edit_kwargs and "username" in edit_kwargs:
                    try:
                        await self.user.edit(avatar=edit_kwargs["avatar"])
                        if current_logo_hash:
                            AVATAR_HASH_FILE.write_text(current_logo_hash, encoding="utf-8")
                    except Exception:
                        pass

        for guild in self.guilds:
            try:
                if guild.me and guild.me.display_name != BRAND_NAME:
                    await guild.me.edit(nick=BRAND_NAME)
            except Exception:
                pass

    async def on_guild_join(self, guild: discord.Guild) -> None:
        try:
            if guild.me and guild.me.display_name != BRAND_NAME:
                await guild.me.edit(nick=BRAND_NAME)
        except Exception:
            pass

        # Who added us? (falls back to the guild owner when the audit log is
        # not readable, e.g. missing View Audit Log permission.)
        inviter: Optional[discord.abc.User] = None
        try:
            async for entry in guild.audit_logs(
                limit=5, action=discord.AuditLogAction.bot_add
            ):
                target_id = getattr(getattr(entry, "target", None), "id", 0)
                if target_id == (getattr(self.user, "id", 0) or 0):
                    inviter = entry.user
                    break
        except Exception:
            inviter = None
        if inviter is None:
            inviter = guild.owner

        if inviter is not None and await self.is_user_authorized(inviter):
            return  # legitimate deployment by an owner — nothing to do

        embed = self.build_access_denied_embed(
            context="server deployment", guild_name=guild.name
        )
        embed.add_field(
            name="📍 DEPLOYMENT",
            value=f"**{guild.name}**\n`{guild.id}`",
            inline=True,
        )
        if inviter is not None:
            embed.add_field(
                name="👤 ADDED BY",
                value=f"{inviter}\n`{inviter.id}`",
                inline=True,
            )
        embed.add_field(
            name="🧹 NEXT STEP",
            value=(
                "Ye node private hai — bot ko server se **remove** kar do, "
                "ya kisi owner se access maango."
            ),
            inline=False,
        )
        try:
            if inviter is not None:
                await inviter.send(embed=embed)
        except Exception as exc:
            logger.debug("Could not DM inviter %s: %s", inviter, exc)

        self._log_denied(
            inviter or guild.owner,
            surface="guild_join",
            detail=f"{guild.name} ({guild.id})",
        )
        await self._notify_owners(
            f"⚠️ Bot ko **{guild.name}** (`{guild.id}`) me add kiya gaya — "
            f"**{inviter}** (`{getattr(inviter, 'id', 0)}`). Unauthorized deployment.",
            bucket=f"join:{guild.id}",
        )

        if self.auto_leave_unauthorized:
            await asyncio.sleep(10)
            try:
                await guild.leave()
                logger.info("Left unauthorized guild %s (%s)", guild.name, guild.id)
            except Exception as exc:
                logger.debug("Auto-leave failed for %s: %s", guild.id, exc)

    async def sync_presence(self) -> None:
        if not self.is_ready():
            return
        try:
            if self.manager.is_running:
                activity = discord.Activity(
                    type=discord.ActivityType.watching,
                    name="Nexcord Cloud • Operational",
                )
            elif self.manager.stopped_by_user:
                activity = discord.Activity(
                    type=discord.ActivityType.watching,
                    name="Nexcord Cloud • Offline",
                )
            else:
                activity = discord.Activity(
                    type=discord.ActivityType.watching,
                    name="Nexcord Digital Service",
                )
            await self.change_presence(status=discord.Status.online, activity=activity)
        except Exception as exc:
            logger.debug("Presence update skipped: %s", exc)

    def _record_operator(self, user_id: int) -> None:
        if user_id not in self._known_operator_ids:
            self._known_operator_ids.add(user_id)
            self._save_backup_meta()

    # ---------------------------------------------------------- access control
    @property
    def node_fingerprint(self) -> str:
        """Stable, non-secret fingerprint shown on the security cards."""
        try:
            bot_id = getattr(getattr(self, "user", None), "id", 0) or 0
        except Exception:
            bot_id = 0
        return hashlib.sha256(str(bot_id).encode()).hexdigest()[:12].upper()

    def build_access_denied_embed(
        self, *, context: str = "control panel", guild_name: str = ""
    ) -> discord.Embed:
        embed = discord.Embed(
            title="🚫  ACCESS DENIED — OWNER-ONLY NODE",
            description=(
                f"**{BRAND_NAME}** ek **private, owner-only node** hai.\n"
                f"Aapke account ke paas `{context}` par control ka adhikaar nahi hai.\n"
                "Ye attempt **log** ho gaya hai aur owners ko notify kar diya gaya hai."
            ),
            color=discord.Color(COLOR_STOPPED),
        )
        embed.set_author(name="NEXCORD DIGITAL SERVICE", icon_url=NEXCORD_LOGO_URL)
        embed.add_field(name="🔐 SECURITY", value="Owner-only execution • Zero-trust", inline=True)
        embed.add_field(
            name="🛰 NODE", value=f"`{self.node_fingerprint}`", inline=True
        )
        embed.add_field(
            name="👑 AUTHORIZED",
            value=f"**{len(self.owner_ids)} owner(s)** only",
            inline=True,
        )
        if guild_name:
            embed.add_field(name="📍 LOCATION", value=f"**{guild_name}**", inline=False)
        embed.set_footer(
            text="Nexcord Digital Service • Secure Node • Unauthorized access is logged",
            icon_url=NEXCORD_LOGO_URL,
        )
        embed.timestamp = datetime.now(timezone.utc)
        return embed

    def _log_denied(self, user: Any, *, surface: str, detail: str = "") -> None:
        try:
            self._access_denied_log.parent.mkdir(parents=True, exist_ok=True)
            entry = {
                "ts": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                "user_id": int(getattr(user, "id", 0) or 0),
                "user": str(
                    getattr(user, "name", "") or getattr(user, "display_name", "") or ""
                )[:64],
                "surface": str(surface)[:64],
                "detail": str(detail)[:200],
            }
            with self._access_denied_log.open("a", encoding="utf-8") as handle:
                handle.write(json.dumps(entry, ensure_ascii=False) + "\n")
        except Exception as exc:
            logger.debug("Denied-access log skipped: %s", exc)

    def read_denied_log(self, limit: int = 10) -> List[Dict[str, Any]]:
        try:
            if not self._access_denied_log.is_file():
                return []
            lines = self._access_denied_log.read_text(encoding="utf-8").splitlines()
        except Exception:
            return []
        rows: List[Dict[str, Any]] = []
        for line in lines[-max(1, limit):]:
            line = line.strip()
            if not line:
                continue
            try:
                doc = json.loads(line)
            except Exception:
                continue
            if isinstance(doc, dict):
                rows.append(doc)
        return rows

    async def _notify_owners(self, text: str, *, bucket: str, cooldown: float = 120.0) -> None:
        """DM every owner, at most once per ``cooldown`` seconds per bucket."""
        now = time.time()
        if now - self._deny_notify_at.get(bucket, 0.0) < cooldown:
            return
        self._deny_notify_at[bucket] = now
        embed = build_toast_embed("🛡 Security Event", text, COLOR_RESTARTING)
        for uid in sorted(self.owner_ids):
            try:
                user = self.get_user(uid) or await self.fetch_user(uid)
                await user.send(embed=embed)
            except Exception as exc:
                logger.debug("Owner notify failed for %s: %s", uid, exc)

    async def _deny(self, interaction: discord.Interaction, *, surface: str) -> None:
        guild_name = getattr(getattr(interaction, "guild", None), "name", "") or "Direct Message"
        self._log_denied(
            interaction.user, surface=surface, detail=f"guild={guild_name}"
        )
        embed = self.build_access_denied_embed(context=surface, guild_name=guild_name)
        try:
            if interaction.response.is_done():
                await interaction.followup.send(embed=embed, ephemeral=True)
            else:
                await interaction.response.send_message(embed=embed, ephemeral=True)
        except Exception:
            pass
        await self._notify_owners(
            f"**{interaction.user}** (`{interaction.user.id}`) ne `{surface}` access try kiya "
            f"({guild_name}).",
            bucket=f"deny:{getattr(interaction.user, 'id', 0)}",
        )

    async def _slash_gate(self, interaction: discord.Interaction) -> bool:
        """Global gate for EVERY slash/hybrid command."""
        try:
            if await self.is_user_authorized(interaction.user):
                return True
        except Exception as exc:
            logger.debug("Slash gate auth error: %s", exc)
        await self._deny(interaction, surface="slash command")
        return False

    async def _prefix_gate(self, ctx: commands.Context) -> bool:
        """Global gate for every prefix command."""
        if await self.is_user_authorized(ctx.author):
            return True
        message = getattr(getattr(ctx, "message", None), "content", "") or ""
        self._log_denied(ctx.author, surface="prefix command", detail=message[:120])
        return False

    async def is_user_authorized(self, user: discord.abc.User) -> bool:
        """Owner-only gate.

        Allowed: ``OWNER_IDS`` → ``ALLOWED_USER_IDS`` → Discord application
        owner. Guild admins/owners are **not** implicitly trusted (the old
        behaviour let any server admin drive the node), and historical
        ``operator_ids`` no longer grant access.
        """
        uid = int(getattr(user, "id", 0) or 0)
        if uid and (
            uid in self.owner_ids
            or uid in self.allowed_user_ids
            or uid in self._cached_owner_ids
        ):
            self._record_operator(uid)
            return True

        if not self.strict_owner_only and isinstance(user, discord.Member):
            perms = user.guild_permissions
            if (
                user.guild.owner_id == uid
                or perms.administrator
                or perms.manage_guild
            ):
                self._record_operator(uid)
                return True

        if getattr(self, "allow_app_owner", False):
            try:
                if await self.is_owner(user):
                    self._cached_owner_ids.add(uid)
                    self._record_operator(uid)
                    self._log_granted_via_app_owner(uid)
                    return True
            except Exception:
                pass
        return False

    def _log_granted_via_app_owner(self, uid: int) -> None:
        """Audit: jab access sirf app-owner/team hone ki wajah se mila."""
        try:
            path = self._access_denied_log
            path.parent.mkdir(parents=True, exist_ok=True)
            entry = {
                "ts": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                "user_id": int(uid or 0),
                "granted_via": "app_owner_or_team",
                "surface": "owner gate",
            }
            with path.open("a", encoding="utf-8") as handle:
                handle.write(json.dumps(entry, ensure_ascii=False) + "\n")
        except Exception as exc:
            logger.debug("grant-audit skipped: %s", exc)

    async def ensure_authorized(self, interaction: discord.Interaction) -> bool:
        if await self.is_user_authorized(interaction.user):
            return True
        await self._deny(interaction, surface="panel control")
        return False

    def _warn_env_token_duplicates(self) -> None:
        """`.env` me duplicate ``DISCORD_BOT_TOKEN`` lines → systemd aakhri leta hai.

        Isi wajah se purana token chalta reh jata tha aur bot ``401 Improper
        token`` deta tha. Startup par ek warning log karte hain.
        """
        try:
            path = Path(__file__).resolve().parent / ".env"
            if not path.is_file():
                return
            lines = path.read_text(encoding="utf-8", errors="ignore").splitlines()
            count = sum(
                1
                for line in lines
                if line.strip().startswith("DISCORD_BOT_TOKEN=")
                or line.strip().startswith("export DISCORD_BOT_TOKEN=")
            )
            if count > 1:
                logger.warning(
                    ".env me %d DISCORD_BOT_TOKEN lines hain — systemd AAKHRI wali "
                    "leta hai (purana token => 401). Panel ke **🤖 Token** button se "
                    "clean write karo.",
                    count,
                )
        except Exception:
            pass

    async def setup_hook(self) -> None:
        # Owner-only: applies to every slash/hybrid command and every prefix
        # command, so no future command can forget the check.
        self.tree.interaction_check = self._slash_gate
        self.add_check(self._prefix_gate)
        self.add_view(ControlPanelView(self))
        self._ui_updater_task = asyncio.create_task(self._live_panel_updater())
        self._pool_watchdog_task = asyncio.create_task(self._captchaly_watchdog_loop())
        self._auto_backup_task = asyncio.create_task(self._auto_backup_loop())
        self._captcha_dm_task = asyncio.create_task(self._captcha_dm_loop())
        self._owo_feed_task = asyncio.create_task(self._owo_feed_loop())
        self._vguard_task = asyncio.create_task(self._verify_guard_loop())
        self._target_task = asyncio.create_task(self._target_watchdog_loop())
        self._cookie_expiry_task = asyncio.create_task(self._cookie_expiry_loop())
        self._cookie_keepalive_task = asyncio.create_task(self._cookie_keepalive_loop())
        self._warn_env_token_duplicates()
        self._restore_cookie_prompt_views()

    async def await_remote_result(
        self, base: Path, rid: str, timeout_sec: float = 60.0
    ) -> Optional[Dict[str, Any]]:
        """Engine ke jawab ka wait (file queue, koi port nahi)."""
        deadline = time.monotonic() + max(5.0, float(timeout_sec))
        while time.monotonic() < deadline:
            result = await asyncio.to_thread(cowoncy_client.fetch_result, base, rid)
            if result:
                await asyncio.to_thread(cowoncy_client.clear_result, base, rid)
                return result
            await asyncio.sleep(1.5)
        return None

    def _restore_cookie_prompt_views(self) -> None:
        """Restart ke baad bhi DM ke Accept/Reject buttons kaam karein."""
        try:
            base = owo_cookie_dir(self)
            state = owo_cookies.load_prompt_state(base)
            for uid, entry in state.items():
                account = str((entry or {}).get("account") or "").strip()
                if not account or (entry or {}).get("decision"):
                    continue
                self.add_view(CookieExpiryPromptView(self, uid, account))
        except Exception as exc:
            logger.debug("Cookie prompt view restore skipped: %s", exc)

    async def _cookie_expiry_loop(self) -> None:
        """Har 5 min: kaunsi cookie 30 min mei expire hogi → operator ko DM."""
        await asyncio.sleep(45)
        while not self.is_closed():
            try:
                sent = await self._check_cookie_expiry()
                if sent:
                    logger.info("Cookie expiry watch: %d DM(s) sent.", sent)
            except Exception as exc:
                logger.debug("Cookie expiry watch failed: %s", exc)
            await asyncio.sleep(COOKIE_WATCH_SEC)

    async def _cookie_keepalive_loop(self) -> None:
        """Sliding TTL — cookie probe pass ho to ``saved_at`` aage badhao.

        Cookie ki asli umar OwO ke haath me hai; hum sirf tab expire karte hain
        jab OwO khud reject kare. ``COOKIE_KEEPALIVE_MIN=0`` se band.
        """
        if COOKIE_KEEPALIVE_MIN <= 0:
            return
        await asyncio.sleep(150)
        while not self.is_closed():
            try:
                touched, dead = await asyncio.to_thread(self._cookie_keepalive_once)
                if touched or dead:
                    logger.info(
                        "Cookie keep-alive: %d live (touched), %d dead.", touched, dead
                    )
            except Exception as exc:
                logger.debug("Cookie keep-alive failed: %s", exc)
            await asyncio.sleep(max(300, COOKIE_KEEPALIVE_MIN * 60))

    def _cookie_keepalive_once(self) -> Tuple[int, int]:
        """Har cookie ko ek read-only probe + touch (network thread me)."""
        base = owo_cookie_dir(self)
        doc = owo_cookies.load_cookies(base)
        touched = dead = 0
        changed = False
        now = time.time()
        for uid, entry in list(doc.items()):
            entry = entry if isinstance(entry, dict) else {}
            cookie = str(entry.get("cookie") or "")
            if not cookie:
                continue
            result = owo_cookies.probe_cookie(cookie)
            updated = owo_cookies.apply_probe(entry, result, now)
            doc[uid] = updated
            changed = True
            if result.get("ok"):
                touched += 1
            elif updated.get("invalid_at"):
                # 401/403 = OwO ne khud reject kiya → cookie turant dead.
                # Pehle sirf counter badhta tha aur cookie 24h tak "live"
                # dikhti rehti thi (account chup-chaap fail hota raha).
                dead += 1
                logger.info(
                    "Cookie dead: %s (http %s)", uid, updated.get("invalid_status")
                )
        if changed:
            owo_cookies.save_cookies(base, doc)
        return touched, dead

    async def _check_cookie_expiry(self) -> int:
        """Prompt for every expiring account that still needs a decision."""
        base = owo_cookie_dir(self)
        rows = await asyncio.to_thread(
            owo_cookies.expiring_accounts, base, COOKIE_PROMPT_TTL_SEC
        )
        if not rows:
            return 0
        state = await asyncio.to_thread(owo_cookies.load_prompt_state, base)
        now = time.time()
        sent = 0
        for row in rows:
            uid = str(row.get("uid") or "")
            entry = state.get(uid)
            if not owo_cookies.needs_prompt(
                entry, row.get("saved_at") or 0.0, now, COOKIE_PROMPT_RESEND_SEC
            ):
                continue
            if sent >= COOKIE_PROMPT_MAX_PER_CYCLE:
                break  # baaki agle cycle mei (DM wall se bacho)
            if not await self._send_cookie_prompt(row):
                continue
            state[uid] = {
                "account": row.get("name"),
                "prompted_for": row.get("saved_at") or 0.0,
                "last_at": now,
                "count": int((entry or {}).get("count") or 0) + 1,
            }
            sent += 1
        if sent:
            await asyncio.to_thread(owo_cookies.save_prompt_state, base, state)
        return sent

    async def _send_cookie_prompt(self, row: Dict[str, Any]) -> bool:
        """DM the operator the Accept/Reject card for one account."""
        try:
            target = self.get_user(self.vguard.dm_user_id)
            if target is None:
                target = await self.fetch_user(self.vguard.dm_user_id)
            await target.send(
                embed=cookie_prompt_embed(row),
                view=CookieExpiryPromptView(self, str(row.get("uid") or ""), row.get("name") or "?"),
            )
            return True
        except Exception as exc:
            logger.warning("Cookie expiry DM failed: %s", exc)
            return False

    async def _target_watchdog_loop(self) -> None:
        """Keep the cloud instance alive: agar process mar jaye to wapas uthao."""
        await asyncio.sleep(20)
        failures = 0
        while not self.is_closed():
            await asyncio.sleep(30)
            try:
                self.uptime.tick(self.manager.is_running)
            except Exception as exc:
                logger.debug("Uptime tick failed: %s", exc)
            try:
                if self.manager.is_running:
                    failures = 0
                    continue
                if getattr(self.manager, "stopped_by_user", False):
                    continue
                if not self.auto_start:
                    continue

                logger.warning("Target process is down — auto-restarting (attempt %d).", failures + 1)
                ok = await self.manager.start()
                if ok:
                    failures = 0
                    logger.info("Auto-restart: target process is back up.")
                    continue

                failures += 1
                if failures == 3 and self._target_alerts < 3:
                    self._target_alerts += 1
                    await self._send_ops_dm(
                        "♻️ Cloud Instance Down",
                        (
                            "Target process teen baar restart karne ki koshish ki par "
                            "nahi chala.\nGrind abhi **band** hai — `/panel` khol ke "
                            "**▶ Start** dabao, ya `journalctl -u neuraself-bot -n 80` "
                            "dekh ke error batao."
                        ),
                    )
                elif failures >= 3:
                    await asyncio.sleep(150)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.warning("Target watchdog error: %s", exc)

    async def run_verify_diag(self) -> str:
        """One-command diagnosis of OwO's verify flow (used by /verifyguard diag)."""
        try:
            sys.path.insert(0, str(Path(__file__).resolve().parent / "blue-toolkit" / "modules"))
            from owo_verify import OwOVerifier  # type: ignore
        except Exception as exc:
            return f"`owo_verify` module load fail: `{exc}`"

        account = None
        try:
            for acc in self.accounts_mgr.load_accounts():
                if acc.get("token"):
                    account = acc
                    break
        except Exception:
            account = None
        if not account:
            return "Koi account/token nahi mila `config/accounts.json` me."

        token = str(account.get("token") or "")
        name = account.get("username") or account.get("name") or "account"
        cookie = ""
        try:
            cookie = str(
                (self.vguard.values or {}).get("owo_cookie") or ""
            )
        except Exception:
            pass

        verifier = OwOVerifier(
            token, cookie, state_dir=getattr(self.captchaly, "base_dir", None)
        )
        try:
            data = await asyncio.wait_for(verifier.diagnose(), timeout=70)
        except Exception as exc:
            return f"Diag fail: `{exc}`"

        lines = [
            f"Account: `{name}`",
            f"Login: `{data.get('login_reason')}` (ok={data.get('login_ok')})",
            f"Page: `{data.get('page_len')}` bytes · hcaptcha page: `{data.get('hcaptcha_page')}`",
            f"Challenge id: `{data.get('challenge') or '—'}`",
            "Endpoints:",
        ]
        for endpoint, status in list((data.get("endpoints") or {}).items())[:6]:
            lines.append(f"  `{endpoint}` → `{status}`")
        lines.append("")
        lines.append("Steps: " + " · ".join(str(s) for s in (data.get("steps") or [])[-6:]))
        verdict = (
            "RESULT: OK — challenge mila, click-verify chalega"
            if data.get("login_ok") and data.get("challenge")
            else "RESULT: BLOCKED — login/cookie issue"
        )
        lines.append(verdict)
        return "\n".join(lines)[:3900]

    async def _send_ops_dm(self, title: str, description: str) -> bool:
        """Small helper: DM the operator (used by watchdogs)."""
        try:
            target = self.get_user(self.vguard.dm_user_id)
            if target is None:
                target = await self.fetch_user(self.vguard.dm_user_id)
            embed = discord.Embed(
                title=title,
                description=description,
                color=COLOR_STOPPED,
                timestamp=datetime.now(timezone.utc),
            )
            embed.set_author(name="NEXCORD DIGITAL SERVICE", icon_url=NEXCORD_LOGO_URL)
            embed.set_footer(text="NEXCORD VAULT · WATCHDOG", icon_url=NEXCORD_LOGO_URL)
            await target.send(embed=embed)
            return True
        except Exception as exc:
            logger.warning("Ops DM failed: %s", exc)
            return False

    async def on_ready(self) -> None:
        logger.info("Logged in as %s (ID: %s)", self.user, self.user.id if self.user else "?")

        # Bot restart hone par grind apne aap wapas chalu ho (accounts band na rahein).
        if self.auto_start and not self.manager.is_running and not self.manager.stopped_by_user:
            try:
                await self.manager.start()
                logger.info("Auto-start: target process launched after restart.")
            except Exception as exc:
                logger.warning("Auto-start failed: %s", exc)

        try:
            rot = await self.captchaly.refresh_all_balances()
            if rot.rotated:
                await self.handle_rotation_event(rot)
        except Exception:
            pass

        try:
            await asyncio.wait_for(self._sync_bot_branding(), timeout=8.0)
        except Exception as exc:
            logger.debug("Branding sync finished/skipped: %s", exc)

        try:
            app_info = await self.application_info()
            if app_info.owner:
                self._cached_owner_ids.add(app_info.owner.id)
            if app_info.team:
                for member in app_info.team.members:
                    self._cached_owner_ids.add(member.id)
        except Exception as exc:
            logger.debug("Could not pre-cache app owner info: %s", exc)

        await self.sync_presence()

        if not self._synced_once:
            try:
                synced = await self.tree.sync()
                logger.info("Synced %d global slash command(s).", len(synced))
                self._synced_once = True
            except Exception as exc:
                logger.warning("Slash command sync warning: %s", exc)

        if self.auto_channel_id:
            channel = self.get_channel(self.auto_channel_id)
            if channel is None:
                try:
                    channel = await self.fetch_channel(self.auto_channel_id)
                except Exception as exc:
                    logger.warning("Could not fetch CHANNEL_ID %s: %s", self.auto_channel_id, exc)
                    channel = None

            if isinstance(channel, discord.abc.Messageable):
                try:
                    await self.send_dashboard_panel(channel)
                    logger.info("Auto-posted Nexcord Bento Suite to channel %s", self.auto_channel_id)
                except Exception as exc:
                    logger.warning("Could not post panel to CHANNEL_ID %s: %s", self.auto_channel_id, exc)

    async def on_message(self, message: discord.Message) -> None:
        if message.author.bot:
            return

        if self.user and message.content.strip() in (
            f"<@{self.user.id}>",
            f"<@!{self.user.id}>",
        ):
            if await self.is_user_authorized(message.author):
                await self.send_dashboard_panel(message.channel)
            return

        await self.process_commands(message)

    def set_active_panel(self, message: discord.Message) -> None:
        self.active_panel_message = message

    async def refresh_interaction_panel(
        self, interaction: discord.Interaction, restarting: bool = False
    ) -> Optional[discord.Message]:
        view = ControlPanelView(self)
        try:
            file = await self.render_dashboard_file(restarting=restarting)
            if interaction.message:
                await interaction.message.edit(
                    content=None,
                    embeds=[],
                    attachments=[file],
                    view=view,
                )
                return interaction.message
            return await interaction.edit_original_response(
                content=None,
                embeds=[],
                attachments=[file],
                view=view,
            )
        except discord.HTTPException as exc:
            logger.warning("Panel refresh HTTP exception: %s", exc)
            return interaction.message

    async def update_active_panel_once(self) -> None:
        if self.active_panel_message is None:
            return
        await self.edit_message_with_dashboard(self.active_panel_message)

    async def _live_panel_updater(self) -> None:
        """Smoothly updates graphical telemetry & state on the active dashboard."""
        last_running: Optional[bool] = None
        last_refresh = 0.0

        try:
            while not self.is_closed():
                await asyncio.sleep(2.0)
                currently_running = self.manager.is_running
                state_changed = last_running is not None and currently_running != last_running
                last_running = currently_running

                if state_changed:
                    await self.sync_presence()

                if self.active_panel_message is None:
                    continue

                now = time.time()
                periodic_tick = currently_running and (
                    now - last_refresh >= PANEL_IMAGE_REFRESH_SEC
                )

                if not state_changed and not periodic_tick:
                    continue

                last_refresh = now
                await self.update_active_panel_once()
        except asyncio.CancelledError:
            pass

    async def close(self) -> None:
        for task in (
            self._ui_updater_task,
            self._pool_watchdog_task,
            self._auto_backup_task,
            self._debounced_backup_task,
        ):
            if task and not task.done():
                task.cancel()
        if self.manager.is_running:
            await self.manager.stop()
        await super().close()


def register_commands(bot: VPSControllerBot) -> None:
    """Register Slash (/panel, /accounts, /apikey, /backup, /restore, /start, /stop, /status) & Prefix commands."""

    @bot.hybrid_command(
        name="panel",
        description="Open the Nexcord Digital Service Bento-Glass Control Dashboard",
    )
    async def panel_cmd(ctx: commands.Context) -> None:
        if ctx.interaction and not ctx.interaction.response.is_done():
            await ctx.defer()
        if not await bot.is_user_authorized(ctx.author):
            await ctx.send(
                embed=build_toast_embed(
                    "Access Restricted",
                    "You do not have permission to access this **Nexcord Digital Service** suite.",
                    COLOR_STOPPED,
                ),
                ephemeral=True,
            )
            return
        await bot.send_dashboard_panel(ctx)

    async def _deny_access(ctx: commands.Context, text: str) -> None:
        embed = build_toast_embed("Access Restricted", text, COLOR_STOPPED)
        if ctx.interaction is not None:
            await ctx.send(embed=embed, ephemeral=True)
        else:
            await ctx.send(embed=embed)

    def _stock_names(bot_ref: "VPSControllerBot") -> Dict[str, str]:
        """``{uid: name}`` — sirf configured accounts (accounts.json)."""
        try:
            return cowoncy_client.account_names(bot_ref.accounts_mgr.load_accounts())
        except Exception:
            return {}

    def _stock_rows_cached(base, names: Dict[str, str]):
        """stats.json se rows — sirf configured accounts, asli staleness ke saath."""
        return cowoncy_client.balance_rows(base, names, stale_hours=STOCK_STALE_HOURS)

    def _data_note(rows, *, live: bool = False, took: Any = None) -> str:
        if live:
            return f"live · {took}s" if took else "live"
        stamps = [float(row.get("updated") or 0) for row in rows if row.get("updated")]
        if not stamps:
            return "purana / no timestamp"
        newest = max(stamps)
        age_min = max(0, int((time.time() - newest) / 60))
        if age_min < 1:
            return "abhi"
        if age_min < 60:
            return f"{age_min} min purana"
        return f"{age_min // 60}h {age_min % 60}m purana"

    def _stock_card(rows, *, note: str = "", hidden_old: int = 0, data_note: str = ""):
        """`!stock` — boxed card (sirf configured accounts, asli stale marks)."""
        total = sum(int(row.get("cash") or 0) for row in rows if row.get("has_data") is not False)
        lines = panel_ui.stock_card_lines(
            rows, total=total, hidden_old=hidden_old, data_note=data_note
        )
        if note:
            lines.insert(3, f"• {note}")
        return lines

    def _fresh_rows(bot_ref, result):
        """Engine ke live ``cash`` jawab → configured accounts ke rows."""
        names_map = _stock_names(bot_ref)
        by_uid = {}
        for row in result.get("accounts") or []:
            uid = str(row.get("uid") or "")
            by_uid[uid] = row
        rows = []
        for uid, name in names_map.items():
            row = by_uid.get(uid)
            if row is None:
                rows.append(
                    {
                        "uid": uid,
                        "name": name,
                        "cash": 0,
                        "has_data": False,
                        "updated": 0.0,
                        "stale": True,
                    }
                )
                continue
            rows.append(
                {
                    "uid": uid,
                    "name": name or row.get("name") or uid,
                    "cash": int(row.get("cash") or 0),
                    "has_data": True,
                    "updated": time.time(),
                    "stale": bool(row.get("stale")),
                }
            )
        # engine ke extra accounts (agar accounts.json me nahi) — chhod do
        rows.sort(key=lambda item: (item.get("has_data", False), item["cash"]), reverse=True)
        return rows

    async def _send_stock_card(
        bot_ref,
        ctx,
        rows,
        *,
        note: str = "",
        hidden_old: int = 0,
        data_note: str = "",
        ephemeral: bool = False,
    ) -> None:
        lines = _stock_card(
            rows, note=note, hidden_old=hidden_old, data_note=data_note
        )

        async def _live(interaction: discord.Interaction) -> None:
            await interaction.response.defer(ephemeral=True)
            base_live, result = await _fetch_live_stock(bot_ref)
            if not result:
                await asyncio.sleep(2)
                base_live, result = await _fetch_live_stock(bot_ref)
            if not result:
                cached = await asyncio.to_thread(
                    _stock_rows_cached, base_live, _stock_names(bot_ref)
                )
                await _send_stock_card(
                    bot_ref,
                    interaction.followup,
                    cached,
                    note="⚠️ live nahi mila (engine busy/queue) — cached balance",
                    hidden_old=hidden_old,
                    data_note=_data_note(cached),
                    ephemeral=True,
                )
                return
            fresh = _fresh_rows(bot_ref, result)
            await _send_stock_card(
                bot_ref,
                interaction.followup,
                fresh,
                note=f"✅ live read · {result.get('took', '?')}s",
                hidden_old=hidden_old,
                data_note="live",
                ephemeral=True,
            )

        view = panel_ui.build_box_view(
            lines,
            buttons=[
                panel_ui.CallbackButton("🔄  Refresh (live)", _live),
            ],
        )
        if view is not None:
            await ctx.send(view=view, ephemeral=ephemeral)
            return
        await ctx.send(
            embed=build_stock_embed(rows, note=note or "Tip: 🔄 **Refresh (live)** dabao."),
            view=StockRefreshView(bot_ref),
            ephemeral=ephemeral,
        )

    def _clean_stale_stats(bot_ref) -> Tuple[int, int, str]:
        """stats.json se purane accounts hatao (backup ke saath).

        Returns ``(removed, kept, backup_path)``.
        """
        base = cowoncy_dir(bot_ref)
        path = cowoncy_client.stats_path(base)
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            return 0, 0, ""
        if not isinstance(raw, dict):
            return 0, 0, ""
        names = _stock_names(bot_ref)
        keep = {str(uid): entry for uid, entry in raw.items() if str(uid) in names}
        removed = len(raw) - len(keep)
        if removed <= 0:
            return 0, len(keep), ""
        backup = path.with_name(f"stats.json.bak-{int(time.time())}")
        try:
            backup.write_text(json.dumps(raw, indent=2), encoding="utf-8")
            path.write_text(json.dumps(keep, indent=2), encoding="utf-8")
        except Exception as exc:
            logger.warning("stats clean fail: %s", exc)
            return 0, len(keep), ""
        return removed, len(keep), backup.name

    async def _fetch_live_stock(bot_ref: "VPSControllerBot"):
        base = cowoncy_dir(bot_ref)
        rid = await asyncio.to_thread(
            cowoncy_client.submit_request, base, {"action": "cash"}
        )
        result = await bot_ref.await_remote_result(base, rid, STOCK_TIMEOUT_SEC)
        return base, result

    @bot.hybrid_command(
        name="stock",
        description="OwO cowoncy — saare accounts ka total (panel)",
    )
    @app_commands.describe(
        live="True = har account se 'owo cash' bhejke fresh balance (~15s)",
        clean="True = stats.json se purane (configured nahi) accounts hata de",
    )
    async def stock_cmd(
        ctx: commands.Context, live: bool = False, clean: bool = False
    ) -> None:
        if ctx.interaction and not ctx.interaction.response.is_done():
            await ctx.defer()
        if not await bot.is_user_authorized(ctx.author):
            await _deny_access(ctx, "Sirf admin/owner hi `!stock` chala sakta hai.")
            return

        base = cowoncy_dir(bot)
        names = _stock_names(bot)
        hidden = await asyncio.to_thread(cowoncy_client.hidden_records, base, names)

        if clean:
            removed, kept, backup = await asyncio.to_thread(_clean_stale_stats, bot)
            note = (
                f"🧹 {removed} purane accounts hata diye ({kept} bache)"
                f" · backup `{backup}`"
                if removed
                else "🧹 Kuch hatane ko nahi mila (sab configured hain)."
            )
            await ctx.send(embed=build_toast_embed("Stock Clean", note, COLOR_STANDBY))
            hidden = 0

        rows = await asyncio.to_thread(_stock_rows_cached, base, names)
        stale_all = (not rows) or all(row.get("stale") for row in rows)
        auto_live = bool(STOCK_AUTO_LIVE and stale_all and not live)
        if auto_live:
            await ctx.send(
                embed=build_toast_embed(
                    "🔄 Fresh balance le raha hoon",
                    f"Cache purana hai — har account se `owo cash` (max {STOCK_TIMEOUT_SEC}s).",
                    COLOR_STANDBY,
                )
            )

        if not (live or auto_live):
            await _send_stock_card(
                bot,
                ctx,
                rows,
                hidden_old=hidden,
                data_note=_data_note(rows),
            )
            return

        # Live fail ho to dead-end nahi — cache card + ⚠️ note (user ko data
        # hamesha mile). Ek retry alag request id se, kyunki purani request
        # engine ne utha kar chhod di ho sakti hai.
        base, result = await _fetch_live_stock(bot)
        if not result:
            await asyncio.sleep(2)
            base, result = await _fetch_live_stock(bot)
        if not result:
            rows = await asyncio.to_thread(_stock_rows_cached, base, names)
            await _send_stock_card(
                bot,
                ctx,
                rows,
                note="⚠️ live nahi mila (engine busy/queue) — ye cached balance hai",
                hidden_old=hidden,
                data_note=_data_note(rows),
            )
            return

        fresh = _fresh_rows(bot, result)
        await _send_stock_card(
            bot,
            ctx,
            fresh,
            note=f"✅ live read · {result.get('took', '?')}s",
            hidden_old=hidden,
            data_note="live",
        )

    def _captcha_rows(base, names: Dict[str, str]):
        """Engine stats.json → configured accounts ke captcha counters.

        ``names`` = ``{uid: label}``. Sirf wahi accounts jinke stats hain —
        purane (configured nahi) ginne me nahi aate.
        """
        path = cowoncy_client.stats_path(base)
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            return [], {}
        if not isinstance(raw, dict):
            return [], {}
        rows = []
        for uid, label in names.items():
            row = raw.get(str(uid)) or {}
            if not isinstance(row, dict):
                continue
            rows.append(
                {
                    "uid": str(uid),
                    "name": label,
                    "solved": int(row.get("captchas_solved") or 0),
                    "today": int(row.get("captchas_solved_today") or 0),
                    "warn": int(row.get("warnings_detected") or 0),
                    "ban": int(row.get("bans_detected") or 0),
                    "username": str(row.get("username") or ""),
                }
            )
        rows.sort(key=lambda item: (-item["solved"], item["name"].lower()))
        return rows, raw

    @bot.hybrid_command(
        name="captcha",
        description="Captcha counters — kitne solve hue, kitni warnings, kitne ban",
    )
    async def captcha_cmd(ctx: commands.Context) -> None:
        if ctx.interaction and not ctx.interaction.response.is_done():
            await ctx.defer()
        if not await bot.is_user_authorized(ctx.author):
            await _deny_access(ctx, "Sirf admin/owner hi `!captcha` chala sakta hai.")
            return

        base = cowoncy_dir(bot)
        names = _stock_names(bot)
        rows, raw = await asyncio.to_thread(_captcha_rows, base, names)
        total_solved = sum(r["solved"] for r in rows)
        total_today = sum(r["today"] for r in rows)
        total_warn = sum(r["warn"] for r in rows)
        total_ban = sum(r["ban"] for r in rows)
        old = max(0, len(raw) - len(rows))

        lines = ["## 🛡️ CAPTCHA STATS"]
        if not rows:
            lines += [
                "`config/accounts.json` ke accounts ka koi data nahi mila.",
                "-# engine se `owo cash` chalwao (`!stock live:true`) — counters tab bante hain.",
            ]
        else:
            lines += [
                f"• **Total solved** — {total_solved:,}",
                f"• **Aaj** — {total_today:,}",
                f"• **Warnings** — {total_warn:,} · **Bans** — {total_ban:,}",
                "",
            ]
            for row in rows[:20]:
                rate = f"{round(row['warn'] * 100 / row['solved'])}%" if row["solved"] else "-"
                flag = " 🚫" if row["ban"] else ""
                lines.append(
                    f"» **{row['name']}** — {row['solved']:,} solved · "
                    f"aaj {row['today']:,} · ⚠️{row['warn']} ({rate}) · ban {row['ban']}{flag}"
                )
            if len(rows) > 20:
                lines.append(f"-# +{len(rows) - 20} aur accounts chhode")
            if old:
                lines.append(f"-# purane accounts ke {old} records chhode (configured nahi)")
            if total_ban:
                lines.append("")
                lines.append("🚫 Ban wale accounts se grinding band rakho (kitne bhi solves ho jayein).")
            lines.append("")
            lines.append(
                f"-# solved = lifetime (auto + manual) · aaj = restart-proof · "
                f"source: `data/stats.json`"
            )

        view = panel_ui.build_box_view(lines)
        if view is not None:
            await ctx.send(view=view)
            return
        await ctx.send(embed=discord.Embed(description="\n".join(lines)))

    @bot.hybrid_command(
        name="give",
        description="Cowoncy transfer — jis channel me command, usi channel se (admin only)",
    )
    @app_commands.describe(
        amount="Kitna cowoncy bhejna hai (e.g. 500000)",
        target="Discord user — @mention ya user ID",
    )
    async def give_cmd(ctx: commands.Context, amount: int, target: str) -> None:
        """`!give 100 @user` = done. Koi invite, koi Execute button, koi token nahi.

        Server + channel wahi jahan command chali; hamara grinding account khud
        (apne token se) wahan pahunchta hai aur ``owo give`` bhejta hai.
        """
        if ctx.interaction and not ctx.interaction.response.is_done():
            await ctx.defer()
        if not await bot.is_user_authorized(ctx.author):
            await _deny_access(ctx, "Sirf admin/owner hi `!give` chala sakta hai.")
            return

        target_uid = cowoncy_client.parse_target(target)
        if not target_uid:
            await ctx.send(
                embed=build_toast_embed(
                    "Target Samajh Nahi Aaya",
                    "Use: `!give 500000 @user` ya `!give 500000 1413976491439554631`",
                    COLOR_STOPPED,
                )
            )
            return
        if amount <= 0:
            await ctx.send(
                embed=build_toast_embed("Amount Galat", "Amount 0 se bada hona chahiye.", COLOR_STOPPED)
            )
            return

        guild_id = str(ctx.guild.id) if ctx.guild else ""
        channel_id = str(ctx.channel.id) if ctx.channel else ""
        if not guild_id or not channel_id:
            await ctx.send(
                embed=build_toast_embed(
                    "Server Channel Chahiye",
                    "`!give` kisi server ke channel me chalao (DM me nahi) — "
                    "wahi channel give ke liye use hota hai.",
                    COLOR_STOPPED,
                )
            )
            return

        if not bot.manager.is_running:
            await ctx.send(
                embed=build_toast_embed(
                    "Engine Band Hai",
                    "Give ke liye engine chalna chahiye. Panel se **▶ Start** dabao, phir `!give` dobara.",
                    COLOR_STOPPED,
                )
            )
            return

        base = cowoncy_dir(bot)
        rows = await asyncio.to_thread(
            _stock_rows_cached, base, _stock_names(bot)
        )
        rows = [row for row in rows if row.get("has_data") is not False]
        plan = cowoncy_client.plan_give(
            rows,
            amount,
            reserve=GIVE_RESERVE,
            max_total=GIVE_MAX_TOTAL,
            min_give=GIVE_MIN,
            exclude=[target_uid],
        )
        steps = plan.get("steps") or []
        if not steps:
            await ctx.send(
                embed=build_toast_embed(
                    "Give Nahi Ho Sakta",
                    "Kisi bhi account me reserve ke baad bhejne layak cowoncy nahi hai.\n"
                    "Fresh balance ke liye `!stock live:true` chalao.",
                    COLOR_STOPPED,
                )
            )
            return

        plan_msg = await ctx.send(
            embed=build_give_plan_embed(plan, target_uid, cowoncy_client.total(rows))
        )

        # 1) Hamare accounts ko usi server me pahunchao (apne token se, koi DM nahi).
        prep_note = await _prepare_give_accounts(bot, guild_id, channel_id, steps)

        # 2) Engine ko bhejo — channel exactly wahi jahan command chali.
        rid = await asyncio.to_thread(
            cowoncy_client.submit_request,
            base,
            {
                "action": "give",
                "target": target_uid,
                "guild_id": guild_id,
                "channel_id": channel_id,
                "steps": [
                    {"uid": s["uid"], "name": s["name"], "amount": s["amount"]}
                    for s in steps
                ],
            },
        )
        result = await bot.await_remote_result(base, rid, GIVE_TIMEOUT_SEC)
        if not result:
            embed = build_toast_embed(
                "Engine Jawab Nahi Diya",
                "Give queue me hai par engine ne reply nahi diya.\n"
                "📋 Panel se ▶ Start karo (engine chal raha ho) aur `data/remote/` check karo.",
                COLOR_STOPPED,
            )
        else:
            total_moved = int(result.get("moved_total") or 0)
            body = cowoncy_client.give_report_lines(result)
            if prep_note:
                body = f"{prep_note}\n\n{body}"
            _append_give_log(
                base,
                {
                    "target": target_uid,
                    "planned": plan.get("total"),
                    "moved": total_moved,
                    "by": ctx.author.id,
                    "guild_id": guild_id,
                    "channel_id": channel_id,
                    "results": result.get("results"),
                },
            )
            embed = build_toast_embed(
                "💸 Give Complete" if total_moved else "Give Nahi Hua",
                body,
                COLOR_ONLINE if total_moved else COLOR_RESTARTING,
            )

        try:
            await plan_msg.edit(embed=embed)
        except Exception:
            await ctx.send(embed=embed)
        try:
            await ctx.author.send(embed=embed)
        except Exception:
            pass

    @bot.hybrid_command(
        name="accounts",
        description="Manage Discord IDs / Tokens, Grind Channels, or add new tokens",
    )
    @app_commands.describe(
        tokens="Optional: paste Discord account token(s) to add immediately, or leave empty to open manager"
    )
    async def accounts_cmd(
        ctx: commands.Context, *, tokens: Optional[str] = None
    ) -> None:
        if ctx.interaction is None and tokens:
            try:
                await ctx.message.delete()
            except Exception:
                pass

        if ctx.interaction and not ctx.interaction.response.is_done():
            await ctx.defer(ephemeral=True)

        if not await bot.is_user_authorized(ctx.author):
            await ctx.send(
                embed=build_toast_embed(
                    "Access Restricted",
                    "You do not have permission to manage Discord accounts on this node.",
                    COLOR_STOPPED,
                ),
                ephemeral=True,
            )
            return

        if not tokens or not tokens.strip():
            embed = build_accounts_status_embed(bot.accounts_mgr)
            await ctx.send(
                embed=embed,
                view=AccountVaultView(bot),
                ephemeral=True,
            )
            return

        embed = await _process_bulk_accounts_submission(bot, raw_tokens=tokens)
        await ctx.send(
            embed=embed,
            view=AccountVaultView(bot),
            ephemeral=True,
        )

    @bot.hybrid_command(
        name="apikey",
        description="Captchaly + YesCaptcha keys: add, live balances, auto switch & auto pause",
    )
    @app_commands.describe(
        keys="Paste unlimited Captchaly API keys (space/comma separated), or leave empty to view vault"
    )
    async def apikey_cmd(
        ctx: commands.Context, *, keys: Optional[str] = None
    ) -> None:
        if ctx.interaction is None and keys:
            try:
                await ctx.message.delete()
            except Exception:
                pass

        if ctx.interaction and not ctx.interaction.response.is_done():
            await ctx.defer(ephemeral=True)

        if not await bot.is_user_authorized(ctx.author):
            await ctx.send(
                embed=build_toast_embed(
                    "Access Restricted",
                    "You do not have permission to manage API keys on this node.",
                    COLOR_STOPPED,
                ),
                ephemeral=True,
            )
            return

        if not keys or not keys.strip():
            rot = await bot.captchaly.refresh_all_balances()
            if rot.rotated:
                await bot.handle_rotation_event(rot)
            else:
                await bot.update_active_panel_once()
            yes_entries = []
            try:
                yes_entries = await captcha_providers.refresh_yescaptcha_balances(
                    provider_engine_dir(bot)
                )
            except Exception:
                pass
            await ctx.send(
                embeds=build_provider_embeds(bot, yes_entries=yes_entries or None),
                view=PoolManageView(bot),
                ephemeral=True,
            )
            return

        parsed = parse_bulk_keys(keys)
        embed = await _process_bulk_keys_submission(bot, parsed)
        await ctx.send(
            embeds=build_provider_embeds(bot, note="✅ Captchaly keys add ho gaye."),
            view=PoolManageView(bot),
            ephemeral=True,
        )

    @bot.hybrid_command(
        name="backup",
        description="Generate a 1-click portable Cloud Backup (.zip) & send it to your Private DM",
    )
    async def backup_cmd(ctx: commands.Context) -> None:
        if ctx.interaction and not ctx.interaction.response.is_done():
            await ctx.defer(ephemeral=True)

        if not await bot.is_user_authorized(ctx.author):
            await ctx.send(
                embed=build_toast_embed(
                    "Access Restricted",
                    "You do not have permission to export backups from this node.",
                    COLOR_STOPPED,
                ),
                ephemeral=True,
            )
            return

        bundle, dm_ok = await bot.create_and_send_backup(target_user=ctx.author)
        embed = build_backup_embed(bundle)

        if ctx.interaction is not None:
            dm_note = " *(Also saved to your Private DM!)*" if dm_ok else ""
            await ctx.send(
                content=f"✅ Portable cloud backup ready!{dm_note}",
                embed=embed,
                file=discord.File(io.BytesIO(bundle.zip_bytes), filename=bundle.filename),
                ephemeral=True,
            )
        elif isinstance(ctx.channel, discord.DMChannel):
            await ctx.send(
                embed=embed,
                file=discord.File(io.BytesIO(bundle.zip_bytes), filename=bundle.filename),
            )
        else:
            # In public channel via !backup: never drop sensitive zip publicly — send strictly via DM!
            if dm_ok:
                await ctx.send(
                    embed=build_toast_embed(
                        "Cloud Backup Sent to Private DM",
                        "For token security, your `nexcord_backup.zip` has been sent to your **Private Discord DM**!",
                        COLOR_ONLINE,
                    )
                )
            else:
                await ctx.send(
                    embed=build_toast_embed(
                        "DMs Closed — Use `/backup`",
                        "Could not DM you! Please enable DMs or run the slash command **`/backup`** to download privately.",
                        COLOR_STOPPED,
                    )
                )

    @bot.tree.command(
        name="restore",
        description="Restore all IDs, Grind Channels, API Keys & Settings onto a new VPS from backup .zip",
    )
    @app_commands.describe(
        backup_file="Attach your nexcord_backup_*.zip file"
    )
    async def restore_slash_cmd(
        interaction: discord.Interaction, backup_file: discord.Attachment
    ) -> None:
        if not await bot.ensure_authorized(interaction):
            return
        await interaction.response.defer(ephemeral=True)

        try:
            raw_zip = await backup_file.read()
            embed = await bot.apply_restore_zip_bytes(raw_zip)
        except Exception as exc:
            embed = build_toast_embed(
                "Restore Failed",
                f"Could not restore backup archive: `{exc}`",
                COLOR_STOPPED,
            )

        await interaction.followup.send(embed=embed, ephemeral=True)

    @bot.command(name="restore")
    async def restore_prefix_cmd(ctx: commands.Context) -> None:
        """
        Zero-download restore: either attach `nexcord_backup.zip` to `!restore`,
        OR simply Reply `!restore` to any previous backup message (even inside DMs!).
        """
        if not await bot.is_user_authorized(ctx.author):
            return

        attachment: Optional[discord.Attachment] = None
        if ctx.message.attachments:
            attachment = ctx.message.attachments[0]
        elif ctx.message.reference and ctx.message.reference.message_id:
            ref_msg = ctx.message.reference.resolved
            if not isinstance(ref_msg, discord.Message):
                try:
                    ref_msg = await ctx.channel.fetch_message(
                        ctx.message.reference.message_id
                    )
                except Exception:
                    ref_msg = None
            if isinstance(ref_msg, discord.Message) and ref_msg.attachments:
                attachment = ref_msg.attachments[0]

        if attachment is None:
            await ctx.send(
                embed=build_toast_embed(
                    "No Backup Archive Found",
                    (
                        "Either:\n"
                        "1. **Reply `!restore`** directly to a `nexcord_backup_*.zip` message in your DM, **OR**\n"
                        "2. Run **`/restore`** and attach your `.zip` backup file!"
                    ),
                    COLOR_STANDBY,
                )
            )
            return

        try:
            raw_zip = await attachment.read()
        except Exception as exc:
            await ctx.send(
                embed=build_toast_embed(
                    "Download Error", f"Could not read backup attachment: `{exc}`", COLOR_STOPPED
                )
            )
            return

        # Delete user's message in server channels so nobody else can download their tokens zip
        if ctx.guild is not None and ctx.message.attachments:
            try:
                await ctx.message.delete()
            except Exception:
                pass

        try:
            embed = await bot.apply_restore_zip_bytes(raw_zip)
        except Exception as exc:
            embed = build_toast_embed(
                "Restore Failed",
                f"Could not restore backup archive: `{exc}`",
                COLOR_STOPPED,
            )

        await ctx.send(embed=embed)

    @bot.hybrid_command(
        name="start",
        description="Launch your Nexcord Digital Service cloud instance",
    )
    async def start_cmd(ctx: commands.Context) -> None:
        if ctx.interaction and not ctx.interaction.response.is_done():
            await ctx.defer()
        if not await bot.is_user_authorized(ctx.author):
            await ctx.send(
                embed=build_toast_embed(
                    "Access Restricted",
                    "You do not have permission to launch this cloud node.",
                    COLOR_STOPPED,
                ),
                ephemeral=True,
            )
            return
        if not bot.manager.is_running:
            ready, why = engine_preflight()
            try:
                if bot.captchaly.pool:
                    await bot.captchaly.check_and_rotate(force=True)
                await bot.manager.start()
            except Exception as exc:
                await ctx.send(
                    embed=build_toast_embed(
                        "Deployment Failed", f"Could not launch cloud instance: `{exc}`", COLOR_STOPPED
                    )
                )
                return
            if not ready:
                await ctx.send(
                    embed=build_toast_embed(
                        "Engine Setup Adhura",
                        f"`{why}`\n\nInstall/update block dobara chalao, phir `!start`.",
                        COLOR_STOPPED,
                    )
                )
            await bot.sync_presence()
            await asyncio.sleep(1.0)
            if not bot.manager.is_running:
                tail = "\n".join(list(bot.manager.buffer.lines)[-4:])[:400]
                await ctx.send(
                    embed=build_toast_embed(
                        "Engine Turant Band Ho Gaya",
                        f"```\n{tail}\n```" if tail else "Koi output nahi aaya.",
                        COLOR_STOPPED,
                    )
                )
        await bot.send_dashboard_panel(ctx)

    @bot.hybrid_command(
        name="stop",
        description="Immediately halt your Nexcord Digital Service cloud instance",
    )
    async def stop_cmd(ctx: commands.Context) -> None:
        if ctx.interaction and not ctx.interaction.response.is_done():
            await ctx.defer()
        if not await bot.is_user_authorized(ctx.author):
            await ctx.send(
                embed=build_toast_embed(
                    "Access Restricted",
                    "You do not have permission to halt this cloud node.",
                    COLOR_STOPPED,
                ),
                ephemeral=True,
            )
            return
        await bot.manager.stop()
        await bot.sync_presence()
        await bot.update_active_panel_once()
        await bot.send_dashboard_panel(ctx)

    @bot.hybrid_command(
        name="status",
        description="View live Nexcord Digital Service Bento-Glass dashboard",
    )
    async def status_cmd(ctx: commands.Context) -> None:
        if ctx.interaction and not ctx.interaction.response.is_done():
            await ctx.defer()
        if not await bot.is_user_authorized(ctx.author):
            await ctx.send(
                embed=build_toast_embed(
                    "Access Restricted",
                    "You do not have permission to view this dashboard.",
                    COLOR_STOPPED,
                ),
                ephemeral=True,
            )
            return
        await bot.send_dashboard_panel(ctx)

    @bot.hybrid_command(
        name="diag",
        description="Self-check: engine dir, settings sync, token lines, owners, solver",
    )
    async def diag_cmd(ctx: commands.Context) -> None:
        if ctx.interaction and not ctx.interaction.response.is_done():
            await ctx.defer()
        if not await bot.is_user_authorized(ctx.author):
            await ctx.send(
                embed=build_toast_embed(
                    "Access Restricted", "Owner-only command.", COLOR_STOPPED
                ),
                ephemeral=True,
            )
            return
        base = provider_engine_dir(bot)
        try:
            credits = float(bot.captchaly.total_pool_credits() or 0.0)
        except Exception:
            credits = 0.0
        try:
            keys = len(bot.captchaly.pool)
        except Exception:
            keys = 0
        body = "\n".join(
            diag_lines(
                base,
                owner_ids=bot.owner_ids,
                strict_owner_only=bot.strict_owner_only,
                engine_running=bot.manager.is_running,
                pid=getattr(bot.manager, "pid", None),
                captchaly_keys=keys,
                captchaly_credits=credits,
            )
        )
        await ctx.send(
            embed=build_toast_embed("🩺 Node Diagnostics", body[:3900], COLOR_STANDBY)
        )

    # ------------------------------------------------------- bulk OwO actions
    def _bulk_names(bot_ref) -> List[str]:
        """Accounts ke display names (cards me dikhane ke liye)."""
        try:
            names = cowoncy_client.account_names(bot_ref.accounts_mgr.load_accounts())
        except Exception:
            names = {}
        labels = [str(name) for name in names.values() if str(name).strip()]
        return labels or ["(saare accounts)"]

    def _box_view(lines, accent, buttons=None):
        return panel_ui.build_box_view(lines, accent=accent, buttons=buttons)

    def _plain_view(buttons):
        """Components V2 na ho to normal View (handlers same rehte hain)."""
        view = discord.ui.View(timeout=900)
        for button in buttons or []:
            view.add_item(
                panel_ui.CallbackButton(
                    button.label, getattr(button, "_handler", None), style=button.style
                )
            )
        return view

    async def _send_box(ctx, lines, *, accent, title, buttons=None, ephemeral=True):
        view = _box_view(lines, accent, buttons)
        if view is not None:
            return await ctx.send(view=view, ephemeral=ephemeral)
        return await ctx.send(
            embed=panel_ui.build_fallback_embed(lines, accent=accent, title=title),
            view=_plain_view(buttons),
            ephemeral=ephemeral,
        )

    async def _edit_box(message, lines, *, accent, title, buttons=None):
        if message is None:
            return
        view = _box_view(lines, accent, buttons)
        try:
            if view is not None:
                await message.edit(view=view)
            else:
                await message.edit(
                    embed=panel_ui.build_fallback_embed(lines, accent=accent, title=title),
                    view=_plain_view(buttons),
                )
        except Exception as exc:
            logger.debug("bulk card edit fail: %s", exc)

    async def _bulk_request(bot_ref, base, payload, timeout: float):
        try:
            rid = await asyncio.to_thread(cowoncy_client.submit_request, base, payload)
            return await bot_ref.await_remote_result(base, rid, timeout)
        except Exception as exc:  # pragma: no cover - defensive
            logger.warning("bulk request fail: %s", exc)
            return None

    async def _sell_preview_send(bot_ref, ctx, *, ephemeral: bool = True) -> None:
        """`!sell all` — pehle `owo zoo` se estimate, phir confirm par asli sell."""
        base = cowoncy_dir(bot_ref)
        labels = _bulk_names(bot_ref)
        info = bulk_ops.kind_info("sell")
        accent = bulk_ops.accent_of("sell")
        title = f"{info['emoji']} {info['title']}"

        status = await _send_box(
            ctx,
            bulk_ops.zoo_running_lines(len(labels)),
            accent=accent,
            title=title,
            ephemeral=ephemeral,
        )

        zoo = await _bulk_request(bot_ref, base, {"action": "zoo"}, ZOO_TIMEOUT_SEC)
        if not zoo:
            await _edit_box(
                status,
                bulk_ops.failure_lines(
                    "sell", "zoo request ka jawab nahi aaya (engine band hai?)"
                ),
                accent=accent,
                title=title,
            )
            return
        if not zoo.get("ok"):
            await _edit_box(
                status,
                bulk_ops.failure_lines("sell", str(zoo.get("error") or "zoo fail")),
                accent=accent,
                title=title,
            )
            return

        rows = zoo.get("accounts") or []
        try:
            prices = await asyncio.to_thread(
                animal_prices.price_table, provider_engine_dir(bot_ref)
            )
        except Exception:
            prices = {}
        estimate_total = bulk_ops.preview_total(rows, prices=prices)
        preview = bulk_ops.preview_lines(rows, prices=prices, took=zoo.get("took"))

        async def _cancel(interaction: discord.Interaction) -> None:
            await interaction.response.defer()
            await _edit_box(
                interaction.message,
                bulk_ops.cancelled_lines("sell"),
                accent=accent,
                title=title,
            )

        async def _sell(interaction: discord.Interaction) -> None:
            await interaction.response.defer()
            running = bulk_ops.running_lines("sell", len(rows), gap_sec=BULK_GAP_SEC)
            await _edit_box(interaction.message, running, accent=accent, title=title)

            payload = bulk_ops.request_payload("sell", gap_sec=BULK_GAP_SEC)
            payload["requested_by"] = str(getattr(interaction.user, "id", "") or "")
            result = await _bulk_request(bot_ref, base, payload, BULK_TIMEOUT_SEC)

            if not result:
                final = bulk_ops.failure_lines(
                    "sell", "sell queue me hai par engine ne reply nahi diya"
                )
            elif not result.get("ok"):
                final = bulk_ops.failure_lines("sell", str(result.get("error") or "unknown"))
            else:
                final = bulk_ops.sold_compare_lines(
                    "sell",
                    result.get("accounts") or [],
                    estimate_cowoncy=estimate_total,
                    took=result.get("took"),
                    engine=str(result.get("engine") or ""),
                )
            await _edit_box(interaction.message, final, accent=accent, title=title)

        buttons = [
            panel_ui.CallbackButton("✅  Sell All", _sell),
            panel_ui.CallbackButton(
                "❌  Cancel", _cancel, style=discord.ButtonStyle.secondary
            ),
        ]
        await _edit_box(status, preview, accent=accent, title=title, buttons=buttons)

    async def _bulk_confirm_send(bot_ref, ctx, kind: str, *, ephemeral: bool = True) -> None:
        """`!lb all` / `!wc all` — seedha confirm, phir engine par command."""
        base = cowoncy_dir(bot_ref)
        labels = _bulk_names(bot_ref)
        info = bulk_ops.kind_info(kind)
        accent = bulk_ops.accent_of(kind)
        title = f"{info['emoji']} {info['title']}"
        lines = bulk_ops.confirm_lines(kind, labels, gap_sec=BULK_GAP_SEC)

        async def _cancel(interaction: discord.Interaction) -> None:
            await interaction.response.defer()
            await _edit_box(
                interaction.message,
                bulk_ops.cancelled_lines(kind),
                accent=accent,
                title=title,
            )

        async def _confirm(interaction: discord.Interaction) -> None:
            await interaction.response.defer()
            running = bulk_ops.running_lines(kind, len(labels), gap_sec=BULK_GAP_SEC)
            await _edit_box(interaction.message, running, accent=accent, title=title)

            payload = bulk_ops.request_payload(kind, gap_sec=BULK_GAP_SEC)
            payload["requested_by"] = str(getattr(interaction.user, "id", "") or "")
            result = await _bulk_request(bot_ref, base, payload, BULK_TIMEOUT_SEC)

            if not result:
                final = bulk_ops.failure_lines(
                    kind, "queue me hai par engine ne reply nahi diya"
                )
            elif not result.get("ok"):
                final = bulk_ops.failure_lines(kind, str(result.get("error") or "unknown"))
            else:
                final = bulk_ops.result_lines(
                    kind,
                    result.get("accounts") or [],
                    took=result.get("took"),
                    engine=str(result.get("engine") or ""),
                )
            await _edit_box(interaction.message, final, accent=accent, title=title)

        buttons = [
            panel_ui.CallbackButton("✅  Confirm", _confirm),
            panel_ui.CallbackButton(
                "❌  Cancel", _cancel, style=discord.ButtonStyle.secondary
            ),
        ]
        await _send_box(
            ctx, lines, accent=accent, title=title, buttons=buttons, ephemeral=ephemeral
        )

    async def _bulk_command(bot_ref, ctx, kind: str, arg: str = "all") -> None:
        """Common flow for `!sell all` / `!lb all` / `!wc all`."""
        if ctx.interaction and not ctx.interaction.response.is_done():
            await ctx.defer()
        if not await bot_ref.is_user_authorized(ctx.author):
            await _deny_access(ctx, "Sirf admin/owner hi bulk OwO commands chala sakta hai.")
            return
        word = str(arg or "all").strip().lower()
        if word not in ("all", "a", "everything", "sab", "preview"):
            info = bulk_ops.kind_info(kind)
            await ctx.send(
                embed=build_toast_embed(
                    f"{info['emoji']} {info['title']}",
                    f"Sirf `all` support hai — `{info['owo']}` chalta hai.\n"
                    f"Example: `!{kind if kind != 'lootbox' else 'lb'} all`",
                    COLOR_STANDBY,
                )
            )
            return
        if bulk_ops.normalize_kind(kind) == "sell":
            await _sell_preview_send(bot_ref, ctx)
            return
        await _bulk_confirm_send(bot_ref, ctx, kind)

    @bot.hybrid_command(
        name="sell",
        description="Pehle zoo se price estimate, phir saare accounts ke animals sell",
    )
    @app_commands.describe(all="all = zoo preview + har account par `owo sell all`")
    async def sell_cmd(ctx: commands.Context, all: str = "all") -> None:
        await _bulk_command(bot, ctx, "sell", all)

    @bot.hybrid_command(
        name="lb",
        description="Saare accounts ke lootboxes open (owo lootbox all) — confirm ke saath",
    )
    @app_commands.describe(all="all = har account par `owo lootbox all`")
    async def lb_cmd(ctx: commands.Context, all: str = "all") -> None:
        await _bulk_command(bot, ctx, "lootbox", all)

    @bot.hybrid_command(
        name="wc",
        description="Saare accounts ke weapon crates open (owo crate all) — confirm ke saath",
    )
    @app_commands.describe(all="all = har account par `owo crate all`")
    async def wc_cmd(ctx: commands.Context, all: str = "all") -> None:
        await _bulk_command(bot, ctx, "crate", all)

    def _web_view(bot_ref, lines, buttons=None):
        return panel_ui.build_box_view(lines, buttons=buttons)

    async def _web_send(bot_ref, ctx, *, ephemeral: bool = False):
        """`!web` card bhejo (tunnel state fresh padh kar)."""
        tunnel = web_tunnel.WebTunnel(
            provider_engine_dir(bot_ref), port=WEB_PORT, cmd=WEB_TUNNEL_CMD
        )
        status = tunnel.status(ttl_min=WEB_URL_TTL_MIN)
        lines = panel_ui.web_card_lines(status, port=WEB_PORT, ttl_min=WEB_URL_TTL_MIN)
        view = _web_view(
            bot_ref, lines, buttons=_web_buttons(bot_ref, tunnel, status, ephemeral)
        )
        if view is not None:
            await ctx.send(view=view, ephemeral=ephemeral)
            return
        await ctx.send(
            embed=panel_ui.build_fallback_embed(lines, title="🌐 Dashboard"),
            ephemeral=ephemeral,
        )

    def _web_buttons(bot_ref, tunnel, status, ephemeral: bool = False):
        """Open (agar URL hai) + New Link + Stop — har card par same."""

        async def _refresh(interaction: discord.Interaction) -> None:
            await interaction.response.defer(ephemeral=True)
            result = await asyncio.to_thread(tunnel.start)
            fresh = tunnel.status(ttl_min=WEB_URL_TTL_MIN)
            new_lines = panel_ui.web_card_lines(
                fresh, port=WEB_PORT, ttl_min=WEB_URL_TTL_MIN
            )
            note = (
                "✅ naya link ban gaya"
                if result.get("ok")
                else f"⚠️ {result.get('error')}"
            )
            new_lines.extend(["", f"-# {note}"])
            view = _web_view(
                bot_ref, new_lines, buttons=_web_buttons(bot_ref, tunnel, fresh, True)
            )
            if view is not None:
                await interaction.followup.send(view=view, ephemeral=True)
            else:
                await interaction.followup.send(
                    embed=panel_ui.build_fallback_embed(
                        new_lines, title="🌐 Dashboard"
                    ),
                    ephemeral=True,
                )

        async def _stop(interaction: discord.Interaction) -> None:
            await interaction.response.defer(ephemeral=True)
            await asyncio.to_thread(tunnel.stop)
            new_lines = panel_ui.web_card_lines(
                {}, port=WEB_PORT, ttl_min=WEB_URL_TTL_MIN
            )
            new_lines.extend(["", "-# tunnel band kar diya"])
            view = _web_view(
                bot_ref, new_lines, buttons=_web_buttons(bot_ref, tunnel, {}, True)
            )
            if view is not None:
                await interaction.followup.send(view=view, ephemeral=True)
            else:
                await interaction.followup.send(
                    embed=panel_ui.build_fallback_embed(
                        new_lines, title="🌐 Dashboard"
                    ),
                    ephemeral=True,
                )

        buttons = []
        url = str(status.get("url") or "")
        if url:
            buttons.append(panel_ui.CallbackButton("🌐  Open Dashboard", url=url))
        buttons.append(panel_ui.CallbackButton("🔄  New Link", _refresh))
        buttons.append(
            panel_ui.CallbackButton(
                "⏹  Stop Tunnel", _stop, style=discord.ButtonStyle.danger
            )
        )
        return buttons

    @bot.hybrid_command(
        name="web",
        description="Dashboard ka public pinggy link (owner-only)",
    )
    async def web_cmd(ctx: commands.Context) -> None:
        if ctx.interaction and not ctx.interaction.response.is_done():
            await ctx.defer()
        if not await bot.is_user_authorized(ctx.author):
            await _deny_access(ctx, "Owner-only command.")
            return
        await _web_send(bot, ctx)

    @bot.hybrid_command(
        name="uptime",
        description="Uptime card — current session, total online, restarts and 7-day bars",
    )
    async def uptime_cmd(ctx: commands.Context) -> None:
        if ctx.interaction and not ctx.interaction.response.is_done():
            await ctx.interaction.response.defer()
        try:
            png = await asyncio.to_thread(bot.render_uptime_png)
        except Exception as exc:
            await ctx.send(
                embed=build_toast_embed(
                    "Uptime Unavailable", f"Card render failed: `{exc}`", COLOR_STOPPED
                )
            )
            return
        payload = bot.uptime_payload()
        embed = build_toast_embed(
            "⏱  Node Uptime",
            f"Current session **{payload['session_text']}** · "
            f"total **{payload['total_text']}** · "
            f"{payload['sessions']} sessions · PID `{payload['pid'] or '—'}`",
            COLOR_ONLINE if payload["running"] else COLOR_STOPPED,
        )
        file = discord.File(io.BytesIO(png), filename="nexcord_uptime.png")
        if ctx.interaction and ctx.interaction.response.is_done():
            await ctx.interaction.followup.send(embed=embed, file=file)
        else:
            await ctx.send(embed=embed, file=file)

    @bot.tree.command(
        name="theme",
        description="Switch the dashboard theme (abyss · aurora · candy · neon · classic)",
    )
    @app_commands.describe(name="abyss (deep navy, default) · aurora · candy · neon · classic (old gold)")
    async def theme_cmd(
        interaction: discord.Interaction, name: Optional[str] = None
    ) -> None:
        if not await bot.ensure_authorized(interaction):
            return
        choice = (name or "").strip().lower()
        if not choice or not bot.apply_panel_theme(choice):
            await interaction.response.send_message(
                embed=build_toast_embed(
                    "Panel Theme",
                    "Usage: `/theme abyss` · `/theme aurora` · `/theme candy` · `/theme neon` · `/theme classic`",
                    COLOR_STANDBY,
                ),
                ephemeral=True,
            )
            return
        await interaction.response.defer(ephemeral=True)
        try:
            file = await bot.render_dashboard_file()
        except Exception:
            file = None
        embed = build_toast_embed(
            "🎨 Theme Applied",
            f"Active theme: **{bot.panel_theme if bot.panel_style != 'classic' else 'classic'}**\n"
            "Panel agle refresh par naya look le lega (saved in `.env`).",
            COLOR_ONLINE,
        )
        await interaction.followup.send(
            embed=embed, file=file, ephemeral=True
        )

    @bot.tree.command(
        name="owners",
        description="Owner-only: authorized IDs, security posture and denied-access log",
    )
    @app_commands.describe(action="list (default) · log")
    async def owners_cmd(
        interaction: discord.Interaction, action: Optional[str] = None
    ) -> None:
        if not await bot.ensure_authorized(interaction):
            return
        await interaction.response.defer(ephemeral=True)
        mode = (action or "list").strip().lower()

        if mode == "log":
            rows = bot.read_denied_log(limit=10)
            embed = discord.Embed(
                title="🛡  DENIED ACCESS — AUDIT LOG",
                description=(
                    "\n".join(
                        f"`{row.get('ts', '')[:19]}` • **{row.get('user') or '?'}** "
                        f"(`{row.get('user_id')}`) • `{row.get('surface')}`"
                        for row in reversed(rows)
                    )
                    or "*Koi denied attempt record nahi hai.*"
                ),
                color=discord.Color(COLOR_RESTARTING),
            )
            embed.set_author(name="NEXCORD DIGITAL SERVICE", icon_url=NEXCORD_LOGO_URL)
            embed.set_footer(
                text=f"Secure Node {bot.node_fingerprint} • last {len(rows)} event(s)",
                icon_url=NEXCORD_LOGO_URL,
            )
            await interaction.followup.send(embed=embed, ephemeral=True)
            return

        embed = discord.Embed(
            title="👑  AUTHORIZED OWNERS",
            description="Sirf ye IDs is node ko control kar sakti hain.",
            color=discord.Color(COLOR_ONLINE),
        )
        embed.set_author(name="NEXCORD DIGITAL SERVICE", icon_url=NEXCORD_LOGO_URL)
        owners_value = "\n".join(
            f"`{idx}.` <@{uid}> — `{uid}`" for idx, uid in enumerate(sorted(bot.owner_ids), 1)
        ) or "*None configured*"
        embed.add_field(name="OWNERS", value=owners_value, inline=False)
        embed.add_field(
            name="EXTRA ALLOWED",
            value=f"**{len(bot.allowed_user_ids)}** id(s)",
            inline=True,
        )
        embed.add_field(
            name="MODE",
            value="**Strict owner-only**" if bot.strict_owner_only else "Guild admins allowed",
            inline=True,
        )
        embed.add_field(
            name="AUTO-LEAVE",
            value="ON" if bot.auto_leave_unauthorized else "OFF",
            inline=True,
        )
        embed.set_footer(
            text=f"Secure Node {bot.node_fingerprint} • configure via OWNER_IDS in .env",
            icon_url=NEXCORD_LOGO_URL,
        )
        await interaction.followup.send(embed=embed, ephemeral=True)

    @bot.event
    async def on_command_error(ctx: commands.Context, error: commands.CommandError) -> None:
        if isinstance(error, commands.CommandNotFound):
            return
        if isinstance(error, commands.CheckFailure):
            # Global owner-only gate rejected this member.
            try:
                await ctx.send(
                    embed=bot.build_access_denied_embed(context="prefix command"),
                    ephemeral=True,
                )
            except Exception:
                pass
            return
        logger.exception("Command error in %s: %s", getattr(ctx.command, "name", "?"), error)
        try:
            await ctx.send(
                embed=build_toast_embed("Command Error", f"`{error}`", COLOR_STOPPED),
                ephemeral=True,
            )
        except Exception:
            pass

    @bot.hybrid_command(
        name="captchadm",
        description="Captcha-solve DM notifier status, on/off toggle, and test DM",
    )
    @app_commands.describe(
        action="status (default) · on · off · test"
    )
    async def captchadm_cmd(
        ctx: commands.Context, action: Optional[str] = None
    ) -> None:
        if not await bot.is_user_authorized(ctx.author):
            await ctx.send(
                embed=build_toast_embed(
                    "Access Restricted",
                    "You do not have permission to change captcha alerts.",
                    COLOR_STOPPED,
                ),
                ephemeral=True,
            )
            return

        if ctx.interaction and not ctx.interaction.response.is_done():
            await ctx.defer(ephemeral=True)

        choice = (action or "status").strip().lower()
        if choice in ("on", "off"):
            bot.captcha_dm_enabled = choice == "on"
            embed = build_toast_embed(
                "Captcha DM Alerts Updated",
                f"Notifier is now **{'ON' if bot.captcha_dm_enabled else 'OFF'}** "
                f"for <@{bot.captcha_dm_user_id}>.",
                COLOR_ONLINE if bot.captcha_dm_enabled else COLOR_STANDBY,
            )
        elif choice == "test":
            ok = await bot.send_captcha_dm(test=True)
            embed = build_toast_embed(
                "Test DM Sent" if ok else "Test DM Failed",
                (
                    f"Check your DMs from the bot. Live alerts target "
                    f"`{bot.captcha_dm_user_id}`."
                    if ok
                    else "Could not DM the configured user id — check the bot's DM permissions / try again."
                ),
                COLOR_COMPLETED if ok else COLOR_STOPPED,
            )
        else:
            embed = build_toast_embed(
                "Captcha DM Notifier",
                (
                    f"Status: **{'ON ✅' if bot.captcha_dm_enabled else 'OFF ⛔'}**\n"
                    f"Target user: `{bot.captcha_dm_user_id}`\n"
                    f"Solves delivered: `{bot.captcha_dm_total}`\n"
                    f"Watcher: `{'running' if bot.manager.is_running else 'idle (process stopped)'}`\n\n"
                    "Every image captcha solve **and** every link/hCaptcha verification "
                    "sends exactly one private DM — no spam, no duplicates.\n\n"
                    "`/captchadm on` · `/captchadm off` · `/captchadm test`"
                ),
                COLOR_ONLINE if bot.captcha_dm_enabled else COLOR_STANDBY,
            )

        await ctx.send(embed=embed, ephemeral=True)

    @bot.hybrid_command(
        name="verifyguard",
        description="OwO real-human (verify) guard — status, on/off, test DM",
    )
    @app_commands.describe(
        action="status | on | off | test | auto | cookie | cookies | cookieclear",
        value="auto: on/off · cookie: account name · cookieclear: account name",
    )
    async def verifyguard_cmd(
        ctx: commands.Context,
        action: Optional[str] = None,
        value: Optional[str] = None,
    ) -> None:
        if not await bot.is_user_authorized(ctx.author):
            await ctx.send(
                embed=build_toast_embed(
                    "Access Restricted",
                    "You do not have permission to manage the verify guard.",
                    COLOR_STOPPED,
                ),
                ephemeral=True,
            )
            return
        store = bot.vguard
        choice = (action or "status").strip().lower()

        # A modal MUST be the first response to the interaction -- opening it
        # after ctx.defer() silently fails, so this branch runs before the defer.
        if choice == "cookie" and ctx.interaction is not None:
            try:
                await ctx.interaction.response.send_modal(
                    OwOCookieModal(bot, account_hint=str(value or ""))
                )
                return
            except Exception:
                logger.exception("cookie modal failed")

        if ctx.interaction and not ctx.interaction.response.is_done():
            await ctx.defer(ephemeral=True)

        if choice in ("on", "enable"):
            store.set("enabled", True)
            embed = build_toast_embed(
                "Verify Guard ON ✅",
                "Har account ke real-human check par auto-solve + DM alert chalu.",
                COLOR_ONLINE,
            )
        elif choice in ("off", "disable"):
            store.set("enabled", False)
            embed = build_toast_embed(
                "Verify Guard OFF ⛔",
                "Auto-solve aur DMs band. (Ye recommended nahi — ban ka risk rehta hai.)",
                COLOR_STOPPED,
            )
        elif choice in ("auto", "auto_solve"):
            new_state = str(value or "").strip().lower() not in ("off", "0", "false", "no")
            store.set("auto_solve", new_state)
            embed = build_toast_embed(
                "Auto-Solve Updated",
                (
                    "hCaptcha khud solve hoga (Captchaly)."
                    if new_state
                    else "Sirf DM alert aayega, solve tum karoge."
                ),
                COLOR_ONLINE if new_state else COLOR_STANDBY,
            )
        elif choice in ("cookie", "cookies", "cookieclear", "cookie_clear"):
            base = owo_cookie_dir(bot)
            if choice == "cookies":
                await ctx.send(embed=build_cookie_status_embed(bot), ephemeral=True)
                return
            if choice in ("cookieclear", "cookie_clear"):
                target = str(value or "").strip()
                if not target:
                    await ctx.send(
                        embed=build_toast_embed(
                            "Account Batao",
                            "Usage: `/verifyguard action:cookieclear value:bluex_001`",
                            COLOR_STANDBY,
                        ),
                        ephemeral=True,
                    )
                    return
                result = await asyncio.to_thread(owo_cookies.clear_cookie, base, target)
                await ctx.send(
                    embed=build_toast_embed(
                        "Cookie Cleared 🗑" if result.get("ok") else "Nothing Cleared",
                        (
                            f"`{result.get('account')}` ka cookie hata diya."
                            if result.get("ok")
                            else str(result.get("error") or "unknown")
                        ),
                        COLOR_COMPLETED if result.get("ok") else COLOR_STANDBY,
                    ),
                    ephemeral=True,
                )
                return
            # cookie → modal already opened above; this is the prefix-command path
            await ctx.send(
                embed=build_toast_embed(
                    "Cookie Vault",
                    "Modal sirf slash se khulta hai — `/verifyguard action:cookie` "
                    "ya panel ka **🍪 Cookie** button dabao.",
                    COLOR_STANDBY,
                ),
                ephemeral=True,
            )
            return
        elif choice in ("diag", "diagnose", "probe"):
            report = await bot.run_verify_diag()
            embed = build_toast_embed(
                "Verify Guard Diag",
                report,
                COLOR_ONLINE if "RESULT: OK" in report else COLOR_STANDBY,
            )
        elif choice in ("test", "check", "dm"):
            ok = await bot.send_verify_dm(
                {
                    "event": "detected",
                    "account": "test_acc",
                    "url": "https://owobot.com/captcha",
                    "warning": 2,
                    "warning_max": 5,
                },
                test=True,
            )
            logger.info(
                "Verify guard test DM -> ok=%s target=%s", ok, store.dm_user_id
            )
            embed = build_toast_embed(
                "Test DM Sent ✅" if ok else "Test DM Failed",
                (
                    f"Check your DMs from **{bot.user.name if bot.user else 'the bot'}** "
                    f"(user id `{store.dm_user_id}`).\n"
                    "DM list me bot ka thread kholo — notification miss ho jata hai."
                    if ok
                    else "DM nahi gaya — detail: `journalctl -u neuraself-bot | grep "
                    "\"Verify guard DM\"`"
                ),
                COLOR_COMPLETED if ok else COLOR_STOPPED,
            )
        else:
            last = store["last_event_ts"]
            last_txt = (
                f"<t:{int(last)}:R>" if isinstance(last, (int, float)) and last else "`—`"
            )
            try:
                _, live_cookies = owo_cookies.status_text(owo_cookie_dir(bot))
            except Exception:
                live_cookies = 0
            cookie_txt = f"`{live_cookies}` live · `/verifyguard action:cookies`"
            pool = bot._captcha_pool_summary()
            if pool:
                bal = pool.get("active_balance")
                pool_txt = (
                    f"Captchaly keys: `{pool.get('usable_keys', 0)}` usable / "
                    f"`{pool.get('total_keys', 0)}` total · "
                    f"~`{pool.get('solves_left', 0)}` solves left\n"
                    f"Active key: `{pool.get('active_email') or '—'}` "
                    f"(${bal:.4f}) · total `${pool.get('total_balance', 0):.2f}`\n"
                    if bal is not None
                    else f"Captchaly keys: `{pool.get('usable_keys', 0)}` usable / "
                    f"`{pool.get('total_keys', 0)}` total\n"
                )
            else:
                pool_txt = "Captchaly keys: `no pool found` (config/captchaly_keys.json)\n"
            embed = build_toast_embed(
                "Verify Guard Status",
                (
                    f"Guard: **{'ON ✅' if store['enabled'] else 'OFF ⛔'}**\n"
                    f"Auto-solve: **{'ON' if store['auto_solve'] else 'OFF'}** "
                    f"(retry `{store['retry_sec']}s`, time-box `{store['deadline_sec']}s` ≈ 9 min)\n"
                    f"{pool_txt}"
                    f"Keys exhausted alerts: `{store['keys_exhausted_count']}` · "
                    f"Solve errors: `{store['error_count']}`\n"
                    f"DM target: `{store.dm_user_id}`\n"
                    f"OwO cookies (OAuth-free): {cookie_txt}\n"
                    f"Feed: `{'connected' if store.feed_path.is_file() else 'not found (Blueodes guard abhi trigger nahi hua)'}`\n\n"
                    f"Challenges: `{store['detected_count']}` · Solved: `{store['solved_count']}` · "
                    f"Failed: `{store['failed_count']}` · Bans: `{store['ban_count']}`\n"
                    f"Last event: {last_txt}\n\n"
                    "**`/verifyguard test`** → test DM · **`/verifyguard off`** → band · "
                    "**`/verifyguard auto off`** → sirf alert, solve khud karo"
                ),
                COLOR_ONLINE if store["enabled"] else COLOR_STANDBY,
            )

        await ctx.send(embed=embed, ephemeral=True)

    @bot.listen("on_message")
    async def _owo_transfer_listener(message: discord.Message) -> None:
        try:
            await bot.handle_owo_transfer_message(message)
        except Exception:
            logger.exception("OwO transfer listener failed")

    @bot.listen("on_message_edit")
    async def _owo_transfer_edit_listener(
        before: discord.Message, after: discord.Message
    ) -> None:
        try:
            await bot.handle_owo_transfer_message(after)
        except Exception:
            logger.exception("OwO transfer edit listener failed")

    @bot.hybrid_command(
        name="owologs",
        description="Log every OwO cowoncy transfer (sent + received) into a channel",
    )
    @app_commands.describe(
        action="set | off | status | test | debug | mode",
        channel="Log channel — used with: /owologs set #channel",
        value="For mode: all (everyone) or mine (sirf aapke accounts)",
    )
    async def owologs_cmd(
        ctx: commands.Context,
        action: Optional[str] = None,
        channel: Optional[discord.TextChannel] = None,
        value: Optional[str] = None,
    ) -> None:
        if not await bot.is_user_authorized(ctx.author):
            await ctx.send(
                embed=build_toast_embed(
                    "Access Restricted",
                    "You do not have permission to manage OwO logs.",
                    COLOR_STOPPED,
                ),
                ephemeral=True,
            )
            return

        if ctx.interaction and not ctx.interaction.response.is_done():
            await ctx.defer(ephemeral=True)

        store = bot.owologs
        choice = (action or "status").strip().lower()

        if choice in ("set", "channel", "on"):
            target = channel or (ctx.channel if isinstance(ctx.channel, discord.TextChannel) else None)
            if target is None:
                embed = build_toast_embed(
                    "Channel Chahiye",
                    "Use: `/owologs set #logs` — jis channel me transfer logs chahiye.",
                    COLOR_STOPPED,
                )
            else:
                store.set_channel(target.id)
                perms = target.permissions_for(target.guild.me) if target.guild else None
                warn = ""
                if perms is not None and not (
                    perms.send_messages and perms.embed_links
                ):
                    warn = "\n\n⚠️ Is channel me bot ke paas **Send Messages + Embed Links** permission nahi hai — wahan kuch nahi aayega."
                embed = build_toast_embed(
                    "OwO Logs ON ✅",
                    f"Ab har OwO cowoncy transfer **{target.mention}** me log hoga.\n"
                    f"Mode: `{store.mode}` (all = sab, mine = sirf aapke accounts){warn}",
                    COLOR_ONLINE,
                )
        elif choice in ("off", "disable", "stop"):
            store.disable()
            embed = build_toast_embed(
                "OwO Logs OFF ⛔",
                "Transfer logging band kar diya. Dobara on: `/owologs set #channel`.",
                COLOR_STANDBY,
            )
        elif choice in ("mode", "filter"):
            if not value:
                embed = build_toast_embed(
                    "Mode Chahiye",
                    f"Abhi: `{store.mode}`\nUse: `/owologs mode all` ya `/owologs mode mine`",
                    COLOR_STANDBY,
                )
            else:
                mode = store.set_mode(value)
                embed = build_toast_embed(
                    "OwO Logs Mode",
                    (
                        f"Ab mode: `{mode}` — "
                        + (
                            "har visible transfer log hoga (sab members)."
                            if mode == "all"
                            else "sirf aapke accounts ki transfers log hongi."
                        )
                    ),
                    COLOR_ONLINE,
                )
        elif choice in ("debug", "last", "scan"):
            recent = list(bot._owo_recent_msgs)[-5:]
            if not recent:
                body = (
                    "Bot ko abhi tak **koi OwO message nahi dikha**.\n\n"
                    "Iska matlab: ye channel bot ke access me nahi hai "
                    "(ya OwO wale DM/group me hai jahan ye bot nahi hai).\n\n"
                    "→ Bot ko us channel me add karo / permission do, ya mujhe batao "
                    "ki transfer DM me hota hai — main DM hook laga dunga."
                )
            else:
                body = "\n".join(
                    f"`#{item['channel']}` · {item['ts']} · {item['text'][:70]}"
                    for item in recent
                )
                body += "\n\n_Transfer match hone par `status` me count badhta hai._"
            embed = build_toast_embed("OwO Message Debug (last 5)", body, COLOR_STANDBY)

        elif choice in ("test", "check"):
            if not store.enabled or not store.channel_id:
                embed = build_toast_embed(
                    "Pehle Channel Set Karo",
                    "Use: `/owologs set #logs`",
                    COLOR_STOPPED,
                )
            else:
                ok = await bot._dispatch_owo_event(
                    {
                        "sender": "test_acc",
                        "target": "test_target",
                        "amount": 1000,
                        "source": "channel",
                        "channel": "logs",
                        "guild": getattr(ctx.guild, "name", "") or "",
                        "direction": "test",
                    }
                )
                embed = build_toast_embed(
                    "Test Log Sent ✅" if ok else "Test Log Failed",
                    (
                        f"Ek test embed bheja <#{store.channel_id}> me."
                        if ok
                        else "Post nahi hua — channel permissions check karo."
                    ),
                    COLOR_COMPLETED if ok else COLOR_STOPPED,
                )
        else:
            ch = f"<#{store.channel_id}>" if store.channel_id else "set nahi hai"
            embed = build_toast_embed(
                "OwO Cowoncy Logs",
                (
                    f"Status: **{'ON ✅' if store.enabled else 'OFF ⛔'}**\n"
                    f"Channel: {ch}\n"
                    f"Mode: `{store.mode}` (all = sab members, mine = sirf aapke accounts)\n"
                    f"Transfers logged: `{store.count}`\n"
                    f"DM feed: `{'connected' if store.dm_feed_path.is_file() else 'not found (channel logs kaafi hain)'}`\n\n"
                    "**Setup:** `/owologs set #logs`\n"
                    "**Test:** `/owologs test` · **Off:** `/owologs off` · **Filter:** `/owologs mode mine`\n\n"
                    "📤 Sent · 📥 Received · 🔁 Internal · 👀 Other members — sab alag embed me."
                ),
                COLOR_ONLINE if store.enabled else COLOR_STANDBY,
            )

        await ctx.send(embed=embed, ephemeral=True)

    @bot.tree.error
    async def on_app_command_error(
        interaction: discord.Interaction, error: app_commands.AppCommandError
    ) -> None:
        logger.exception("Slash command error: %s", error)
        err_embed = build_toast_embed("Interaction Error", f"`{error}`", COLOR_STOPPED)
        try:
            if interaction.response.is_done():
                await interaction.followup.send(embed=err_embed, ephemeral=True)
            else:
                await interaction.response.send_message(embed=err_embed, ephemeral=True)
        except Exception:
            pass


def create_bot_from_env(enable_message_content: bool = True) -> VPSControllerBot:
    target_cmd = os.getenv("TARGET_COMMAND", "").strip() or DEFAULT_TARGET_COMMAND
    auto_confirm = _parse_bool(os.getenv("AUTO_CONFIRM"), default=True)
    auto_yn_value = os.getenv("AUTO_YN_VALUE", "n").strip() or "n"
    allowed_users = _parse_allowed_users(os.getenv("ALLOWED_USER_IDS", ""))
    prefix = os.getenv("COMMAND_PREFIX", "!").strip() or "!"

    raw_channel = os.getenv("CHANNEL_ID", "").strip()
    auto_channel_id = int(raw_channel) if raw_channel.isdigit() else None

    neura_dir = detect_neuraself_dir(target_cmd)
    manager = VPSProcessManager(
        command=target_cmd,
        auto_confirm=auto_confirm,
        auto_yn_value=auto_yn_value,
    )
    captchaly = CaptchalyConfigManager(base_dir=neura_dir)
    accounts_mgr = NeuraAccountsManager(base_dir=neura_dir)
    bot = VPSControllerBot(
        manager=manager,
        captchaly=captchaly,
        accounts_mgr=accounts_mgr,
        allowed_user_ids=allowed_users,
        auto_channel_id=auto_channel_id,
        command_prefix=prefix,
        enable_message_content=enable_message_content,
    )
    register_commands(bot)
    return bot


async def run_bot() -> None:
    token = os.getenv("DISCORD_BOT_TOKEN", "").strip()
    if not token or token == "your_discord_bot_token_here":
        logger.error(
            "DISCORD_BOT_TOKEN missing in .env! Run `bash install.sh` or edit `.env` to add your Discord Bot Token."
        )
        sys.exit(1)

    bot = create_bot_from_env(enable_message_content=True)
    try:
        async with bot:
            await bot.start(token)
    except discord.PrivilegedIntentsRequired:
        logger.warning(
            "Message Content Intent is disabled in Discord Developer Portal — "
            "reconnecting in Slash-Command & Button mode (/panel, /accounts, /apikey, /backup, /restore)!"
        )
        fallback_bot = create_bot_from_env(enable_message_content=False)
        async with fallback_bot:
            await fallback_bot.start(token)


if __name__ == "__main__":
    try:
        asyncio.run(run_bot())
    except KeyboardInterrupt:
        logger.info("Nexcord Digital Service bot shut down cleanly.")
