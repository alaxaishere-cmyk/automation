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

Verify Guard
------------
OwO ka "are you a real human?" challenge (link + hCaptcha) 10 minute me solve
na ho to account ban ho jata hai. Ye cog:

* kisi bhi account ke DM/channel me challenge ko pakadta hai
  (zero-width characters ke saath bhi),
* hCaptcha ko Captchaly se solve karke OwO ko submit karta hai,
* har 25 second retry karta hai — **solve hone tak / time khatam hone tak**,
* aur har stage par `data/verify_events.jsonl` me event likhta hai, jise
  Nexcord controller DM me badal deta hai (operator ko ping),
* grind ko kabhi stop/pause nahi karta.
"""

import asyncio
import time


from discord.ext import commands

from modules.verify_guard import (
    VerifyGuardConfig,
    collect_urls,
    emit_event,
    is_ban_notice,
    is_verified_notice,
    is_verify_prompt,
    parse_warning_counter,
    pick_verify_url,
    prompt_id,
)


class VerifyGuard(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self._task = None
        self._active_prompt = None
        self._solved = False
        self._attempts = 0
        self._warning = (None, None)

    # ------------------------------------------------------------------ utils
    def _cfg(self):
        try:
            return VerifyGuardConfig(self.bot.base_dir)
        except Exception:
            return VerifyGuardConfig(".")

    def _account(self):
        return (
            getattr(self.bot, "username", None)
            or str(getattr(getattr(self.bot, "user", None), "id", "account"))
        )

    def _emit(self, event, **fields):
        payload = {"event": event, "account": self._account()}
        payload.update(fields)
        try:
            emit_event(self.bot.base_dir, payload)
        except Exception:
            pass

    # --------------------------------------------------------------- listener
    @commands.Cog.listener()
    async def on_message(self, message):
        try:
            monitor_id = str(
                self.bot.config.get("core", {}).get(
                    "monitor_bot_id", "408785106942164992"
                )
            )
            if str(getattr(message.author, "id", "")) != monitor_id:
                return

            text = getattr(message, "content", "") or ""

            if is_ban_notice(text):
                cfg = self._cfg()
                if cfg["ban_alerts"]:
                    self._emit("ban", text=text[:200], url="")
                    self.bot.log(
                        "ERROR", "[GUARD] OwO ban notice detected — grind pause recommended."
                    )
                return

            if is_verified_notice(text):
                if self._active_prompt:
                    self._solved = True
                    self._emit("solved", prompt=self._active_prompt, attempt=self._attempts, url="")
                    self.bot.log("SUCCESS", "[GUARD] Verified confirmed by OwO.")
                return

            urls = collect_urls(message)
            if not is_verify_prompt(text, has_url=bool(urls)):
                return

            cfg = self._cfg()
            url = pick_verify_url(urls)
            counter = parse_warning_counter(text)
            warning = counter[0] if counter else None
            warning_max = counter[1] if counter else None
            created = getattr(message, "created_at", None)
            stamp = created.timestamp() if created is not None else time.time()
            pid = prompt_id(self._account(), url, stamp)

            if self._active_prompt == pid:
                return  # same challenge already being solved

            self._active_prompt = pid
            self._solved = False
            self._attempts = 0
            self._warning = (warning, warning_max)
            channel_name = getattr(message.channel, "name", "dm")
            self._emit(
                "detected",
                prompt=pid,
                url=url,
                channel=str(channel_name),
                auto=bool(cfg["auto_solve"]),
                enabled=bool(cfg["enabled"]),
                warning=warning,
                warning_max=warning_max,
            )
            self.bot.log(
                "SECURITY",
                f"[GUARD] Real-human check detected — auto-solve "
                f"{'ON' if cfg['enabled'] and cfg['auto_solve'] else 'OFF'} ({url[:70]})",
            )

            if not (cfg["enabled"] and cfg["auto_solve"]):
                return

            if self._task is None or self._task.done():
                self._task = asyncio.create_task(self._run(pid, url))
        except Exception as exc:
            try:
                self.bot.log("ERROR", f"[GUARD] listener error: {exc}")
            except Exception:
                pass

    # ----------------------------------------------------------------- solver
    async def _run(self, pid, url):
        cfg = self._cfg()
        retry = max(1, int(cfg["retry_sec"]))
        max_attempts = max(1, int(cfg["max_attempts"]))
        notify_after = max(1, int(cfg["notify_after_attempt"]))

        for attempt in range(1, max_attempts + 1):
            if self._solved or self._active_prompt != pid:
                return
            self._attempts = attempt

            ok = False
            try:
                ok = await self.bot.web_solver.auto_verify(2, page_url=url)
            except Exception as exc:
                self.bot.log("ERROR", f"[GUARD] auto_verify crashed (attempt {attempt}): {exc}")

            if ok or self._solved:
                self._solved = True
                self._emit("solved", prompt=pid, attempt=attempt, url=url)
                self.bot.log(
                    "SUCCESS", f"[GUARD] Verified automatically (attempt {attempt})."
                )
                return

            self.bot.log(
                "WARN",
                f"[GUARD] attempt {attempt}/{max_attempts} failed — retrying in {retry}s.",
            )

            if attempt == notify_after:
                minutes_left = int(((max_attempts - attempt) * retry) / 60)
                self._emit(
                    "escalate",
                    prompt=pid,
                    url=url,
                    attempt=attempt,
                    minutes_left=minutes_left,
                    warning=self._warning[0],
                    warning_max=self._warning[1],
                )
                self.bot.log(
                    "WARN",
                    f"[GUARD] Still unsolved after {attempt} attempts — operator pinged "
                    f"(~{minutes_left} min left).",
                )

            await asyncio.sleep(retry)

        if not self._solved:
            self._emit(
                "failed",
                prompt=pid,
                url=url,
                attempts=max_attempts,
                warning=self._warning[0],
                warning_max=self._warning[1],
            )
            self.bot.log(
                "ERROR",
                "[GUARD] Could not verify automatically — manual help needed before the "
                "10 minute window closes.",
            )


async def setup(bot):
    await bot.add_cog(VerifyGuard(bot))
