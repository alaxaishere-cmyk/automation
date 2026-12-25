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
"""


import aiohttp
import asyncio
from typing import Optional


class CaptchalyService:
    """Captchaly hCaptcha provider ($0.10 style keys).

    Hardened in blue-toolkit:
      * tolerant JSON parsing (token / solution / gRecaptchaResponse)
      * explicit handling for 402 (no funds), 429 (concurrency), 503 (unsolvable)
      * exponential backoff instead of fixed sleeps
      * 180s total budget so slow tasks do not kill the captcha window
    """

    BASE = "https://v1.captchaly.com"

    def __init__(self, bot, api_key, site_key):
        self.bot = bot
        self.api_key = api_key
        self.site_key = site_key
        # Filled in by solve_hcaptcha/get_balance so the caller can rotate keys:
        #   "insufficient" -> no funds (rotate), "invalid_key" -> 401 (drop),
        #   "no_token" / "http_<code>" -> transient (keep the key).
        self.last_error: Optional[str] = None
        self.last_status: Optional[int] = None
        self.email: str = ""
        # The page OwO serves the widget on; the root URL makes hCaptcha 503.
        self.page_url: str = "https://owobot.com/captcha"

    def _log(self, level, message):
        try:
            self.bot.log(level, message)
        except Exception:
            pass

    async def get_balance(self):
        if not self.api_key:
            return 0
        url = f"{self.BASE}/account?apikey={self.api_key}"
        try:
            async with aiohttp.ClientSession() as session:
                async with session.get(url, timeout=aiohttp.ClientTimeout(total=15)) as resp:
                    self.last_status = resp.status
                    if resp.status == 401:
                        self.last_error = "invalid_key"
                        self._log("WARN", "Captchaly balance HTTP 401 (invalid key)")
                        return 0
                    if resp.status != 200:
                        self._log("WARN", f"Captchaly balance HTTP {resp.status}")
                        return 0
                    data = await resp.json(content_type=None)
                    if isinstance(data, dict) and data.get("email"):
                        self.email = str(data["email"])
                    for field in ("balance", "credits", "amount"):
                        if field in data:
                            try:
                                return float(data[field])
                            except (TypeError, ValueError):
                                continue
                    return 0
        except Exception as exc:
            self._log("ERROR", f"Failed to get Captchaly balance: {exc}")
            return 0

    def _extract_token(self, payload):
        """Token nikaalo — instance method hona zaroori hai (``self.last_error``)."""
        if not isinstance(payload, dict):
            if self.last_error is None:
                self.last_error = "no_token"
            return None
        for field in ("token", "solution", "gRecaptchaResponse", "response", "captcha"):
            value = payload.get(field)
            if isinstance(value, str) and len(value) > 20:
                return value
            if isinstance(value, dict):
                for nested in ("token", "gRecaptchaResponse", "text"):
                    nested_value = value.get(nested)
                    if isinstance(nested_value, str) and len(nested_value) > 20:
                        return nested_value
        return None

    async def solve_hcaptcha(self, retries=3, page_url: Optional[str] = None):
        """Solve hCaptcha for ``page_url`` (must be the REAL page, not the root).

        hCaptcha validation is host+page sensitive: submitting
        ``https://owobot.com`` instead of ``https://owobot.com/captcha`` makes
        the provider return 503 "Failed to solve the captcha" (verified live).
        """
        self.last_error = None
        self.last_status = None
        if not self.api_key:
            self.last_error = "invalid_key"
            self._log("ERROR", "Captchaly API key missing.")
            return None

        from urllib.parse import quote

        target_page = page_url or self.page_url or "https://owobot.com/captcha"
        url = (
            f"{self.BASE}/hcaptcha?url={quote(target_page, safe='')}"
            f"&sitekey={self.site_key}&apikey={self.api_key}"
        )

        async with aiohttp.ClientSession() as session:
            for attempt in range(max(1, retries)):
                try:
                    self._log("SYS", f"Creating Captchaly task (Attempt {attempt + 1})...")
                    async with session.get(url, timeout=aiohttp.ClientTimeout(total=180)) as resp:
                        self.last_status = resp.status
                        if resp.status == 200:
                            try:
                                data = await resp.json(content_type=None)
                            except Exception:
                                data = {"token": (await resp.text()).strip()}
                            token = self._extract_token(data)
                            if token:
                                self._log("SUCCESS", "Captchaly solved hCaptcha successfully.")
                                return token
                            message = ""
                            if isinstance(data, dict):
                                message = str(data.get("error") or data.get("message") or data)[:160]
                            lowered = message.lower()
                            if any(
                                word in lowered
                                for word in ("insufficient", "no funds", "balance", "credit")
                            ):
                                self.last_error = "insufficient"
                            elif any(word in lowered for word in ("invalid", "unauthorized", "key")):
                                self.last_error = "invalid_key"
                            else:
                                self.last_error = "no_token"
                            self._log("ERROR", f"Captchaly response missing token: {message}")
                            await asyncio.sleep(2 * (attempt + 1))
                        elif resp.status == 429:
                            self._log("ERROR", "Captchaly: concurrency limit reached (429) - backing off.")
                            await asyncio.sleep(6 * (attempt + 1))
                        elif resp.status == 402:
                            self.last_error = "insufficient"
                            self._log("ERROR", "Captchaly: not enough funds (402) - add balance.")
                            break
                        elif resp.status == 401:
                            self.last_error = "invalid_key"
                            self._log("ERROR", "Captchaly: invalid API key (401).")
                            break
                        elif resp.status == 503:
                            self._log("ERROR", "Captchaly: CAPTCHA_UNSOLVABLE / timeout (503) - retrying.")
                            await asyncio.sleep(3 * (attempt + 1))
                        else:
                            try:
                                data = await resp.json(content_type=None)
                                self._log("ERROR", f"Captchaly error {resp.status}: {str(data)[:160]}")
                            except Exception:
                                self._log("ERROR", f"Captchaly error {resp.status}")
                            self.last_error = f"http_{resp.status}"
                            await asyncio.sleep(3 * (attempt + 1))
                except asyncio.TimeoutError:
                    self._log("ERROR", "Captchaly task timed out (180s limit).")
                except Exception as exc:
                    self._log("ERROR", f"Captchaly task exception: {exc}")
                    await asyncio.sleep(2)
            return None
