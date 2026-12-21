"""Cowoncy (OwO cash) helpers — parsing + transfer planning.

Pure functions only: no Discord, no network, no file I/O. The cog that talks to
the accounts (``cogs/cowoncy_ops.py``) and the panel commands (``bot.py``) both
lean on these, so they can be unit-tested without a running bot.
"""

from __future__ import annotations

import re
from typing import Any, Dict, Iterable, List, Optional, Sequence

# OwO replies:
#   "🌱 | **bluex_001** currently has **1,234,567** cowoncy!"
#   "you currently have **123** cowoncy"
CASH_PATTERNS = (
    re.compile(r"currently has\s+\*\*([\d,]+)\*\*", re.IGNORECASE),
    re.compile(r"currently have\s+\*\*([\d,]+)\*\*", re.IGNORECASE),
    re.compile(r"has\s+\*\*([\d,]+)\*\*\s*(?:<:cowoncy:\d+>|cowoncy)", re.IGNORECASE),
)

GAVE_PATTERNS = (
    re.compile(r"gave\s+\*\*([\d,]+)\*\*", re.IGNORECASE),
    re.compile(r"gave\s+(?:you\s+)?([\d,]+)\s*(?:<:cowoncy:\d+>|cowoncy)", re.IGNORECASE),
)

INSUFFICIENT_PATTERNS = (
    "don't have enough cowoncy",
    "do not have enough cowoncy",
    "not enough cowoncy",
    "you can't give",
    "cannot give",
)

GIVE_DISABLED_PATTERNS = (
    "owo give is disabled",
    "gifts are disabled",
    "cannot find that user",
    "unknown user",
    "you can't transfer",
)

# Safety defaults (panel side also enforces these)
DEFAULT_RESERVE = 1_000
DEFAULT_MAX_TOTAL = 5_000_000
MIN_GIVE = 10


def parse_number(raw: str) -> Optional[int]:
    """``"1,234,567"`` → ``1234567`` (``None`` when it is not a number)."""
    text = str(raw or "").replace(",", "").replace("_", "").strip()
    if not text or not text.isdigit():
        return None
    try:
        return int(text)
    except ValueError:
        return None


def parse_cash(text: str) -> Optional[int]:
    """Cash amount out of an ``owo cash`` reply (``None`` when unknown)."""
    body = str(text or "")
    if not body:
        return None
    for pattern in CASH_PATTERNS:
        match = pattern.search(body)
        if match:
            value = parse_number(match.group(1))
            if value is not None:
                return value
    return None


def parse_give(text: str) -> Dict[str, Any]:
    """Classify an ``owo give`` reply."""
    body = str(text or "").lower()
    if not body:
        return {"state": "unknown", "amount": None}
    if any(needle in body for needle in INSUFFICIENT_PATTERNS):
        return {"state": "insufficient", "amount": None}
    if any(needle in body for needle in GIVE_DISABLED_PATTERNS):
        return {"state": "refused", "amount": None}
    for pattern in GAVE_PATTERNS:
        match = pattern.search(str(text or ""))
        if match:
            return {"state": "ok", "amount": parse_number(match.group(1))}
    return {"state": "unknown", "amount": None}


def format_amount(value: Any) -> str:
    try:
        return f"{int(value):,}"
    except (TypeError, ValueError):
        return "0"


def _as_int(value: Any, default: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def plan_transfer(
    balances: Sequence[Dict[str, Any]],
    amount: int,
    *,
    reserve: int = DEFAULT_RESERVE,
    max_total: int = DEFAULT_MAX_TOTAL,
    min_give: int = MIN_GIVE,
) -> Dict[str, Any]:
    """Greedy multi-account transfer plan.

    ``balances`` items: ``{"uid": str, "name": str, "cash": int}``.

    Each account gives everything above ``reserve`` until ``amount`` is filled —
    exactly what the operator asked for: "jitna hai utna de, baaki agli id se".

    Returns ``{steps, total, shortfall, capped, requested}``; never raises.
    """
    requested = max(0, _as_int(amount))
    capped = False
    if max_total and requested > max_total:
        requested = int(max_total)
        capped = True

    steps: List[Dict[str, Any]] = []
    remaining = requested

    # Biggest balance first — kam accounts touch honge, kam command jayengi.
    ordered = sorted(
        (row for row in balances if row),
        key=lambda row: _as_int(row.get("cash")),
        reverse=True,
    )

    for row in ordered:
        if remaining <= 0:
            break
        cash = max(0, _as_int(row.get("cash")))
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

    total = sum(step["amount"] for step in steps)
    return {
        "steps": steps,
        "total": total,
        "shortfall": max(0, requested - total),
        "capped": capped,
        "requested": requested,
    }


def stock_rows(stats: Dict[str, Any], names: Optional[Dict[str, str]] = None) -> List[Dict[str, Any]]:
    """``data/stats.json`` doc → sorted rows for the panel card."""
    names = names or {}
    rows: List[Dict[str, Any]] = []
    for uid, entry in (stats or {}).items():
        if not isinstance(entry, dict):
            continue
        cash = entry.get("current_cash")
        if cash is None:
            cash = entry.get("cash")
        rows.append(
            {
                "uid": str(uid),
                "name": str(names.get(str(uid)) or entry.get("username") or uid),
                "cash": max(0, _as_int(cash)),
            }
        )
    rows.sort(key=lambda row: row["cash"], reverse=True)
    return rows


def total_cash(rows: Iterable[Dict[str, Any]]) -> int:
    return sum(max(0, _as_int(row.get("cash"))) for row in rows)


def steps_summary(steps: Sequence[Dict[str, Any]]) -> str:
    """``"killer1 420,000 · bluex_001 80,000"`` for compact cards."""
    return " · ".join(
        f"{step.get('name')} {format_amount(step.get('amount'))}" for step in steps
    )
