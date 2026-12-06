import asyncio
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
ASSETS_DIR = Path(__file__).resolve().parent / "assets"
LOCAL_LOGO_PATH = ASSETS_DIR / "nexcord_logo.png"

NEXCORD_LOGO_URL = (
    "https://raw.githubusercontent.com/alaxaishere-cmyk/automation/main/assets/nexcord_logo.png"
)
NEXCORD_BANNER_URL = (
    "https://raw.githubusercontent.com/alaxaishere-cmyk/automation/main/assets/nexcord_banner.png"
)

# Luxury Dark-Mode Accent Palette
COLOR_ONLINE = 0x00F5A0      # Cyber Emerald Neon
COLOR_RESTARTING = 0xFFB800  # Royal Champagne Gold
COLOR_STOPPED = 0xFF3366     # Velvet Crimson
COLOR_STANDBY = 0x8B5CF6     # Royal Amethyst
COLOR_COMPLETED = 0x00D2FF   # Electric Crystal Cyan


def _parse_allowed_users(raw: str) -> Set[int]:
    result: Set[int] = set()
    for part in (raw or "").split(","):
        part = part.strip()
        if part.isdigit():
            result.add(int(part))
    return result


def _parse_bool(raw: Optional[str], default: bool = True) -> bool:
    if raw is None or raw.strip().lower() == "":
        return default
    return raw.strip().lower() in ("1", "true", "yes", "y", "on")


def _render_bar(percent: float, width: int = 6) -> str:
    clamped = max(0.0, min(100.0, percent))
    filled = int(round((clamped / 100.0) * width))
    if clamped >= 1.0 and filled == 0:
        filled = 1
    return ("▰" * filled) + ("▱" * (width - filled))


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


def _resolve_brand_icon(bot_user: Optional[discord.ClientUser] = None) -> str:
    if bot_user is not None and bot_user.avatar is not None:
        return bot_user.avatar.url
    return NEXCORD_LOGO_URL


def _get_vps_telemetry() -> tuple[str, str]:
    try:
        cpu_pct = psutil.cpu_percent(interval=None)
        cores = psutil.cpu_count(logical=True) or 1
        core_label = f"{cores} vCPU Core" if cores == 1 else f"{cores} vCPU Cores"
        cpu_str = f"`{_render_bar(cpu_pct, 6)} {cpu_pct:.0f}%`\n╰ *{core_label}*"
    except Exception:
        cpu_str = "`▰▱▱▱▱▱ —`\n╰ *Cloud vCPU*"

    try:
        mem = psutil.virtual_memory()
        used_gb = mem.used / (1024 ** 3)
        total_gb = mem.total / (1024 ** 3)
        mem_str = (
            f"`{_render_bar(mem.percent, 6)} {mem.percent:.0f}%`\n"
            f"╰ *{used_gb:.1f} / {total_gb:.1f} GB*"
        )
    except Exception:
        mem_str = "`▰▰▱▱▱▱ —`\n╰ *Allocated RAM*"

    return cpu_str, mem_str


def build_toast_embed(
    title: str,
    description: str,
    color: int,
    bot_user: Optional[discord.ClientUser] = None,
) -> discord.Embed:
    embed = discord.Embed(
        title=title,
        description=f"> {description}",
        color=discord.Color(color),
    )
    embed.set_author(
        name="✦  NEXCORD DIGITAL SERVICE",
        icon_url=_resolve_brand_icon(bot_user),
    )
    return embed


def build_panel_embed(
    manager: VPSProcessManager,
    bot_user: Optional[discord.ClientUser] = None,
    restarting: bool = False,
) -> discord.Embed:
    """Construct the console-free Nexcord Digital Service Luxury Control Suite embed."""
    if restarting:
        banner_headline = "🟡  REBOOTING NODE  •  CYCLING ENGINE"
        banner_sub = "Performing clean instance restart and re-initializing cloud runtime..."
        status_pill = "`⚡ REBOOTING`"
        status_sub = "Cycling Engine"
        uptime_sub = "Resetting Clock"
        color = COLOR_RESTARTING
    elif manager.is_running:
        banner_headline = "🟢  SYSTEM ONLINE  •  PRODUCTION LIVE"
        banner_sub = "Dedicated cloud node is live with **Nexcord Smart-Pilot** protection."
        status_pill = "`🟢 ONLINE`"
        status_sub = "Live Production"
        uptime_sub = "Active Session"
        color = COLOR_ONLINE
    elif manager.stopped_by_user:
        banner_headline = "🔴  SYSTEM OFFLINE  •  NODE HALTED"
        banner_sub = "All cloud processes terminated cleanly. Ready for instant re-launch."
        status_pill = "`🔴 OFFLINE`"
        status_sub = "Halted Cleanly"
        uptime_sub = "Last Session"
        color = COLOR_STOPPED
    elif manager.exit_code is not None:
        if manager.exit_code == 0:
            banner_headline = "🔵  SESSION COMPLETE  •  STANDBY"
            banner_sub = "Previous cloud workload finished cleanly. Ready for next launch."
            status_pill = "`✅ COMPLETE`"
            status_sub = "Clean Exit"
            uptime_sub = "Last Session"
            color = COLOR_COMPLETED
        else:
            banner_headline = f"🔴  RUNTIME EXITED  •  CODE {manager.exit_code}"
            banner_sub = "Cloud process stopped unexpectedly. Press **↻ Restart** or **▶ Start**."
            status_pill = f"`⚠️ EXIT {manager.exit_code}`"
            status_sub = "Needs Restart"
            uptime_sub = "Last Session"
            color = COLOR_STOPPED
    else:
        banner_headline = "🟣  STANDBY MODE  •  READY TO LAUNCH"
        banner_sub = "Nexcord cloud engine is armed. Press **▶ Start** below for instant deploy."
        status_pill = "`🟣 STANDBY`"
        status_sub = "Ready to Deploy"
        uptime_sub = "Awaiting Start"
        color = COLOR_STANDBY

    description = f"> **{banner_headline}**\n> {banner_sub}"

    embed = discord.Embed(
        title="⚡  Nexcord Cloud  —  Instance Control Suite",
        description=description,
        color=discord.Color(color),
        timestamp=datetime.now(timezone.utc),
    )

    brand_icon = _resolve_brand_icon(bot_user)
    embed.set_author(
        name="✦  NEXCORD DIGITAL SERVICE  •  VIP CLOUD",
        icon_url=brand_icon,
    )
    embed.set_thumbnail(url=brand_icon)
    embed.set_image(url=NEXCORD_BANNER_URL)

    cpu_str, mem_str = _get_vps_telemetry()

    if manager.auto_confirm:
        autopilot_pill = "`⚡ ENGAGED`"
        autopilot_sub = "Auto-Guard ON"
    else:
        autopilot_pill = "`⏸️ PAUSED`"
        autopilot_sub = "Manual Mode"

    if manager.is_running and manager.pid:
        engine_pill = f"`PID #{manager.pid}`"
        engine_sub = "Protected Core"
    else:
        engine_pill = "`IDLE • READY`"
        engine_sub = "Standby Node"

    # Row 1: Core Instance Status
    embed.add_field(
        name="◈  STATUS",
        value=f"{status_pill}\n╰ *{status_sub}*",
        inline=True,
    )
    embed.add_field(
        name="◈  UPTIME",
        value=f"`{_format_clock_uptime(manager)}`\n╰ *{uptime_sub}*",
        inline=True,
    )
    embed.add_field(
        name="◈  SMART-PILOT",
        value=f"{autopilot_pill}\n╰ *{autopilot_sub}*",
        inline=True,
    )

    # Row 2: Live Hardware Telemetry
    embed.add_field(
        name="◈  CPU ENGINE",
        value=cpu_str,
        inline=True,
    )
    embed.add_field(
        name="◈  MEMORY",
        value=mem_str,
        inline=True,
    )
    embed.add_field(
        name="◈  CLOUD NODE",
        value=f"{engine_pill}\n╰ *{engine_sub}*",
        inline=True,
    )

    embed.set_footer(
        text="✦ Nexcord Digital Service  •  Enterprise Cloud Suite",
        icon_url=brand_icon,
    )
    return embed


class ControlPanelView(discord.ui.View):
    """
    Minimalist luxury 3-button control bar: Start, Stop, Restart.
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
                    "⚡ Node Already Active",
                    "Your cloud node is already running. Press **↻ Restart** to cycle or **⏹ Stop** to halt.",
                    COLOR_ONLINE,
                    bot_user=self.bot.user,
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
                    "❌ Deployment Failed",
                    f"Could not launch cloud instance: `{exc}`",
                    COLOR_STOPPED,
                    bot_user=self.bot.user,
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
                    "🟣 Node Already Offline",
                    "No active cloud runtime is running. Press **▶ Start** to launch immediately.",
                    COLOR_STANDBY,
                    bot_user=self.bot.user,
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
        style=discord.ButtonStyle.primary,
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
                    "❌ Reboot Failed",
                    f"Could not restart cloud instance: `{exc}`",
                    COLOR_STOPPED,
                    bot_user=self.bot.user,
                ),
                ephemeral=True,
            )
            return

        await self.bot.sync_presence()
        await asyncio.sleep(0.2)
        msg = await self.bot.refresh_interaction_panel(interaction)
        if msg:
            self.bot.set_active_panel(msg)


class VPSControllerBot(commands.Bot):
    def __init__(
        self,
        *,
        manager: VPSProcessManager,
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
            bot_user=self.user,
            restarting=restarting,
        )

    async def _sync_bot_branding(self) -> None:
        """Automatically brand the bot's Discord avatar, username, and guild nickname."""
        if self._branding_checked or self.user is None:
            return
        self._branding_checked = True

        edit_kwargs = {}
        if self.user.avatar is None and LOCAL_LOGO_PATH.is_file():
            edit_kwargs["avatar"] = LOCAL_LOGO_PATH.read_bytes()
        if self.user.name != BRAND_NAME:
            edit_kwargs["username"] = BRAND_NAME

        if edit_kwargs:
            try:
                await self.user.edit(**edit_kwargs)
                logger.info(
                    "Applied Nexcord Digital Service profile branding (%s).",
                    ", ".join(edit_kwargs.keys()),
                )
            except Exception as exc:
                logger.debug("Combined profile update skipped: %s", exc)
                if "avatar" in edit_kwargs and "username" in edit_kwargs:
                    try:
                        await self.user.edit(avatar=edit_kwargs["avatar"])
                    except Exception:
                        pass

        # 3. Ensure server display nickname is Nexcord Digital Service in all guilds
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
                    name="🟢 Nexcord Cloud • Live",
                )
            elif self.manager.stopped_by_user:
                activity = discord.Activity(
                    type=discord.ActivityType.watching,
                    name="🔴 Nexcord Node • Offline",
                )
            else:
                activity = discord.Activity(
                    type=discord.ActivityType.watching,
                    name="⚡ Nexcord Digital Service",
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
            "🔒 Access Restricted",
            "You do not have permission to control this **Nexcord Digital Service** node.",
            COLOR_STOPPED,
            bot_user=self.user,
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

        # Mentioning @Bot alone opens the Nexcord Control Suite directly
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
        """Smoothly updates telemetry & running state on the active Nexcord dashboard."""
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
        if self._ui_updater_task and not self._ui_updater_task.done():
            self._ui_updater_task.cancel()
        if self.manager.is_running:
            await self.manager.stop()
        await super().close()


def register_commands(bot: VPSControllerBot) -> None:
    """Register Slash (/panel, /start, /stop, /status) and Prefix (!panel, !start, !stop) commands."""

    @bot.hybrid_command(
        name="panel",
        description="Open the Nexcord Digital Service VIP Cloud Control Suite",
    )
    async def panel_cmd(ctx: commands.Context) -> None:
        if ctx.interaction and not ctx.interaction.response.is_done():
            await ctx.defer()
        if not await bot.is_user_authorized(ctx.author):
            await ctx.send(
                embed=build_toast_embed(
                    "🔒 Access Restricted",
                    "You do not have permission to access this **Nexcord Digital Service** suite.",
                    COLOR_STOPPED,
                    bot_user=bot.user,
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
        name="start",
        description="Launch your Nexcord Digital Service cloud instance",
    )
    async def start_cmd(ctx: commands.Context) -> None:
        if ctx.interaction and not ctx.interaction.response.is_done():
            await ctx.defer()
        if not await bot.is_user_authorized(ctx.author):
            await ctx.send(
                embed=build_toast_embed(
                    "🔒 Access Restricted",
                    "You do not have permission to launch this cloud node.",
                    COLOR_STOPPED,
                    bot_user=bot.user,
                ),
                ephemeral=True,
            )
            return
        if not bot.manager.is_running:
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
                    "🔒 Access Restricted",
                    "You do not have permission to halt this cloud node.",
                    COLOR_STOPPED,
                    bot_user=bot.user,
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
                    "🔒 Access Restricted",
                    "You do not have permission to view this dashboard.",
                    COLOR_STOPPED,
                    bot_user=bot.user,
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
                embed=build_toast_embed(
                    "⚠️ Command Error",
                    f"`{error}`",
                    COLOR_STOPPED,
                    bot_user=bot.user,
                ),
                ephemeral=True,
            )
        except Exception:
            pass

    @bot.tree.error
    async def on_app_command_error(
        interaction: discord.Interaction, error: app_commands.AppCommandError
    ) -> None:
        logger.exception("Slash command error: %s", error)
        err_embed = build_toast_embed(
            "⚠️ Interaction Error",
            f"`{error}`",
            COLOR_STOPPED,
            bot_user=bot.user,
        )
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
    bot = VPSControllerBot(
        manager=manager,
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
            "reconnecting in Slash-Command & Button mode (/panel, /start, /stop)!"
        )
        fallback_bot = create_bot_from_env(enable_message_content=False)
        async with fallback_bot:
            await fallback_bot.start(token)


if __name__ == "__main__":
    try:
        asyncio.run(run_bot())
    except KeyboardInterrupt:
        logger.info("Nexcord Digital Service bot shut down cleanly.")
