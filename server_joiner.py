"""Bulk "join this server" for freshly added accounts.

Panel se tokens paste karte hi ek invite link diya ja sakta hai — har account
usi guild mei join ho jata hai, 15 second ke gap pe (Discord anti-spam).

Design notes
------------
* Pure helpers (``parse_invite``, ``classify``) are Discord-free so they can be
  unit-tested without a network.
* ``join_accounts`` takes an injectable ``join_fn`` + ``sleep_fn`` so the tests
  never touch discord.com and never actually wait.
* Nothing here mutates ``accounts.json`` — it only joins guilds. The caller
  decides which tokens to pass in.
"""

from __future__ import annotations

import asyncio
import json
import re
import time
from typing import Any, Awaitable, Callable, Dict, Iterable, List, Optional, Sequence, Tuple

API_BASE = "https://discord.com/api/v9"
DEFAULT_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)
# Ek hi IP se 20 joins ek saath = flag. 15s gap ~= 5 min for 20 accounts.
DEFAULT_JOIN_DELAY = 15.0
MAX_RATE_LIMIT_WAIT = 90.0

INVITE_CODE_RE = re.compile(r"([a-zA-Z0-9\-_]{2,32})")
INVITE_URL_RE = re.compile(
    r"(?:https?://)?(?:www\.)?(?:discord(?:app)?\.com/invite|discord\.gg|discord\.me|discordapp\.com/join)/"
    r"([a-zA-Z0-9\-_]{2,32})",
    re.IGNORECASE,
)

# Result states
JOINED = "joined"
JOINED_VERIFY = "joined_verification"
ALREADY = "already_member"
INVALID_INVITE = "invalid_invite"
INVALID_TOKEN = "invalid_token"
VERIFICATION_REQUIRED = "verification_required"
BANNED = "banned"
RATE_LIMITED = "rate_limited"
FAILED = "failed"
SKIPPED = "skipped"

OK_STATES = (JOINED, JOINED_VERIFY, ALREADY)


# --------------------------------------------------------------------- parsing
def parse_invite(raw: str) -> str:
    """``https://discord.gg/abc`` / ``discord.gg/abc`` / ``abc`` → ``abc``."""
    text = str(raw or "").strip()
    if not text:
        return ""
    match = INVITE_URL_RE.search(text)
    if match:
        return match.group(1)
    # Bare code (no slash) — reject sentences ("hello world" is not a code).
    if " " in text.strip():
        return ""
    text = text.split("?")[0].strip("/")
    if text and "/" not in text and INVITE_CODE_RE.fullmatch(text):
        return text
    return ""


def invite_join_url(code: str) -> str:
    return f"{API_BASE}/invites/{code}"


def invite_resolve_url(code: str) -> str:
    return f"{API_BASE}/invites/{code}?with_counts=true&with_expiration=true"


def classify(status: int, body: str) -> Dict[str, Any]:
    """Map a Discord *join* response to a stable result state."""
    doc: Dict[str, Any] = {}
    try:
        parsed = json.loads(body) if body else {}
        if isinstance(parsed, dict):
            doc = parsed
    except Exception:
        doc = {}

    api_code = doc.get("code")
    message = str(doc.get("message") or "").lower()

    if status in (200, 201, 204):
        if doc.get("show_verification_form"):
            return {"state": JOINED_VERIFY, "detail": "rules accept karna baaki"}
        return {"state": JOINED, "detail": ""}
    if status == 429:
        try:
            retry_after = float(doc.get("retry_after") or 0)
        except (TypeError, ValueError):
            retry_after = 0.0
        return {"state": RATE_LIMITED, "detail": "rate limited", "retry_after": retry_after}
    if status == 401:
        return {"state": INVALID_TOKEN, "detail": "token invalid"}
    if status == 404 or api_code == 10006:
        return {"state": INVALID_INVITE, "detail": "invite invalid/expired"}
    if status == 403:
        if "verif" in message:
            return {"state": VERIFICATION_REQUIRED, "detail": "guild needs phone verification"}
        if "ban" in message:
            return {"state": BANNED, "detail": "account banned from guild"}
        return {"state": FAILED, "detail": doc.get("message") or "forbidden"}
    if "already" in message:
        return {"state": ALREADY, "detail": "already a member"}
    if "verif" in message:
        return {"state": VERIFICATION_REQUIRED, "detail": "guild needs phone verification"}
    return {"state": FAILED, "detail": (doc.get("message") or f"HTTP {status}")[:120]}


# ------------------------------------------------------------------- network
async def _request(
    method: str, url: str, token: str, timeout: float = 20.0
) -> Tuple[int, str]:
    """One HTTP call; returns (status, body). Never raises."""
    try:
        import aiohttp
    except Exception:  # pragma: no cover - aiohttp ships with discord.py
        return 0, "aiohttp missing"
    headers = {
        "Authorization": token,
        "User-Agent": DEFAULT_UA,
        "Accept": "application/json",
        "Content-Type": "application/json",
        "X-Discord-Locale": "en-US",
    }
    try:
        client_timeout = aiohttp.ClientTimeout(total=timeout)
        async with aiohttp.ClientSession(timeout=client_timeout) as session:
            async with session.request(method, url, headers=headers, json={}) as resp:
                body = await resp.text()
                return int(resp.status), body
    except Exception as exc:
        return 0, f"network: {exc}"


async def join_one(code: str, token: str, *, timeout: float = 20.0) -> Dict[str, Any]:
    """Join one account to one invite. Returns ``{uid, name?, state, detail}``."""
    token = str(token or "").strip()
    if not code:
        return {"state": INVALID_INVITE, "detail": "invite empty"}
    if not token:
        return {"state": INVALID_TOKEN, "detail": "token empty"}
    status, body = await _request("POST", invite_join_url(code), token, timeout=timeout)
    result = classify(status, body)
    result["status"] = status
    return result


async def account_name(token: str) -> str:
    """Display name for a token (best effort, never raises)."""
    status, body = await _request("GET", f"{API_BASE}/users/@me", str(token or ""))
    if status != 200:
        return ""
    try:
        doc = json.loads(body)
    except Exception:
        return ""
    if not isinstance(doc, dict):
        return ""
    return str(doc.get("username") or doc.get("global_name") or "")


# ------------------------------------------------------------------- bulk run
JoinFn = Callable[[str, str], Awaitable[Dict[str, Any]]]
SleepFn = Callable[[float], Awaitable[None]]
ProgressFn = Callable[[int, int, Dict[str, Any]], Optional[Awaitable[None]]]


async def join_accounts(
    code: str,
    accounts: Sequence[Dict[str, Any]],
    *,
    delay: float = DEFAULT_JOIN_DELAY,
    join_fn: Optional[JoinFn] = None,
    sleep_fn: Optional[SleepFn] = None,
    on_progress: Optional[ProgressFn] = None,
) -> Dict[str, Any]:
    """Join every account in ``accounts`` to ``code``, spaced by ``delay``.

    ``accounts`` items: ``{"name": str, "token": str, "uid": str?}``.
    Returns ``{code, results, counts}`` — never raises.
    """
    joiner = join_fn or join_one
    sleeper = sleep_fn or asyncio.sleep
    results: List[Dict[str, Any]] = []
    counts: Dict[str, int] = {}

    total = len(accounts)
    for index, account in enumerate(accounts):
        name = str(account.get("name") or account.get("uid") or "account")
        token = str(account.get("token") or "")
        if not token:
            entry = {"name": name, "state": SKIPPED, "detail": "token missing"}
        else:
            try:
                raw = await joiner(code, token)
            except Exception as exc:  # never let one account kill the batch
                raw = {"state": FAILED, "detail": f"error: {exc}"}
            entry = {
                "name": name,
                "state": raw.get("state") or FAILED,
                "detail": raw.get("detail") or "",
            }
            if entry["state"] == RATE_LIMITED:
                wait = float(raw.get("retry_after") or delay)
                await sleeper(min(MAX_RATE_LIMIT_WAIT, max(1.0, wait)))
                # ek retry — rate limit avoid karne ke liye
                try:
                    raw2 = await joiner(code, token)
                except Exception:
                    raw2 = {}
                if raw2.get("state"):
                    entry["state"] = raw2["state"]
                    entry["detail"] = raw2.get("detail") or ""
        counts[entry["state"]] = counts.get(entry["state"], 0) + 1
        results.append(entry)

        if on_progress is not None:
            try:
                maybe = on_progress(index + 1, total, entry)
                if asyncio.iscoroutine(maybe):
                    await maybe
            except Exception:
                pass

        if index + 1 < total and delay > 0:
            await sleeper(delay)

    return {"code": code, "results": results, "counts": counts}


def summarize(summary: Dict[str, Any], limit: int = 6) -> str:
    """Human line(s) for the panel: joined / already / failed breakdown."""
    counts = summary.get("counts") or {}
    joined = counts.get(JOINED, 0) + counts.get(JOINED_VERIFY, 0)
    already = counts.get(ALREADY, 0)
    total = sum(counts.values())
    lines = [f"🔗 Invite `{summary.get('code')}` — **{joined}/{total}** joined"]
    if already:
        lines.append(f"⚪ already member: {already}")
    trouble = {
        k: v
        for k, v in counts.items()
        if k not in OK_STATES and v
    }
    if trouble:
        pretty = {
            INVALID_TOKEN: "invalid token",
            INVALID_INVITE: "invite invalid/expired",
            VERIFICATION_REQUIRED: "phone verification needed",
            BANNED: "banned from guild",
            RATE_LIMITED: "rate limited",
            FAILED: "failed",
            SKIPPED: "skipped",
        }
        lines.append(
            "❌ " + " · ".join(f"{pretty.get(k, k)}: {v}" for k, v in trouble.items())
        )
    problems = [row for row in summary.get("results", []) if row["state"] not in OK_STATES]
    for row in problems[:limit]:
        lines.append(f"• `{row['name']}` — {row['state']} ({row['detail'] or '—'})")
    if len(problems) > limit:
        lines.append(f"… +{len(problems) - limit} more")
    return "\n".join(lines)


def tokens_from_raw(raw_text: str) -> List[str]:
    """Extract every token-looking string from pasted text (order kept)."""
    seen: List[str] = []
    for line in str(raw_text or "").splitlines():
        for chunk in re.split(r"[\s,|;]+", line.strip()):
            value = chunk.strip().strip("\"'`")
            # Discord user token: 3 dot-separated base64 segments
            if value.count(".") >= 2 and len(value) >= 50 and value not in seen:
                seen.append(value)
    return seen


def accounts_from_pairs(pairs: Iterable[Tuple[str, str]]) -> List[Dict[str, str]]:
    """``[(name, token), ...]`` → ``[{"name": ..., "token": ...}]``."""
    out: List[Dict[str, str]] = []
    for name, token in pairs:
        if not token:
            continue
        out.append({"name": str(name or "account"), "token": str(token)})
    return out


def is_joinable(state: str) -> bool:
    return state not in OK_STATES


def now_ts() -> float:
    return time.time()
