import asyncio
import hashlib
import logging
import os
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional, Set

import discord
import psutil
from discord import app_commands
from discord.ext import commands
from dotenv import load_dotenv

from captchaly_manager import (
    CaptchalyConfigManager,
    detect_neuraself_dir,
    mask_api_key,
    verify_captchaly_key,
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
        status_line = "🟢 **Operational**  ·  Smart-Pilot Guard Active"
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

    # Row 1: Core State & Captchaly Live Status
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


async def _apply_new_captchaly_key(
    bot: "VPSControllerBot", raw_key: str
) -> tuple[discord.Embed, Optional[discord.ui.View]]:
    cleaned = raw_key.strip().strip("\"'")
    if not cleaned:
        return (
            build_toast_embed(
                "Invalid API Key",
                "API key cannot be empty. Please paste a valid Captchaly API key.",
                COLOR_STOPPED,
            ),
            None,
        )

    verify_res = await verify_captchaly_key(cleaned)
    if not verify_res.valid:
        return (
            build_toast_embed(
                "Invalid Captchaly API Key",
                f"{verify_res.error or 'Captchaly rejected this API key.'}\nYour existing configuration was kept unchanged.",
                COLOR_STOPPED,
            ),
            None,
        )

    update_res = await bot.captchaly.update_api_key(
        cleaned, verified_balance=verify_res.balance
    )
    await bot.update_active_panel_once()

    bal_str = (
        f"`${update_res.balance:.2f}`"
        if update_res.balance is not None
        else "`Verified · Saved`"
    )
    embed = build_toast_embed(
        "Captchaly API Key Updated",
        "New Captchaly API key has been saved across all account configurations.",
        COLOR_ONLINE,
    )
    embed.add_field(name="Active Key", value=f"`{update_res.masked_key}`", inline=True)
    embed.add_field(name="Live Balance", value=bal_str, inline=True)
    embed.add_field(
        name="Synced Configs",
        value=f"`{update_res.updated_files} File(s)`",
        inline=True,
    )

    followup_view: Optional[discord.ui.View] = None
    if bot.manager.is_running:
        followup_view = ApplyKeyRestartView(bot)

    return embed, followup_view


class ApplyKeyRestartView(discord.ui.View):
    """One-click restart helper offered right after updating the Captchaly API key."""

    def __init__(self, bot: "VPSControllerBot") -> None:
        super().__init__(timeout=300)
        self.bot = bot

    @discord.ui.button(
        label="↻  Restart Node to Apply Live",
        style=discord.ButtonStyle.secondary,
    )
    async def restart_apply_btn(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        if not await self.bot.ensure_authorized(interaction):
            return

        await interaction.response.defer(ephemeral=True)
        if self.bot.manager.is_running:
            await self.bot.manager.stop()
            await asyncio.sleep(0.3)

        await self.bot.manager.start()
        await self.bot.sync_presence()
        await asyncio.sleep(0.2)
        await self.bot.update_active_panel_once()

        button.disabled = True
        button.label = "✓  Node Restarted with New Key"
        try:
            await interaction.edit_original_response(view=self)
        except discord.HTTPException:
            pass


class OpenKeyModalView(discord.ui.View):
    """Attached to `/apikey` status check so the user can edit the key in 1 click."""

    def __init__(self, bot: "VPSControllerBot") -> None:
        super().__init__(timeout=300)
        self.bot = bot

    @discord.ui.button(
        label="🔑  Change API Key",
        style=discord.ButtonStyle.secondary,
    )
    async def open_modal_btn(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        if not await self.bot.ensure_authorized(interaction):
            return
        await interaction.response.send_modal(CaptchalyKeyModal(self.bot))


class CaptchalyKeyModal(discord.ui.Modal, title="Captchaly API Manager"):
    def __init__(
        self,
        bot: "VPSControllerBot",
        panel_message: Optional[discord.Message] = None,
    ) -> None:
        super().__init__()
        self.bot = bot
        self.panel_message = panel_message

        current_key = bot.captchaly.get_current_api_key()
        masked = mask_api_key(current_key)
        if current_key and bot.captchaly.last_balance is not None:
            placeholder = f"Current: {masked} (${bot.captchaly.last_balance:.2f}) — Paste new key"
        elif current_key:
            placeholder = f"Current: {masked} — Paste new Captchaly API key"
        else:
            placeholder = "Paste your Captchaly API key here..."

        self.api_key_input = discord.ui.TextInput(
            label="New Captchaly API Key",
            placeholder=placeholder[:100],
            style=discord.TextStyle.short,
            required=True,
            min_length=4,
            max_length=200,
        )
        self.add_item(self.api_key_input)

    async def on_submit(self, interaction: discord.Interaction) -> None:
        if not await self.bot.ensure_authorized(interaction):
            return

        await interaction.response.defer(ephemeral=True)
        embed, view = await _apply_new_captchaly_key(
            self.bot, self.api_key_input.value
        )

        if self.panel_message is not None:
            try:
                await self.panel_message.edit(
                    embed=self.bot.render_embed(),
                    view=ControlPanelView(self.bot),
                )
                self.bot.set_active_panel(self.panel_message)
            except discord.HTTPException:
                pass

        if view is not None:
            await interaction.followup.send(embed=embed, view=view, ephemeral=True)
        else:
            await interaction.followup.send(embed=embed, ephemeral=True)


class ControlPanelView(discord.ui.View):
    """
    Minimalist luxury 4-button control bar: Start, Stop, Restart, API Key.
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
        label="🔑  API Key",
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
        self._synced_once: bool = False
        self._branding_checked: bool = False
        self._cached_owner_ids: Set[int] = set()

    def render_embed(self, restarting: bool = False) -> discord.Embed:
        return build_panel_embed(
            self.manager,
            captchaly=self.captchaly,
            bot_user=self.user,
            restarting=restarting,
        )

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

    async def on_ready(self) -> None:
        logger.info("Logged in as %s (ID: %s)", self.user, self.user.id if self.user else "?")

        # Warm Captchaly live balance cache cleanly on startup
        try:
            await self.captchaly.refresh_balance(force=True)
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
                await self.captchaly.refresh_balance(max_age=30.0)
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
        """Smoothly updates telemetry, Captchaly balance & running state on the active dashboard."""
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

                await self.captchaly.refresh_balance(max_age=60.0)
                last_refresh = now
                await self.update_active_panel_once()
        except asyncio.CancelledError:
            pass

    async def close(self) -> None:
        if self._ui_updater_task and not self._ui_updater_task.done():
            self._ui_updater_task.cancel()
        if self.manager.is_running:
            await self.manager.stop()
        await super().close()


def register_commands(bot: VPSControllerBot) -> None:
    """Register Slash (/panel, /start, /stop, /status, /apikey) & Prefix commands."""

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
        await bot.captchaly.refresh_balance(max_age=30.0)
        msg = await ctx.send(
            embed=bot.render_embed(),
            view=ControlPanelView(bot),
        )
        bot.set_active_panel(msg)

    @bot.hybrid_command(
        name="apikey",
        description="View or update your Captchaly API Key & live balance from Discord",
    )
    @app_commands.describe(
        key="Paste new Captchaly API key (or leave empty to check current balance)"
    )
    async def apikey_cmd(
        ctx: commands.Context, *, key: Optional[str] = None
    ) -> None:
        # Delete plaintext prefix message if user ran `!apikey <secret>` in chat
        if ctx.interaction is None and key:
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

        if not key or not key.strip():
            bal = await bot.captchaly.refresh_balance(force=True)
            await bot.update_active_panel_once()
            cur_key = bot.captchaly.get_current_api_key()
            masked = mask_api_key(cur_key)
            bal_str = (
                f"`${bal:.2f}`"
                if bal is not None
                else ("`Unavailable`" if cur_key else "`—`")
            )
            files_count = len(bot.captchaly.list_settings_files())

            status_embed = build_toast_embed(
                "Captchaly API Manager",
                "View your live Captchaly solver status or press **🔑 Change API Key** below.",
                COLOR_ONLINE if cur_key else COLOR_STANDBY,
            )
            status_embed.add_field(name="Active Key", value=f"`{masked}`", inline=True)
            status_embed.add_field(name="Live Balance", value=bal_str, inline=True)
            status_embed.add_field(
                name="Config Files", value=f"`{files_count} Detected`", inline=True
            )
            await ctx.send(
                embed=status_embed,
                view=OpenKeyModalView(bot),
                ephemeral=True,
            )
            return

        embed, view = await _apply_new_captchaly_key(bot, key)
        if view is not None:
            await ctx.send(embed=embed, view=view, ephemeral=True)
        else:
            await ctx.send(embed=embed, ephemeral=True)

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
            await bot.manager.start()
            await bot.sync_presence()
            await asyncio.sleep(0.2)
        await bot.captchaly.refresh_balance(max_age=30.0)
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
        await bot.captchaly.refresh_balance(max_age=30.0)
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
