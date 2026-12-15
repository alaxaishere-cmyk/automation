"""Verify Guard — automatic "are you a real human?" handling for OwO.

OwO occasionally asks an account to verify itself with a link + hCaptcha and
bans it if nothing happens within 10 minutes.  Plain keyword matching fails
because OwO sprinkles zero-width characters into the sentence::

    "ar\u200be y\u200bou a\u200b rea\u200bl human?"   ->  "are you a real human?"

This module holds the pure logic (normalisation + detection + config + the
event feed that the Nexcord controller turns into Discord DMs) so it can be
unit-tested without a live Discord session.
"""

from __future__ import annotations

import json
import os
import re
import zlib
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

# Zero-width / bidi / soft-hyphen characters OwO hides inside its message.
_INVISIBLE_RE = re.compile(
    "[\u200b-\u200f\u202a-\u202e\u2060-\u2064\u00ad\ufeff\u180e\u061c]"
)

VERIFY_MARKERS = (
    # "are you a real human? Please use the link below"
    "areyouarealhuman",
    "pleasecompletethiswithin10minutes",
    "verifyyourself",
    "youneedtoverify",
    "completeverification",
    # "Please complete your captcha to verify that you are human! (2/5)"
    "pleasecompleteyourcaptcha",
    "completeyourcaptcha",
    "verifythatyouarehuman",
    "verifythatyouareahuman",
    "verifyyouarehuman",
)
VERIFIED_MARKERS = (
    "successfullyverified",
    "youareverified",
    "verificationcomplete",
    "thankyouforverifying",
    "youhavebeenverified",
)
BAN_MARKERS = (
    "youhavebeenbanned",
    "temporarilybanned",
    "bannedfor1h",
    "bannedfor1d",
    "bannedfor1hour",
    "bannedfor1day",
)

CONFIG_FILENAME = "verifyguard.json"
FEED_FILENAME = "verify_events.jsonl"
MAX_FEED_BYTES = 1_000_000
DEFAULT_CAPTCHA_URL = "https://owobot.com/captcha"


def strip_invisible(text: str) -> str:
    """Remove zero-width/bidi/soft-hyphen junk OwO inserts."""
    if not text:
        return ""
    return _INVISIBLE_RE.sub("", str(text))


def compact(text: str) -> str:
    """Lowercase, invisible-free, whitespace-free form used for matching."""
    cleaned = strip_invisible(text).lower()
    return re.sub(r"[^a-z0-9]", "", cleaned)


def is_verify_prompt(text: str, has_url: bool = False) -> bool:
    """True when a message is an OwO human-verification challenge.

    OwO keeps rewording the prompt ("are you a real human?", "Please complete
    your captcha to verify that you are human!"), so besides known markers we
    also accept any OwO message that ships a Verify link/button *and* talks
    about captcha + human/verify. That keeps the guard future-proof.
    """
    body = compact(text)
    if not body:
        return False
    if any(marker in body for marker in VERIFY_MARKERS):
        return True
    if has_url and "captcha" in body and ("human" in body or "verify" in body):
        return True
    return False


_WARNING_RE = re.compile(r"\(\s*(\d{1,2})\s*/\s*(\d{1,2})\s*\)")


def parse_warning_counter(text: str):
    """Return ``(current, total)`` from "(2/5)" style warnings, else None."""
    try:
        match = _WARNING_RE.search(strip_invisible(str(text or "")))
    except Exception:
        return None
    if not match:
        return None
    try:
        current, total = int(match.group(1)), int(match.group(2))
    except (TypeError, ValueError):
        return None
    if total <= 0 or current <= 0:
        return None
    return current, total


def is_verified_notice(text: str) -> bool:
    body = compact(text)
    if not body:
        return False
    return any(marker in body for marker in VERIFIED_MARKERS)


def is_ban_notice(text: str) -> bool:
    body = compact(text)
    if not body:
        return False
    return any(marker in body for marker in BAN_MARKERS)


# OwO posts ONE ban notice in the shared channel:
#   **\u2620 | vivek001321**!  You have been banned for **1H** ...
# Every account's client sees that same line, so the account name in the text
# is the only truth about *who* was banned.
_BAN_VICTIM_RE = re.compile(r"\|\s*\**\s*([A-Za-z0-9_.\-]{2,40}?)\s*\**\s*!", re.IGNORECASE)


_BAN_DURATION_RE = re.compile(
    r"banned\s+for\s+\**\s*(\d+)\s*\**\s*(m|min|minute|h|hr|hour|d|day)s?",
    re.IGNORECASE,
)


def parse_ban_seconds(text: str) -> int:
    """Ban duration from an OwO notice (``banned for **1H**``) in seconds."""
    body = strip_invisible(str(text or ""))
    if not body:
        return 0
    match = _BAN_DURATION_RE.search(body)
    if not match:
        return 0
    try:
        amount = int(match.group(1))
    except (TypeError, ValueError):
        return 0
    unit = (match.group(2) or "h").lower()
    if unit.startswith("d"):
        factor = 86_400
    elif unit.startswith("h"):
        factor = 3_600
    else:
        factor = 60
    return max(0, amount) * factor


def parse_ban_victim(text: str) -> str:
    """Return the banned account name from an OwO ban notice ('' if unknown)."""
    body = strip_invisible(str(text or ""))
    if not body:
        return ""
    match = _BAN_VICTIM_RE.search(body)
    if not match:
        return ""
    name = str(match.group(1) or "").strip().strip("|*! ").strip()
    if not name or name.isdigit():
        return ""
    return name


_URL_RE = re.compile(r"https?://[^\s<>()\]\"']+", re.IGNORECASE)


def _urls_from_component(component: Any) -> List[str]:
    urls: List[str] = []
    try:
        url = getattr(component, "url", None)
        if isinstance(url, str) and url.startswith("http"):
            urls.append(url)
        for child in getattr(component, "children", []) or []:
            urls.extend(_urls_from_component(child))
    except Exception:
        pass
    return urls


def collect_urls(message: Any) -> List[str]:
    """Every URL we can find in a Discord message (buttons, embeds, text)."""
    urls: List[str] = []
    try:
        for component in getattr(message, "components", []) or []:
            urls.extend(_urls_from_component(component))
    except Exception:
        pass
    try:
        for embed in getattr(message, "embeds", []) or []:
            for attr in ("url", "image", "thumbnail"):
                value = getattr(embed, attr, None)
                url = getattr(value, "url", value) if value is not None else None
                if isinstance(url, str) and url.startswith("http"):
                    urls.append(url)
    except Exception:
        pass
    try:
        urls.extend(_URL_RE.findall(strip_invisible(getattr(message, "content", "") or "")))
    except Exception:
        pass

    cleaned: List[str] = []
    for url in urls:
        url = url.rstrip(").,>")
        if url not in cleaned:
            cleaned.append(url)
    return cleaned


def pick_verify_url(urls: List[str]) -> str:
    """Prefer an owobot.com link, else the first URL, else the generic page."""
    for url in urls or []:
        if "owobot.com" in url.lower():
            return url
    if urls:
        return urls[0]
    return DEFAULT_CAPTCHA_URL


class VerifyGuardConfig:
    """Shared config (``config/verifyguard.json``) read by NeuraSelf + Nexcord."""

    DEFAULTS: Dict[str, Any] = {
        "enabled": True,
        "auto_solve": True,
        "retry_sec": 25,
        "max_attempts": 40,
        "deadline_sec": 540,  # 9 minutes — OwO's window is 10
        "notify_after_attempt": 7,
        "oauth_cooldown_sec": 240,  # Discord 429 -> whole fleet pauses OAuth
        "cookie_cache": True,  # reuse owobot session, skip OAuth on retries
        "session_warmup": True,  # pre-login every warmup_sec so captcha == 1s
        "warmup_sec": 900,
        "login_stagger_sec": 20,  # accounts never authorize at the same second
        "dm_user_id": 1556361490456649798,
        "ban_alerts": True,
        # Self-heal: a detected challenge is never dropped just because the
        # flag was left off — flip it back on and solve.
        "selfheal": True,
        # 0 = only alert, 2/3 = loud alarm at this many OwO strikes.
        "strike_alert_at": 2,
        "strike_ban_at": 3,
        # One OwO ban notice fans out to every account's client. Only the
        # account named *inside* the text is the real victim; duplicates are
        # dropped (and remembered for ban_dedupe_sec so a restart cannot
        # re-send them).
        "ban_dedupe": True,
        "ban_dedupe_sec": 86400,
        # OwO's last warning (5/5): stop grinding that account instead of
        # feeding it more commands (one more missed captcha = ban).
        "pause_on_warning_max": True,
        "warning_pause_sec": 21600,
    }

    def __init__(self, base_dir: Path) -> None:
        self.base_dir = Path(base_dir)
        self.path = self.base_dir / "config" / CONFIG_FILENAME
        self.values: Dict[str, Any] = dict(self.DEFAULTS)
        self.load()

    def load(self) -> None:
        if not self.path.is_file():
            return
        try:
            doc = json.loads(self.path.read_text(encoding="utf-8"))
        except Exception:
            return
        if isinstance(doc, dict):
            for key, default in self.DEFAULTS.items():
                value = doc.get(key, default)
                if isinstance(default, bool):
                    self.values[key] = bool(value)
                elif isinstance(default, int):
                    try:
                        self.values[key] = int(value)
                    except (TypeError, ValueError):
                        self.values[key] = default
                else:
                    self.values[key] = value

    def save(self) -> None:
        """Write atomically so a reader never sees a half-written file."""
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            payload = json.dumps(self.values, indent=2) + "\n"
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(payload, encoding="utf-8")
            os.replace(tmp, self.path)
        except Exception:
            pass

    def __getitem__(self, key: str) -> Any:
        return self.values.get(key, self.DEFAULTS.get(key))

    def __setitem__(self, key: str, value: Any) -> None:
        self.values[key] = value

    def set(self, key: str, value: Any) -> None:
        self.values[key] = value
        self.save()

    @property
    def feed_path(self) -> Path:
        return self.base_dir / "data" / FEED_FILENAME


def emit_event(base_dir: Path, event: Dict[str, Any]) -> None:
    """Append one event for the controller to pick up (and DM the operator)."""
    path = Path(base_dir) / "data" / FEED_FILENAME
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.is_file() and path.stat().st_size > MAX_FEED_BYTES:
            tail = path.read_bytes()[-200_000:]
            cut = tail.find(b"\n")
            path.write_bytes(tail[cut + 1 :] if cut != -1 else b"")
        payload = dict(event)
        payload.setdefault("ts", time.time())
        with path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(payload, ensure_ascii=False) + "\n")
    except Exception:
        pass


def prompt_id(account: str, url: str, ts: Optional[float] = None) -> str:
    """Stable id for one challenge (survives process restarts).

    ``hash()`` is salted per process, so it must never be used for this.
    """
    bucket = int((ts or time.time()) // 600)  # 10-minute windows
    digest = zlib.crc32(str(url or "").encode("utf-8")) & 0xFFFFFFFF
    return f"{account}:{bucket}:{digest}"


# --------------------------------------------------------------------- strikes
STRIKE_FILENAME = "verifyguard_strikes.json"
_STRIKE_MARKS = ("\u274c", "\u2716", "\u2717")  # ❌ ✖ ✗


def parse_strikes(text: str) -> Optional[int]:
    """OwO posts ``Captchas failed to solve within 10 minutes: ❌❌▫️``.

    Returns how many failures OwO is reporting (0 when the message is not a
    strike notice). ``▫️`` is a *remaining* slot, so it is not counted.
    """
    body = strip_invisible(str(text or ""))
    if not body:
        return None
    lowered = body.lower()
    if "failed to solve" not in lowered and "unsolved captcha" not in lowered:
        return None
    return sum(body.count(mark) for mark in _STRIKE_MARKS)


class StrikeStore:
    """Per-account OwO strike counter (survives restarts)."""

    def __init__(self, base_dir: Path) -> None:
        self.path = Path(base_dir) / "config" / STRIKE_FILENAME
        self.accounts: Dict[str, Dict[str, Any]] = {}
        self.load()

    def load(self) -> None:
        try:
            if not self.path.is_file():
                return
            doc = json.loads(self.path.read_text(encoding="utf-8"))
        except Exception:
            return
        if isinstance(doc, dict) and isinstance(doc.get("accounts"), dict):
            self.accounts = {
                str(k): dict(v) for k, v in doc["accounts"].items() if isinstance(v, dict)
            }

    def save(self) -> None:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(
                json.dumps({"accounts": self.accounts}, indent=2) + "\n",
                encoding="utf-8",
            )
            os.replace(tmp, self.path)
        except Exception:
            pass

    def record(self, account: str, count: int, *, ts: Optional[float] = None) -> int:
        """Store max(known, ``count``) and return the current strike count."""
        account = str(account or "account")[:64]
        entry = self.accounts.setdefault(account, {"strikes": 0, "updated": 0})
        count = max(0, int(count))
        if count > int(entry.get("strikes") or 0):
            entry["strikes"] = count
        entry["updated"] = float(ts if ts is not None else time.time())
        self.save()
        return int(entry["strikes"])

    def get(self, account: str) -> int:
        return int((self.accounts.get(str(account)) or {}).get("strikes") or 0)

    def clear(self, account: str) -> None:
        if str(account) in self.accounts:
            self.accounts[str(account)]["strikes"] = 0
            self.save()

    def summary(self) -> Dict[str, int]:
        return {k: int(v.get("strikes") or 0) for k, v in self.accounts.items()}


# ----------------------------------------------------------------- seen markers
SEEN_FILENAME = "verify_seen.json"
SEEN_MAX_AGE_SEC = 86_400


class SeenStore:
    """Cross-process "already handled this Discord message?" marker.

    Every account runs in its own process, but they all see the same OwO
    channel messages (ban notices, verification prompts). This file makes the
    decision shared, so one ban notice produces exactly one alert.
    """

    def __init__(self, base_dir: Path, name: str = SEEN_FILENAME) -> None:
        self.path = Path(base_dir) / "data" / name
        self.entries: Dict[str, float] = {}
        self.load()

    def load(self) -> None:
        self.entries = {}
        if not self.path.is_file():
            return
        try:
            doc = json.loads(self.path.read_text(encoding="utf-8"))
        except Exception:
            return
        if not isinstance(doc, dict):
            return
        cutoff = time.time() - SEEN_MAX_AGE_SEC
        for key, value in doc.items():
            try:
                stamp = float(value)
            except (TypeError, ValueError):
                continue
            if stamp >= cutoff:
                self.entries[str(key)] = stamp

    def save(self) -> None:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps(self.entries, indent=2), encoding="utf-8")
            os.replace(tmp, self.path)
        except Exception:
            pass

    def mark(self, key: str, *, ttl: float = SEEN_MAX_AGE_SEC) -> bool:
        """Record ``key``; return True when it is *new*, False when already seen."""
        key = str(key or "")
        if not key:
            return True
        now = time.time()
        stamp = self.entries.get(key)
        if stamp is not None and (now - stamp) < max(1.0, float(ttl)):
            return False
        self.entries[key] = now
        self.save()
        return True


# ------------------------------------------------------------------- pause flag
PAUSE_FILENAME = "verifyguard_pause.json"


class PauseStore:
    """Per-account grind pause (OwO warning 5/5, ban notice, manual).

    The captcha solver is *not* blocked by this: solving is what lowers the
    warning. Only outgoing grind commands stop.
    """

    def __init__(self, base_dir: Path, name: str = PAUSE_FILENAME) -> None:
        self.path = Path(base_dir) / "data" / name
        self.accounts: Dict[str, Dict[str, Any]] = {}
        self.load()

    def load(self) -> None:
        self.accounts = {}
        if not self.path.is_file():
            return
        try:
            doc = json.loads(self.path.read_text(encoding="utf-8"))
        except Exception:
            return
        if isinstance(doc, dict):
            for name, entry in doc.items():
                if isinstance(entry, dict):
                    self.accounts[str(name)] = entry

    def save(self) -> None:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps(self.accounts, indent=2), encoding="utf-8")
            os.replace(tmp, self.path)
        except Exception:
            pass

    def pause(
        self,
        account: str,
        seconds: float,
        reason: str = "manual",
        *,
        ts: Optional[float] = None,
    ) -> Dict[str, Any]:
        account = str(account or "account")[:64]
        now = float(ts if ts is not None else time.time())
        entry = {
            "until": now + max(1.0, float(seconds)),
            "reason": str(reason or "manual")[:64],
            "since": now,
        }
        self.accounts[account] = entry
        self.save()
        return entry

    def resume(self, account: str) -> bool:
        existed = str(account) in self.accounts
        self.accounts.pop(str(account), None)
        if existed:
            self.save()
        return existed

    def info(self, account: str) -> Dict[str, Any]:
        entry = self.accounts.get(str(account)) or {}
        try:
            left = max(0, int(float(entry.get("until") or 0) - time.time()))
        except (TypeError, ValueError):
            left = 0
        return {
            "paused": left > 0,
            "remaining": left,
            "reason": str(entry.get("reason") or ""),
        }

    def remaining(self, account: str) -> int:
        return int(self.info(account)["remaining"])

    def is_paused(self, account: str) -> bool:
        return bool(self.info(account)["paused"])

    def summary(self) -> Dict[str, Dict[str, Any]]:
        return {name: self.info(name) for name in list(self.accounts)}
