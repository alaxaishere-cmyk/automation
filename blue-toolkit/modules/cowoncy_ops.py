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
    # OwO ka asli success reply: "💳 | **KILLER** sent **100 cowoncy** to **Bhavesh**!"
    re.compile(r"sent\s+\*\*([\d,]+)\s*(?:<:cowoncy:\d+>|cowoncy)?\*\*\s*to", re.IGNORECASE),
    re.compile(r"sent\s+([\d,]+)\s*(?:<:cowoncy:\d+>|cowoncy)\s+to", re.IGNORECASE),
)

INSUFFICIENT_PATTERNS = (
    "don't have enough cowoncy",
    "do not have enough cowoncy",
    "not enough cowoncy",
    "you can't give",
    "cannot give",
)

# OwO ka naya transaction confirm prompt (Dec 2026):
#   "you are about to give cowoncy to ~ user"  +  [✅ Confirm] [❌ Cancel]
GIVE_PROMPT_HINTS = (
    "about to give cowoncy",
    "to confirm this transaction",
    "give cowoncy to",
)

PROMPT_CONFIRM_HINTS = ("confirm", "✅", "yes")
PROMPT_CANCEL_HINTS = ("cancel", "❌", "no")

# Component type numbers (Components V2 / legacy action rows).
COMP_TYPE_NAMES = {
    1: "action_row",
    2: "button",
    3: "select_menu",
    9: "section",
    10: "text_display",
    11: "thumbnail",
    12: "media_gallery",
    13: "file",
    14: "separator",
    17: "container",
    18: "label",
}

# OwO ko target hi nahi mila — client us server me join nahi hai.
GIVE_NO_USER_PATTERNS = (
    "cannot find that user",
    "can't find that user",
    "couldn't find that user",
    "could not find that user",
    "unknown user",
    "no user found",
    "that user doesn't exist",
)

# OwO ne transaction ke andar exception khaya — DB/kabhi-kabhi transient.
# Live text: "❌ | KILLER, there was an error sending cowoncy! Please try again later."
GIVE_OWO_ERROR_PATTERNS = (
    "error sending cowoncy",
    "there was an error sending",
    "try again later",
)

GIVE_DISABLED_PATTERNS = (
    "owo give is disabled",
    "gifts are disabled",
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
    if any(needle in body for needle in GIVE_NO_USER_PATTERNS):
        return {"state": "no_user", "amount": None}
    if any(needle in body for needle in INSUFFICIENT_PATTERNS):
        return {"state": "insufficient", "amount": None}
    if any(needle in body for needle in GIVE_DISABLED_PATTERNS):
        return {"state": "refused", "amount": None}
    if any(needle in body for needle in GIVE_OWO_ERROR_PATTERNS):
        # OwO ka catch-all error — transfer NAHI hua ("try again later").
        return {"state": "owo_error", "amount": None}
    for pattern in GAVE_PATTERNS:
        match = pattern.search(str(text or ""))
        if match:
            return {"state": "ok", "amount": parse_number(match.group(1))}
    return {"state": "unknown", "amount": None}


def is_give_prompt(text: str) -> bool:
    """Kya ye OwO ka "confirm this transaction" prompt hai?"""
    body = str(text or "").lower()
    if not body:
        return False
    return any(hint in body for hint in GIVE_PROMPT_HINTS)


def _label_of(component: Any) -> str:
    fields = ("label", "placeholder", "custom_id")
    if isinstance(component, dict):
        for field in fields:
            value = component.get(field)
            if isinstance(value, str) and value.strip():
                return value
        return ""
    for attr in fields:
        value = getattr(component, attr, None)
        if isinstance(value, str) and value.strip():
            return value
    return ""


def find_confirm_button(components: Any) -> Dict[str, Any]:
    """Prompt ke components me se ✅ Confirm button dhundo.

    Returns ``{"custom_id": str, "label": str, "button": obj}`` — kuch na mile
    to ``{}``. ``api`` field ke liye discord.py / discord.py-self dono shape
    (ActionRow.children) handle hote hain.
    """
    rows = list(components or [])
    for row in rows:
        children = getattr(row, "children", None)
        if children is None and isinstance(row, dict):
            children = row.get("components") or []
        for child in list(children or []):
            label = _label_of(child).lower()
            if not label:
                continue
            if any(hint in label for hint in PROMPT_CANCEL_HINTS):
                continue
            if any(hint in label for hint in PROMPT_CONFIRM_HINTS):
                custom_id = getattr(child, "custom_id", "") or (
                    child.get("custom_id", "") if isinstance(child, dict) else ""
                )
                return {
                    "custom_id": str(custom_id or ""),
                    "label": _label_of(child),
                    "button": child,
                }
    return {}


def _comp_field(component: Any, field: str) -> Any:
    if isinstance(component, dict):
        return component.get(field)
    return getattr(component, field, None)


def comp_type(component: Any) -> Optional[int]:
    """Component ka numeric ``type`` (dict ya object shape, dono)."""
    value = _comp_field(component, "type")
    try:
        return int(value) if value is not None else None
    except (TypeError, ValueError):
        return None


def comp_name(component: Any) -> str:
    name = _comp_field(component, "name")
    if isinstance(name, str) and name:
        return name
    return COMP_TYPE_NAMES.get(comp_type(component) or 0, "unknown")


def _is_button(component: Any) -> bool:
    """Component button hai? (V2 me type 2, legacy me Button class)."""
    kind = comp_type(component)
    if kind is not None:
        return kind == 2
    return hasattr(component, "custom_id") or hasattr(component, "style")


def _button_label(component: Any) -> str:
    """Label + emoji naam + custom_id — sab ek string me (match ke liye)."""
    parts = [_label_of(component)]
    emoji = _comp_field(component, "emoji")
    if isinstance(emoji, dict):
        parts.append(str(emoji.get("name") or ""))
    elif emoji is not None:
        parts.append(str(getattr(emoji, "name", "") or ""))
    return " ".join(part for part in parts if part).strip()


def find_confirm_button_v2(components: Any, text: str = "") -> Dict[str, Any]:
    """Flat component list me se give ka ✅ Confirm button.

    Do level par kaam karta hai:
    1. label/custom_id me ``confirm`` / ``✅`` / ``yes`` (``Cancel`` ko chhod kar)
    2. kuch match na ho par message give-prompt ho → **jo bhi non-cancel button**
       hai wahi confirm maan lo. OwO apni wording/custom_id badalta rehta hai;
       is fallback ke bina prompt "milta hai par button nahi" ban jata tha.
    """
    fallback: Dict[str, Any] = {}
    for comp in list(components or []):
        if not _is_button(comp):
            continue
        label = _button_label(comp)
        custom_id = str(_comp_field(comp, "custom_id") or "")
        low = f"{label} {custom_id}".lower()
        if not low.strip():
            continue
        if any(hint in low for hint in PROMPT_CANCEL_HINTS):
            continue
        if any(hint in low for hint in PROMPT_CONFIRM_HINTS):
            return {
                "custom_id": custom_id,
                "label": label or custom_id,
                "button": comp,
            }
        if not fallback and custom_id:
            fallback = {
                "custom_id": custom_id,
                "label": label or custom_id,
                "button": comp,
            }
    if fallback and "give" in str(text or "").lower():
        return fallback
    return {}


def component_dump(components: Any, limit: int = 20) -> List[Dict[str, Any]]:
    """Debug ke liye components ka JSON-friendly snapshot."""
    out: List[Dict[str, Any]] = []
    for comp in list(components or [])[:limit]:
        row = {
            "type": comp_type(comp),
            "name": comp_name(comp),
            "label": _label_of(comp),
            "custom_id": str(_comp_field(comp, "custom_id") or ""),
        }
        url = _comp_field(comp, "url")
        if url:
            row["url"] = str(url)
        content = _comp_field(comp, "content")
        if isinstance(content, str) and content:
            row["content"] = content[:200]
        out.append(row)
    return out


def v2_prompt_text(components: Any) -> str:
    """V2 components ka poora visible text (prompt detect karne ke liye)."""
    parts: List[str] = []
    for comp in list(components or []):
        for value in (
            _comp_field(comp, "content"),
            _comp_field(comp, "label"),
        ):
            if isinstance(value, str) and value.strip():
                parts.append(value.strip())
    return "\n".join(parts)


def describe_components(components: Any, limit: int = 14) -> str:
    """``"17:container | 10:text_display | 2:button(✅ Confirm#give_yes)"`` — logs."""
    out: List[str] = []
    for comp in list(components or [])[:limit]:
        name = comp_name(comp)
        label = _label_of(comp)
        custom_id = str(_comp_field(comp, "custom_id") or "")
        extra = label or custom_id
        if label and custom_id:
            extra = f"{label}#{custom_id}"
        out.append(f"{comp_type(comp)}:{name}" + (f"({extra})" if extra else ""))
    return " | ".join(out)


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
