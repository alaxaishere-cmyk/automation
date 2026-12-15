# This file is part of blue-toolkit.
# blue-toolkit is a fork of NeuraSelf-UwU by Routo.
#
# OwO cookie helper — bypasses Discord OAuth completely.
#
# Discord rate-limits ``/oauth2/authorize`` (HTTP 429, sometimes for ~40 min).
# When that happens the automatic captcha solver can *never* log in, so a
# challenge goes unsolved and the account gets banned. The fix is to reuse the
# owobot.com session cookie from a normal browser login instead of asking
# Discord for a new OAuth grant.
#
# Usage (run on the bot host, inside the bot directory):
#
#   python owo_cookie_tool.py --list                 # accounts + ids + cache state
#   python owo_cookie_tool.py bluex_001 "a=b; c=d"   # paste a cookie
#   python owo_cookie_tool.py --check                # how much TTL is left
#   python owo_cookie_tool.py --probe bluex_001     # is the cookie still valid?
#   python owo_cookie_tool.py --clear bluex_001      # forget one cookie
#
# Where to get the cookie: open https://owobot.com in the browser *while logged
# in as that account*, press F12 -> Application -> Storage -> Cookies ->
# https://owobot.com and copy every ``name=value`` pair as ``a=b; c=d``.
"""OwO cookie helper (OAuth-free captcha solving)."""

from __future__ import annotations

import base64
import json
import sys
import time
import urllib.request
from pathlib import Path
from typing import Any, Dict, List, Optional

BASE_DIR = Path(__file__).resolve().parent
ACCOUNTS_FILE = BASE_DIR / "config" / "accounts.json"
COOKIE_FILE = BASE_DIR / "data" / "owo_cookies.json"
COOKIE_MAX_AGE_SEC = 6 * 3600
OWO_AUTH_URL = "https://owobot.com/api/auth"
BROWSER_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)


# --------------------------------------------------------------------- accounts
def load_accounts() -> List[Dict[str, Any]]:
    if not ACCOUNTS_FILE.is_file():
        return []
    try:
        doc = json.loads(ACCOUNTS_FILE.read_text(encoding="utf-8"))
    except Exception:
        return []
    if isinstance(doc, dict):
        doc = doc.get("accounts", doc)
    if isinstance(doc, dict):  # {"1234": {...}}
        rows = []
        for key, value in doc.items():
            if isinstance(value, dict):
                value.setdefault("id", key)
                rows.append(value)
        return rows
    if isinstance(doc, list):
        return [row for row in doc if isinstance(row, dict)]
    return []


def uid_from_token(token: str) -> str:
    """A Discord token starts with base64(user_id)."""
    try:
        segment = str(token or "").split(".")[0]
        if not segment:
            return ""
        padded = segment + "=" * (-len(segment) % 4)
        value = base64.b64decode(padded).decode("utf-8", "ignore").strip()
        return value if value.isdigit() else ""
    except Exception:
        return ""


def account_name(row: Dict[str, Any]) -> str:
    for key in ("name", "username", "label", "profile", "display_name"):
        value = row.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return ""


def account_uid(row: Dict[str, Any]) -> str:
    for key in ("id", "user_id", "uid", "discord_id"):
        value = row.get(key)
        if value is not None and str(value).strip().isdigit():
            return str(value).strip()
    return uid_from_token(str(row.get("token") or ""))


def find_account(needle: str) -> Optional[Dict[str, Any]]:
    needle = (needle or "").strip().lower()
    if not needle:
        return None
    rows = load_accounts()
    for row in rows:
        if account_name(row).lower() == needle:
            return row
    for row in rows:
        if account_uid(row) == needle:
            return row
    for row in rows:  # partial match (e.g. "gabru")
        if needle in account_name(row).lower():
            return row
    return None


# ---------------------------------------------------------------------- cookies
def load_cookies() -> Dict[str, Any]:
    if not COOKIE_FILE.is_file():
        return {}
    try:
        doc = json.loads(COOKIE_FILE.read_text(encoding="utf-8"))
    except Exception:
        return {}
    return doc if isinstance(doc, dict) else {}


def save_cookies(doc: Dict[str, Any]) -> None:
    COOKIE_FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = COOKIE_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(doc, indent=2), encoding="utf-8")
    tmp.replace(COOKIE_FILE)
    try:
        COOKIE_FILE.chmod(0o600)  # live session cookie — owner only
    except Exception:
        pass


def clean_cookie(raw: str) -> str:
    """Accept "Cookie: a=b; c=d" (or a plain header dump) and normalise it."""
    text = str(raw or "").strip()
    if not text:
        return ""
    text = text.splitlines()[0].strip()
    if text.lower().startswith("cookie:"):
        text = text[7:].strip()
    pairs = []
    for chunk in text.split(";"):
        chunk = chunk.strip()
        if not chunk or "=" not in chunk:
            continue
        name, _, value = chunk.partition("=")
        name = name.strip()
        if not name:
            continue
        pairs.append(f"{name}={value.strip()}")
    return "; ".join(pairs)


def cookie_age(entry: Dict[str, Any]) -> float:
    try:
        return max(0.0, time.time() - float(entry.get("saved_at") or 0))
    except (TypeError, ValueError):
        return float("inf")


def human_ttl(seconds: float) -> str:
    if seconds <= 0:
        return "expired"
    minutes = int(seconds // 60)
    if minutes < 60:
        return f"{minutes} min"
    return f"{minutes // 60}h {minutes % 60}m"


# ------------------------------------------------------------------------ verbs
def cmd_list() -> int:
    rows = load_accounts()
    cookies = load_cookies()
    if not rows:
        print(f"no accounts found at {ACCOUNTS_FILE}")
        return 1
    print(f"{'account':22} {'uid':20} {'cookie':>12}")
    print("-" * 58)
    cached = 0
    for row in rows:
        name = account_name(row) or "?"
        uid = account_uid(row) or "?"
        entry = cookies.get(uid) if uid != "?" else None
        if entry:
            ttl = COOKIE_MAX_AGE_SEC - cookie_age(entry)
            label = human_ttl(ttl) if ttl > 0 else "expired"
            if ttl > 0:
                cached += 1
        else:
            label = "none"
        print(f"{name:22} {uid:20} {label:>12}")
    print("-" * 58)
    print(f"{cached}/{len(rows)} accounts have a live cookie (no OAuth needed)")
    return 0


def cmd_check() -> int:
    rows = load_accounts()
    cookies = load_cookies()
    by_uid = {}
    for row in rows:
        by_uid[account_uid(row)] = account_name(row) or "?"
    if not cookies:
        print("cookies: none — paste one with: python owo_cookie_tool.py <account> \"a=b; c=d\"")
        return 0
    for uid, entry in cookies.items():
        ttl = COOKIE_MAX_AGE_SEC - cookie_age(entry)
        name = by_uid.get(uid, "unknown")
        print(f"{name:22} {uid:20} {human_ttl(ttl):>10}")
    return 0


def cmd_set(needle: str, raw_cookie: str) -> int:
    row = find_account(needle)
    if row is None:
        print(f"account '{needle}' not found — run --list to see names")
        return 1
    uid = account_uid(row)
    if not uid:
        print(f"could not derive a Discord id for '{account_name(row)}' (no token?)")
        return 1
    cookie = clean_cookie(raw_cookie)
    if not cookie:
        print("cookie looks empty/invalid — use: \"name=value; name2=value2\"")
        return 1
    cookies = load_cookies()
    cookies[uid] = {"cookie": cookie, "saved_at": time.time()}
    save_cookies(cookies)
    print(f"OK  {account_name(row)} ({uid})")
    print(f"    cookie saved ({len(cookie)} chars, {cookie.count('=') and cookie.count(';') + 1} pairs)")
    print("    next solve uses this cookie — zero Discord OAuth calls")
    print("    restart the bot to pick it up:  systemctl restart neuraself-bot")
    return 0


def cmd_probe(needle: str) -> int:
    """One read-only request: does this cookie still log the account in?

    Touches owobot.com only — never discord.com/oauth2/authorize, so it cannot
    make a 429 rate limit worse.
    """
    row = find_account(needle)
    if row is None:
        print(f"account '{needle}' not found — run --list to see names")
        return 1
    uid = account_uid(row)
    entry = load_cookies().get(uid) or {}
    cookie = str(entry.get("cookie") or "")
    if not cookie:
        print(f"no cookie cached for {account_name(row)} — paste one first")
        return 1
    ttl = COOKIE_MAX_AGE_SEC - cookie_age(entry)
    print(f"cookie: {human_ttl(ttl)} left ({len(cookie)} chars)")
    request = urllib.request.Request(
        OWO_AUTH_URL,
        headers={
            "Cookie": cookie,
            "User-Agent": BROWSER_UA,
            "Accept": "application/json, text/plain, */*",
            "Referer": "https://owobot.com/captcha",
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=20) as resp:
            body = resp.read().decode("utf-8", "ignore")
            status = resp.status
    except Exception as exc:  # HTTPError carries a status too
        status = getattr(exc, "code", 0)
        body = ""
        try:
            body = exc.read().decode("utf-8", "ignore")  # type: ignore[attr-defined]
        except Exception:
            body = str(exc)
    print(f"HTTP {status}")
    if status == 200:
        try:
            doc = json.loads(body)
        except Exception:
            print("body:", body[:200])
            print("=> login OK (unparsed body)")
            return 0
        user = doc.get("user") or doc.get("data") or {}
        name = user.get("username") or user.get("name") or "?"
        captcha = doc.get("captcha") or {}
        active = bool(captcha.get("active")) or bool(captcha.get("uuid"))
        print(f"=> login OK as {name} | captcha active: {active}")
        print("   bot ab is cookie se solve kar sakta hai (OAuth zero)")
        return 0
    if status in (401, 403):
        print("=> cookie expired/invalid — dobara browser login karke paste karo")
        return 2
    print("body:", body[:200])
    return 1


def cmd_clear(needle: str) -> int:
    row = find_account(needle)
    if row is None:
        print(f"account '{needle}' not found")
        return 1
    uid = account_uid(row)
    cookies = load_cookies()
    if uid in cookies:
        cookies.pop(uid, None)
        save_cookies(cookies)
        print(f"cleared cookie for {account_name(row)} ({uid})")
    else:
        print(f"no cookie cached for {account_name(row)} ({uid})")
    return 0


def main(argv: List[str]) -> int:
    args = [a for a in argv[1:]]
    if not args or args[0] in ("-h", "--help", "help"):
        print(__doc__ or "usage: python owo_cookie_tool.py --list")
        print("  --list                 accounts + ids + cache state")
        print("  --check                cookie TTL per account")
        print("  --probe <account>      test the cookie against owobot.com")
        print("  --clear <account>      forget a cached cookie")
        print("  <account> <cookie>     paste a cookie")
        return 0
    if args[0] == "--list":
        return cmd_list()
    if args[0] == "--check":
        return cmd_check()
    if args[0] == "--probe":
        if len(args) < 2:
            print("usage: python owo_cookie_tool.py --probe <account>")
            return 1
        return cmd_probe(args[1])
    if args[0] == "--clear":
        if len(args) < 2:
            print("usage: python owo_cookie_tool.py --clear <account>")
            return 1
        return cmd_clear(args[1])
    if len(args) < 2:
        print("usage: python owo_cookie_tool.py <account> \"a=b; c=d\"")
        return 1
    return cmd_set(args[0], " ".join(args[1:]))


if __name__ == "__main__":
    sys.exit(main(sys.argv))
