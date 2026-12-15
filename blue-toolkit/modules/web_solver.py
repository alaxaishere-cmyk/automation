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

Web (hCaptcha) captcha solver with:

  * automatic hCaptcha sitekey detection (no more stale hardcoded key)
  * fresh OAuth + cookie session for *every* attempt
  * retries with backoff and per error reason logging
  * automatic failover across every configured captcha service
    (captchaly -> yescaptcha -> nopecha -> anticaptcha)
  * manual solve queue kept as the final safety net
"""


import asyncio
import aiohttp
import time
import re
import webbrowser
import sys
import os
import subprocess
from typing import Optional
from urllib.parse import quote

from modules.services.yescaptcha import YesCaptchaService
from modules.services.nopecha import NopeCaptchaService
from modules.services.anticaptcha import AntiCaptchaService
from modules.captcha_keys import SOLVE_COST, load_pool, mask_key
from modules.owo_verify import OwOVerifier, acquire_solve_slot, jitter
from modules.services.captchaly import CaptchalyService

import core.state as state

CAPTCHA_PAGE = "https://owobot.com/captcha"
AUTH_CHECK_URL = "https://owobot.com/api/auth"
VERIFY_URL = "https://owobot.com/api/captcha/verify"
OAUTH_URL = (
    "https://discord.com/api/v9/oauth2/authorize?client_id=408785106942164992"
    "&response_type=code&redirect_uri=https://owobot.com/api/auth/discord/redirect"
    "&scope=identify guilds"
)
DEFAULT_SITEKEY = "a6a1d5ce-612d-472d-8e37-7601408fbc09"

BROWSER_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
}

SITEKEY_PATTERNS = (
    r'data-sitekey=["\']([0-9a-fA-F-]{30,40})["\']',
    r'sitekey["\']?\s*[:=]\s*["\']([0-9a-fA-F-]{30,40})["\']',
    r'hcaptcha\.render\([^)]*?["\']([0-9a-fA-F-]{30,40})["\']',
    r'["\']([0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12})["\']',
)


class WebSolver:
    _manual_lock = asyncio.Lock()
    _solve_queue = asyncio.Queue()
    _processor_task = None
    _verification_futures = {}

    def __init__(self, bot):
        self.bot = bot
        self.site_key = DEFAULT_SITEKEY
        self._sitekey_checked_at = 0.0
        self.auth_url = OAUTH_URL
        self.key_pool = None
        self.last_solve_error: Optional[str] = None
        self._reload_service()

    # ---------------------------------------------------------------- helpers
    def _log(self, level, message):
        try:
            self.bot.log(level, message)
        except Exception:
            pass

    def _reload_service(self):
        cfg = self.bot.config.get("security", {}).get("captcha_solver", {})
        self.api_key = cfg.get("api_key", "")
        self.active_service_name = (cfg.get("service") or "captchaly").lower()
        self.enabled = cfg.get("enabled", True)
        self.browser_cfg = cfg.get("browser_config", {})
        self.solver_cfg = cfg
        if self.key_pool is None:
            base_dir = getattr(self.bot, "base_dir", None)
            if base_dir:
                self.key_pool = load_pool(base_dir)
        self._build_service(self.active_service_name)

    def _build_service(self, name):
        cfg = self.solver_cfg if hasattr(self, "solver_cfg") else {}
        name = (name or "").lower()
        key = ""
        if name == "nopecha":
            key = cfg.get("nopecha_api_key", "")
            self.service = NopeCaptchaService(self.bot, key, self.site_key)
        elif name == "anticaptcha":
            key = cfg.get("anticaptcha_api_key", "")
            self.service = AntiCaptchaService(self.bot, key, self.site_key)
        elif name == "captchaly":
            key = cfg.get("captchaly_api_key", "")
            self.service = CaptchalyService(self.bot, key, self.site_key)
        else:
            name = "yescaptcha"
            key = cfg.get("yescaptcha_api_key", "")
            self.service = YesCaptchaService(self.bot, key, self.site_key)
        self.active_service_name = name
        self.active_key = key
        return self.service

    def _configured_services(self):
        """Configured services with a key, active one first."""
        cfg = self.solver_cfg if hasattr(self, "solver_cfg") else {}
        order = [self.active_service_name, "captchaly", "yescaptcha", "nopecha", "anticaptcha"]
        services, seen = [], set()
        for name in order:
            if name in seen:
                continue
            seen.add(name)
            key_field = f"{name}_api_key"
            if cfg.get(key_field) or (name == self.active_service_name and self.api_key):
                services.append(name)
        return services

    async def _detect_sitekey(self, session, force=False):
        """Read the live hCaptcha sitekey from the captcha page (cached 6h)."""
        now = time.time()
        if not force and self.site_key and (now - self._sitekey_checked_at) < 6 * 3600:
            return self.site_key
        try:
            async with session.get(CAPTCHA_PAGE, headers=BROWSER_HEADERS) as resp:
                if resp.status != 200:
                    self._log("WARN", f"Sitekey detection: captcha page returned {resp.status}")
                    self._sitekey_checked_at = now
                    return self.site_key
                html = await resp.text()
            for pattern in SITEKEY_PATTERNS:
                match = re.search(pattern, html)
                if match:
                    detected = match.group(1)
                    if detected != self.site_key:
                        self._log("SYS", f"hCaptcha sitekey updated -> {detected}")
                    self.site_key = detected
                    self._sitekey_checked_at = now
                    for name in ("service",):
                        svc = getattr(self, name, None)
                        if svc is not None:
                            svc.site_key = detected
                    return self.site_key
            self._log("WARN", "Sitekey detection: no sitekey found in page, using last known key.")
        except Exception as exc:
            self._log("WARN", f"Sitekey detection failed: {exc}")
        self._sitekey_checked_at = now
        return self.site_key

    async def get_balance(self):
        self._reload_service()
        if not getattr(self.service, "api_key", ""):
            return 0
        try:
            return await self.service.get_balance()
        except Exception as exc:
            self._log("WARN", f"Balance check failed: {exc}")
            return 0

    async def solve_hcaptcha(self, retries=3):
        self._reload_service()
        if not self.active_key and self.active_service_name != "nopecha":
            self._log("ERROR", f"{self.active_service_name.capitalize()} API key missing in settings.")
            return None
        try:
            return await self.service.solve_hcaptcha(retries)
        except Exception as exc:
            self._log("ERROR", f"{self.active_service_name.capitalize()} solve crashed: {exc}")
            return None

    # ------------------------------------------------------------- auto solve
    async def auto_verify(self, tries=3, page_url=None):
        """Solve and submit the hCaptcha. True only when OwO confirms it.

        ``page_url`` lets the Verify Guard hand over the exact link OwO sent
        (e.g. https://owobot.com/captcha/abc) instead of the generic page.
        """
        self._reload_service()

        # ── OwO's new flow: just click "I have verified that you're a human!" ──
        # (no captcha service, no money — runs before any key checks)
        click_first = bool(self.solver_cfg.get("owo_click_verify", True))
        if click_first:
            result = await self.click_verify()
            if result.get("ok"):
                try:
                    self.mark_verification_done(str(self.bot.user.id))
                except Exception:
                    pass
                self.last_solve_error = "ok"
                return True
            self.last_solve_error = result.get("reason") or "click_verify_failed"
            self._log(
                "WARN",
                f"Click-verify failed ({self.last_solve_error})"
                + (f" — {result.get('steps')[-3:]}" if result.get("steps") else ""),
            )
            if result.get("reason") == "no_active_challenge":
                self._log(
                    "SYS",
                    "Click-verify: OwO par koi active challenge nahi "
                    "(already solved/expired) — kuch karne ki zaroorat nahi.",
                )
                return False
            if result.get("reason") in ("no_challenge", "no_captcha_token"):
                # Nothing to solve server-side; asking a captcha service cannot help.
                return False

        services = self._configured_services()
        if not services:
            self._log(
                "ERROR",
                "No captcha service key configured (add one in dashboard → Security, e.g. Captchaly).",
            )
            return False

        for service_name in services:
            if service_name == "captchaly" and self.key_pool is not None:
                if await self._auto_verify_captchaly(max(1, tries), page_url):
                    return True
                continue

            self._build_service(service_name)
            balance_ok = True
            try:
                balance = await self.service.get_balance()
                if hasattr(self.service, "balance_is_empty") and balance <= 0:
                    balance_ok = False
                if service_name == "yescaptcha" and balance and balance < 30:
                    balance_ok = False
                if service_name in ("captchaly", "nopecha", "anticaptcha") and balance is not None and balance < 0.002:
                    balance_ok = False
            except Exception:
                pass

            if not balance_ok:
                self._log("WARN", f"{service_name.capitalize()} balance too low - trying next service.")
                continue

            self._log("SYS", f"Auto-solve using {service_name.capitalize()}...")
            for attempt in range(1, max(1, tries) + 1):
                ok = await self._attempt_solve(service_name, attempt)
                if ok:
                    return True
                if attempt < tries:
                    delay = 3 * attempt
                    self._log("SYS", f"{service_name.capitalize()} attempt {attempt} failed - retrying in {delay}s...")
                    await asyncio.sleep(delay)

            self._log("WARN", f"{service_name.capitalize()} could not solve - failing over.")
        return False

    async def _captchaly_token(self, sitekey: str, page_url: str = "") -> Optional[str]:
        """hCaptcha token for ``sitekey`` using the pooled Captchaly keys."""
        pool = self.key_pool
        if pool is not None:
            pool.sync_from_settings()
            try:
                await pool.refresh()
            except Exception:
                pass
            keys = [pool.current()] if pool.current() else []
            keys += [e for e in pool.usable() if e not in keys]
        else:
            keys = []

        def _fallback_keys():
            key = (self.solver_cfg or {}).get("captchaly_api_key", "")
            return [{"key": key, "balance": None}] if key else []

        for entry in (keys or _fallback_keys()):
            try:
                self._build_service("captchaly")
                self.service.api_key = entry["key"]
                self.service.site_key = sitekey
                token = await self.service.solve_hcaptcha(1, page_url=page_url or None)
            except Exception as exc:
                self._log("ERROR", f"Captchaly token error: {exc}")
                token = None
            if token:
                if pool is not None:
                    pool.spend(entry["key"])
                return token
            if getattr(self.service, "last_error", None) in ("insufficient", "invalid_key"):
                if pool is not None:
                    pool.mark_exhausted(entry["key"], self.service.last_error)
                self._log("WARN", f"Key {mask_key(entry['key'])} exhausted — next key.")
                continue
        return None

    async def click_verify(self, wait_for_slot: bool = True) -> dict:
        """Solve OwO's button-only human check (no captcha service needed).

        Uses a cross-process slot file so 8 accounts do not hit OwO at the same
        second, plus a small jitter to avoid a thundering herd.
        """
        cfg = self.solver_cfg if hasattr(self, "solver_cfg") else {}
        base_dir = getattr(self.bot, "base_dir", None)
        max_concurrent = int(cfg.get("max_concurrent_solves", 2) or 2)

        if wait_for_slot and base_dir:
            for _ in range(6):
                if acquire_solve_slot(base_dir, max_concurrent=max_concurrent):
                    break
                await asyncio.sleep(3)
                await asyncio.sleep(jitter(1.5))

        await asyncio.sleep(jitter(float(cfg.get("solve_jitter_sec", 4) or 0)))

        token = getattr(self.bot, "token", "") or ""
        cookie = str(cfg.get("owo_cookie") or "")
        try:
            user_id = str(self.bot.user.id)
        except Exception:
            user_id = ""
        verifier = self._verifier(token, cookie, user_id)
        provider = self._captchaly_token if bool(cfg.get("owo_captcha_fallback", True)) else None
        try:
            return await verifier.solve(
                token_provider=provider, click_first=bool(cfg.get("owo_click_first", True))
            )
        except Exception as exc:
            self._log("ERROR", f"Click-verify crashed: {exc}")
            return {"ok": False, "reason": "click_verify_exception"}

    # ------------------------------------------------------------------ verifier
    def _guard_cfg(self):
        """Shared verify-guard config (cooldown / cookie cache live there)."""
        try:
            from modules.verify_guard import VerifyGuardConfig

            return VerifyGuardConfig(getattr(self.bot, "base_dir", ".") or ".")
        except Exception:
            return None

    def _verifier(self, token: str, cookie: str = "", user_id: str = ""):
        cfg = self.solver_cfg if hasattr(self, "solver_cfg") else {}
        guard = self._guard_cfg()
        cooldown = int(cfg.get("oauth_cooldown_sec") or 0)
        cache = cfg.get("cookie_cache")
        if guard is not None:
            cooldown = cooldown or int(guard["oauth_cooldown_sec"] or 240)
            cache = guard["cookie_cache"] if cache is None else cache
        return OwOVerifier(
            token,
            cookie,
            logger=self._log,
            user_id=user_id,
            state_dir=getattr(self.bot, "base_dir", None),
            oauth_cooldown_sec=cooldown or 240,
            cookie_cache=True if cache is None else bool(cache),
        )

    async def warm_session(self) -> dict:
        """Pre-login (no solve) so the next challenge needs no OAuth."""
        token = getattr(self.bot, "token", "") or ""
        if not token:
            return {"ok": False, "reason": "no_account_token"}
        try:
            user_id = str(self.bot.user.id)
        except Exception:
            user_id = ""
        cfg = self.solver_cfg if hasattr(self, "solver_cfg") else {}
        cookie = str(cfg.get("owo_cookie") or "")
        try:
            return await self._verifier(token, cookie, user_id).ensure_session()
        except Exception as exc:
            self._log("ERROR", f"Session warmup crashed: {exc}")
            return {"ok": False, "reason": "warmup_exception"}

    async def _auto_verify_captchaly(self, tries: int, page_url=None) -> bool:
        """Solve with the pooled keys, switching instantly when a key is spent.

        A free key only holds ~$0.10, so "key out of credits" is the normal case,
        not an error: mark it, take the next one and keep going on the *same*
        challenge. Only when every key is empty do we report failure.
        """
        pool = self.key_pool
        pool.sync_from_settings()
        try:
            await pool.refresh()
        except Exception:
            pass

        seen = set()
        for _ in range(max(1, len(pool.entries) + 2)):
            entry = pool.current()
            if entry is None:
                self.last_solve_error = "keys_exhausted"
                self._log(
                    "ERROR",
                    "Captchaly: saari API keys khatam (balance 0) — panel → API Keys me nayi key add karo.",
                )
                return False
            key = entry["key"]
            if key in seen and len(seen) >= len(pool.usable()):
                self.last_solve_error = "keys_exhausted"
                return False
            seen.add(key)

            self._build_service("captchaly")
            self.service.api_key = key
            self.service.site_key = self.site_key
            self._log(
                "SYS",
                f"Auto-solve using Captchaly ({mask_key(key)}"
                + (f", ${entry['balance']:.4f}" if entry.get("balance") is not None else "")
                + ")...",
            )

            for attempt in range(1, tries + 1):
                ok = await self._attempt_solve("captchaly", attempt)
                if ok:
                    pool.spend(key)
                    pool.write_settings_key(key)
                    return True

                err = self.last_solve_error
                if err in ("insufficient", "invalid_key"):
                    pool.mark_exhausted(key, err)
                    left = len(pool.usable())
                    self._log(
                        "WARN",
                        f"Key {mask_key(key)} {'out of credits' if err == 'insufficient' else 'invalid'}"
                        f" — switching to next key instantly ({left} usable left).",
                    )
                    break  # next key, no sleep
                if attempt < tries:
                    delay = 3 * attempt
                    self._log(
                        "SYS",
                        f"Captchaly attempt {attempt} failed - retrying in {delay}s...",
                    )
                    await asyncio.sleep(delay)

        self.last_solve_error = "keys_exhausted" if pool.exhausted() else self.last_solve_error
        return False

    async def _attempt_solve(self, service_name, attempt):
        self.last_solve_error = None
        headers = {
            "Authorization": self.bot.token,
            "Content-Type": "application/json",
            "User-Agent": BROWSER_HEADERS["User-Agent"],
            "X-Discord-Locale": "en-US",
        }
        async with aiohttp.ClientSession(headers=headers) as session:
            try:
                # 1) OAuth2 authorize -> redirect url (this is what "logs in" the account)
                auth_payload = {
                    "authorize": True,
                    "permissions": "0",
                    "integration_type": 0,
                    "location_context": {"guild_id": "10000", "channel_id": "10000", "channel_type": 10000},
                }
                async with session.post(self.auth_url, json=auth_payload) as resp:
                    if resp.status == 429:
                        self._log("WARN", "OAuth rate limited (429).")
                        return False
                    if resp.status != 200:
                        self._log("ERROR", f"OAuth authorize failed (HTTP {resp.status}).")
                        return False
                    auth_data = await resp.json()
                    redirect_url = auth_data.get("location")
                if not redirect_url:
                    self._log("ERROR", "OAuth authorize returned no redirect url.")
                    return False

                # 2) follow the redirect to bind the owobot session cookie
                async with session.get(redirect_url) as r:
                    if r.status >= 400:
                        self._log("WARN", f"OAuth redirect returned HTTP {r.status} (continuing).")

                # 3) load the captcha page (also refreshes the sitekey)
                target_page = page_url or CAPTCHA_PAGE
                async with session.get(target_page, headers=BROWSER_HEADERS) as captcha_resp:
                    if captcha_resp.status != 200:
                        self._log("ERROR", f"Captcha page returned HTTP {captcha_resp.status}.")
                        return False
                    html = await captcha_resp.text()
                for pattern in SITEKEY_PATTERNS:
                    match = re.search(pattern, html)
                    if match:
                        self.site_key = match.group(1)
                        break
                self._sitekey_checked_at = time.time()

                # 4) verify the owobot session is authenticated
                async with session.get(AUTH_CHECK_URL) as auth_check:
                    if auth_check.status != 200:
                        body = ""
                        try:
                            body = (await auth_check.text())[:160]
                        except Exception:
                            pass
                        self._log("ERROR", f"OwO auth session check failed (HTTP {auth_check.status}) {body}")
                        return False

                # 5) ask the solver service for an hCaptcha token
                self.service.site_key = self.site_key
                token = await self.service.solve_hcaptcha(1)
                if not token:
                    self.last_solve_error = getattr(self.service, "last_error", None)
                    self._log("ERROR", f"{service_name.capitalize()} returned no token.")
                    return False

                # 6) submit it
                verify_headers = {
                    "Referer": target_page,
                    "Origin": "https://owobot.com",
                    "Accept": "application/json, text/plain, */*",
                    "Content-Type": "application/json",
                }
                async with session.post(
                    VERIFY_URL, json={"token": token}, headers=verify_headers
                ) as verify_resp:
                    text = ""
                    try:
                        text = await verify_resp.text()
                    except Exception:
                        pass
                    if verify_resp.status == 200:
                        lowered = text.lower()
                        if '"success":false' in lowered.replace(" ", "") and "captcha" not in lowered:
                            self._log("ERROR", f"Verification rejected: {text[:160]}")
                            return False
                        self._log("SUCCESS", "Captcha verified successfully.")
                        self.mark_verification_done(str(self.bot.user.id))
                        return True
                    self._log("ERROR", f"Verification failed (HTTP {verify_resp.status}): {text[:160]}")
                    return False

            except asyncio.TimeoutError:
                self._log("ERROR", "Auto-verification timed out.")
                return False
            except Exception as exc:
                self._log("ERROR", f"Auto-verification crashed: {exc}")
                return False

    # ---------------------------------------------------------- manual queue
    @classmethod
    def enqueue_manual_solve(cls, bot_id, captcha_url=None):
        cls._solve_queue.put_nowait((bot_id, captcha_url or CAPTCHA_PAGE))
        if cls._processor_task is None or cls._processor_task.done():
            cls._processor_task = asyncio.create_task(cls._manual_processor())

    @classmethod
    async def _manual_processor(cls):
        while True:
            try:
                bot_id, captcha_url = await cls._solve_queue.get()

                async with cls._manual_lock:
                    future = asyncio.get_event_loop().create_future()
                    cls._verification_futures[bot_id] = future

                    bot = cls._get_bot_by_user_id(bot_id)
                    if not bot:
                        cls._verification_futures.pop(bot_id, None)
                        cls._solve_queue.task_done()
                        continue

                    username = getattr(bot, "username", bot_id)
                    bot.log("SECURITY", f"[QUEUE] Manual solve started for {username} - {captcha_url}")

                    try:
                        from dashboard.app import register_captcha_challenge
                        register_captcha_challenge(bot_id, {"account_name": username, "captcha_url": captcha_url})
                    except Exception as exc:
                        bot.log("ERROR", f"[QUEUE] Failed to register captcha for dashboard: {exc}")

                    async def alert_loop():
                        start = time.time()
                        last_alert = 0
                        while not future.done():
                            elapsed = int(time.time() - start)
                            if elapsed > 0 and elapsed % 60 == 0 and elapsed != last_alert:
                                mins = elapsed // 60
                                secs = elapsed % 60
                                if mins == 0:
                                    bot.log("SECURITY", f"[QUEUE] {username}: {secs}s elapsed – captcha still pending")
                                elif mins < 10:
                                    bot.log("SECURITY", f"[QUEUE] {username}: {mins}m {secs}s elapsed – captcha still pending")
                                else:
                                    bot.log("SECURITY", f"[QUEUE] {username}: {mins}m {secs}s elapsed – OVER 10 MINUTES! Solve now to avoid strike!")
                                last_alert = elapsed
                            await asyncio.sleep(1)

                    alert_task = asyncio.create_task(alert_loop())

                    sec_cfg = bot.config.get("security", {})
                    if not getattr(bot, "is_mobile", False):
                        auto_open = sec_cfg.get("open_captcha_url_on_pc", False)
                    else:
                        auto_open = sec_cfg.get("open_captcha_url_on_mobile", False)

                    if auto_open:
                        bot.log("SYS", f"[QUEUE] Opening captcha for {username}...")
                        success = await cls.open_in_browser(captcha_url, bot=bot)
                        if not success:
                            bot.log("ERROR", f"[QUEUE] Failed to open browser for {username}")

                    await future

                    bot.log("SUCCESS", f"[QUEUE] {username}: Manual captcha VERIFIED!")

                    alert_task.cancel()
                    try:
                        await alert_task
                    except asyncio.CancelledError:
                        pass

                    cls._verification_futures.pop(bot_id, None)
                    cls._solve_queue.task_done()

            except Exception as exc:
                import traceback
                print(f"[QUEUE ERROR] Manual processor crashed: {exc}")
                traceback.print_exc()

    @classmethod
    def _get_bot_by_user_id(cls, user_id):
        try:
            for bot in getattr(state, "bot_instances", []):
                if hasattr(bot, "user") and bot.user and str(bot.user.id) == str(user_id):
                    return bot
            return None
        except Exception:
            return None

    @classmethod
    def mark_verification_done(cls, bot_id):
        future = cls._verification_futures.get(bot_id)
        if future and not future.done():
            future.set_result(True)

        try:
            from dashboard.app import clear_captcha_challenge
            clear_captcha_challenge(bot_id)
        except Exception as exc:
            bot = cls._get_bot_by_user_id(bot_id)
            if bot:
                bot.log("ERROR", f"Failed to clear captcha challenge: {exc}")

    @staticmethod
    async def open_in_browser(captcha_url=None, bot=None):
        if not bot:
            return False

        headers = {
            "Authorization": bot.token,
            "Content-Type": "application/json",
            "User-Agent": BROWSER_HEADERS["User-Agent"],
        }
        async with aiohttp.ClientSession(headers=headers) as session:
            try:
                auth_payload = {
                    "authorize": True,
                    "permissions": "0",
                    "integration_type": 0,
                    "location_context": {"guild_id": "10000", "channel_id": "10000", "channel_type": 10000},
                }

                full_auth_url = OAUTH_URL
                if captcha_url:
                    full_auth_url += f"&state={quote(captcha_url)}"

                async with session.post(full_auth_url, json=auth_payload) as resp:
                    if resp.status != 200:
                        bot.log("ERROR", f"Browser Solver: OAuth failed (Status {resp.status})")
                        if captcha_url:
                            bot.log("SYS", "OAuth failed. Opening raw captcha URL as fallback.")
                            _open_url(captcha_url, bot)
                        return False

                    auth_data = await resp.json()
                    redirect_url = auth_data.get("location")

                if redirect_url:
                    bot.log("SYS", f"Opening Auth Login for {bot.username}...")
                    _open_url(redirect_url, bot)
                    return True
                return False
            except Exception as exc:
                bot.log("ERROR", f"Browser solver start failed: {exc}")
                return False


def _open_url(url, bot):
    if getattr(bot, "is_mobile", False):
        try:
            subprocess.Popen(["termux-open", url], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            bot.log("SYS", "Opened URL using termux-open")
            return
        except FileNotFoundError:
            try:
                subprocess.Popen(
                    ["am", "start", "-a", "android.intent.action.VIEW", "-d", url],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
                bot.log("SYS", "Opened URL using am start")
                return
            except FileNotFoundError:
                bot.log("WARN", "Failed to open URL on mobile. Install termux-open or use dashboard.")
                return

    opened = False
    try:
        if webbrowser.open_new_tab(url):
            bot.log("SYS", "Opened URL using webbrowser module")
            opened = True
    except Exception:
        pass

    if not opened:
        try:
            if sys.platform == "win32":
                subprocess.Popen(["cmd", "/c", "start", "", url], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                bot.log("SYS", "Opened URL using Windows start command")
                opened = True
            elif sys.platform == "darwin":
                subprocess.Popen(["open", url], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                bot.log("SYS", "Opened URL using macOS open command")
                opened = True
            else:
                try:
                    subprocess.Popen(["xdg-open", url], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                    bot.log("SYS", "Opened URL using xdg-open")
                    opened = True
                except FileNotFoundError:
                    try:
                        subprocess.Popen(
                            ["sensible-browser", url], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
                        )
                        bot.log("SYS", "Opened URL using sensible-browser")
                        opened = True
                    except FileNotFoundError:
                        pass
        except Exception as exc:
            bot.log("WARN", f"Failed command line opener fallback: {exc}")

    if not opened:
        bot.log("WARN", "All browser opening methods failed. Please use dashboard to solve captcha manually.")


def setup_web_solver(bot):
    return WebSolver(bot)
