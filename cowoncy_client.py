"""Panel ↔ engine bridge for Cowoncy (``!stock`` / ``!give``).

The engine (blue-toolkit) is the only process that can act *as* the accounts.
The panel cannot poke its RAM, so both sides talk through a tiny file queue:

    <neuraself dir>/data/remote/<id>.req.json   ← panel likhta hai
    <neuraself dir>/data/remote/<id>.res.json   ← engine jawab deta hai

No ports, no tokens in URLs, restart-safe. Everything here is pure/sync except
the optional auto-join helpers; the Discord layer lives in ``bot.py``.
"""

from __future__ import annotations

import json
import os
import re
import time
import uuid
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Sequence, Set, Tuple

STATS_FILENAME = "stats.json"
REMOTE_DIRNAME = ("data", "remote")

DEFAULT_RESERVE = 1_000
DEFAULT_MAX_TOTAL = 5_000_000
DEFAULT_MIN_GIVE = 10
DEFAULT_GIVE_DELAY_SEC = 8.0
DEFAULT_MAX_STEPS = 20

INVITE_RE = re.compile(r"([a-zA-Z0-9\-_]{2,32})")


# ------------------------------------------------------------------- paths
def remote_dir(base_dir: Any) -> Path:
    return Path(base_dir).joinpath(*REMOTE_DIRNAME)


def stats_path(base_dir: Any) -> Path:
    return Path(base_dir) / "data" / STATS_FILENAME


def _read_json(path: Path) -> Dict[str, Any]:
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {}
    return doc if isinstance(doc, dict) else {}


# ---------------------------------------------------------------- balances
# `data/stats.json` me last-known cash per account hota hai. Uska
# `last_cash_update` purana ho sakta hai — us par bharosa karna `!stock` ko
# jhootha bana deta tha ("13 active" jabki data mahino purana).
STALE_HOURS = 6.0


def stats_uids(base_dir: Any) -> Set[str]:
    """``stats.json`` me jinke records hain (purane accounts bhi)."""
    return {str(uid) for uid in _read_json(stats_path(base_dir))}


def read_balances(
    base_dir: Any,
    names: Optional[Dict[str, str]] = None,
    *,
    only_uids: Optional[Set[str]] = None,
    stale_hours: float = STALE_HOURS,
    now: Optional[float] = None,
) -> List[Dict[str, Any]]:
    """Last-known balances + sach me stale hai ya nahi.

    ``only_uids`` diya to sirf wahi accounts (panel ke configured accounts),
    warna purane/foreign records bhi aa jate hain — jo `!stock` ko galat
    total dikhate the.
    """
    names = names or {}
    now = time.time() if now is None else float(now)
    limit_sec = max(0.0, float(stale_hours)) * 3600.0
    doc = _read_json(stats_path(base_dir))
    rows: List[Dict[str, Any]] = []
    for uid, entry in doc.items():
        if not isinstance(entry, dict):
            continue
        uid = str(uid)
        if only_uids is not None and uid not in only_uids:
            continue
        cash = entry.get("current_cash")
        has_data = cash is not None
        if cash is None:
            cash = entry.get("cash")
            has_data = cash is not None
        try:
            value = max(0, int(cash or 0))
        except (TypeError, ValueError):
            value = 0
        try:
            updated = float(entry.get("last_cash_update") or 0.0)
        except (TypeError, ValueError):
            updated = 0.0
        stale = (updated <= 0) or (limit_sec and (now - updated) > limit_sec)
        rows.append(
            {
                "uid": uid,
                "name": str(names.get(uid) or entry.get("username") or uid),
                "cash": value,
                "has_data": bool(has_data),
                "updated": updated,
                "stale": bool(stale),
            }
        )
    rows.sort(key=lambda row: row["cash"], reverse=True)
    return rows


def balance_rows(
    base_dir: Any,
    names: Optional[Dict[str, str]] = None,
    *,
    stale_hours: float = STALE_HOURS,
    now: Optional[float] = None,
) -> List[Dict[str, Any]]:
    """Configured accounts ke rows — jinka stats nahi unke liye ``— (no data)``."""
    names = names or {}
    found = {
        row["uid"]: row
        for row in read_balances(
            base_dir, names, only_uids=set(names) or None, stale_hours=stale_hours, now=now
        )
    }
    rows: List[Dict[str, Any]] = []
    for uid, name in names.items():
        row = found.get(uid)
        if row is None:
            row = {
                "uid": uid,
                "name": name,
                "cash": 0,
                "has_data": False,
                "updated": 0.0,
                "stale": True,
            }
        rows.append(row)
    rows.sort(key=lambda row: (row.get("has_data", False), row["cash"]), reverse=True)
    return rows


def hidden_records(base_dir: Any, names: Optional[Dict[str, str]] = None) -> int:
    """``stats.json`` me pade purane accounts (configured list se bahar)."""
    known = set(names or {})
    if not known:
        return 0
    return len(stats_uids(base_dir) - known)


def total(rows: Sequence[Dict[str, Any]]) -> int:
    try:
        return sum(max(0, int(row.get("cash") or 0)) for row in rows)
    except (TypeError, ValueError):
        return 0


def account_names(accounts: Sequence[Dict[str, Any]]) -> Dict[str, str]:
    """``accounts.json`` rows → ``{uid: name}``."""
    out: Dict[str, str] = {}
    for row in accounts or []:
        token = str(row.get("token") or "")
        uid = str(row.get("id") or row.get("user_id") or "")
        if not uid and token:
            uid = _uid_from_token(token)
        name = str(row.get("name") or "").strip()
        if uid and name:
            out[uid] = name
    return out


def _uid_from_token(token: str) -> str:
    try:
        import base64

        segment = str(token or "").split(".")[0]
        padded = segment + "=" * (-len(segment) % 4)
        value = base64.b64decode(padded).decode("utf-8", "ignore").strip()
        return value if value.isdigit() else ""
    except Exception:
        return ""


def uid_from_token(token: str) -> str:
    """Public alias — account token ka pehla segment Discord user id hota hai."""
    return _uid_from_token(token)


def token_for_uid(accounts: Sequence[Dict[str, Any]], uid: str) -> str:
    uid = str(uid or "").strip()
    for row in accounts or []:
        token = str(row.get("token") or "")
        row_uid = str(row.get("id") or row.get("user_id") or "") or _uid_from_token(token)
        if row_uid == uid:
            return token
    return ""


def name_for_uid(accounts: Sequence[Dict[str, Any]], uid: str) -> str:
    """``accounts.json`` se account ka naam (card/notes me dikhane ke liye)."""
    uid = str(uid or "").strip()
    for row in accounts or []:
        token = str(row.get("token") or "")
        row_uid = str(row.get("id") or row.get("user_id") or "") or _uid_from_token(token)
        if row_uid == uid:
            return str(row.get("name") or row.get("username") or "")
    return ""


def accounts_summary(accounts: Sequence[Dict[str, Any]], limit: int = 8) -> str:
    """Accounts ke naam ek line me — card me "kaun kaun add hai" dikhane ke liye."""
    names = [str(row.get("name") or row.get("username") or "") for row in accounts or []]
    names = [name for name in names if name]
    if not names:
        return "koi account nahi"
    shown = ", ".join(f"`{name}`" for name in names[:limit])
    return shown + (f" +{len(names) - limit} more" if len(names) > limit else "")


# ------------------------------------------------------------------- queue
def submit_request(base_dir: Any, payload: Dict[str, Any]) -> str:
    """Write a request for the engine; returns the request id."""
    rid = uuid.uuid4().hex[:12]
    folder = remote_dir(base_dir)
    folder.mkdir(parents=True, exist_ok=True)
    doc = dict(payload or {})
    doc["id"] = rid
    doc["created_at"] = time.time()
    tmp = folder / f"{rid}.req.json.tmp"
    tmp.write_text(json.dumps(doc, indent=2), encoding="utf-8")
    tmp.replace(folder / f"{rid}.req.json")
    return rid


def fetch_result(base_dir: Any, rid: str) -> Optional[Dict[str, Any]]:
    path = remote_dir(base_dir) / f"{rid}.res.json"
    if not path.is_file():
        return None
    doc = _read_json(path)
    return doc or None


def clear_result(base_dir: Any, rid: str) -> None:
    for suffix in (".res.json", ".req.json", ".claimed"):
        try:
            (remote_dir(base_dir) / f"{rid}{suffix}").unlink(missing_ok=True)
        except Exception:
            pass


def pending_request(base_dir: Any, rid: str) -> bool:
    folder = remote_dir(base_dir)
    return (folder / f"{rid}.req.json").is_file() or (folder / f"{rid}.claimed").is_file()


# ----------------------------------------------------------------- planning
def plan_give(
    balances: Sequence[Dict[str, Any]],
    amount: int,
    *,
    reserve: int = DEFAULT_RESERVE,
    max_total: int = DEFAULT_MAX_TOTAL,
    min_give: int = DEFAULT_MIN_GIVE,
    exclude: Sequence[str] = (),
    max_steps: int = DEFAULT_MAX_STEPS,
) -> Dict[str, Any]:
    """Greedy plan: har account jitna de sakta hai, baaki agli id se."""
    skip = {str(uid) for uid in exclude or ()}
    try:
        requested = max(0, int(amount))
    except (TypeError, ValueError):
        requested = 0
    capped = False
    if max_total and requested > int(max_total):
        requested = int(max_total)
        capped = True

    steps: List[Dict[str, Any]] = []
    remaining = requested
    ordered = sorted(
        (row for row in balances or [] if str(row.get("uid")) not in skip),
        key=lambda row: int(row.get("cash") or 0),
        reverse=True,
    )
    for row in ordered:
        if remaining <= 0 or len(steps) >= int(max_steps or 0 or 10_000):
            break
        try:
            cash = max(0, int(row.get("cash") or 0))
        except (TypeError, ValueError):
            cash = 0
        spare = cash - max(0, int(reserve))
        if spare < min_give:
            continue
        take = min(spare, remaining)
        if take < min_give:
            continue
        steps.append(
            {
                "uid": str(row.get("uid") or ""),
                "name": str(row.get("name") or row.get("uid") or "account"),
                "amount": int(take),
                "balance": cash,
            }
        )
        remaining -= take

    total_planned = sum(step["amount"] for step in steps)
    return {
        "steps": steps,
        "total": total_planned,
        "shortfall": max(0, requested - total_planned),
        "capped": capped,
        "requested": requested,
        "truncated": bool(remaining > 0 and len(steps) >= int(max_steps or 0)),
    }


def format_amount(value: Any) -> str:
    try:
        return f"{int(value):,}"
    except (TypeError, ValueError):
        return "0"


def parse_target(raw: str) -> str:
    """``<@123>`` / ``<@!123>`` / ``123`` / ``@user#1234`` → ``"123"``."""
    text = str(raw or "").strip()
    if not text:
        return ""
    match = re.search(r"<@!?(\d{15,25})>", text)
    if match:
        return match.group(1)
    match = re.search(r"(\d{15,25})", text)
    if match:
        return match.group(1)
    return ""


def parse_invite(raw: str) -> str:
    text = str(raw or "").strip()
    match = re.search(
        r"(?:discord(?:app)?\.com/invite|discord\.gg|discord\.me)/([a-zA-Z0-9\-_]{2,32})",
        text,
        re.IGNORECASE,
    )
    if match:
        return match.group(1)
    if " " not in text and "/" not in text and INVITE_RE.fullmatch(text):
        return text
    return ""


# --------------------------------------------------------- auto-join helpers
def auth_header(token: str, bot_auth: bool = False) -> str:
    """Discord header value — bot token ke liye **`Bot <token>`** prefix zaroori.

    Bina prefix ke Discord har bot-token call par ``401 Unauthorized`` deta hai
    (isliye invite/DM/membership sab fail ho rahe the). User tokens ko prefix
    nahi chahiye — unhe waise hi bhejna hai.
    """
    value = str(token or "").strip()
    if not value:
        return ""
    if bot_auth and not value.lower().startswith(("bot ", "bearer ")):
        return f"Bot {value}"
    return value


async def _request(
    method: str,
    url: str,
    token: str,
    *,
    timeout: float = 20.0,
    payload: Optional[Dict[str, Any]] = None,
    bot_auth: bool = False,
) -> Tuple[int, str]:
    try:
        import aiohttp
    except Exception:  # pragma: no cover
        return 0, "aiohttp missing"
    headers = {
        "Authorization": auth_header(token, bot_auth),
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
            "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
        ),
        "Accept": "application/json",
        "Content-Type": "application/json",
    }
    try:
        client_timeout = aiohttp.ClientTimeout(total=timeout)
        async with aiohttp.ClientSession(timeout=client_timeout) as session:
            async with session.request(
                method, url, headers=headers, json=payload if payload is not None else {}
            ) as resp:
                return int(resp.status), await resp.text()
    except Exception as exc:
        return 0, f"network: {exc}"


def classify_status(status: int, body: str) -> str:
    """Discord membership/join response → short state string."""
    if status in (200, 201, 204):
        return "ok"
    if status == 404:
        return "not_found"
    if status == 401:
        return "invalid_token"
    if status == 429:
        return "rate_limited"
    if status == 403:
        lowered = str(body or "").lower()
        if "verif" in lowered:
            return "verification_required"
        return "forbidden"
    return f"http_{status}"


JOIN_ERROR_TEXT = {
    "target_missing": "Target ID samajh nahi aayi — `!give 500 @user` format use karo.",
    "guild_unknown": "Server ki ID nahi mili — command usi server ke channel me chalao jahan give karna hai.",
    "no_token": "Is target ka token Accounts me nahi hai — auto-join ke liye token zaroori hai.",
    "invite_failed": "Invite nahi ban payi.",
    "unverified": "Membership verify nahi ho payi (bot me GUILD_MEMBERS intent nahi) — give try kiya ja raha hai.",
    "not_found": "Invite expire ho gaya ya target user exist nahi karta.",
    "invalid_token": "Target ka token invalid/expired hai — naya token daalo.",
    "rate_limited": "Discord ne rate-limit kiya — 10-15 min baad try karo.",
    "verification_required": "Target account par verification/captcha aa gaya — browser se solve karo.",
    "forbidden": "Bot ko **Create Invite** permission nahi mili us channel me.",
}


def join_error_text(reason: Any) -> str:
    """Engine/Discord reason → operator ke liye seedha message."""
    text = str(reason or "").strip()
    if not text:
        return "Target ko server me join nahi karaya ja saka."
    if text in JOIN_ERROR_TEXT:
        return JOIN_ERROR_TEXT[text]
    if text.startswith("http_"):
        return f"Discord ne error diya ({text[5:]}) — thodi der baad try karo."
    return text


async def guild_id_for_channel(bot_token: str, channel_id: str) -> str:
    status, body = await _request(
        "GET",
        f"https://discord.com/api/v9/channels/{channel_id}",
        bot_token,
        bot_auth=True,
    )
    if status != 200:
        return ""
    try:
        doc = json.loads(body)
    except Exception:
        return ""
    return str(doc.get("guild_id") or "") if isinstance(doc, dict) else ""


MEMBER_URL = "https://discord.com/api/v9/guilds/{guild}/members/{uid}"

MEMBER = "member"
NOT_MEMBER = "not_member"
UNKNOWN = "unknown"


async def is_member(bot_token: str, guild_id: str, uid: str) -> bool:
    """Purana bool helper — sirf 200 par True (unverified ko False maanta hai)."""
    status, _ = await _request(
        "GET", MEMBER_URL.format(guild=guild_id, uid=uid), bot_token, bot_auth=True
    )
    return status == 200


async def member_state(
    bot_token: str,
    guild_id: str,
    uid: str,
    user_tokens: Sequence[str] = (),
) -> str:
    """``member`` / ``not_member`` / ``unknown``.

    Bot token se Get Member sirf tab chalta hai jab bot me **GUILD_MEMBERS**
    privileged intent ON ho — warna Discord 403 deta hai. Pehle bot token se
    try, phir (403/unknown par) engine ke user tokens se — user token ko intent
    ki zaroorat nahi hoti.
    """
    if not guild_id or not uid:
        return UNKNOWN

    url = MEMBER_URL.format(guild=guild_id, uid=uid)
    status, _ = await _request("GET", url, bot_token, bot_auth=True)
    if status == 200:
        return MEMBER
    if status == 404:
        return NOT_MEMBER

    for token in [str(t or "").strip() for t in user_tokens][:3]:
        if not token:
            continue
        status, _ = await _request("GET", url, token)
        if status == 200:
            return MEMBER
        if status == 404:
            return NOT_MEMBER
    return UNKNOWN


async def create_invite(
    token: str,
    channel_id: str,
    *,
    max_age: int = 86400,
    uses: int = 0,
    bot_auth: bool = True,
) -> str:
    """Invite banao — bot token (``Bot`` prefix) ya user token, dono chalke."""
    status, body = await _request(
        "POST",
        f"https://discord.com/api/v9/channels/{channel_id}/invites",
        token,
        payload={"max_age": int(max_age), "max_uses": int(uses), "unique": False},
        bot_auth=bot_auth,
    )
    if status not in (200, 201):
        return ""
    try:
        doc = json.loads(body)
    except Exception:
        return ""
    return str(doc.get("code") or "") if isinstance(doc, dict) else ""


async def join_invite(user_token: str, code: str) -> str:
    status, body = await _request(
        "POST", f"https://discord.com/api/v9/invites/{code}", user_token
    )
    return classify_status(status, body)


async def ensure_member(
    bot_token: str,
    channel_id: str,
    target_uid: str,
    target_token: str,
    *,
    guild_id: str = "",
    user_tokens: Sequence[str] = (),
) -> Dict[str, Any]:
    """Target ko guild me pahunchao (pehle se hai to kuch nahi karta).

    ``guild_id`` diya jaye to wahi use hota hai (jis server me command chali).
    Na diya jaye to channel se resolve karne ki koshish hoti hai — par bot token
    sirf un guilds ko dekh sakta hai jinme bot hai, isliye guild id hamesha
    command ke context se pass karna behtar hai.
    """
    if not target_uid:
        return {"ok": False, "reason": "target_missing"}
    guild = str(guild_id or "").strip() or await guild_id_for_channel(bot_token, channel_id)
    if not guild:
        return {"ok": False, "reason": "guild_unknown"}

    state = await member_state(bot_token, guild, target_uid, user_tokens)
    if state == MEMBER:
        return {"ok": True, "reason": "already_member", "guild_id": guild}
    if state == UNKNOWN and not target_token:
        # Verify nahi ho paya — block mat karo, OwO khud batayega.
        return {"ok": True, "reason": "unverified", "guild_id": guild}
    if not target_token:
        return {"ok": False, "reason": "no_token", "guild_id": guild}
    code = ""
    for token, is_bot in [(bot_token, True), (target_token, False)] + [
        (tok, False) for tok in user_tokens[:2]
    ]:
        if not str(token or "").strip():
            continue
        code = await create_invite(str(token), channel_id, bot_auth=is_bot)
        if code:
            break
    if not code:
        return {"ok": False, "reason": "invite_failed", "guild_id": guild}
    state = await join_invite(target_token, code)
    joined = state == "ok"
    return {
        "ok": joined,
        "reason": state if joined else state,
        "guild_id": guild,
        "invite": code,
    }


async def prepare_give_accounts(
    bot_token: str,
    guild_id: str,
    channel_id: str,
    uids: Sequence[str],
    tokens_by_uid: Mapping[str, str],
    *,
    user_tokens: Sequence[str] = (),
) -> Dict[str, Any]:
    """Give se pehle **hamare** accounts ko usi guild me pahunchao (self-join).

    Client/target ka koi role nahi: jis server+channel me ``!give`` chali wahi
    channel use hota hai, aur har account **apne hi token** se join karta hai
    (ek hi invite bana kar sabke liye reuse hota hai, taaki API calls kam hon).

    Returns ``{"already": [...], "joined": [...], "failed": [{uid, reason}],
    "invite": code}`` — koi exception raise nahi karta, sirf report deta hai.
    """
    bot_token = str(bot_token or "").strip()
    guild = str(guild_id or "").strip()
    chan = str(channel_id or "").strip()
    tokens_by_uid = {str(k): str(v or "").strip() for k, v in (tokens_by_uid or {}).items()}
    already: List[str] = []
    joined: List[str] = []
    failed: List[Dict[str, str]] = []
    pending: List[str] = []

    if not guild:
        return {
            "already": [],
            "joined": [],
            "failed": [{"uid": str(u), "reason": "guild_unknown"} for u in (uids or [])],
            "invite": "",
        }

    for raw_uid in uids or []:
        uid = str(raw_uid or "").strip()
        if not uid:
            continue
        try:
            state = await member_state(bot_token, guild, uid, user_tokens)
        except Exception:
            state = UNKNOWN
        if state == MEMBER:
            already.append(uid)
            continue
        if not tokens_by_uid.get(uid):
            # Verify nahi hua aur token bhi nahi — block mat karo, OwO khud batayega.
            failed.append({"uid": uid, "reason": "no_token" if state == NOT_MEMBER else "unverified"})
            continue
        pending.append(uid)

    if not pending:
        return {"already": already, "joined": joined, "failed": failed, "invite": ""}

    if not chan:
        for uid in pending:
            failed.append({"uid": uid, "reason": "channel_unknown"})
        return {"already": already, "joined": joined, "failed": failed, "invite": ""}

    code = ""
    candidates = [(bot_token, True)]
    candidates += [(str(tok or "").strip(), False) for tok in list(user_tokens or [])[:2]]
    candidates += [(tokens_by_uid.get(uid, ""), False) for uid in pending[:1]]
    for token, is_bot in candidates:
        if not token:
            continue
        try:
            code = await create_invite(token, chan, bot_auth=is_bot)
        except Exception:
            code = ""
        if code:
            break
    if not code:
        for uid in pending:
            failed.append({"uid": uid, "reason": "invite_failed"})
        return {"already": already, "joined": joined, "failed": failed, "invite": ""}

    for uid in pending:
        token = tokens_by_uid.get(uid, "")
        try:
            state = await join_invite(token, code)
        except Exception:
            state = "error"
        if state == "ok":
            joined.append(uid)
        else:
            failed.append({"uid": uid, "reason": state or "join_failed"})

    return {"already": already, "joined": joined, "failed": failed, "invite": code}


def prepare_summary(prep: Mapping[str, Any]) -> str:
    """``prepare_give_accounts`` ka ek-line, operator-friendly summary."""
    already = len(list(prep.get("already") or []))
    joined = len(list(prep.get("joined") or []))
    failed = list(prep.get("failed") or [])
    parts = []
    if already:
        parts.append(f"{already} pehle se server me")
    if joined:
        parts.append(f"{joined} ko join karaya")
    if failed:
        reasons = []
        for row in failed[:3]:
            reason = str(row.get("reason") or "failed")
            if reason not in reasons:
                reasons.append(reason)
        parts.append(f"{len(failed)} join nahi hue ({', '.join(reasons)})")
    if not parts:
        return ""
    return "🔗 " + " · ".join(parts)


async def invite_link(bot_token: str, channel_id: str, *, max_age: int = 3600) -> str:
    """Manual join ke liye shareable invite (`https://discord.gg/xxx`)."""
    code = await create_invite(bot_token, channel_id, max_age=max_age)
    return f"https://discord.gg/{code}" if code else ""


async def invite_for_share(
    bot_token: str,
    channel_id: str,
    *,
    max_age: int = 3600,
    user_tokens: Sequence[str] = (),
) -> Dict[str, str]:
    """Invite + uske fail hone ka asli reason (permission / token / channel).

    Pehle bot token (``Bot`` prefix), fail hone par engine ke user tokens —
    panel bot us server me na ho tab bhi invite ban jaye.
    """
    if not channel_id:
        return {"link": "", "reason": "channel_missing"}
    status, body = 0, ""
    for token, is_bot in [(bot_token, True)] + [
        (tok, False) for tok in list(user_tokens)[:3]
    ]:
        if not str(token or "").strip():
            continue
        status, body = await _request(
            "POST",
            f"https://discord.com/api/v9/channels/{channel_id}/invites",
            str(token),
            payload={"max_age": int(max_age), "max_uses": 0, "unique": False},
            bot_auth=is_bot,
        )
        if status in (200, 201):
            break
    if status in (200, 201):
        code = ""
        try:
            doc = json.loads(body)
            code = str((doc or {}).get("code") or "") if isinstance(doc, dict) else ""
        except Exception:
            code = ""
        if code:
            return {"link": f"https://discord.gg/{code}", "reason": "ok"}
        return {"link": "", "reason": "invite_unreadable"}
    if status == 403:
        return {"link": "", "reason": "forbidden"}
    if status == 404:
        return {"link": "", "reason": "channel_not_found"}
    return {"link": "", "reason": f"http_{status}" if status else "network"}


INVITE_ERROR_TEXT = {
    "forbidden": "Bot ko us channel me **Create Invite** permission nahi mili.",
    "channel_not_found": "Channel nahi mila — command kisi text channel me chalao.",
    "channel_missing": "Channel ID nahi mili — command server ke text channel me chalao.",
    "invite_unreadable": "Invite ban gaya par code nahi padha ja saka — dobara try karo.",
}


def invite_error_text(reason: Any) -> str:
    text = str(reason or "").strip()
    if text in INVITE_ERROR_TEXT:
        return INVITE_ERROR_TEXT[text]
    if text in ("http_401", "http_403"):
        code = text[5:]
        return (
            f"Discord ne **{code}** diya — bot token / permission issue. "
            "`.env` ka `DISCORD_BOT_TOKEN` valid hai? Bot ke paas us channel me "
            "**Create Invite** ON hai?"
        )
    if text.startswith("http_"):
        return f"Discord ne error diya ({text[5:]}) — thodi der baad try karo."
    if text == "network":
        return "Network error — VPS ka internet check karo."
    return text or "Invite nahi ban payi."


async def dm_invite(bot_token: str, uid: str, link: str) -> str:
    """Client ko invite link DM karo. ``sent`` / ``blocked`` / ``failed``."""
    if not uid or not link:
        return "failed"
    status, body = await _request(
        "POST",
        "https://discord.com/api/v9/users/@me/channels",
        bot_token,
        payload={"recipient_id": str(uid)},
        bot_auth=True,
    )
    if status not in (200, 201):
        return "blocked" if status in (400, 403) else "failed"
    try:
        import json as _json

        channel_id = str((_json.loads(body) or {}).get("id") or "")
    except Exception:
        channel_id = ""
    if not channel_id:
        return "failed"
    status, _ = await _request(
        "POST",
        f"https://discord.com/api/v9/channels/{channel_id}/messages",
        bot_token,
        payload={
            "content": (
                f"Yeh raha invite — join karke mujhe bata dena, phir cowoncy aa jayegi: {link}"
            )
        },
        bot_auth=True,
    )
    if status in (200, 201):
        return "sent"
    return "blocked" if status == 403 else "failed"


# ------------------------------------------------------------------ reports
def stock_lines(rows: Sequence[Dict[str, Any]], *, limit: int = 25) -> str:
    if not rows:
        return "Koi account balance nahi mila (`owo cash` chalao ya 🔄 Refresh dabao)."
    lines = [
        f"• `{row['name']}` — **{format_amount(row['cash'])}**"
        + (" ⚠️ *stale*" if row.get("stale") else "")
        for row in rows[:limit]
    ]
    if len(rows) > limit:
        lines.append(f"… +{len(rows) - limit} more")
    return "\n".join(lines)


def give_report_lines(summary: Dict[str, Any]) -> str:
    results = summary.get("results") or []
    if not results:
        return f"Engine ne jawab diya par koi result nahi: `{summary.get('error', 'unknown')}`"
    moved = int(summary.get("moved_total") or 0)
    _failed = 0
    lines = [f"💸 Target: <@{summary.get('target') or '?'}> · moved **{format_amount(moved)}**"]
    icons = {
        "ok": "✅",
        "unchanged": "⚠️",
        "no_client": "⚪",
        "send_failed": "❌",
        "insufficient": "⛔",
        "confirm_failed": "🖐",
        "unconfirmed": "🖐",
        "owo_error": "💥",
        "no_user": "🚷",
        "refused": "🚫",
        "limit": "⏳",
        "unknown": "❓",
    }
    for row in results:
        icon = icons.get(str(row.get("state")), "•")
        if row.get("state") in (
            "insufficient",
            "refused",
            "send_failed",
            "no_client",
            "confirm_failed",
            "unconfirmed",
            "owo_error",
            "no_user",
            "limit",
        ):
            _failed += 1
        bits = []
        if row.get("detail"):
            bits.append(str(row["detail"]))
        elif row.get("moved"):
            bits.append(f"moved {format_amount(row.get('moved'))}")
        # Confirm engine chala ya nahi — card par seedha dikhta hai.
        if row.get("confirm"):
            bits.append(f"confirm:{row['confirm']}")
        # Transfer kaise verify hua: OwO reply se ya fresh balance delta se.
        if row.get("verified"):
            bits.append(f"via {row['verified']}")
        detail = " · ".join(bits)
        lines.append(
            f"{icon} `{row.get('name')}` — {format_amount(row.get('amount'))}"
            + (f" ({detail})" if detail else "")
        )
    if _failed:
        lines.append(f"\n⚠️ {_failed} step(s) fail — details upar dekh lo.")
    if any(str(row.get("state")) == "unconfirmed" for row in results):
        lines.append(
            "\n🖐 **OwO ka Confirm click nahi hua — cowoncy transfer NAHI hua.** "
            "Channel me OwO ka prompt khula ho to manually ✅ Confirm dabao."
        )
    if any(str(row.get("state")) == "limit" for row in results):
        lines.append(
            "\n⏳ **OwO ki daily give limit lag gayi — transfer NAHI hua.** "
            "OwO: \"you can only send N more cowoncy today\". Bot ne N amount se "
            "ek retry kiya; phir bhi bacha to kal bhejo (limit roz reset hoti hai)."
        )
    if any(str(row.get("state")) == "owo_error" for row in results):
        lines.append(
            "\n💥 **OwO ne khud error diya tha (error sending cowoncy) — paisa nahi gaya.** "
            "Bot ne ek auto-retry bhi kiya. Phir bhi fail: target se ek baar `owo daily` "
            "chalwao + OwO ke DM allow karwao, ya doosra target try karo — 10-20 cowoncy se test."
        )
    return "\n".join(lines)
