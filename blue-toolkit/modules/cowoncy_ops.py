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

# OwO ki daily give/receive limit (source: cowoncyUtils.js — canGive):
#   send limit    = 50,000 + level*14,000 + floor(level/10)*5,000,000
#   receive limit = ceil(send_limit * (floor(level/10)/2 + 1))
# OwO in cases me bhi error deta hai, aur "N more" = aaj kitna baaki hai:
#   ", you can only send **N** more cowoncy today!"
#   ", you already hit your daily cowoncy give limit of: **N**"
#   ", **user** can only receive **N** more cowoncy today!"
#   ", **user** cannot receive any more cowoncy today."
GIVE_LIMIT_PATTERNS = (
    "can only send",
    "can only receive",
    "already hit your daily cowoncy give limit",
    "cannot receive any more cowoncy",
)
GIVE_LIMIT_AMOUNT = re.compile(r"can only (?:send|receive) \**([\d,]+)\**", re.I)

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
    if any(needle in body for needle in GIVE_LIMIT_PATTERNS):
        # Transfer NAHI hua — sirf aaj ki limit khatam/ kam hai. "N more" =
        # itna hi aaj bhej sakte hain, isliye amount me wahi number dete hain.
        match = GIVE_LIMIT_AMOUNT.search(str(text or ""))
        allowed = parse_number(match.group(1)) if match else None
        kind = "receive" if "receive" in body else "send"
        return {"state": "limit", "amount": allowed, "kind": kind}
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


# ---------------------------------------------------------------- bulk actions
# Panel ke `!sell all` / `!lb all` / `!wc all` — har account par ek OwO command.
# OwO ke replies har version me thode alag hote hain, isliye patterns tolerant
# hain aur "kuch nahi tha" case alag se pakda jata hai.

BULK_COMMANDS = {
    "sell": "owo sell all",
    "lootbox": "owo lootbox all",
    "crate": "owo crate all",
}

BULK_KIND_ALIASES = {
    "sell": "sell",
    "sellall": "sell",
    "lb": "lootbox",
    "lootbox": "lootbox",
    "lootboxes": "lootbox",
    "wc": "crate",
    "crate": "crate",
    "crates": "crate",
    "weaponcrate": "crate",
}

BULK_COUNT_PATTERNS = {
    "sell": (
        re.compile(r"sold\s+\*{0,2}([\d,]+)\*{0,2}\s+animals?", re.IGNORECASE),
        re.compile(r"sold\s+(?:a\s+total\s+of\s+)?([\d,]+)\s+(?:animals?|pets?)", re.IGNORECASE),
        re.compile(r"([\d,]+)\s+animals?\s+(?:sold|beche)", re.IGNORECASE),
    ),
    # OwO likhta hai "opens 12 weapon crates" (opens, opened nahi) — isliye dono.
    "lootbox": (
        re.compile(r"open(?:s|ed|ing)?\s+\*{0,2}([\d,]+)\*{0,2}\s+lootbox(?:es)?", re.IGNORECASE),
        re.compile(r"([\d,]+)\s+lootbox(?:es)?\s+(?:opened|opening|open)", re.IGNORECASE),
    ),
    "crate": (
        re.compile(
            r"open(?:s|ed|ing)?\s+\*{0,2}([\d,]+)\*{0,2}\s+(?:weapon\s+)?crates?",
            re.IGNORECASE,
        ),
        re.compile(r"([\d,]+)\s+(?:weapon\s+)?crates?\s+(?:opened|opening|open)", re.IGNORECASE),
    ),
}

# Count na mile par action ho gaya — ye tab bhi "matched" hai (panel "chala ✅"
# dikhata hai, warna user ko lagega kuch nahi hua).
BULK_ACTION_PATTERNS = {
    "sell": (
        re.compile(r"for\s+\*{0,2}[\d,]+\*{0,2}\s*(?:<:cowoncy:\d+>|cowoncy)", re.IGNORECASE),
        re.compile(r"you\s+sold", re.IGNORECASE),
    ),
    "lootbox": (
        re.compile(r"and\s+finds?", re.IGNORECASE),
        re.compile(r"open(?:s|ed|ing)?\b.*lootbox", re.IGNORECASE),
    ),
    "crate": (
        re.compile(r"and\s+finds?", re.IGNORECASE),
        re.compile(r"open(?:s|ed|ing)?\b.*crates?", re.IGNORECASE),
    ),
}

BULK_GAIN_PATTERNS = (
    re.compile(r"for\s+\*{0,2}([\d,]+)\*{0,2}\s*(?:<:cowoncy:\d+>|cowoncy)", re.IGNORECASE),
    re.compile(
        r"(?:earned|got|received)\s+\*{0,2}([\d,]+)\*{0,2}\s*(?:<:cowoncy:\d+>|cowoncy)",
        re.IGNORECASE,
    ),
)

BULK_EMPTY_PATTERNS = {
    "sell": (
        "don't have any animals",
        "do not have any animals",
        "no animals to sell",
        "you have no animals",
        "nothing to sell",
    ),
    "lootbox": (
        "don't have any lootbox",
        "do not have any lootbox",
        "no lootboxes",
        "you have no lootbox",
        "nothing to open",
    ),
    "crate": (
        "don't have any crate",
        "do not have any crate",
        "no crates",
        "you have no crate",
        "don't have any weapon crate",
        "nothing to open",
    ),
}


def normalize_bulk_kind(kind: str) -> Optional[str]:
    """``sell`` / ``lb`` / ``wc`` → canonical kind (``None`` = unknown)."""
    key = re.sub(r"[^a-z]", "", str(kind or "").lower())
    return BULK_KIND_ALIASES.get(key)


def bulk_command(kind: str) -> Optional[str]:
    """Canonical kind → OwO command (``None`` = unknown kind)."""
    canonical = normalize_bulk_kind(kind)
    return BULK_COMMANDS.get(canonical) if canonical else None


def parse_bulk_reply(text: str, kind: str) -> Dict[str, Any]:
    """``owo sell all`` / ``owo lootbox all`` / ``owo crate all`` ka reply.

    Returns ``{"count", "cowoncy", "empty", "matched"}`` — ``matched`` batata
    hai ki reply samajh aaya ya nahi (panel "⚠️ samajh nahi aaya" dikhata hai).
    """
    body = str(text or "")
    out: Dict[str, Any] = {"count": None, "cowoncy": None, "empty": False, "matched": False}
    canonical = normalize_bulk_kind(kind)
    if not body or not canonical:
        return out

    lowered = body.lower()
    for needle in BULK_EMPTY_PATTERNS.get(canonical, ()):
        if needle in lowered:
            out["empty"] = True
            out["matched"] = True
            out["count"] = 0
            if canonical == "sell":
                out["cowoncy"] = 0
            return out

    for pattern in BULK_COUNT_PATTERNS.get(canonical, ()):
        match = pattern.search(body)
        if match:
            out["count"] = parse_number(match.group(1))
            out["matched"] = out["count"] is not None
            break

    if not out["matched"]:
        # "and finds: …" / "you sold" — action ho gaya, count bas nahi mila.
        for pattern in BULK_ACTION_PATTERNS.get(canonical, ()):
            if pattern.search(body):
                out["matched"] = True
                break

    if canonical == "sell":
        for pattern in BULK_GAIN_PATTERNS:
            match = pattern.search(body)
            if match:
                out["cowoncy"] = parse_number(match.group(1))
                break

    return out


# --------------------------------------------------------------- embed text
def embed_text(embed: Any) -> str:
    """Ek embed (dict ya discord.Embed) se saara text — title/desc/fields/footer."""
    if embed is None:
        return ""
    get = embed.get if isinstance(embed, dict) else lambda key, default=None: getattr(embed, key, default)
    parts: List[str] = []
    for key in ("title", "description"):
        value = get(key)
        if value:
            parts.append(str(value))
    fields = get("fields") or []
    for field in fields:
        if isinstance(field, dict):
            name, value = field.get("name"), field.get("value")
        else:
            name = getattr(field, "name", None)
            value = getattr(field, "value", None)
        if name:
            parts.append(str(name))
        if value:
            parts.append(str(value))
    footer = get("footer")
    if footer:
        text = footer.get("text") if isinstance(footer, dict) else getattr(footer, "text", None)
        if text:
            parts.append(str(text))
    return "\n".join(part.strip() for part in parts if str(part).strip())


def message_text(content: Any, embeds: Any = None) -> str:
    """Message ka poora text — content + saare embeds.

    Live bug: `owo zoo` ka reply **embed** me aata hai; sirf ``content`` padhne se
    animals ka list hi nahi milta tha.
    """
    parts = [str(content or "").strip()]
    for embed in list(embeds or []):
        chunk = embed_text(embed)
        if chunk:
            parts.append(chunk)
    return "\n".join(part for part in parts if part).strip()


# ------------------------------------------------------------------- zoo parse
ZOO_RANK_WORDS = (
    "common", "uncommon", "rare", "epic", "mythical", "legendary", "fabled",
    "hidden", "distorted", "gem", "bot", "patreon", "custom patreon", "special",
)
ZOO_SKIP_WORDS = ZOO_RANK_WORDS + (
    "zoo", "page", "total", "animals", "animal", "cowoncy", "rank", "level",
    "points", "team", "guild", "http", "display", "history", "pets", "pet",
    "and", "finds", "found", "you", "your", "has", "have",
)

ZOO_EMOJI_RE = re.compile(r"<a?:[A-Za-z0-9_]+:\d+>|:[A-Za-z0-9_]+:")
ZOO_COUNT_RE = re.compile(
    r"([A-Za-z][A-Za-z'\- ]{1,28}?)\s*[×x✕*]{1,2}\s*\*{0,2}([\d,]{1,7})", re.IGNORECASE
)
ZOO_PAREN_RE = re.compile(r"([A-Za-z][A-Za-z'\- ]{1,28}?)\s*\((?:x\s*)?([\d,]{1,7})\)", re.IGNORECASE)
ZOO_DASH_RE = re.compile(r"([A-Za-z][A-Za-z'\- ]{1,28}?)\s*(?:—|–|-|:)\s*\*{0,2}([\d,]{1,7})\b")
ZOO_BOLD_RE = re.compile(r"\*\*([A-Za-z][A-Za-z'\- ]{1,28})\*\*\s*[:×x✕]?\s*([\d,]{1,7})")
# Multiplier (`×`/`x`) compulsory — warna emoji ke **ID digits** count ban jate the.
ZOO_EMOJI_COUNT_RE = re.compile(r"(<a?:[A-Za-z0-9_]+:\d+>|:[A-Za-z0-9_]+:)\s*[×x✕*]\s*(\d{1,6})")
ZOO_PAGE_RE = re.compile(r"(?:page\s*)?\(?\b(\d{1,2})\s*(?:of|/)\s*(\d{1,2})\b\)?", re.IGNORECASE)


def _clean_animal(name: str) -> str:
    text = re.sub(r"[^A-Za-z'\- ]", "", str(name or "")).strip().lower()
    return re.sub(r"\s{2,}", " ", text).strip()


def _animal_ok(name: str) -> bool:
    if not name or len(name) < 2 or len(name) > 28:
        return False
    return not any(word == name or word in name.split() for word in ZOO_SKIP_WORDS)


def parse_zoo(text: str, emoji_names: Optional[Dict[str, str]] = None) -> Dict[str, int]:
    """Zoo reply se ``{animal: count}`` — embed/core dono formats.

    ``emoji_names`` (optional) ``{":bee:": "bee"}`` deta hai, to sirf-emoji wale
    rows bhi padh liye jate hain.
    """
    body = str(text or "")
    found: Dict[str, int] = {}

    def _add(name: str, count: Any) -> None:
        clean = _clean_animal(name)
        value = parse_number(count)
        if not value or not _animal_ok(clean):
            return
        found[clean] = max(found.get(clean, 0), int(value))

    # 1) Sirf-emoji rows (emoji × N) — map ho to naam nikal lo.
    if emoji_names:
        for emoji, count in ZOO_EMOJI_COUNT_RE.findall(body):
            name = emoji_names.get(emoji) or emoji_names.get(emoji.strip(":"))
            if name:
                _add(name, count)

    # 2) Naam wale rows. Pehle emoji tokens hatao — warna `<:bee:111>` ka
    #    `:111` galti se count ban jata tha (live bug: "bee" = 111).
    clean_body = ZOO_EMOJI_RE.sub(" ", body)
    for pattern in (ZOO_COUNT_RE, ZOO_PAREN_RE, ZOO_DASH_RE, ZOO_BOLD_RE):
        for name, count in pattern.findall(clean_body):
            _add(name, count)

    return found


def zoo_pages(text: str) -> Dict[str, int]:
    """``page 1/3`` ya ``(1/3)`` → ``{"page": 1, "total": 3}`` (na mile to {})."""
    match = ZOO_PAGE_RE.search(str(text or ""))
    if not match:
        return {}
    try:
        page, total = int(match.group(1)), int(match.group(2))
    except (TypeError, ValueError):
        return {}
    if page < 1 or total < 1 or page > total or total > 20:
        return {}
    return {"page": page, "total": total}


def zoo_totals(animals: Dict[str, int]) -> int:
    """Zoo ke animals ki total ginti."""
    try:
        return sum(int(value) for value in (animals or {}).values())
    except (TypeError, ValueError):
        return 0
