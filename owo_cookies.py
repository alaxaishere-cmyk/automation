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
DEFAULT_COOKIE_MAX_AGE_H = 24.0


def cookie_ttl_sec() -> int:
    """Cookie kitni der "valid" maani jaye.

    Pehle 6h hardcoded tha — cookie alive hone ke baad bhi engine use chhod
    deta tha aur OAuth (429/block) par chala jata tha. Ab ``OWO_COOKIE_MAX_AGE_H``
    (default 24h, max 30 din) se control hota hai. Sliding TTL ke saath —
    ``touch_cookie`` har successful use par ``saved_at`` aage badha deta hai.
    """
    raw = str(os.getenv("OWO_COOKIE_MAX_AGE_H", "") or "").strip()
    try:
        hours = float(raw) if raw else DEFAULT_COOKIE_MAX_AGE_H
    except ValueError:
        hours = DEFAULT_COOKIE_MAX_AGE_H
    hours = max(1.0, min(24.0 * 30, hours))
    return int(hours * 3600)


COOKIE_MAX_AGE_SEC = cookie_ttl_sec()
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
    """Cookie ki "umar". OwO ne reject kiya ho to turant ``inf`` (expired).

    Pehle sirf ``saved_at`` dekha jata tha — 401/403 ke baad bhi cookie
    24h tak "live" dikhti thi aur account chup-chaap fail karta rehta tha.
    """
    if entry.get("invalid_at"):
        return float("inf")
    try:
        return max(0.0, time.time() - float(entry.get("saved_at") or 0))
    except (TypeError, ValueError):
        return float("inf")


#: Probe statuses jinka matlab "cookie mar chuki hai" (OwO ne khud reject kiya).
COOKIE_DEAD_STATUSES = (401, 403)


def apply_probe(
    entry: Optional[Dict[str, Any]], probe: Dict[str, Any], now: Optional[float] = None
) -> Dict[str, Any]:
    """Cookie entry ko ek live probe ke hisaab se update karo (pure function).

    - ``ok`` → sliding TTL: ``saved_at`` aage, invalid marks saaf
    - ``401/403`` → cookie **dead**, ``invalid_at`` set (turant expired)
    - network blip → sirf ``last_probe`` me fail likho, TTL mat chhedo
    """
    at = float(now or time.time())
    out = dict(entry or {})
    probe = dict(probe or {})
    ok = bool(probe.get("ok"))
    status = int(probe.get("status") or 0)
    error = str(probe.get("error") or "")
    out["last_probe"] = {
        "at": at,
        "ok": ok,
        "status": status,
        "error": error,
        "username": str(probe.get("username") or ""),
    }
    if ok:
        out["saved_at"] = at
        out["last_ok"] = at
        for key in ("invalid_at", "invalid_status", "invalid_reason"):
            out.pop(key, None)
        return out
    if status in COOKIE_DEAD_STATUSES:
        out["invalid_at"] = at
        out["invalid_status"] = status
        out["invalid_reason"] = error or f"http_{status}"
    return out


def remaining_ttl(entry: Dict[str, Any]) -> int:
    age = cookie_age(entry)
    if age == float("inf"):  # dead cookie (OwO ne reject kiya)
        return 0
    return max(0, int(cookie_ttl_sec() - age))


def touch_cookie(base_dir: Any, account: str, at: Optional[float] = None) -> Dict[str, Any]:
    """Sliding TTL — cookie kaam kar rahi hai to ``saved_at`` aage badhao.

    Panel/cron isse call karta hai jab live probe (``probe_cookie``) pass ho.
    Isse cookie apni asli OwO validity tak chalti hai, fixed window tak nahi.
    """
    rows = load_accounts(base_dir)
    row = find_account(rows, account)
    if row is None:
        return {"ok": False, "error": f"account '{account}' nahi mila"}
    uid = account_uid(row)
    doc = load_cookies(base_dir)
    entry = doc.get(uid)
    if not isinstance(entry, dict) or not entry.get("cookie"):
        return {"ok": False, "error": "is account ka koi cached cookie nahi hai"}
    stamp = float(at or time.time())
    entry["saved_at"] = stamp
    entry["touched_at"] = time.time()
    entry["last_ok"] = stamp
    for key in ("invalid_at", "invalid_status", "invalid_reason"):
        entry.pop(key, None)
    doc[uid] = entry
    save_cookies(base_dir, doc)
    return {
        "ok": True,
        "account": account_name(row) or account,
        "uid": uid,
        "ttl": remaining_ttl(entry),
    }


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
        probe: Dict[str, Any] = {}
        reason = ""
        if entry:
            ttl = remaining_ttl(entry)
            probe = dict(entry.get("last_probe") or {})
            if entry.get("invalid_at"):
                state = "dead"
                reason = str(entry.get("invalid_reason") or "OwO ne reject kiya")
            else:
                state = "live" if ttl > 0 else "expired"
        else:
            ttl, state = 0, "none"
        out.append(
            {
                "name": name,
                "uid": uid or "?",
                "ttl": ttl,
                "state": state,
                "probe": probe,
                "reason": reason,
            }
        )
    return out


def status_text(base_dir: Any) -> Tuple[str, int]:
    """Panel/DM friendly multi-line report + count of live cookies."""
    rows = status_rows(base_dir)
    if not rows:
        return (f"accounts.json nahi mila: `{accounts_path(base_dir)}`", 0)
    icons = {"live": "✅", "expired": "❌", "dead": "💀", "none": "⚪"}
    lines = []
    live = 0
    for row in rows:
        if row["state"] == "live":
            live += 1
            ttl_txt = human_ttl(row["ttl"])
        elif row["state"] == "none":
            ttl_txt = "—"
        elif row["state"] == "dead":
            ttl_txt = f"dead — {row.get('reason') or 'OwO reject'}"
        else:
            ttl_txt = "expired"
        probe = row.get("probe") or {}
        probe_txt = ""
        if probe.get("at"):
            age = human_ttl(time.time() - float(probe["at"]))
            mark = "✅" if probe.get("ok") else "❌"
            detail = ""
            if not probe.get("ok"):
                detail = f" ({probe.get('status') or probe.get('error') or 'fail'})"
            probe_txt = f" · probe {mark} {age} pehle{detail}"
        lines.append(f"{icons[row['state']]} `{row['name']}` — {ttl_txt}{probe_txt}")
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


# ------------------------------------------------------------------- policy
# ``data/owo_cookie_policy.json`` is the hand-shake between the panel (this
# module, controller side) and the guard inside NeuraSelf
# (``modules/owo_verify.OwOVerifier``). One entry per Discord id:
#
#   {"<uid>": {"mode": "auto"|"oauth"|"stop", "set_at": ts, "account": "..."}}
#
#   auto  → normal behaviour (cookie first, OAuth only if it is missing)
#   oauth → operator chose "grind chalu rakho" — skip the cached cookie and
#           take the old OAuth route (Discord may still answer 429)
#   stop  → operator chose "band karo" — the guard leaves this account alone
#
# ``stop``/``oauth`` expire after POLICY_MAX_AGE_SEC so a forgotten choice can
# never silence an account forever.
POLICY_FILENAME = "owo_cookie_policy.json"
PROMPT_FILENAME = "cookie_prompts.json"
POLICY_MODES = ("auto", "oauth", "stop")
POLICY_MAX_AGE_SEC = 12 * 3600


def policy_path(base_dir: Any) -> Path:
    return Path(base_dir) / "data" / POLICY_FILENAME


def prompt_state_path(base_dir: Any) -> Path:
    return Path(base_dir) / "data" / PROMPT_FILENAME


def _read_json_dict(path: Path) -> Dict[str, Any]:
    if not path.is_file():
        return {}
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {}
    return doc if isinstance(doc, dict) else {}


def _write_json_dict(path: Path, doc: Dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(doc, indent=2), encoding="utf-8")
    try:
        os.chmod(tmp, 0o600)  # operator decisions — owner only
    except Exception:
        pass
    tmp.replace(path)


def load_policy(base_dir: Any) -> Dict[str, Any]:
    return _read_json_dict(policy_path(base_dir))


def save_policy(base_dir: Any, doc: Dict[str, Any]) -> None:
    _write_json_dict(policy_path(base_dir), doc)


def policy_for_uid(base_dir: Any, uid: str, now: Optional[float] = None) -> Dict[str, Any]:
    """Effective policy for one account (stale choices fall back to ``auto``)."""
    entry = load_policy(base_dir).get(str(uid or "").strip())
    if not isinstance(entry, dict):
        return {"mode": "auto", "set_at": 0.0, "account": ""}
    mode = str(entry.get("mode") or "auto").lower()
    if mode not in POLICY_MODES:
        mode = "auto"
    try:
        set_at = float(entry.get("set_at") or 0)
    except (TypeError, ValueError):
        set_at = 0.0
    stamp = time.time() if now is None else now
    if mode != "auto" and set_at and (stamp - set_at) > POLICY_MAX_AGE_SEC:
        mode = "auto"
    return {
        "mode": mode,
        "set_at": set_at,
        "account": str(entry.get("account") or ""),
        "by": entry.get("by"),
    }


def set_policy(
    base_dir: Any, account: str, mode: str, by: Any = None
) -> Dict[str, Any]:
    """Store the operator's Accept/Reject choice for one account."""
    mode = str(mode or "").lower().strip()
    if mode not in POLICY_MODES:
        return {"ok": False, "error": f"mode '{mode}' invalid (auto|oauth|stop)"}
    rows = load_accounts(base_dir)
    row = find_account(rows, account)
    if row is None:
        return {"ok": False, "error": f"account '{account}' nahi mila"}
    uid = account_uid(row)
    name = account_name(row) or str(account)
    if not uid:
        return {"ok": False, "error": f"'{name}' ka Discord id nahi mila (token missing?)"}
    doc = load_policy(base_dir)
    if mode == "auto":
        doc.pop(uid, None)
    else:
        doc[uid] = {
            "mode": mode,
            "set_at": time.time(),
            "account": name,
            "by": str(by or ""),
        }
    save_policy(base_dir, doc)
    return {"ok": True, "uid": uid, "account": name, "mode": mode}


def clear_policy(base_dir: Any, account: str) -> Dict[str, Any]:
    """Forget the decision — called when a fresh cookie is pasted."""
    rows = load_accounts(base_dir)
    row = find_account(rows, account)
    uid = account_uid(row) if row else str(account or "").strip()
    doc = load_policy(base_dir)
    if uid and uid in doc:
        doc.pop(uid, None)
        save_policy(base_dir, doc)
        return {"ok": True, "uid": uid, "account": account_name(row) if row else uid}
    return {"ok": False, "error": "koi policy set nahi thi"}


def policy_summary(base_dir: Any) -> List[Dict[str, str]]:
    """Only the accounts with a non-default choice (for the status card)."""
    out: List[Dict[str, str]] = []
    for uid in load_policy(base_dir):
        state = policy_for_uid(base_dir, uid)
        if state["mode"] == "auto":
            continue
        out.append({"uid": uid, "mode": state["mode"], "account": state["account"] or uid})
    return out


def expiring_accounts(
    base_dir: Any, threshold_sec: int = 1800, include_missing: bool = True
) -> List[Dict[str, Any]]:
    """Accounts whose cached cookie expires within ``threshold_sec``.

    Expired cookies are included (``state='expired'``) because the guard is
    already falling back to OAuth for them. ``include_missing`` also reports
    accounts with **no** cookie at all (``state='none'``) — those are the ones
    that hit ``oauth_429`` and need a paste or an Accept/Reject decision.
    Accounts the operator already decided about are skipped so nobody gets
    nagged twice.
    """
    try:
        threshold = max(0, int(threshold_sec))
    except (TypeError, ValueError):
        threshold = 1800
    rows = load_accounts(base_dir)
    cookies = load_cookies(base_dir)
    out: List[Dict[str, Any]] = []
    now = time.time()
    for row in rows:
        name = account_name(row) or "?"
        uid = account_uid(row)
        entry = cookies.get(uid) if uid else None
        if not isinstance(entry, dict):
            if not include_missing or not uid:
                continue
            if policy_for_uid(base_dir, uid, now=now)["mode"] != "auto":
                continue
            out.append(
                {"name": name, "uid": uid, "ttl": 0, "saved_at": 0.0, "state": "none"}
            )
            continue
        ttl = remaining_ttl(entry)
        if ttl > threshold:
            continue
        if policy_for_uid(base_dir, uid, now=now)["mode"] != "auto":
            continue
        try:
            saved_at = float(entry.get("saved_at") or 0)
        except (TypeError, ValueError):
            saved_at = 0.0
        out.append(
            {
                "name": name,
                "uid": uid,
                "ttl": ttl,
                "saved_at": saved_at,
                "state": "live" if ttl > 0 else "expired",
            }
        )
    out.sort(key=lambda item: item["ttl"])
    return out


# --------------------------------------------------------------- prompt state
def load_prompt_state(base_dir: Any) -> Dict[str, Any]:
    return _read_json_dict(prompt_state_path(base_dir))


def save_prompt_state(base_dir: Any, doc: Dict[str, Any]) -> None:
    _write_json_dict(prompt_state_path(base_dir), doc)


def needs_prompt(
    state_entry: Any,
    cookie_saved_at: float,
    now: float,
    resend_sec: float = 3 * 3600,
) -> bool:
    """DM once per cookie generation, plus at most one reminder per window."""
    if not isinstance(state_entry, dict):
        return True
    try:
        prompted_for = float(state_entry.get("prompted_for") or 0)
        last_at = float(state_entry.get("last_at") or 0)
    except (TypeError, ValueError):
        return True
    try:
        saved = float(cookie_saved_at or 0)
    except (TypeError, ValueError):
        saved = 0.0
    if abs(prompted_for - saved) > 1.0:  # naya cookie → dobara poochho
        return True
    return (float(now) - last_at) >= max(0.0, float(resend_sec))


# --------------------------------------------------------------- grind pause
# ``data/verifyguard_pause.json`` is owned by NeuraSelf
# (``modules.verify_guard.PauseStore``) and is keyed by *account name*, not uid.
# Reject → pause that one account (grind commands stop, captcha solving still
# runs, which is what lowers an OwO warning). Accept / naya cookie → resume.
PAUSE_FILENAME = "verifyguard_pause.json"


def pause_path(base_dir: Any) -> Path:
    return Path(base_dir) / "data" / PAUSE_FILENAME


def pause_account(
    base_dir: Any,
    account: str,
    seconds: float = 24 * 3600,
    reason: str = "operator: cookie expired",
) -> Dict[str, Any]:
    rows = load_accounts(base_dir)
    row = find_account(rows, account)
    name = account_name(row) if row else str(account or "").strip()
    if not name:
        return {"ok": False, "error": "account name nahi mila"}
    doc = _read_json_dict(pause_path(base_dir))
    now = time.time()
    doc[name] = {
        "until": now + max(60.0, float(seconds)),
        "reason": str(reason)[:64],
        "since": now,
    }
    _write_json_dict(pause_path(base_dir), doc)
    return {"ok": True, "account": name, "until": doc[name]["until"]}


def resume_account(base_dir: Any, account: str) -> Dict[str, Any]:
    rows = load_accounts(base_dir)
    row = find_account(rows, account)
    name = account_name(row) if row else str(account or "").strip()
    if not name:
        return {"ok": False, "error": "account name nahi mila"}
    doc = _read_json_dict(pause_path(base_dir))
    removed = doc.pop(name, None) is not None
    if removed:
        _write_json_dict(pause_path(base_dir), doc)
    return {"ok": True, "account": name, "resumed": removed}
