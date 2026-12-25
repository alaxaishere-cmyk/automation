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


"""OwO "I have verified that you're a human!" click-verify.

OwO ne hCaptcha hata diya (Dec 2026): ab challenge page par bas ek button aur
ek challenge id hoti hai, e.g.::

    I've been looking for you vivek001321#0!
    Please click the button below to verify that you're a human.
    [ I have verified that you're a human! ]
    2d50ddd7-62e5-43c2-9c01-64ee116949aa

So the solve is: logged-in session -> challenge id -> verify API call. No
captcha service, no money, ~1-2 seconds.

This module is deliberately dependency-light (aiohttp only) so the controller
can use it for `/verifyguard diag` too.
"""

from __future__ import annotations

import asyncio
import base64
import json
import os
import random
import re
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import aiohttp

OWO_BASE = "https://owobot.com"
CAPTCHA_PAGE = f"{OWO_BASE}/captcha"
AUTH_CHECK_URL = f"{OWO_BASE}/api/auth"
AUTH_REDIRECT = f"{OWO_BASE}/api/auth/discord/redirect"
OWO_CLIENT_ID = "408785106942164992"
OAUTH_URLS = (
    "https://discord.com/api/v9/oauth2/authorize?client_id="
    f"{OWO_CLIENT_ID}&response_type=code&redirect_uri={AUTH_REDIRECT}"
    "&scope=identify guilds",
    "https://discord.com/api/v10/oauth2/authorize?client_id="
    f"{OWO_CLIENT_ID}&response_type=code&redirect_uri={AUTH_REDIRECT}"
    "&scope=identify guilds",
)

# Confirmed from OwO's live bundle (Dec 2026):
#   verifyCaptcha: axios.post("https://owobot.com/api/captcha/verify", {token}, {withCredentials:true})
#   get-user     : https://owobot.com/api/util/get-user/<discord_id>
VERIFY_URL = f"{OWO_BASE}/api/captcha/verify"
USER_URL = f"{OWO_BASE}/api/util/get-user/"
DEFAULT_SITEKEY = "a6a1d5ce-612d-472d-8e37-7601408fbc09"

# Candidate endpoints for the "I have verified that you're a human!" button.
# We probe them in order with a few payload shapes until one accepts the id.
VERIFY_ENDPOINTS = (
    "/api/captcha/verify",
    "/api/captcha/submit",
    "/api/verify",
    "/api/human/verify",
)
CHALLENGE_ENDPOINTS = ("/api/captcha", "/api/captcha/challenge", "/api/verify")
PAYLOAD_KEYS = ("token", "captcha", "challenge", "id", "answer")

# ── shared OAuth state (Discord rate-limits /oauth2/authorize per IP) ────────
# One 429 used to trigger a retry storm from all 9 accounts (25s x 9), which
# made the block deeper. These three helpers keep the whole fleet polite:
#   * a cookie cache so OAuth is needed only ONCE per account
#   * a cross-process login lock so only one account authorizes at a time
#   * a shared cooldown file so a single 429 silences every account
OAUTH_COOLDOWN_FILE = "owo_oauth_cooldown.json"
OAUTH_LOCK_FILE = "owo_oauth.lock"
COOKIE_CACHE_FILE = "owo_cookies.json"
# Operator decision from the panel (Accept/Reject on the expiry DM).
#   auto  → cookie first, OAuth only when the cookie is missing/stale
#   oauth → ignore the cached cookie, take the old OAuth route
#   stop  → leave this account alone (grind paused by the operator)
COOKIE_POLICY_FILE = "owo_cookie_policy.json"
COOKIE_POLICY_MAX_AGE_SEC = 12 * 3600
OAUTH_COOLDOWN_SEC = 240
OAUTH_COOLDOWN_MAX = 1800
def _env_cookie_max_age() -> int:
    """``OWO_COOKIE_MAX_AGE_H`` (default 24h) — panel ke ``owo_cookies.py`` jaisa."""
    raw = str(os.getenv("OWO_COOKIE_MAX_AGE_H", "") or "").strip()
    try:
        hours = float(raw) if raw else 24.0
    except ValueError:
        hours = 24.0
    hours = max(1.0, min(24.0 * 30, hours))
    return int(hours * 3600)


COOKIE_MAX_AGE_SEC = _env_cookie_max_age()

UUID_RE = re.compile(
    r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}"
)
HCAPTCHA_HINT = ("hcaptcha", "h-captcha", "data-sitekey")
SITEKEY_RE = re.compile(r"data-sitekey=[\"']([0-9a-fA-F-]{30,40})[\"']")

BROWSER_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
    "Origin": OWO_BASE,
    "Referer": f"{OWO_BASE}/",
}


# ─────────────────────────────────────────────────────────────── cross-process
def acquire_solve_slot(base_dir: Any, max_concurrent: int = 2, ttl: float = 90.0) -> bool:
    """Soft lock so 8 accounts don't hammer OwO at the same second.

    Best-effort: a shared file lists recent solve starts; if it is already full
    the caller waits and retries instead of firing another request.
    """
    try:
        path = Path(base_dir) / "data" / "owo_solve_slots.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        now = time.time()
        slots: List[float] = []
        if path.is_file():
            try:
                raw = json.loads(path.read_text(encoding="utf-8"))
                slots = [float(x) for x in raw if isinstance(x, (int, float))]
            except Exception:
                slots = []
        slots = [t for t in slots if now - t < ttl]
        if len(slots) >= max_concurrent:
            return False
        slots.append(now)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(slots) + "\n", encoding="utf-8")
        os.replace(tmp, path)
        return True
    except Exception:
        return True  # never block a solve because of a lock-file problem


def jitter(seconds: float = 8.0) -> float:
    return random.uniform(0.0, max(0.0, seconds))


# ──────────────────────────────────────────────────────────────────── verifier
class OwOVerifier:
    """Login -> challenge id -> click verify."""

    def __init__(
        self,
        token: str,
        cookie: str = "",
        logger=None,
        user_id: str = "",
        state_dir: Any = None,
        oauth_cooldown_sec: int = OAUTH_COOLDOWN_SEC,
        cookie_cache: bool = True,
    ):
        self.token = (token or "").strip()
        self.cookie = (cookie or "").strip()
        self.user_id = str(user_id or "")
        self._log = logger or (lambda level, msg: None)
        self.steps: List[str] = []
        self.state_dir = state_dir
        self.oauth_cooldown_sec = max(30, int(oauth_cooldown_sec or OAUTH_COOLDOWN_SEC))
        self.cookie_cache = bool(cookie_cache)
        self._used_cookie_cache = False

    # ------------------------------------------------------- shared OAuth state
    def _data_path(self, name: str) -> Optional[Path]:
        if not self.state_dir:
            return None
        try:
            folder = Path(self.state_dir) / "data"
            folder.mkdir(parents=True, exist_ok=True)
            return folder / name
        except Exception:
            return None

    def _cache_key(self) -> str:
        return (
            self.user_id
            or self.uid_from_token(self.token)
            or (self.token[:16] if self.token else "default")
        )

    # -- cooldown -------------------------------------------------------------
    def oauth_cooldown_remaining(self) -> int:
        """Seconds left on the *shared* OAuth cooldown (0 = clear)."""
        path = self._data_path(OAUTH_COOLDOWN_FILE)
        if path is None or not path.is_file():
            return 0
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
            return max(0, int(float(payload.get("until") or 0) - time.time()))
        except Exception:
            return 0

    def _extend_cooldown(self, retry_after: float = 0.0) -> int:
        """Record a 429 and return how long the fleet should stay quiet."""
        path = self._data_path(OAUTH_COOLDOWN_FILE)
        base = self.oauth_cooldown_sec
        if path is None:
            return max(int(retry_after), base)
        hits, until = 0, 0.0
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
            hits = int(payload.get("hits") or 0)
            until = float(payload.get("until") or 0)
        except Exception:
            pass
        if until < time.time():
            hits = 0  # previous cooldown expired -> restart the escalation
        hits += 1
        secs = min(OAUTH_COOLDOWN_MAX, base * (2 ** (hits - 1)))
        secs = max(int(secs), int(retry_after))
        try:
            path.write_text(
                json.dumps(
                    {"until": time.time() + secs, "hits": hits, "secs": secs},
                    indent=2,
                ),
                encoding="utf-8",
            )
        except Exception:
            pass
        self._note(f"oauth cooldown set {secs}s (hit #{hits})")
        return secs

    def clear_cooldown(self) -> None:
        path = self._data_path(OAUTH_COOLDOWN_FILE)
        try:
            if path is not None:
                path.unlink(missing_ok=True)
        except Exception:
            pass

    # -- login lock -----------------------------------------------------------
    def _lock_path(self) -> Optional[Path]:
        return self._data_path(OAUTH_LOCK_FILE)

    async def _acquire_login_lock(self, timeout: float = 60.0) -> bool:
        path = self._lock_path()
        if path is None:
            return True
        wait_until = time.monotonic() + timeout
        while True:
            try:
                handle = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
                os.write(handle, str(os.getpid()).encode())
                os.close(handle)
                return True
            except FileExistsError:
                try:
                    if time.time() - path.stat().st_mtime > 90:
                        path.unlink(missing_ok=True)
                        continue
                except Exception:
                    pass
                if time.monotonic() >= wait_until:
                    self._note("login lock timeout (another account is logging in)")
                    return False
                await asyncio.sleep(1.5)
            except Exception:
                return True

    def _release_login_lock(self) -> None:
        path = self._lock_path()
        try:
            if path is not None:
                path.unlink(missing_ok=True)
        except Exception:
            pass

    # -- operator policy ------------------------------------------------------
    def cookie_policy_mode(self) -> str:
        """``auto`` | ``oauth`` | ``stop`` for this account (panel decision).

        Stale decisions fall back to ``auto`` so a forgotten Accept/Reject can
        never silence an account forever.
        """
        path = self._data_path(COOKIE_POLICY_FILE)
        if path is None or not path.is_file():
            return "auto"
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            return "auto"
        entry = payload.get(self._cache_key()) if isinstance(payload, dict) else None
        if not isinstance(entry, dict):
            return "auto"
        mode = str(entry.get("mode") or "auto").lower()
        if mode not in ("oauth", "stop"):
            return "auto"
        try:
            set_at = float(entry.get("set_at") or 0)
        except (TypeError, ValueError):
            set_at = 0.0
        if set_at and (time.time() - set_at) > COOKIE_POLICY_MAX_AGE_SEC:
            return "auto"
        return mode

    def _apply_policy(self) -> str:
        """Note the forced route once; returns the effective mode."""
        mode = self.cookie_policy_mode()
        if mode == "stop":
            self._note("operator policy: grind paused (Reject)")
        elif mode == "oauth":
            self.cookie = ""
            self._used_cookie_cache = False
            self._note("operator policy: OAuth method forced (Accept)")
        return mode

    # -- cookie cache ---------------------------------------------------------
    def _load_cookie(self) -> str:
        if not self.cookie_cache:
            return ""
        path = self._data_path(COOKIE_CACHE_FILE)
        if path is None or not path.is_file():
            return ""
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            return ""
        entry = payload.get(self._cache_key()) or {}
        cookie = str(entry.get("cookie") or "")
        saved = float(entry.get("saved_at") or 0)
        # Panel ne probe me 401/403 dekha? To cookie abhi dead hai — TTL ka
        # intezaar mat karo (warna OAuth/captcha route late milta hai).
        if entry.get("invalid_at"):
            return ""
        if not cookie or (time.time() - saved) > _env_cookie_max_age():
            return ""
        return cookie

    def _touch_cookie(self) -> None:
        """Sliding TTL: cookie se login chal gaya → ``saved_at`` refresh karo.

        Isse cookie fixed 6h window par nahi marti; jab tak OwO accept karta hai
        tab tak chalti hai, aur reject hote hi ``_forget_cookie`` clear kar deta
        hai (OAuth/captcha route).
        """
        path = self._data_path(COOKIE_CACHE_FILE)
        if path is None or not path.is_file():
            return
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
            entry = payload.get(self._cache_key())
            if not isinstance(entry, dict) or not entry.get("cookie"):
                return
            now = time.time()
            entry["saved_at"] = now
            entry["last_ok"] = now
            payload[self._cache_key()] = entry
            path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
            try:
                os.chmod(path, 0o600)
            except Exception:
                pass
        except Exception:
            pass

    def _store_cookie(self, session: aiohttp.ClientSession) -> None:
        if not self.cookie_cache:
            return
        path = self._data_path(COOKIE_CACHE_FILE)
        if path is None:
            return
        try:
            jar = getattr(session, "cookie_jar", None)
            pairs = []
            if jar is not None:
                for morsel in jar:
                    pairs.append(f"{morsel.key}={morsel.value}")
            cookie = "; ".join(pairs) or self.cookie
            if not cookie:
                return
            payload = {}
            if path.is_file():
                try:
                    payload = json.loads(path.read_text(encoding="utf-8"))
                except Exception:
                    payload = {}
            payload[self._cache_key()] = {"cookie": cookie, "saved_at": time.time()}
            path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
            try:
                os.chmod(path, 0o600)  # live session cookie — owner only
            except Exception:
                pass
            self._note("session cookie cached (next solve skips OAuth)")
        except Exception as exc:
            self._note(f"cookie cache write failed: {exc}")

    def _forget_cookie(self) -> None:
        path = self._data_path(COOKIE_CACHE_FILE)
        if path is None or not path.is_file():
            return
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
            payload.pop(self._cache_key(), None)
            path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        except Exception:
            pass

    # ------------------------------------------------------------------ helpers
    def _note(self, text: str) -> None:
        self.steps.append(text)

    @staticmethod
    def uid_from_token(token: str) -> str:
        """Discord token = base64(user_id).base64(ts).hmac -> decode the id."""
        try:
            segment = (token or "").split(".")[0]
            if not segment:
                return ""
            padded = segment + "=" * (-len(segment) % 4)
            value = base64.b64decode(padded).decode("utf-8", "ignore").strip()
            return value if value.isdigit() else ""
        except Exception:
            return ""

    def _headers(self) -> Dict[str, str]:
        """Browser-like headers only — owobot.com rejects the Discord token."""
        headers = dict(BROWSER_HEADERS)
        headers["Content-Type"] = "application/json"
        return headers

    def _seed_cookie(self, session: aiohttp.ClientSession) -> None:
        """Allow a browser-created session (``connect.sid=...``) to be reused."""
        if not self.cookie:
            return
        for part in self.cookie.split(";"):
            if "=" not in part:
                continue
            name, _, value = part.partition("=")
            name, value = name.strip(), value.strip()
            if not name or not value:
                continue
            try:
                session.cookie_jar.update_cookies(
                    {name: value}, response_url=aiohttp.client.URL(OWO_BASE)  # type: ignore[attr-defined]
                )
            except Exception:
                pass

    @staticmethod
    def extract_challenge(text: str) -> Optional[str]:
        if not text:
            return None
        match = UUID_RE.search(text)
        return match.group(0) if match else None

    @staticmethod
    def looks_like_hcaptcha(html: str) -> bool:
        low = (html or "").lower()
        return any(hint in low for hint in HCAPTCHA_HINT)

    @staticmethod
    def _looks_verified(payload: str) -> bool:
        low = (payload or "").lower()
        if not low:
            return True  # 204 / empty body is a success
        bad = ('"success":false', '"ok":false', '"error"', '"verified":false')
        if any(token in low for token in bad):
            return False
        return True

    # -------------------------------------------------------------------- flows
    async def _login(self, session: aiohttp.ClientSession) -> Tuple[bool, str]:
        """Discord OAuth -> owobot.com session cookie.

        Discord rate-limits ``/oauth2/authorize`` hard (429 page: "The resource
        is being rate limited"). One 429 must never turn into a retry storm, so:
        an active fleet-wide cooldown short-circuits here, and a cross-process
        lock makes sure only one account authorizes at a time.
        """
        remaining = self.oauth_cooldown_remaining()
        if remaining > 0:
            self._note(f"oauth cooldown active, {remaining}s left")
            return False, "oauth_cooldown"

        if not await self._acquire_login_lock():
            return False, "oauth_cooldown"
        try:
            return await self._login_locked(session)
        finally:
            self._release_login_lock()

    async def _login_locked(
        self, session: aiohttp.ClientSession
    ) -> Tuple[bool, str]:
        try:
            async with session.get(OWO_BASE, headers=BROWSER_HEADERS) as warm:
                self._note(f"warmup {warm}")
        except Exception as exc:
            self._note(f"warmup failed: {exc}")

        payload = {
            "authorize": True,
            "permissions": "0",
            "integration_type": 0,
            "location_context": {
                "guild_id": "10000",
                "channel_id": "10000",
                "channel_type": 10000,
            },
        }

        last_reason = "oauth_failed"
        for url in OAUTH_URLS:
            try:
                auth_headers = {
                    **self._headers(),
                    "Authorization": self.token,
                    "Origin": "https://discord.com",
                }
                async with session.post(
                    url, json=payload, headers=auth_headers
                ) as resp:
                    if resp.status == 429:
                        retry_after = 0.0
                        for header in ("Retry-After", "X-RateLimit-Reset-After"):
                            try:
                                retry_after = max(
                                    retry_after, float(resp.headers.get(header) or 0)
                                )
                            except Exception:
                                pass
                        if retry_after <= 0:
                            try:
                                body = await resp.json(content_type=None)
                                retry_after = float((body or {}).get("retry_after") or 0)
                            except Exception:
                                retry_after = 0.0
                        secs = self._extend_cooldown(retry_after)
                        self._note(f"authorize 429 -> fleet cooldown {secs}s")
                        return False, "oauth_429"
                    if resp.status >= 500:
                        last_reason = f"oauth_{resp.status}"
                        self._note(f"authorize {resp.status}")
                        continue
                    if resp.status != 200:
                        last_reason = f"oauth_{resp.status}"
                        self._note(f"authorize {resp.status}")
                        continue
                    data = await resp.json(content_type=None)
                    location = (data or {}).get("location")
            except Exception as exc:
                last_reason = "oauth_exception"
                self._note(f"authorize error: {exc}")
                continue

            if not location:
                last_reason = "oauth_no_location"
                self._note("no redirect location")
                continue

            # The callback sets the session cookie; OwO 500s without a Referer.
            for variant in ({"Referer": f"{OWO_BASE}/"}, {"Origin": OWO_BASE}, {}):
                try:
                    async with session.get(location, headers={**BROWSER_HEADERS, **variant}) as cb:
                        self._note(f"callback {cb.status}")
                        if cb.status < 400:
                            break
                        last_reason = f"callback_{cb.status}"
                except Exception as exc:
                    last_reason = "callback_exception"
                    self._note(f"callback error: {exc}")

            try:
                async with session.get(AUTH_CHECK_URL, headers=BROWSER_HEADERS) as chk:
                    body = (await chk.text())[:120]
                    self._note(f"auth {chk.status}")
                    if chk.status == 200 and "unauthorized" not in body.lower():
                        self._store_cookie(session)
                        self.clear_cooldown()
                        return True, "ok"
                    last_reason = (
                        "auth_unauthorized" if chk.status in (401, 403) else f"auth_{chk.status}"
                    )
            except Exception as exc:
                last_reason = "auth_exception"
                self._note(f"auth error: {exc}")
        return False, last_reason

    async def _challenge(
        self, session: aiohttp.ClientSession
    ) -> Tuple[Optional[str], Optional[str], bool]:
        """Return (challenge_id, html, is_hcaptcha_page)."""
        html = ""
        try:
            async with session.get(CAPTCHA_PAGE, headers=BROWSER_HEADERS) as page:
                html = await page.text()
                self._note(f"page {page.status} len {len(html)}")
        except Exception as exc:
            self._note(f"page error: {exc}")

        if html and self.looks_like_hcaptcha(html):
            return None, html, True

        challenge = self.extract_challenge(html)
        if challenge:
            return challenge, html, False

        # SPA: the id usually arrives from a JSON endpoint.
        for endpoint in CHALLENGE_ENDPOINTS:
            try:
                async with session.get(f"{OWO_BASE}{endpoint}", headers=BROWSER_HEADERS) as resp:
                    if resp.status != 200:
                        continue
                    text = await resp.text()
                    found = self.extract_challenge(text)
                    if found:
                        return found, html, False
            except Exception:
                continue
        return None, html, False

    async def get_state(self, session: aiohttp.ClientSession) -> Dict[str, Any]:
        """``GET /api/auth`` -> full user object incl. ``captcha{active,uuid}``.

        Verified live: this is where OwO exposes the pending challenge; the
        public ``/api/util/get-user/<id>`` payload has no ``captcha`` field.
        """
        try:
            async with session.get(AUTH_CHECK_URL, headers=BROWSER_HEADERS) as resp:
                self._note(f"auth {resp.status}")
                if resp.status != 200:
                    return {}
                data = await resp.json(content_type=None)
        except Exception as exc:
            self._note(f"auth error: {exc}")
            return {}
        return data if isinstance(data, dict) else {}

    async def get_user(self, session: aiohttp.ClientSession) -> Dict[str, Any]:
        """``GET /api/util/get-user/<id>`` -> user object (incl. ``captcha``)."""
        uid = self.user_id or self.uid_from_token(self.token)
        if not uid:
            return {}
        try:
            async with session.get(
                f"{USER_URL}{uid}", headers=BROWSER_HEADERS
            ) as resp:
                self._note(f"user {resp.status}")
                if resp.status != 200:
                    return {}
                data = await resp.json(content_type=None)
        except Exception as exc:
            self._note(f"user error: {exc}")
            return {}
        if isinstance(data, dict) and isinstance(data.get("user"), dict):
            return data["user"]
        return data if isinstance(data, dict) else {}

    async def post_verify(
        self,
        session: aiohttp.ClientSession,
        token: str,
        extra: Optional[Dict[str, Any]] = None,
    ) -> Tuple[bool, str]:
        """The button itself: ``POST /api/captcha/verify`` (``{"token": ...}``).

        ``extra`` lets the caller try a richer body first (e.g. ``uuid+token``)
        when the plain body answers 200 without clearing the challenge.
        """
        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json, text/plain, */*",
            "Origin": OWO_BASE,
            "Referer": CAPTCHA_PAGE,
        }
        payloads = []
        if extra:
            payloads.append({**extra, "token": token})
        payloads.extend([{"token": token}, {"captcha": token}, {"uuid": token}])
        for payload in payloads:
            try:
                async with session.post(VERIFY_URL, json=payload, headers=headers) as resp:
                    body = (await resp.text())[:220]
                    self._note(f"verify {list(payload)[0]} -> {resp.status}")
                    if resp.status in (200, 201, 204):
                        lowered = body.lower()
                        if '"success":false' in lowered or '"error"' in lowered:
                            return False, "verify_rejected"
                        return True, "ok"
                    if resp.status in (401, 403):
                        return False, "verify_unauthorized"
                    if resp.status == 400:
                        # Token shape rejected -> try the next payload key.
                        continue
                    return False, f"verify_{resp.status}"
            except Exception as exc:
                self._note(f"verify error: {exc}")
        return False, "verify_failed"

    async def _click_verify(
        self, session: aiohttp.ClientSession, challenge: str
    ) -> Tuple[bool, str]:
        """OwO's button-only path: submit the challenge id, no captcha token.

        OwO's page is a plain button now, so the id alone can clear it. That is
        free and ~1s, so it runs *before* any paid captcha service. Payloads are
        capped at three and a 401/403 never retries (no baiting OwO).
        """
        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json, text/plain, */*",
            "Origin": OWO_BASE,
            "Referer": CAPTCHA_PAGE,
        }
        for payload in (
            {"token": challenge},
            {"captcha": challenge},
            {"challenge": challenge},
        ):
            try:
                async with session.post(VERIFY_URL, json=payload, headers=headers) as resp:
                    body = (await resp.text())[:200]
                    self._note(f"click {list(payload)[0]} -> {resp.status}")
                    if resp.status in (401, 403):
                        return False, "verify_unauthorized"
                    if resp.status in (200, 201, 204):
                        if '"success":false' in body.lower() or '"error"' in body.lower():
                            return False, "verify_rejected"
                        cleared = await self._challenge_cleared(session, challenge)
                        if cleared is not False:
                            return True, "ok"
                        return False, "not_cleared"
                    if resp.status == 400:
                        continue  # wrong payload key -> next shape
                    return False, f"verify_{resp.status}"
            except Exception as exc:
                self._note(f"click error: {exc}")
        return False, "verify_failed"

    async def ensure_session(self) -> Dict[str, Any]:
        """Login only (no solve) so a later challenge needs no OAuth at all.

        Called by the guard's warmup loop: staggered, one account at a time, and
        a no-op while the fleet cooldown is active.
        """
        if self.oauth_cooldown_remaining() > 0:
            return {"ok": False, "reason": "oauth_cooldown", "steps": self.steps}
        mode = self._apply_policy()
        if mode == "stop":
            return {"ok": False, "reason": "user_stopped", "steps": self.steps}
        force_oauth = mode == "oauth"
        timeout = aiohttp.ClientTimeout(total=45)
        async with aiohttp.ClientSession(headers=self._headers(), timeout=timeout) as session:
            if not self.cookie and not force_oauth:
                cached = self._load_cookie()
                if cached:
                    self.cookie = cached
                    self._used_cookie_cache = True
            self._seed_cookie(session)
            if self.cookie and not force_oauth:
                if await self.get_state(session):
                    self._touch_cookie()
                    return {"ok": True, "reason": "cached", "steps": self.steps}
                self._forget_cookie()
                self.cookie = ""
                self._seed_cookie(session)
            ok, reason = await self._login(session)
            if ok and not await self.get_state(session):
                return {"ok": False, "reason": "auth_unauthorized", "steps": self.steps}
            return {"ok": ok, "reason": reason, "steps": self.steps}

    async def _submit(self, session: aiohttp.ClientSession, challenge: str) -> Tuple[bool, str]:
        headers = {
            **BROWSER_HEADERS,
            "Content-Type": "application/json",
            "Accept": "application/json, text/plain, */*",
            "Referer": CAPTCHA_PAGE,
        }
        for endpoint in VERIFY_ENDPOINTS:
            for key in PAYLOAD_KEYS:
                try:
                    async with session.post(
                        f"{OWO_BASE}{endpoint}", json={key: challenge}, headers=headers
                    ) as resp:
                        body = (await resp.text())[:200]
                        self._note(f"{endpoint} [{key}] -> {resp.status}")
                        if resp.status in (404, 405):
                            break  # wrong endpoint, try the next one
                        if resp.status in (200, 201, 204) and self._looks_verified(body):
                            return True, "ok"
                        if resp.status in (401, 403):
                            return False, "verify_unauthorized"
                except Exception as exc:
                    self._note(f"{endpoint} error: {exc}")
        return False, "verify_failed"

    # ---------------------------------------------------------------- public API
    async def solve(self, token_provider=None, click_first: bool = True) -> Dict[str, Any]:
        """login -> /api/auth captcha state -> hCaptcha token -> verify POST.

        ``token_provider`` is an async callable ``(sitekey, page_url) -> token``;
        the caller wires Captchaly there with the *captcha page* URL — passing
        the site root makes hCaptcha answer 503 (verified live).
        """
        if not self.token:
            return {"ok": False, "reason": "no_account_token", "steps": self.steps}
        mode = self._apply_policy()
        if mode == "stop":
            return {"ok": False, "reason": "user_stopped", "steps": self.steps}
        force_oauth = mode == "oauth"
        timeout = aiohttp.ClientTimeout(total=60)
        async with aiohttp.ClientSession(headers=self._headers(), timeout=timeout) as session:
            self._seed_cookie(session)
            if not self.cookie and not force_oauth:
                cached = self._load_cookie()
                if cached:
                    self.cookie = cached
                    self._used_cookie_cache = True
                    self._seed_cookie(session)
                    self._note("cached owobot cookie — OAuth skipped")
            if self.cookie and not force_oauth:
                logged_in = True
            else:
                logged_in, reason = await self._login(session)
            if not logged_in:
                return {"ok": False, "reason": reason, "steps": self.steps}

            state = await self.get_state(session)
            if not state and self._used_cookie_cache:
                # Stale cached cookie: fall back to one real OAuth login.
                self._note("cached cookie stale -> fresh login")
                self._forget_cookie()
                self.cookie = ""
                logged_in, reason = await self._login(session)
                if not logged_in:
                    return {"ok": False, "reason": reason, "steps": self.steps}
                state = await self.get_state(session)
            if state and self._used_cookie_cache:
                self._touch_cookie()
            captcha = (state or {}).get("captcha") or {}
            uuid = str(captcha.get("uuid") or "") or None
            active = bool(captcha.get("active")) or bool(uuid)
            self._note(f"captcha active={active} uuid={uuid}")
            if not active:
                return {"ok": False, "reason": "no_active_challenge", "steps": self.steps}

            # OwO hardcodes this sitekey client-side ("hcaptchaKey()"); the
            # challenge payload may carry its own, which wins when present.
            sitekey = (
                str(captcha.get("sitekey") or captcha.get("siteKey") or "")
                or DEFAULT_SITEKEY
            )

            # 1) free button-only path (no captcha service, ~1s)
            if click_first and uuid:
                click_ok, click_why = await self._click_verify(session, uuid)
                if click_ok:
                    self._note("cleared via click (no captcha token)")
                    self._store_cookie(session)
                    return {
                        "ok": True,
                        "reason": "ok",
                        "via": "click",
                        "confirmed": True,
                        "steps": self.steps,
                    }
                self._note(f"click path failed: {click_why}")
                if click_why == "verify_unauthorized":
                    # Session is dead: a captcha token would 401 too.
                    return {
                        "ok": False,
                        "reason": "verify_unauthorized",
                        "active": active,
                        "steps": self.steps,
                    }

            # 2) hCaptcha token (Captchaly, correct page URL) -> verify endpoint
            if token_provider is not None:
                try:
                    try:
                        htoken = await token_provider(sitekey, CAPTCHA_PAGE)
                    except TypeError:
                        htoken = await token_provider(sitekey)
                except Exception as exc:
                    self._note(f"token provider error: {exc}")
                    htoken = None
                if not htoken:
                    return {
                        "ok": False,
                        "reason": "no_captcha_token",
                        "active": active,
                        "steps": self.steps,
                    }
                ok, why = await self.post_verify(session, htoken)
                if not ok:
                    return {"ok": False, "reason": why, "active": active, "steps": self.steps}

                # HTTP 200 is not proof: OwO can answer 200 and keep the
                # challenge pending (live-observed). Only a cleared
                # ``captcha.active`` counts as solved.
                cleared = await self._challenge_cleared(session, uuid)
                if cleared is not False:
                    return {
                        "ok": True,
                        "reason": "ok",
                        "via": "hcaptcha",
                        "confirmed": cleared is True,
                        "steps": self.steps,
                    }
                # Still pending -> retry with the challenge id in the body.
                self._note("verify 200 but challenge still active -> retry with uuid")
                if uuid:
                    ok2, why2 = await self.post_verify(session, htoken, extra={"uuid": uuid})
                    self._note(f"verify uuid+token -> {ok2} ({why2})")
                    if ok2:
                        cleared2 = await self._challenge_cleared(session, uuid)
                        if cleared2 is not False:
                            return {
                                "ok": True,
                                "reason": "ok",
                                "via": "hcaptcha+uuid",
                                "confirmed": cleared2 is True,
                                "steps": self.steps,
                            }
                return {
                    "ok": False,
                    "reason": "not_cleared",
                    "active": True,
                    "steps": self.steps,
                }

            return {"ok": False, "reason": "no_captcha_token", "steps": self.steps}

    async def _challenge_cleared(
        self, session: aiohttp.ClientSession, uuid: Optional[str] = None
    ) -> Optional[bool]:
        """``True`` = gone, ``False`` = still pending, ``None`` = unknown."""
        state = await self.get_state(session)
        if not state:
            return None
        captcha = (state or {}).get("captcha") or {}
        still = bool(captcha.get("active")) or bool(captcha.get("uuid"))
        self._note(f"post-verify captcha active={still}")
        if still and uuid and str(captcha.get("uuid") or "") not in ("", uuid):
            # A *different* challenge id means the old one was cleared and a
            # fresh one arrived — not a failure of our submit.
            return True
        return not still

    # -------------------------------------------------------------- diagnostics
    async def diagnose(self) -> Dict[str, Any]:
        """Same flow, but reports every step (used by /verifyguard diag)."""
        timeout = aiohttp.ClientTimeout(total=60)
        report: Dict[str, Any] = {"steps": self.steps}
        async with aiohttp.ClientSession(headers=self._headers(), timeout=timeout) as session:
            self._seed_cookie(session)
            ok, reason = await self._login(session)
            report["login_ok"] = ok
            report["login_reason"] = reason
            state = await self.get_state(session)
            captcha = (state or {}).get("captcha") or {}
            report["captcha"] = captcha
            report["username"] = (state or {}).get("username")
            report["challenge_page"] = CAPTCHA_PAGE

            challenge, html, is_hcaptcha = await self._challenge(session)
            report["hcaptcha_page"] = is_hcaptcha
            report["challenge"] = challenge
            report["page_len"] = len(html or "")
            for endpoint in VERIFY_ENDPOINTS:
                try:
                    async with session.get(f"{OWO_BASE}{endpoint}", headers=BROWSER_HEADERS) as resp:
                        report.setdefault("endpoints", {})[endpoint] = resp.status
                except Exception as exc:
                    report.setdefault("endpoints", {})[endpoint] = f"ERR {exc}"
        report["steps"] = self.steps
        return report
