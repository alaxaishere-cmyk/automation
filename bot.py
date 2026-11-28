import asyncio
import io
import logging
import os
import sys
import time
from typing import Optional, Set

import discord
from discord import app_commands
from discord.ext import commands
from dotenv import load_dotenv

from process_manager import DEFAULT_TARGET_COMMAND, VPSProcessManager

load_dotenv()

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger("vps_bot")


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


def _sanitize_codeblock(text: str) -> str:
    """Prevent triple backticks inside terminal logs from breaking Discord markdown."""
    return text.replace("```", "`\u200b``")


def build_panel_embed(manager: VPSProcessManager) -> discord.Embed:
    """Construct the live Discord Control Panel embed."""
    if manager.is_running:
        if manager.waiting_for_manual_input:
            status_text = "🟠 Waiting for Custom Input"
            color = discord.Color.orange()
        else:
            status_text = "🟢 Running"
            color = discord.Color.green()
    elif manager.stopped_by_user:
        status_text = "🔴 Stopped"
        color = discord.Color.red()
    elif manager.exit_code is not None:
        if manager.exit_code == 0:
            status_text = "✅ Completed (Exit Code: 0)"
            color = discord.Color.blurple()
        else:
            status_text = f"❌ Exited (Code: {manager.exit_code})"
            color = discord.Color.dark_red()
    else:
        status_text = "⚪ Idle / Ready"
        color = discord.Color.light_grey()

    cmd_preview = _sanitize_codeblock(manager.command)
    if len(cmd_preview) > 500:
        cmd_preview = cmd_preview[:497] + "..."

    logs_tail = _sanitize_codeblock(manager.buffer.get_tail(max_lines=18, max_chars=1800))

    description = (
        f"**Command:**\n```bash\n{cmd_preview}\n```\n"
        f"**Live VPS Terminal Output:**\n```text\n{logs_tail}\n```"
    )

    embed = discord.Embed(
        title="🖥️ VPS NeuraSelf Control Panel",
        description=description,
        color=color,
    )
    embed.add_field(name="Status", value=status_text, inline=True)
    pid_info = f"`{manager.pid}` • {manager.get_uptime_str()}" if manager.pid else "—"
    embed.add_field(name="PID / Uptime", value=pid_info, inline=True)

    auto_state = "ON" if manager.auto_confirm else "OFF"
    embed.add_field(
        name="Auto `y/n` & `Enter`",
        value=f"`{auto_state}` (Auto-entered: **{manager.auto_answers_count}**)",
        inline=True,
    )
    embed.set_footer(
        text="Click Start to run on VPS • Stop to terminate immediately • y/n prompts auto-enter"
    )
    return embed


class CustomInputModal(discord.ui.Modal, title="Send Input to VPS Terminal"):
    user_input = discord.ui.TextInput(
        label="Input text (leave blank to send bare Enter)",
        placeholder="e.g. y, 1, or any text...",
        required=False,
        max_length=500,
    )

    def __init__(self, bot: "VPSControllerBot") -> None:
        super().__init__()
        self.bot = bot

    async def on_submit(self, interaction: discord.Interaction) -> None:
        if not await self.bot.ensure_authorized(interaction):
            return

        if not self.bot.manager.is_running:
            await interaction.response.send_message(
                "⚠️ Koi process abhi run nahi ho raha hai. Pehle **Start** dabayein.",
                ephemeral=True,
            )
            return

        value = self.user_input.value or ""
        ok = self.bot.manager.send_input(value, add_newline=True)
        if ok:
            await asyncio.sleep(0.3)
            if interaction.message:
                try:
                    await interaction.message.edit(
                        embed=build_panel_embed(self.bot.manager),
                        view=ControlPanelView(self.bot),
                    )
                except discord.HTTPException:
                    pass
            shown = f"`{value}` + Enter" if value else "`Enter`"
            await interaction.response.send_message(
                f"✅ Terminal me bhej diya gaya: {shown}", ephemeral=True
            )
        else:
            await interaction.response.send_message(
                "❌ Terminal me input bhejne me error aaya.", ephemeral=True
            )


class ControlPanelView(discord.ui.View):
    """
    Persistent Discord button panel for controlling the VPS command.
    Icons are embedded directly in `label` rather than `emoji` so Discord's REST API
    never rejects non-Twemoji symbols (e.g. U+23CE) with HTTP 400 Invalid emoji.
    """

    def __init__(self, bot: "VPSControllerBot") -> None:
        super().__init__(timeout=None)
        self.bot = bot

    @discord.ui.button(
        label="▶ Start",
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
                "ℹ️ Command pehle se VPS par chal raha hai! Rokne ke liye **Stop** ya dubara chalane ke liye **Restart** dabayein.",
                ephemeral=True,
            )
            return

        try:
            await self.bot.manager.start()
        except Exception as exc:
            await self.bot.refresh_interaction_panel(interaction)
            await interaction.followup.send(
                f"❌ Command start karne me error: `{exc}`", ephemeral=True
            )
            return

        await asyncio.sleep(0.25)
        msg = await self.bot.refresh_interaction_panel(interaction)
        if msg:
            self.bot.set_active_panel(msg)

    @discord.ui.button(
        label="⏹ Stop",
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
                "ℹ️ Abhi koi process nahi chal raha hai (already stopped).",
                ephemeral=True,
            )
            return

        await self.bot.manager.stop()
        await self.bot.refresh_interaction_panel(interaction)
        await self.bot.update_active_panel_once()

    @discord.ui.button(
        label="↻ Restart",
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

        if self.bot.manager.is_running:
            await self.bot.manager.stop()
            await asyncio.sleep(0.3)

        try:
            await self.bot.manager.start()
        except Exception as exc:
            await self.bot.refresh_interaction_panel(interaction)
            await interaction.followup.send(
                f"❌ Restart karne me error: `{exc}`", ephemeral=True
            )
            return

        await asyncio.sleep(0.25)
        msg = await self.bot.refresh_interaction_panel(interaction)
        if msg:
            self.bot.set_active_panel(msg)

    @discord.ui.button(
        label="⟳ Refresh",
        style=discord.ButtonStyle.secondary,
        custom_id="vps_panel:refresh",
        row=0,
    )
    async def refresh_button(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        if not await self.bot.ensure_authorized(interaction):
            return

        await interaction.response.edit_message(
            embed=build_panel_embed(self.bot.manager),
            view=ControlPanelView(self.bot),
        )
        if interaction.message and self.bot.manager.is_running:
            self.bot.set_active_panel(interaction.message)

    @discord.ui.button(
        label="✓ Send y",
        style=discord.ButtonStyle.secondary,
        custom_id="vps_panel:send_y",
        row=1,
    )
    async def send_y_button(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        if not await self.bot.ensure_authorized(interaction):
            return

        if not self.bot.manager.is_running:
            await interaction.response.send_message(
                "⚠️ Process abhi nahi chal raha hai.", ephemeral=True
            )
            return

        self.bot.manager.send_input("y", add_newline=True)
        await asyncio.sleep(0.25)
        await interaction.response.edit_message(
            embed=build_panel_embed(self.bot.manager),
            view=ControlPanelView(self.bot),
        )

    @discord.ui.button(
        label="↵ Send Enter",
        style=discord.ButtonStyle.secondary,
        custom_id="vps_panel:send_enter",
        row=1,
    )
    async def send_enter_button(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        if not await self.bot.ensure_authorized(interaction):
            return

        if not self.bot.manager.is_running:
            await interaction.response.send_message(
                "⚠️ Process abhi nahi chal raha hai.", ephemeral=True
            )
            return

        self.bot.manager.send_input("", add_newline=True)
        await asyncio.sleep(0.25)
        await interaction.response.edit_message(
            embed=build_panel_embed(self.bot.manager),
            view=ControlPanelView(self.bot),
        )

    @discord.ui.button(
        label="⌨ Custom Input",
        style=discord.ButtonStyle.secondary,
        custom_id="vps_panel:custom_input",
        row=1,
    )
    async def custom_input_button(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        if not await self.bot.ensure_authorized(interaction):
            return

        await interaction.response.send_modal(CustomInputModal(self.bot))

    @discord.ui.button(
        label="📄 Full Logs",
        style=discord.ButtonStyle.secondary,
        custom_id="vps_panel:full_logs",
        row=1,
    )
    async def full_logs_button(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        if not await self.bot.ensure_authorized(interaction):
            return

        log_content = self.bot.manager.buffer.get_full_log()
        buf = io.BytesIO(log_content.encode("utf-8", errors="replace"))
        file = discord.File(buf, filename="vps_terminal_log.txt")
        await interaction.response.send_message(
            "📄 Latest VPS terminal output:", file=file, ephemeral=True
        )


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
        self._cached_owner_ids: Set[int] = set()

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
        if interaction.response.is_done():
            await interaction.followup.send(
                "⛔ Aapko ye VPS bot control karne ki permission nahi hai.",
                ephemeral=True,
            )
        else:
            await interaction.response.send_message(
                "⛔ Aapko ye VPS bot control karne ki permission nahi hai.",
                ephemeral=True,
            )
        return False

    async def setup_hook(self) -> None:
        # Register persistent view so buttons keep working across bot restarts
        self.add_view(ControlPanelView(self))
        self._ui_updater_task = asyncio.create_task(self._live_panel_updater())

    async def on_ready(self) -> None:
        logger.info("Logged in as %s (ID: %s)", self.user, self.user.id if self.user else "?")

        # Pre-cache application owner(s) so interaction checks take 0ms
        try:
            app_info = await self.application_info()
            if app_info.owner:
                self._cached_owner_ids.add(app_info.owner.id)
            if app_info.team:
                for member in app_info.team.members:
                    self._cached_owner_ids.add(member.id)
        except Exception as exc:
            logger.debug("Could not pre-cache app owner info: %s", exc)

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
                        embed=build_panel_embed(self.manager),
                        view=ControlPanelView(self),
                    )
                    self.set_active_panel(msg)
                    logger.info("Auto-posted control panel to channel %s", self.auto_channel_id)
                except Exception as exc:
                    logger.warning("Could not post panel to CHANNEL_ID %s: %s", self.auto_channel_id, exc)

    async def on_message(self, message: discord.Message) -> None:
        if message.author.bot:
            return

        # If user simply mentions @Bot alone, open the Control Panel directly
        if self.user and message.content.strip() in (
            f"<@{self.user.id}>",
            f"<@!{self.user.id}>",
        ):
            if await self.is_user_authorized(message.author):
                msg = await message.channel.send(
                    embed=build_panel_embed(self.manager),
                    view=ControlPanelView(self),
                )
                self.set_active_panel(msg)
            return

        await self.process_commands(message)

    def set_active_panel(self, message: discord.Message) -> None:
        self.active_panel_message = message

    async def refresh_interaction_panel(
        self, interaction: discord.Interaction
    ) -> Optional[discord.Message]:
        embed = build_panel_embed(self.manager)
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
                embed=build_panel_embed(self.manager),
                view=ControlPanelView(self),
            )
        except discord.NotFound:
            self.active_panel_message = None
        except discord.HTTPException as exc:
            logger.debug("Panel auto-update HTTP exception: %s", exc)

    async def _live_panel_updater(self) -> None:
        """Continuously refreshes the active Discord panel embed while output streams."""
        last_version = -1
        last_uptime_push = 0.0

        try:
            while not self.is_closed():
                await asyncio.sleep(2.0)
                if self.active_panel_message is None:
                    continue

                now = time.time()
                version_changed = self.manager.version != last_version
                uptime_tick = self.manager.is_running and (now - last_uptime_push >= 6.0)

                if not version_changed and not uptime_tick:
                    continue

                last_version = self.manager.version
                last_uptime_push = now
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
    """Register both Slash (/panel, /start, /stop, /status) and Prefix (!panel, !start, !stop) commands."""

    @bot.hybrid_command(name="panel", description="Open the VPS Start/Stop Control Panel")
    async def panel_cmd(ctx: commands.Context) -> None:
        if ctx.interaction and not ctx.interaction.response.is_done():
            await ctx.defer()
        if not await bot.is_user_authorized(ctx.author):
            await ctx.send("⛔ Aapko ye VPS bot use karne ki permission nahi hai.", ephemeral=True)
            return
        msg = await ctx.send(
            embed=build_panel_embed(bot.manager),
            view=ControlPanelView(bot),
        )
        bot.set_active_panel(msg)

    @bot.hybrid_command(name="start", description="Start the NeuraSelf setup command on VPS")
    async def start_cmd(ctx: commands.Context) -> None:
        if ctx.interaction and not ctx.interaction.response.is_done():
            await ctx.defer()
        if not await bot.is_user_authorized(ctx.author):
            await ctx.send("⛔ Aapko ye VPS bot use karne ki permission nahi hai.", ephemeral=True)
            return
        if not bot.manager.is_running:
            await bot.manager.start()
            await asyncio.sleep(0.25)
        msg = await ctx.send(
            embed=build_panel_embed(bot.manager),
            view=ControlPanelView(bot),
        )
        bot.set_active_panel(msg)

    @bot.hybrid_command(name="stop", description="Immediately stop the running VPS command")
    async def stop_cmd(ctx: commands.Context) -> None:
        if ctx.interaction and not ctx.interaction.response.is_done():
            await ctx.defer()
        if not await bot.is_user_authorized(ctx.author):
            await ctx.send("⛔ Aapko ye VPS bot use karne ki permission nahi hai.", ephemeral=True)
            return
        was_running = await bot.manager.stop()
        await bot.update_active_panel_once()
        status_note = (
            "⏹ VPS process turant stop kar diya gaya!"
            if was_running
            else "ℹ️ Abhi koi process nahi chal raha tha."
        )
        msg = await ctx.send(
            content=status_note,
            embed=build_panel_embed(bot.manager),
            view=ControlPanelView(bot),
        )
        bot.set_active_panel(msg)

    @bot.hybrid_command(name="status", description="Show current VPS process status and terminal logs")
    async def status_cmd(ctx: commands.Context) -> None:
        if ctx.interaction and not ctx.interaction.response.is_done():
            await ctx.defer()
        if not await bot.is_user_authorized(ctx.author):
            await ctx.send("⛔ Aapko ye VPS bot use karne ki permission nahi hai.", ephemeral=True)
            return
        msg = await ctx.send(
            embed=build_panel_embed(bot.manager),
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
            await ctx.send(f"❌ Command error: `{error}`", ephemeral=True)
        except Exception:
            pass

    @bot.tree.error
    async def on_app_command_error(
        interaction: discord.Interaction, error: app_commands.AppCommandError
    ) -> None:
        logger.exception("Slash command error: %s", error)
        try:
            if interaction.response.is_done():
                await interaction.followup.send(f"❌ Error: `{error}`", ephemeral=True)
            else:
                await interaction.response.send_message(f"❌ Error: `{error}`", ephemeral=True)
        except Exception:
            pass


def create_bot_from_env(enable_message_content: bool = True) -> VPSControllerBot:
    target_cmd = os.getenv("TARGET_COMMAND", "").strip() or DEFAULT_TARGET_COMMAND
    auto_confirm = _parse_bool(os.getenv("AUTO_CONFIRM"), default=True)
    auto_yes_value = os.getenv("AUTO_YES_VALUE", "y")
    allowed_users = _parse_allowed_users(os.getenv("ALLOWED_USER_IDS", ""))
    prefix = os.getenv("COMMAND_PREFIX", "!").strip() or "!"

    raw_channel = os.getenv("CHANNEL_ID", "").strip()
    auto_channel_id = int(raw_channel) if raw_channel.isdigit() else None

    manager = VPSProcessManager(
        command=target_cmd,
        auto_confirm=auto_confirm,
        auto_yes_value=auto_yes_value,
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

    # First attempt with message_content=True so prefix commands (!panel) work everywhere.
    # If Message Content Intent is not enabled in Discord Developer Portal, gracefully fall back
    # to default intents so Slash commands (/panel, /start, /stop), @Mentions, and Buttons still work!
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
        logger.info("Bot shut down cleanly.")
