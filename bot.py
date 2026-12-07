import asyncio
import hashlib
import logging
import os
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional, Sequence, Set

import discord
import psutil
from discord import app_commands
from discord.ext import commands
from dotenv import load_dotenv

from captchaly_manager import (
    MAX_POOL_KEYS,
    CaptchalyConfigManager,
    RotationResult,
    detect_neuraself_dir,
    mask_api_key,
    parse_bulk_keys,
)
from process_manager import DEFAULT_TARGET_COMMAND, VPSProcessManager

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
APP_ROOT = Path(__file__).resolve().parent
LOCAL_LOGO_PATH = APP_ROOT / "assets" / "nexcord_logo.png"
AVATAR_HASH_FILE = APP_ROOT / ".nexcord_avatar.sha256"

NEXCORD_LOGO_URL = (
    "https://raw.githubusercontent.com/alaxaishere-cmyk/automation/main/assets/nexcord_logo.png?v=2"
)
NEXCORD_BANNER_URL = (
    "https://raw.githubusercontent.com/alaxaishere-cmyk/automation/main/assets/nexcord_banner.png?v=2"
)

# Check active Captchaly API key balance every 60 seconds (1 minute)
POOL_CHECK_INTERVAL_SEC = 60.0

# Minimalist Black-Card Luxury Palette (Brushed Champagne Gold, Platinum, Velvet Ruby)
COLOR_ONLINE = 0xD4AF37      # Brushed Champagne Gold
COLOR_RESTARTING = 0xF59E0B  # Warm Royal Amber
COLOR_STOPPED = 0xDC2626     # Deep Velvet Ruby
COLOR_STANDBY = 0xA1A1AA     # Brushed Titanium Platinum
COLOR_COMPLETED = 0xD4AF37   # Brushed Champagne Gold


def _parse_allowed_users(raw: str) -> Set[int]:
    result: Set[int] = set()
    for part in (raw or "").split(","):
        part = part.strip()
        if part.isdigit():
            result.add(int(part))
    return result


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


def build_pool_status_embed(
    captchaly: CaptchalyConfigManager,
    headline_note: Optional[str] = None,
) -> discord.Embed:
    entries = captchaly.pool
    total = len(entries)
    funded = captchaly.funded_keys_count()
    total_usd = sum(
        e.balance for e in entries if e.balance is not None and e.balance > 0
    )
    est_solves = int(round(total_usd / 0.001))

    if total == 0:
        desc_parts = []
        if headline_note:
            desc_parts.append(headline_note)
        desc_parts.append(
            "No Captchaly API keys are currently saved in the pool.\n"
            "Click **➕ Add Keys** below to paste **1 to 10 API keys** (checked every 1 minute)."
        )
        embed = build_toast_embed(
            f"Captchaly API Pool  •  0/{captchaly.max_keys} Slots",
            "\n\n".join(desc_parts),
            COLOR_STANDBY,
        )
        return embed

    rows = []
    for idx, entry in enumerate(entries, start=1):
        masked = mask_api_key(entry.key)
        bal_txt = f"${entry.balance:.2f}" if entry.balance is not None else "  —  "
        if entry.status == "active":
            badge = "● ACTIVE"
        elif entry.status == "exhausted":
            badge = "✕ EMPTY "
        elif entry.status == "invalid":
            badge = "✕ BAD   "
        else:
            badge = "○ READY "
        rows.append(f"#{idx:02d}  {masked:<10}  {bal_txt:>6}   {badge}")

    table_block = "```text\n" + "\n".join(rows) + "\n```"
    summary_line = (
        f"Funded Keys: **`{funded}/{total}`**  ·  "
        f"Pool Credits: **`${total_usd:.2f}`** *(~{est_solves} solves)*  ·  "
        f"Watchdog: **`Every 1m`**"
    )

    desc_sections = []
    if headline_note:
        desc_sections.append(headline_note)
    desc_sections.append(summary_line)
    desc_sections.append(table_block)

    color = COLOR_ONLINE if funded > 0 else COLOR_STOPPED
    embed = build_toast_embed(
        f"Captchaly API Pool  •  {total}/{captchaly.max_keys} Slots",
        "\n".join(desc_sections),
        color,
    )
    return embed


def build_panel_embed(
    manager: VPSProcessManager,
    captchaly: Optional[CaptchalyConfigManager] = None,
    bot_user: Optional[discord.ClientUser] = None,
    restarting: bool = False,
) -> discord.Embed:
    """
    Construct the ultra-clean, zero-wrapping Nexcord Digital Service Control Suite.
    Intentionally omits right-hand `thumbnail` so all 3 columns span full card width cleanly.
    """
    if restarting:
        status_line = "🟡 **Rebooting**  ·  Cycling Cloud Runtime"
        status_pill = "`REBOOTING`"
        color = COLOR_RESTARTING
    elif manager.is_running:
        status_line = "🟢 **Operational**  ·  1m API Auto-Switch Active"
        status_pill = "`ONLINE`"
        color = COLOR_ONLINE
    elif manager.stopped_by_user:
        status_line = "🔴 **Offline**  ·  Instance Halted Cleanly"
        status_pill = "`OFFLINE`"
        color = COLOR_STOPPED
    elif manager.exit_code is not None:
        if manager.exit_code == 0:
            status_line = "🟢 **Completed**  ·  Ready for Next Session"
            status_pill = "`COMPLETE`"
            color = COLOR_COMPLETED
        else:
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

    embed.set_author(
        name="NEXCORD DIGITAL SERVICE",
        icon_url=NEXCORD_LOGO_URL,
    )
    embed.set_image(url=NEXCORD_BANNER_URL)

    cpu_str, mem_str = _get_vps_telemetry()
    uptime_str = f"`{_format_clock_uptime(manager)}`"
    captchaly_str = (
        captchaly.format_panel_pill()
        if captchaly is not None
        else ("`ACTIVE`" if manager.auto_confirm else "`PAUSED`")
    )
    runtime_str = f"`PID #{manager.pid}`" if (manager.is_running and manager.pid) else "`READY`"

    # Row 1: Core State & Captchaly Pool Live Status
    embed.add_field(name="Status", value=status_pill, inline=True)
    embed.add_field(name="Uptime", value=uptime_str, inline=True)
    embed.add_field(name="Captchaly", value=captchaly_str, inline=True)

    # Row 2: Hardware Telemetry
    embed.add_field(name="Processor", value=cpu_str, inline=True)
    embed.add_field(name="Memory", value=mem_str, inline=True)
    embed.add_field(name="Runtime", value=runtime_str, inline=True)

    embed.set_footer(
        text="Nexcord Digital Service  •  VIP Cloud",
        icon_url=NEXCORD_LOGO_URL,
    )
    return embed


async def _process_bulk_keys_submission(
    bot: "VPSControllerBot", raw_keys: Sequence[str]
) -> discord.Embed:
    if not raw_keys:
        return build_toast_embed(
            "No API Keys Detected",
            "Please paste between **1 and 10** Captchaly API keys (one per line).",
            COLOR_STOPPED,
        )

    res = await bot.captchaly.add_keys_bulk(raw_keys)
    if res.funded_count > 0:
        bot._exhausted_alerted = False

    notes = []
    if res.added_or_updated > 0:
        notes.append(
            f"✅ Saved **{res.added_or_updated}** key(s) into pool (`{res.total_pool_size}/{bot.captchaly.max_keys}` slots used)."
        )
    if res.invalid_keys:
        notes.append(
            f"⚠️ Ignored **{len(res.invalid_keys)}** invalid key(s) rejected by Captchaly."
        )
    if res.skipped_over_limit > 0:
        notes.append(
            f"ℹ️ Skipped **{res.skipped_over_limit}** extra key(s) (maximum pool limit is **{bot.captchaly.max_keys}**)."
        )

    # If the active key changed while the cloud node is running, automatically reload node
    # so all 20 running accounts pick up the new funded key in RAM right away!
    if res.switched_active and bot.manager.is_running:
        await bot.reload_running_node_for_new_key()
        notes.append(
            "🔄 **Live Applied**: Cloud node automatically reloaded with the new active key."
        )
    elif res.switched_active and res.updated_settings_files > 0:
        notes.append(
            f"🔑 Synced active key across **{res.updated_settings_files}** account config file(s)."
        )

    await bot.update_active_panel_once()
    return build_pool_status_embed(bot.captchaly, headline_note="\n".join(notes))


class PoolManageView(discord.ui.View):
    """Ephemeral controls for managing the 10-key Captchaly pool."""

    def __init__(self, bot: "VPSControllerBot") -> None:
        super().__init__(timeout=300)
        self.bot = bot

    @discord.ui.button(
        label="➕  Add Keys",
        style=discord.ButtonStyle.success,
    )
    async def add_keys_btn(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        if not await self.bot.ensure_authorized(interaction):
            return
        await interaction.response.send_modal(CaptchalyKeyModal(self.bot))

    @discord.ui.button(
        label="🔄  Refresh All",
        style=discord.ButtonStyle.secondary,
    )
    async def refresh_all_btn(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        if not await self.bot.ensure_authorized(interaction):
            return
        await interaction.response.defer(ephemeral=True)
        rot = await self.bot.captchaly.refresh_all_balances()
        note = "🔄 Live balances refreshed for all keys."
        if rot.rotated:
            if self.bot.manager.is_running:
                await self.bot.reload_running_node_for_new_key()
            note = (
                f"🔄 Active key had no credits — switched to **Slot #{rot.new_slot}** "
                f"(`{mask_api_key(rot.new_key)}`)."
            )
        await self.bot.update_active_panel_once()
        embed = build_pool_status_embed(self.bot.captchaly, headline_note=note)
        await interaction.edit_original_response(embed=embed, view=self)

    @discord.ui.button(
        label="🗑️  Clear All",
        style=discord.ButtonStyle.danger,
    )
    async def clear_all_btn(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        if not await self.bot.ensure_authorized(interaction):
            return
        await interaction.response.defer(ephemeral=True)
        removed = await self.bot.captchaly.clear_pool()
        await self.bot.update_active_panel_once()
        embed = build_pool_status_embed(
            self.bot.captchaly,
            headline_note=f"🗑️ Cleared **{removed}** key(s) from the API pool.",
        )
        await interaction.edit_original_response(embed=embed, view=self)


class CaptchalyKeyModal(discord.ui.Modal, title="Captchaly API Pool (Max 10)"):
    def __init__(
        self,
        bot: "VPSControllerBot",
        panel_message: Optional[discord.Message] = None,
    ) -> None:
        super().__init__()
        self.bot = bot
        self.panel_message = panel_message

        used = len(bot.captchaly.pool)
        funded = bot.captchaly.funded_keys_count()
        placeholder = (
            f"Pool: {used}/{MAX_POOL_KEYS} slots ({funded} funded)\n"
            "Paste 1 to 10 Captchaly API keys here (one per line).\n"
            "Bot checks every 1 min & auto-switches when credits hit $0!"
        )

        self.api_keys_input = discord.ui.TextInput(
            label=f"Paste 1–{MAX_POOL_KEYS} Captchaly API Keys (1 per line)",
            placeholder=placeholder[:100],
            style=discord.TextStyle.paragraph,
            required=True,
            min_length=4,
            max_length=1500,
        )
        self.add_item(self.api_keys_input)

    async def on_submit(self, interaction: discord.Interaction) -> None:
        if not await self.bot.ensure_authorized(interaction):
            return

        await interaction.response.defer(ephemeral=True)
        parsed_keys = parse_bulk_keys(self.api_keys_input.value)
        embed = await _process_bulk_keys_submission(self.bot, parsed_keys)

        if self.panel_message is not None:
            try:
                await self.panel_message.edit(
                    embed=self.bot.render_embed(),
                    view=ControlPanelView(self.bot),
                )
                self.bot.set_active_panel(self.panel_message)
            except discord.HTTPException:
                pass

        await interaction.followup.send(
            embed=embed,
            view=PoolManageView(self.bot),
            ephemeral=True,
        )


class ControlPanelView(discord.ui.View):
    """
    Minimalist luxury 4-button control bar: Start, Stop, Restart, API Keys.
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

        # Before starting, ensure an unexhausted key from the pool is active on disk
        if self.bot.captchaly.pool:
            await self.bot.captchaly.check_and_rotate(force=True)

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

        modal = CaptchalyKeyModal(self.bot, panel_message=interaction.message)
        await interaction.response.send_modal(modal)


class VPSControllerBot(commands.Bot):
    def __init__(
        self,
        *,
        manager: VPSProcessManager,
        captchaly: CaptchalyConfigManager,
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
        self.allowed_user_ids = allowed_user_ids
        self.auto_channel_id = auto_channel_id
        self.active_panel_message: Optional[discord.Message] = None
        self._ui_updater_task: Optional[asyncio.Task] = None
        self._pool_watchdog_task: Optional[asyncio.Task] = None
        self._reload_lock = asyncio.Lock()
        self._synced_once: bool = False
        self._branding_checked: bool = False
        self._exhausted_alerted: bool = False
        self._cached_owner_ids: Set[int] = set()

    def render_embed(self, restarting: bool = False) -> discord.Embed:
        return build_panel_embed(
            self.manager,
            captchaly=self.captchaly,
            bot_user=self.user,
            restarting=restarting,
        )

    async def reload_running_node_for_new_key(self) -> None:
        """
        Cleanly cycles the running cloud process so all 20 accounts load the
        newly rotated Captchaly API key into RAM and clear any safety pauses.
        """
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

            await self.update_active_panel_once()

            if self.active_panel_message is not None:
                bal_str = f"${rot.new_balance:.2f}" if rot.new_balance is not None else "OK"
                reload_note = " & reloaded running accounts" if reloaded else ""
                notice = build_toast_embed(
                    "Captchaly API Auto-Switched",
                    (
                        f"Previous key (`{mask_api_key(rot.previous_key)}`) ran out of credits.\n"
                        f"Switched to **Slot #{rot.new_slot}** (`{mask_api_key(rot.new_key)}` · `{bal_str}`){reload_note}. "
                        f"Remaining funded keys: **`{rot.funded_keys}/{rot.total_keys}`**."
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
                    "All Captchaly APIs Exhausted",
                    (
                        f"All **{rot.total_keys}** saved Captchaly API key(s) have `$0.00` credits left.\n"
                        "Click **🔑 API Keys** on `/panel` to paste new `$0.10` keys."
                    ),
                    COLOR_STOPPED,
                )
                try:
                    await self.active_panel_message.channel.send(embed=alert)
                except Exception:
                    pass

    async def _captchaly_watchdog_loop(self) -> None:
        """
        24/7 Background API Credit Watchdog:
        - Checks active Captchaly API key balance every 60 seconds (1 minute).
        - Also watches live process logs every 3 seconds for 'Not Enough Funds' /
          'Captchaly balance too low' to trigger instant failover without waiting!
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
        """Automatically sync the bot's luxury Platinum-Gold Nexcord avatar, username & nickname."""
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

    async def is_user_authorized(self, user: discord.abc.User) -> bool:
        if user.id in self.allowed_user_ids or user.id in self._cached_owner_ids:
            return True

        if not self.allowed_user_ids and isinstance(user, discord.Member):
            if (
                user.guild.owner_id == user.id
                or user.guild_permissions.administrator
                or user.guild_permissions.manage_guild
            ):
                return True

        try:
            if await self.is_owner(user):
                self._cached_owner_ids.add(user.id)
                return True
        except Exception:
            pass
        return False

    async def ensure_authorized(self, interaction: discord.Interaction) -> bool:
        if await self.is_user_authorized(interaction.user):
            return True
        denied = build_toast_embed(
            "Access Restricted",
            "You do not have permission to control this **Nexcord Digital Service** node.",
            COLOR_STOPPED,
        )
        if interaction.response.is_done():
            await interaction.followup.send(embed=denied, ephemeral=True)
        else:
            await interaction.response.send_message(embed=denied, ephemeral=True)
        return False

    async def setup_hook(self) -> None:
        self.add_view(ControlPanelView(self))
        self._ui_updater_task = asyncio.create_task(self._live_panel_updater())
        self._pool_watchdog_task = asyncio.create_task(self._captchaly_watchdog_loop())

    async def on_ready(self) -> None:
        logger.info("Logged in as %s (ID: %s)", self.user, self.user.id if self.user else "?")

        try:
            rot = await self.captchaly.check_and_rotate(force=True)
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
                    msg = await channel.send(
                        embed=self.render_embed(),
                        view=ControlPanelView(self),
                    )
                    self.set_active_panel(msg)
                    logger.info("Auto-posted Nexcord control suite to channel %s", self.auto_channel_id)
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
                msg = await message.channel.send(
                    embed=self.render_embed(),
                    view=ControlPanelView(self),
                )
                self.set_active_panel(msg)
            return

        await self.process_commands(message)

    def set_active_panel(self, message: discord.Message) -> None:
        self.active_panel_message = message

    async def refresh_interaction_panel(
        self, interaction: discord.Interaction, restarting: bool = False
    ) -> Optional[discord.Message]:
        embed = self.render_embed(restarting=restarting)
        view = ControlPanelView(self)
        try:
            if interaction.message:
                await interaction.message.edit(embed=embed, view=view)
                return interaction.message
            return await interaction.edit_original_response(embed=embed, view=view)
        except discord.HTTPException as exc:
            logger.warning("Panel refresh HTTP exception: %s", exc)
            return interaction.message

    async def update_active_panel_once(self) -> None:
        if self.active_panel_message is None:
            return
        try:
            await self.active_panel_message.edit(
                embed=self.render_embed(),
                view=ControlPanelView(self),
            )
        except discord.NotFound:
            self.active_panel_message = None
        except discord.HTTPException as exc:
            logger.debug("Panel auto-update HTTP exception: %s", exc)

    async def _live_panel_updater(self) -> None:
        """Smoothly updates telemetry & running state on the active dashboard."""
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
                periodic_tick = currently_running and (now - last_refresh >= 10.0)

                if not state_changed and not periodic_tick:
                    continue

                last_refresh = now
                await self.update_active_panel_once()
        except asyncio.CancelledError:
            pass

    async def close(self) -> None:
        for task in (self._ui_updater_task, self._pool_watchdog_task):
            if task and not task.done():
                task.cancel()
        if self.manager.is_running:
            await self.manager.stop()
        await super().close()


def register_commands(bot: VPSControllerBot) -> None:
    """Register Slash (/panel, /apikey, /start, /stop, /status) & Prefix commands."""

    @bot.hybrid_command(
        name="panel",
        description="Open the Nexcord Digital Service Cloud Control Suite",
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
        msg = await ctx.send(
            embed=bot.render_embed(),
            view=ControlPanelView(bot),
        )
        bot.set_active_panel(msg)

    @bot.hybrid_command(
        name="apikey",
        description="Manage your 10-slot Captchaly API Pool & auto-rotation status",
    )
    @app_commands.describe(
        keys="Paste 1 to 10 Captchaly API keys (space/comma separated), or leave empty to view pool"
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
            embed = build_pool_status_embed(bot.captchaly)
            await ctx.send(
                embed=embed,
                view=PoolManageView(bot),
                ephemeral=True,
            )
            return

        parsed = parse_bulk_keys(keys)
        embed = await _process_bulk_keys_submission(bot, parsed)
        await ctx.send(
            embed=embed,
            view=PoolManageView(bot),
            ephemeral=True,
        )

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
            if bot.captchaly.pool:
                await bot.captchaly.check_and_rotate(force=True)
            await bot.manager.start()
            await bot.sync_presence()
            await asyncio.sleep(0.2)
        msg = await ctx.send(
            embed=bot.render_embed(),
            view=ControlPanelView(bot),
        )
        bot.set_active_panel(msg)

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
        msg = await ctx.send(
            embed=bot.render_embed(),
            view=ControlPanelView(bot),
        )
        bot.set_active_panel(msg)

    @bot.hybrid_command(
        name="status",
        description="View live Nexcord Digital Service telemetry & cloud status",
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
        msg = await ctx.send(
            embed=bot.render_embed(),
            view=ControlPanelView(bot),
        )
        if bot.manager.is_running:
            bot.set_active_panel(msg)

    @bot.event
    async def on_command_error(ctx: commands.Context, error: commands.CommandError) -> None:
        if isinstance(error, commands.CommandNotFound):
            return
        logger.exception("Command error in %s: %s", getattr(ctx.command, "name", "?"), error)
        try:
            await ctx.send(
                embed=build_toast_embed("Command Error", f"`{error}`", COLOR_STOPPED),
                ephemeral=True,
            )
        except Exception:
            pass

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

    manager = VPSProcessManager(
        command=target_cmd,
        auto_confirm=auto_confirm,
        auto_yn_value=auto_yn_value,
    )
    captchaly = CaptchalyConfigManager(base_dir=detect_neuraself_dir(target_cmd))
    bot = VPSControllerBot(
        manager=manager,
        captchaly=captchaly,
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
            "reconnecting in Slash-Command & Button mode (/panel, /apikey, /start, /stop)!"
        )
        fallback_bot = create_bot_from_env(enable_message_content=False)
        async with fallback_bot:
            await fallback_bot.start(token)


if __name__ == "__main__":
    try:
        asyncio.run(run_bot())
    except KeyboardInterrupt:
        logger.info("Nexcord Digital Service bot shut down cleanly.")
