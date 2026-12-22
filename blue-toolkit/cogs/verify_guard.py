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
import json
import random
import time


from discord.ext import commands

from component_v2_neura import parse_v2_message

from modules.verify_guard import (
    PauseStore,
    SeenStore,
    StrikeStore,
    VerifyGuardConfig,
    collect_urls,
    emit_event,
    is_ban_notice,
    is_verified_notice,
    is_verify_prompt,
    parse_ban_seconds,
    parse_ban_victim,
    parse_strikes,
    parse_warning_counter,
    pick_verify_url,
    prompt_id,
)


# OwO's new flow fails in ways that retrying cannot fix (wrong page, no session,
# challenge not exposed to us). For these we alert early instead of burning the
# whole 9-minute window.
HARD_FAIL_REASONS = {
    "no_challenge",
    "hcaptcha_page",
    "auth_unauthorized",
    "auth_401",
    "auth_403",
    "verify_unauthorized",
    "no_account_token",
    "no_captcha_token",
    "not_cleared",
    "no_active_challenge",
    "verify_rejected",
    "click_verify_exception",
}

# Discord 429s on /oauth2/authorize: retrying fast makes the block deeper, so
# these pause the *whole fleet* for oauth_cooldown_sec instead of retry_sec.
OAUTH_BACKOFF_REASONS = {"oauth_429", "oauth_cooldown"}

# Marker: guard ab saare configured providers dekhta hai (sirf Captchaly nahi).
GUARD_ENGINE = "providers-1"

def v2_text(components) -> str:
    """Components V2 payload se poora readable text (content/label/placeholder)."""
    parts = []
    for comp in components or []:
        for attr in ("content", "label", "placeholder"):
            value = getattr(comp, attr, "")
            if isinstance(value, str) and value.strip():
                text = value.strip()
                if text not in parts:
                    parts.append(text)
    return "\n".join(parts)


def v2_urls(components) -> list:
    """Components V2 payload se saare http(s) URLs (buttons/links)."""
    urls = []
    for comp in components or []:
        url = getattr(comp, "url", None)
        if isinstance(url, str) and url.startswith("http") and url not in urls:
            urls.append(url)
    return urls




class VerifyGuard(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self._warmup_task = None
        self._task = None
        self._active_prompt = None
        self._solved = False
        self._attempts = 0
        self._warning = (None, None)
        self._keys_alerted_at = 0.0
        self._last_error_emit = 0.0
        self._hard_reason_hits = 0
        # pid -> ts: on_message aur raw listener dono same prompt bhejte hain,
        # isliye ek hi challenge par do baar solve shuru na ho.
        self._seen_prompts = {}

    # ------------------------------------------------------------- warmup loop
    async def cog_load(self):
        """Keep one fresh owobot session per account (OAuth only when needed)."""
        try:
            self.bot.log("SYS", f"[GUARD] verify guard ready ({GUARD_ENGINE})")
        except Exception:
            pass
        try:
            self._warmup_task = self.bot.loop.create_task(self._warmup_loop())
        except Exception:
            self._warmup_task = None

    async def cog_unload(self):
        if self._warmup_task is not None:
            self._warmup_task.cancel()
            self._warmup_task = None

    async def _warmup_loop(self):
        """Staggered pre-login: 9 accounts must never authorize together."""
        cfg = self._cfg()
        stagger = random.uniform(8.0, max(9.0, float(cfg["login_stagger_sec"] or 20)))
        await asyncio.sleep(stagger)
        while True:
            wait = 900
            try:
                cfg = self._cfg()
                wait = max(180, int(cfg["warmup_sec"] or 900))
                if cfg["enabled"] and cfg["auto_solve"] and bool(cfg["session_warmup"]):
                    paused = PauseStore(self.bot.base_dir).info(self._account())
                    if paused["paused"]:
                        # Paused account must not burn OAuth attempts either.
                        self.bot.log(
                            "WARN",
                            f"[GUARD] warmup skip — {self._account()} paused "
                            f"{int(paused['remaining'] // 60)} min "
                            f"({paused['reason']}).",
                        )
                        await asyncio.sleep(max(120, int(paused["remaining"]) or 120))
                        continue
                    solver = getattr(self.bot, "web_solver", None)
                    result = {}
                    if solver is not None and hasattr(solver, "warm_session"):
                        result = await solver.warm_session()
                    reason = str((result or {}).get("reason") or "")
                    if (result or {}).get("ok"):
                        if reason != "cached":
                            self.bot.log(
                                "SUCCESS",
                                "[GUARD] session warm — agla captcha bina OAuth solve hoga.",
                            )
                    elif reason and reason != "oauth_cooldown":
                        self.bot.log("WARN", f"[GUARD] session warmup: {reason}")
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                self.bot.log("ERROR", f"[GUARD] warmup loop error: {exc}")
                wait = 300
            await asyncio.sleep(wait)

    # ------------------------------------------------------------------ utils
    def _cfg(self):
        try:
            return VerifyGuardConfig(self.bot.base_dir)
        except Exception:
            return VerifyGuardConfig(".")

    def _record_strikes(self, count: int) -> None:
        """Persist OwO's strike counter and alert loudly at 2+."""
        account = self._account()
        try:
            store = StrikeStore(self.bot.base_dir)
            total = store.record(account, count)
        except Exception as exc:
            self.bot.log("ERROR", f"[GUARD] strike store failed: {exc}")
            return
        cfg = self._cfg()
        alert_at = int(cfg["strike_alert_at"] or 2)
        ban_at = int(cfg["strike_ban_at"] or 3)
        self._emit(
            "strikes",
            strikes=total,
            warning=count,
            alert_at=alert_at,
            ban_at=ban_at,
            url="",
        )
        if total >= alert_at:
            self.bot.log(
                "ERROR",
                f"[GUARD] OwO strikes {total}/{ban_at} for {account} — "
                "is account ka grind pause karo, warna ban!",
            )
        else:
            self.bot.log(
                "WARN", f"[GUARD] OwO strike counter {total}/{ban_at} for {account}."
            )

    def _account(self):
        return (
            getattr(self.bot, "username", None)
            or str(getattr(getattr(self.bot, "user", None), "id", "account"))
        )

    def _pool(self):
        try:
            return getattr(getattr(self.bot, "web_solver", None), "key_pool", None)
        except Exception:
            return None

    def _pool_summary(self):
        try:
            pool = self._pool()
            return pool.summary() if pool is not None else {}
        except Exception:
            return {}

    def _configured_providers(self):
        """Solver me jin providers ki key lagi hai (Captchaly/YesCaptcha/...)."""
        solver = getattr(self.bot, "web_solver", None)
        try:
            names = list(solver._configured_services() or []) if solver is not None else []
        except Exception:
            names = []
        return [str(name) for name in names if str(name or "").strip()]

    def _providers_available(self):
        """Kam se kam ek funded provider ho to solve chalta rahe.

        Purana bug: sirf Captchaly pool dekha jata tha, isliye pool khaali hote
        hi guard ``keys_exhausted`` bol kar ruk jata tha — YesCaptcha key
        hote hue bhi usse call hi nahi hota tha.
        """
        providers = self._configured_providers()
        pool = self._pool()
        pool_dry = False
        if pool is not None:
            try:
                pool_dry = bool(pool.exhausted())
            except Exception:
                pool_dry = False
        others = [name for name in providers if name != "captchaly"]
        if pool_dry and others:
            self.bot.log(
                "WARN",
                "[GUARD] Captchaly pool khaali — "
                f"{', '.join(others)} se solve try hoga (guard rukega nahi).",
            )
            return True
        if pool_dry and not others:
            return False
        return True

    def _emit_keys_exhausted(self, count=1):
        """Alert (max once / 10 min) jab *saare* providers khatam hon."""
        now = time.time()
        if now - self._keys_alerted_at < 600:
            return
        self._keys_alerted_at = now
        summary = self._pool_summary()
        providers = self._configured_providers()
        self._emit(
            "keys_exhausted",
            prompt=self._active_prompt,
            count=count,
            total_keys=summary.get("total_keys", 0),
            usable_keys=summary.get("usable_keys", 0),
            providers=providers,
        )
        self.bot.log(
            "ERROR",
            "[GUARD] Saare captcha providers khatam "
            f"(providers: {', '.join(providers) or 'koi nahi'}) — "
            "panel me nayi key add karo.",
        )

    def _emit_error(self, reason, attempt=0):
        """Durable, per-account failure reason (never deduped away by the logger)."""
        now = time.time()
        if now - self._last_error_emit < 120:
            return
        self._last_error_emit = now
        self._emit(
            "error",
            reason=reason or "unknown",
            attempt=attempt,
            url="https://owobot.com/captcha",
            prompt=self._active_prompt,
            warning=self._warning[0],
            warning_max=self._warning[1],
        )

    def _pause(self, account, seconds, reason):
        """Stop this account's grind commands (captcha solving keeps working)."""
        account = str(account or self._account() or "account")
        try:
            store = PauseStore(self.bot.base_dir)
            info = store.info(account)
            if info["paused"] and info["reason"] == str(reason):
                return
            store.pause(account, seconds, reason)
            self._emit(
                "paused",
                account=account,
                reason=str(reason),
                seconds=int(seconds),
                minutes=int(max(1, float(seconds) // 60)),
            )
            self.bot.log(
                "WARN",
                f"[GUARD] {account} paused {int(float(seconds) // 60)} min "
                f"({reason}) — grind commands band, captcha solve chalu.",
            )
        except Exception as exc:
            self.bot.log("ERROR", f"[GUARD] pause failed: {exc}")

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

            strikes = parse_strikes(text)
            if strikes is not None:
                self._record_strikes(strikes)
                return

            if is_ban_notice(text):
                cfg = self._cfg()
                own = str(self._account() or "")
                victim = parse_ban_victim(text)
                mine = bool(victim) and bool(own) and victim.lower() == own.lower()
                if victim and not mine:
                    # Another account was banned — OwO posts one notice and every
                    # client sees it. Never DM the owner 9 times for 1 ban.
                    self.bot.log(
                        "SYS",
                        f"[GUARD] Ban notice for '{victim}' (not {own}) — duplicate "
                        "suppressed.",
                    )
                    return
                mid = str(getattr(message, "id", "") or "")
                dedupe = bool(cfg["ban_dedupe"])
                if dedupe and mid:
                    try:
                        store = SeenStore(self.bot.base_dir)
                        fresh = store.mark(
                            f"ban:{mid}", ttl=float(cfg["ban_dedupe_sec"] or 86400)
                        )
                    except Exception:
                        fresh = True
                    if not fresh:
                        return
                if cfg["ban_alerts"]:
                    self._emit("ban", text=text[:200], url="", victim=victim)
                ban_secs = parse_ban_seconds(text)
                pause_secs = (
                    ban_secs + 300 if ban_secs else int(cfg["warning_pause_sec"] or 21600)
                )
                self._pause(victim or own, pause_secs, "ban_notice")
                self.bot.log(
                    "ERROR",
                    f"[GUARD] OwO ban notice for '{victim or own}' — "
                    "account paused, grind band.",
                )
                return

            if is_verified_notice(text):
                if self._active_prompt:
                    self._solved = True
                    self._emit("solved", prompt=self._active_prompt, attempt=self._attempts, url="")
                    self.bot.log("SUCCESS", "[GUARD] Verified confirmed by OwO.")
                return

            urls = collect_urls(message)
            created = getattr(message, "created_at", None)
            created_stamp = created.timestamp() if created is not None else 0.0
            await self._handle_prompt(
                text,
                urls,
                getattr(getattr(message, "channel", None), "name", "dm"),
                created_stamp,
            )
        except Exception as exc:
            try:
                self.bot.log("ERROR", f"[GUARD] listener error: {exc}")
            except Exception:
                pass

    # --------------------------------------------------- raw gateway (V2 fix)
    @commands.Cog.listener()
    async def on_socket_raw_receive(self, msg):
        """Components V2 prompts ko raw payload se pakdo.

        OwO naye prompts ``container``/``text_display`` (type 17/10) me bhejta
        hai — us par ``message.content`` aur ``message.components`` dono khaali
        aate hain, isliye ``on_message`` challenge miss kar deta tha. Yahan
        poora gateway JSON milta hai, to text/URLs khud nikaal lete hain.
        """
        try:
            if isinstance(msg, (bytes, bytearray)):
                return
            raw = json.loads(msg)
        except Exception:
            return
        if not isinstance(raw, dict) or raw.get("t") not in ("MESSAGE_CREATE", "MESSAGE_UPDATE"):
            return
        data = raw.get("d")
        if not isinstance(data, dict):
            return
        try:
            monitor_id = str(
                self.bot.config.get("core", {}).get("monitor_bot_id", "408785106942164992")
            )
            author_id = str((data.get("author") or {}).get("id") or "")
            if author_id != monitor_id:
                return
            components = parse_v2_message(data) or []
            extra_text = v2_text(components)
            content = str(data.get("content") or "")
            text = f"{content}\n{extra_text}".strip() if extra_text else content
            urls = v2_urls(components)
            if not text and not urls:
                return
            label = str((data.get("channel_id") or "dm"))[:40]
            created_stamp = 0.0
            try:
                created_stamp = (int(str(data.get("id") or "0")) >> 22) + 1420070400.0
            except (TypeError, ValueError):
                created_stamp = 0.0
            await self._handle_prompt(text, urls, label, created_stamp)
        except Exception as exc:
            try:
                self.bot.log("ERROR", f"[GUARD] raw listener error: {exc}")
            except Exception:
                pass

    async def _handle_prompt(
        self, text: str, urls, channel_name: str = "dm", stamp: float = 0.0
    ):
        """Ek verify-prompt candidate ko poora handle karo (message/raw dono se)."""
        try:
            if not is_verify_prompt(text, has_url=bool(urls)):
                return

            cfg = self._cfg()
            url = pick_verify_url(urls)
            counter = parse_warning_counter(text)
            warning = counter[0] if counter else None
            warning_max = counter[1] if counter else None
            pid = prompt_id(self._account(), url, float(stamp or time.time()))

            now = time.time()
            for old_pid, seen_at in list(self._seen_prompts.items()):
                if now - seen_at > 900:
                    self._seen_prompts.pop(old_pid, None)
            if self._active_prompt == pid or pid in self._seen_prompts:
                return  # same challenge already handled / being solved
            self._seen_prompts[pid] = now

            self._active_prompt = pid
            self._solved = False
            self._attempts = 0
            self._warning = (warning, warning_max)

            # 5/5 = OwO's last warning. Stop *sending commands* for this account
            # (one more missed captcha is a ban) while still solving the open
            # challenge — solving is what lowers the counter.
            if (
                bool(cfg["pause_on_warning_max"])
                and warning
                and warning_max
                and warning >= warning_max
            ):
                self._pause(
                    self._account(),
                    int(cfg["warning_pause_sec"] or 21600),
                    f"warning_{warning}of{warning_max}",
                )

            self._emit(
                "detected",
                prompt=pid,
                url=url,
                channel=str(channel_name),
                auto=bool(cfg["auto_solve"]),
                enabled=bool(cfg["enabled"]),
                warning=warning,
                warning_max=warning_max,
                providers=self._configured_providers(),
                guard=GUARD_ENGINE,
            )
            self.bot.log(
                "SECURITY",
                f"[GUARD] Real-human check detected — auto-solve "
                f"{'ON' if cfg['enabled'] and cfg['auto_solve'] else 'OFF'} ({url[:70]})",
            )

            if not (cfg["enabled"] and cfg["auto_solve"]):
                # A detected challenge must never be dropped just because the
                # flag was left off: alert the operator and self-heal.
                self._emit(
                    "guard_off",
                    prompt=pid,
                    url=url,
                    enabled=bool(cfg["enabled"]),
                    auto=bool(cfg["auto_solve"]),
                )
                self.bot.log(
                    "ERROR",
                    "[GUARD] Challenge detected but guard was OFF "
                    f"(enabled={bool(cfg['enabled'])}, auto={bool(cfg['auto_solve'])}).",
                )
                if not bool(cfg["selfheal"]):
                    return
                try:
                    cfg.set("enabled", True)
                    cfg.set("auto_solve", True)
                    self.bot.log("SUCCESS", "[GUARD] self-heal: enabled=true (continuing).")
                except Exception as exc:
                    self.bot.log("ERROR", f"[GUARD] self-heal failed: {exc}")
                    return

            # A brand-new challenge must never be ignored because an older
            # solve loop is still sleeping — cancel it and start fresh.
            if self._task is not None and not self._task.done():
                self._task.cancel()
                self.bot.log("SYS", "[GUARD] New challenge — restarting the solve loop.")
            self._task = asyncio.create_task(self._run(pid, url))
        except Exception as exc:
            try:
                self.bot.log("ERROR", f"[GUARD] listener error: {exc}")
            except Exception:
                pass

    # ----------------------------------------------------------------- solver
    async def _run(self, pid, url):
        """Retry until verified or until the OwO window is nearly over.

        Time-boxed (``deadline_sec``, default 9 min) instead of a fixed attempt
        count: one hCaptcha round can take several minutes, and a count-based
        loop could silently overshoot OwO's 10 minute window.
        """
        cfg = self._cfg()
        retry = max(1, int(cfg["retry_sec"]))
        # clamp: at least 5s (tests/manual) and never past OwO's 10 min window
        deadline_sec = max(2, min(570, int(cfg["deadline_sec"])))
        max_attempts = max(1, int(cfg["max_attempts"]))
        escalate_after = deadline_sec * 0.45  # ping before the window closes

        self._hard_reason_hits = 0
        if not self._providers_available():
            self._emit_keys_exhausted(0)
            self._active_prompt = None
            return

        started = time.monotonic()
        attempt = 0
        escalated = False
        try:
            while True:
                if self._solved or self._active_prompt != pid:
                    return
                elapsed = time.monotonic() - started
                remaining = deadline_sec - elapsed
                if remaining <= 0 or attempt >= max_attempts:
                    break

                attempt += 1
                self._attempts = attempt

                ok = False
                try:
                    # tries=1 keeps the 25s cadence under our control.
                    ok = await self.bot.web_solver.auto_verify(1, page_url=url)
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    self.bot.log(
                        "ERROR", f"[GUARD] auto_verify crashed (attempt {attempt}): {exc}"
                    )

                if not ok:
                    err = getattr(
                        getattr(self.bot, "web_solver", None), "last_solve_error", None
                    )
                    if err == "no_active_challenge":
                        # OwO says there is nothing pending (already solved/expired).
                        self.bot.log(
                            "SUCCESS",
                            "[GUARD] Koi active challenge nahi mila — challenge already "
                            "solved/expired. Guard ruk raha hai (koi DM nahi).",
                        )
                        self._active_prompt = None
                        return
                    if err:
                        self._emit_error(err, attempt)
                    if err in OAUTH_BACKOFF_REASONS:
                        pause = int(cfg["oauth_cooldown_sec"] or 240)
                        left = max(30.0, deadline_sec - (time.monotonic() - started))
                        pause = int(max(30, min(pause, left)))
                        self.bot.log(
                            "WARN",
                            f"[GUARD] Discord OAuth rate-limited ({err}) — {pause}s tak "
                            "koi OAuth nahi (retry storm band). Link manually solve karo.",
                        )
                        # _emit_error() already DM'd the link + hint; no double DM.
                        await asyncio.sleep(pause)
                        continue
                    if err in HARD_FAIL_REASONS:
                        self._hard_reason_hits += 1
                        if self._hard_reason_hits >= 2:
                            self._emit(
                                "failed",
                                prompt=pid,
                                url=url,
                                attempts=attempt,
                                reason=err,
                                warning=self._warning[0],
                                warning_max=self._warning[1],
                            )
                            self.bot.log(
                                "ERROR",
                                f"[GUARD] Auto-solve is not possible for this challenge ({err}) "
                                "— manual click needed.",
                            )
                            self._active_prompt = None
                            return
                    if err == "keys_exhausted":
                        # No funded key left: retrying cannot help, tell the operator.
                        self._emit_keys_exhausted(attempt)
                        self._active_prompt = None
                        return

                if ok or self._solved:
                    self._solved = True
                    self._emit("solved", prompt=pid, attempt=attempt, url=url)
                    self.bot.log(
                        "SUCCESS", f"[GUARD] Verified automatically (attempt {attempt})."
                    )
                    self._active_prompt = None
                    return

                elapsed = time.monotonic() - started
                minutes_left = max(1, int((deadline_sec - elapsed) // 60))
                self.bot.log(
                    "WARN",
                    f"[GUARD] attempt {attempt} failed ({int(elapsed)}s elapsed, "
                    f"~{minutes_left} min left) — retrying in {retry}s.",
                )

                if not escalated and elapsed >= escalate_after:
                    escalated = True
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
                        f"[GUARD] Still unsolved after {int(elapsed)}s — operator pinged "
                        f"(~{minutes_left} min left).",
                    )

                wait = min(retry, max(1.0, deadline_sec - (time.monotonic() - started)))
                await asyncio.sleep(wait)
        except asyncio.CancelledError:
            self.bot.log("SYS", "[GUARD] Solve loop cancelled (newer challenge arrived).")
            raise

        if not self._solved:
            self._emit(
                "failed",
                prompt=pid,
                url=url,
                attempts=attempt,
                warning=self._warning[0],
                warning_max=self._warning[1],
            )
            self.bot.log(
                "ERROR",
                "[GUARD] Could not verify automatically in time — manual help needed "
                "before the 10 minute window closes.",
            )
            self._active_prompt = None


async def setup(bot):
    await bot.add_cog(VerifyGuard(bot))
