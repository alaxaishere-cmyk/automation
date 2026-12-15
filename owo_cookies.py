"""OwO session-cookie vault for the NEXCORD panel.

Discord rate-limits ``/oauth2/authorize`` (HTTP 429, sometimes for ~40 minutes,
per account). While that block is active the automatic captcha solver can never
log in — so a challenge goes unsolved and the account gets banned.

The fix is to reuse the owobot.com session cookie from a normal browser login.
This module owns that vault:

* ``config/accounts.json``  → account name ⇄ Discord id
* ``data/owo_cookies.json`` → ``{uid: {"cookie": "...", "saved_at": ts}}``
  (exactly the file ``modules/owo_verify.OwOVerifier`` reads, chmod 600)

Everything here is pure/blocking and Discord-agnostic so it can be unit-tested;
the cog/modal layer only formats the results.
"""

from __future__ import annotations

import base64
import json
import os
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

COOKIE_FILENAME = "owo_cookies.json"
ACCOUNTS_FILENAME = "accounts.json"
COOKIE_MAX_AGE_SEC = 6 * 3600
OWO_AUTH_URL = "https://owobot.com/api/auth"
BROWSER_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)
MAX_COOKIE_CHARS = 4096


# ----------------------------------------------------------------------- paths
def accounts_path(base_dir: Any) -> Path:
    return Path(base_dir) / "config" / ACCOUNTS_FILENAME


def cookie_path(base_dir: Any) -> Path:
    return Path(base_dir) / "data" / COOKIE_FILENAME


# -------------------------------------------------------------------- accounts
def load_accounts(base_dir: Any) -> List[Dict[str, Any]]:
    path = accounts_path(base_dir)
    if not path.is_file():
        return []
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return []
    if isinstance(doc, dict):
        doc = doc.get("accounts", doc)
    if isinstance(doc, dict):  # {"<uid>": {...}}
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


def find_account(rows: List[Dict[str, Any]], needle: str) -> Optional[Dict[str, Any]]:
    """Match by name (exact), then uid, then partial name."""
    target = (needle or "").strip().lower()
    if not target:
        return None
    for row in rows:
        if account_name(row).lower() == target:
            return row
    for row in rows:
        if account_uid(row) == target:
            return row
    for row in rows:
        if target in account_name(row).lower():
            return row
    return None


# --------------------------------------------------------------------- cookies
def clean_cookie(raw: str) -> str:
    """Accept ``Cookie: a=b; c=d`` dumps and normalise to ``a=b; c=d``."""
    text = str(raw or "").replace("\r", " ").replace("\n", " ").strip()
    if not text:
        return ""
    if text.lower().startswith("cookie:"):
        text = text[7:].strip()
    pairs: List[str] = []
    seen = set()
    for chunk in text.split(";"):
        chunk = chunk.strip()
        if not chunk or "=" not in chunk:
            continue
        name, _, value = chunk.partition("=")
        name = name.strip()
        if not name or any(ch.isspace() for ch in name):
            continue
        if name.lower() in seen:  # last write wins
            pairs = [p for p in pairs if not p.lower().startswith(f"{name.lower()}=")]
        seen.add(name.lower())
        pairs.append(f"{name}={value.strip()}")
    return "; ".join(pairs)[:MAX_COOKIE_CHARS]


def load_cookies(base_dir: Any) -> Dict[str, Any]:
    path = cookie_path(base_dir)
    if not path.is_file():
        return {}
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {}
    return doc if isinstance(doc, dict) else {}


def save_cookies(base_dir: Any, doc: Dict[str, Any]) -> None:
    path = cookie_path(base_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(doc, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, path)
    try:
        path.chmod(0o600)  # live session cookie — owner only
    except Exception:
        pass


def cookie_age(entry: Dict[str, Any]) -> float:
    try:
        return max(0.0, time.time() - float(entry.get("saved_at") or 0))
    except (TypeError, ValueError):
        return float("inf")


def remaining_ttl(entry: Dict[str, Any]) -> int:
    return max(0, int(COOKIE_MAX_AGE_SEC - cookie_age(entry)))


def human_ttl(seconds: float) -> str:
    seconds = max(0, int(seconds))
    if seconds <= 0:
        return "expired"
    minutes = seconds // 60
    if minutes < 60:
        return f"{minutes} min"
    return f"{minutes // 60}h {minutes % 60}m"


# ------------------------------------------------------------------------ verbs
def set_cookie(base_dir: Any, account: str, raw_cookie: str) -> Dict[str, Any]:
    """Validate + store a cookie. Returns a result dict (never raises)."""
    rows = load_accounts(base_dir)
    if not rows:
        return {"ok": False, "error": f"accounts.json nahi mila ({accounts_path(base_dir)})"}
    row = find_account(rows, account)
    if row is None:
        names = ", ".join(account_name(r) for r in rows if account_name(r)) or "—"
        return {"ok": False, "error": f"account '{account}' nahi mila. Available: {names}"}
    name = account_name(row) or account
    uid = account_uid(row)
    if not uid:
        return {"ok": False, "error": f"'{name}' ka Discord id nahi mila (token missing?)"}
    cookie = clean_cookie(raw_cookie)
    if not cookie:
        return {
            "ok": False,
            "error": "cookie khaali/invalid — format: `connect.sid=s%3A...` ya poora `a=b; c=d`",
        }
    doc = load_cookies(base_dir)
    doc[uid] = {"cookie": cookie, "saved_at": time.time()}
    save_cookies(base_dir, doc)
    return {
        "ok": True,
        "account": name,
        "uid": uid,
        "cookie_len": len(cookie),
        "pairs": cookie.count(";") + 1,
    }


def clear_cookie(base_dir: Any, account: str) -> Dict[str, Any]:
    rows = load_accounts(base_dir)
    row = find_account(rows, account)
    if row is None:
        return {"ok": False, "error": f"account '{account}' nahi mila"}
    name = account_name(row) or account
    uid = account_uid(row)
    doc = load_cookies(base_dir)
    if uid not in doc:
        return {"ok": False, "error": f"'{name}' ka koi cookie cached nahi hai"}
    doc.pop(uid, None)
    save_cookies(base_dir, doc)
    return {"ok": True, "account": name, "uid": uid}


def status_rows(base_dir: Any) -> List[Dict[str, Any]]:
    """One row per account: name, uid, ttl, state (live/none/expired)."""
    rows = load_accounts(base_dir)
    cookies = load_cookies(base_dir)
    out: List[Dict[str, Any]] = []
    for row in rows:
        name = account_name(row) or "?"
        uid = account_uid(row) or ""
        entry = cookies.get(uid) if uid else None
        if entry:
            ttl = remaining_ttl(entry)
            state = "live" if ttl > 0 else "expired"
        else:
            ttl, state = 0, "none"
        out.append({"name": name, "uid": uid or "?", "ttl": ttl, "state": state})
    return out


def status_text(base_dir: Any) -> Tuple[str, int]:
    """Panel/DM friendly multi-line report + count of live cookies."""
    rows = status_rows(base_dir)
    if not rows:
        return (f"accounts.json nahi mila: `{accounts_path(base_dir)}`", 0)
    icons = {"live": "✅", "expired": "❌", "none": "⚪"}
    lines = []
    live = 0
    for row in rows:
        if row["state"] == "live":
            live += 1
            ttl_txt = human_ttl(row["ttl"])
        else:
            ttl_txt = "—" if row["state"] == "none" else "expired"
        lines.append(f"{icons[row['state']]} `{row['name']}` — {ttl_txt}")
    return ("\n".join(lines), live)


def probe_cookie(raw_cookie: str, timeout: float = 20.0) -> Dict[str, Any]:
    """One read-only request to owobot.com — never the OAuth authorize route."""
    cookie = clean_cookie(raw_cookie)
    if not cookie:
        return {"ok": False, "status": 0, "error": "cookie khaali hai"}
    request = urllib.request.Request(
        OWO_AUTH_URL,
        headers={
            "Cookie": cookie,
            "User-Agent": BROWSER_UA,
            "Accept": "application/json, text/plain, */*",
            "Referer": "https://owobot.com/captcha",
        },
    )
    status = 0
    body = ""
    try:
        with urllib.request.urlopen(request, timeout=timeout) as resp:
            status = int(getattr(resp, "status", 200) or 200)
            body = resp.read().decode("utf-8", "ignore")
    except urllib.error.HTTPError as exc:
        status = int(getattr(exc, "code", 0) or 0)
        try:
            body = exc.read().decode("utf-8", "ignore")
        except Exception:
            body = str(exc)
    except Exception as exc:
        return {"ok": False, "status": 0, "error": f"network: {exc}"}

    if status == 200:
        username = ""
        captcha_active = False
        try:
            doc = json.loads(body)
            user = doc.get("user") if isinstance(doc, dict) else None
            if not isinstance(user, dict):
                user = doc.get("data") if isinstance(doc, dict) else None
            if isinstance(user, dict):
                username = str(user.get("username") or user.get("name") or "")
            captcha = doc.get("captcha") if isinstance(doc, dict) else None
            if isinstance(captcha, dict):
                captcha_active = bool(captcha.get("active")) or bool(captcha.get("uuid"))
        except Exception:
            pass
        return {
            "ok": True,
            "status": status,
            "username": username,
            "captcha_active": captcha_active,
        }
    if status in (401, 403):
        snippet = body[:120].replace("\n", " ")
        return {"ok": False, "status": status, "error": f"cookie expired/invalid ({snippet})"}
    return {"ok": False, "status": status, "error": f"HTTP {status}: {body[:120]}"}


def paste_and_probe(base_dir: Any, account: str, raw_cookie: str) -> Dict[str, Any]:
    """Store → probe → roll back when the cookie is dead. Returns a summary."""
    result = set_cookie(base_dir, account, raw_cookie)
    if not result.get("ok"):
        return result
    probe = probe_cookie(raw_cookie)
    result["probe"] = probe
    if probe.get("ok"):
        result["message"] = "login OK"
        return result
    if probe.get("status") in (401, 403):
        clear_cookie(base_dir, account)
        result["ok"] = False
        result["rolled_back"] = True
        result["error"] = "cookie expired/invalid — kuch save nahi hua, dobara copy karo"
        return result
    # Network hiccup: keep the cookie, the bot may still succeed later.
    result["warn"] = f"probe fail ({probe.get('error', 'unknown')}) — cookie save hai, bot try karega"
    return result
