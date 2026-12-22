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



""" you can singup and on contacting support of yescaptcha you will get 
free 1500 credits for new singup and you can solve 50 captchas with that"""

# https://yescaptcha.com/i/hpJNaV


import aiohttp
import asyncio

class YesCaptchaService:
    """YesCaptcha hCaptcha solver (task-based API).

    hCaptcha token **page se bandha** hota hai: agar task me galat
    ``websiteURL`` (jaise ``https://owobot.com`` root) bheja jaye to token
    milta hai par OwO use reject kar deta hai ("Verification rejected").
    Isliye page URL hamesha asli challenge page ka bhejna chahiye.
    """

    DEFAULT_PAGE = "https://owobot.com/captcha"

    def __init__(self, bot, api_key, site_key):
        self.bot = bot
        self.api_key = api_key
        self.site_key = site_key
        self.page_url = self.DEFAULT_PAGE
        self.last_error = None

    async def get_balance(self):
        if not self.api_key: return 0
        url = "https://api.yescaptcha.com/getBalance"
        try:
            async with aiohttp.ClientSession() as session:
                async with session.post(url, json={"clientKey": self.api_key}, timeout=aiohttp.ClientTimeout(total=10)) as resp:
                    data = await resp.json()
                    return int(data.get("balance", 0)) if data.get("errorId") == 0 else 0
        except Exception as e:
            self.bot.log("ERROR", f"Failed to get YesCaptcha balance: {e}")
            return 0

    def _mark_error(self, description):
        """API error ko gate ke samajhne wale reason me badlo."""
        text = str(description or "").lower()
        if "insufficient" in text or "balance" in text or "not enough" in text:
            self.last_error = "insufficient"
        elif "key" in text:
            self.last_error = "invalid_key"
        else:
            self.last_error = text[:60] or "error"

    async def solve_hcaptcha(self, retries=2, page_url=None):
        """solves hcaptcha for ``page_url`` (asli page, root nahi) and returns token"""
        create_url = "https://api.yescaptcha.com/createTask"
        result_url = "https://api.yescaptcha.com/getTaskResult"
        target_page = str(page_url or self.page_url or self.DEFAULT_PAGE).strip()
        self.page_url = target_page
        self.last_error = None

        payload = {
            "clientKey": self.api_key,
            "task": {
                "type": "HCaptchaTaskProxyless",
                "websiteKey": self.site_key,
                "websiteURL": target_page,
            },
            "softID": 100629,
        }

        async with aiohttp.ClientSession() as session:
            for attempt in range(retries):
                try:
                    self.bot.log("SYS", f"Creating YesCaptcha task (Attempt {attempt+1})...")
                    async with session.post(create_url, json=payload, timeout=aiohttp.ClientTimeout(total=15)) as resp:
                        data = await resp.json()
                    
                    if data.get("errorId") != 0:
                        self._mark_error(data.get("errorDescription"))
                        self.bot.log("ERROR", f"YesCaptcha Error: {data.get('errorDescription')}")
                        continue

                    task_id = data.get("taskId")
                    for _ in range(45): 
                        await asyncio.sleep(2)
                        try:
                            async with session.post(result_url, json={"clientKey": self.api_key, "taskId": task_id}, timeout=aiohttp.ClientTimeout(total=10)) as res_resp:
                                res = await res_resp.json()
                            
                            if res.get("status") == "ready":
                                solution = res["solution"]["gRecaptchaResponse"]
                                if solution:
                                    self.bot.log("SUCCESS", "YesCaptcha solved hCaptcha successfully.")
                                    return solution
                            if res.get("errorId") != 0:
                                self._mark_error(res.get("errorDescription"))
                                self.bot.log("ERROR", f"YesCaptcha Error: {res.get('errorDescription')}")
                                break
                        except asyncio.TimeoutError:
                            continue 
                            
                except asyncio.TimeoutError:
                    self.bot.log("ERROR", "YesCaptcha createTask timed out.")
                except Exception as e:
                    self.bot.log("ERROR", f"Solver task failed: {e}")
            return None
