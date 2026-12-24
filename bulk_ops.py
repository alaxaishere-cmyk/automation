"""Bulk OwO actions — `!sell all`, `!lb all`, `!wc all` ke cards.

Panel engine ko ek request bhejta hai:

    {"action": "bulk", "what": "sell" | "lootbox" | "crate", "gap_sec": 6}

Engine har account se asli OwO command (`owo sell all` / `owo lootbox all` /
`owo crate all`) chalata hai aur per-account result wapas likhta hai. Ye module
sirf **cards** (Components V2 box ke lines) aur kind metadata banata hai — pure
functions, isliye Discord ke bina test ho sakte hain.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional, Sequence

# ------------------------------------------------------------------ metadata
ACCENT_SELL = 0xE5484D
ACCENT_LOOTBOX = 0xF5A524
ACCENT_CRATE = 0x2F6BFF

KINDS: Dict[str, Dict[str, Any]] = {
    "sell": {
        "emoji": "🧨",
        "title": "SELL ALL",
        "owo": "owo sell all",
        "unit": "animals",
        "gain": True,
        "accent": ACCENT_SELL,
        "warn": "saare animals bech diye jayenge — wapas nahi aayenge",
    },
    "lootbox": {
        "emoji": "🎁",
        "title": "LOOTBOX ALL",
        "owo": "owo lootbox all",
        "unit": "lootboxes",
        "gain": False,
        "accent": ACCENT_LOOTBOX,
        "warn": "saare lootboxes khul jayenge",
    },
    "crate": {
        "emoji": "🔫",
        "title": "CRATE ALL",
        "owo": "owo crate all",
        "unit": "crates",
        "gain": False,
        "accent": ACCENT_CRATE,
        "warn": "saare weapon crates khul jayenge",
    },
}

ALIASES = {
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

SEP = "─────────────────────────────"


def normalize_kind(kind: str) -> Optional[str]:
    """``sell`` / ``lb`` / ``wc`` → canonical kind, warna ``None``."""
    key = "".join(ch for ch in str(kind or "").lower() if ch.isalnum())
    return ALIASES.get(key)


def kind_info(kind: str) -> Dict[str, Any]:
    canonical = normalize_kind(kind) or "sell"
    return dict(KINDS[canonical], key=canonical)


def accent_of(kind: str) -> int:
    return int(kind_info(kind).get("accent") or ACCENT_CRATE)


# --------------------------------------------------------------------- cards
def _one_line_names(names: Sequence[str], *, limit: int = 12) -> List[str]:
    rows: List[str] = []
    for name in list(names)[:limit]:
        rows.append(f"» `{name}`")
    if len(names) > limit:
        rows.append(f"… +{len(names) - limit} more")
    return rows


def confirm_lines(
    kind: str,
    accounts: Sequence[str],
    *,
    gap_sec: float = 6.0,
) -> List[str]:
    """Confirm card — kuch chalta nahi jab tak ✅ Confirm na dabao."""
    info = kind_info(kind)
    count = len(accounts)
    lines = [
        f"## {info['emoji']} {info['title']}",
        f"• **Accounts** — {count}",
        f"• **Command** — `{info['owo']}` (har account)",
        f"• **Gap** — {int(round(float(gap_sec)))}s per account (rate-limit safe)",
        f"• **Warning** — {info['warn']}",
    ]
    if accounts:
        lines.append(SEP)
        lines.extend(_one_line_names(accounts))
    else:
        lines.append("• ⚠️ Koi account nahi mila — pehle `!accounts` se add karo.")
    lines.extend(["", f"-# ✅ Confirm dabao tabhi `{info['owo']}` chalega · ❌ Cancel = kuch nahi"])
    return lines


def running_lines(kind: str, count: int, *, gap_sec: float = 6.0) -> List[str]:
    """Confirm ke turant baad ka card (feedback — kaam shuru ho gaya)."""
    info = kind_info(kind)
    per_account = max(8.0, float(gap_sec) + 8.0)
    eta = int(round(count * per_account))
    return [
        f"## {info['emoji']} {info['title']} · chal raha hai",
        f"• **Accounts** — {count}",
        f"• **Command** — `{info['owo']}`",
        f"• **ETA** — ~{eta // 60}m {eta % 60:02d}s",
        "",
        "-# engine ek-ek account par command bhej raha hai — card khud update hoga",
    ]


def _fmt_seconds(value: Any) -> str:
    try:
        total = max(0, int(round(float(value))))
    except (TypeError, ValueError):
        total = 0
    return f"{total // 60}m {total % 60:02d}s" if total >= 60 else f"{total}s"


def result_lines(
    kind: str,
    rows: Sequence[Dict[str, Any]],
    *,
    took: Any = 0,
    engine: str = "",
    limit: int = 25,
) -> List[str]:
    """Result card — per-account rows + totals (total row sirf tab jab data ho)."""
    info = kind_info(kind)
    gain = bool(info.get("gain"))
    unit = str(info.get("unit") or "items")

    ok = empty = failed = 0
    total_count = 0
    total_gain = 0
    for row in rows:
        if row.get("error") and not row.get("matched"):
            failed += 1
            continue
        if row.get("empty"):
            empty += 1
            continue
        ok += 1
        total_count += int(row.get("count") or 0)
        total_gain += int(row.get("cowoncy") or 0)

    title = f"## {info['emoji']} {info['title']} · done"
    lines = [
        title,
        f"• **Accounts** — {len(rows)} ({ok} ok · {empty} empty · {failed} fail)",
        f"• **Command** — `{info['owo']}`",
    ]
    if not rows:
        lines.append("• ⚠️ Engine ne koi account report nahi kiya.")
        return lines

    lines.append(SEP)
    for row in list(rows)[:limit]:
        name = str(row.get("name") or row.get("uid") or "?")
        if row.get("error") and not row.get("matched"):
            lines.append(f"» `{name}` — ⚠️ {row.get('error')}")
            continue
        if row.get("empty"):
            lines.append(f"» `{name}` — kuch nahi tha ⚪")
            continue
        count = int(row.get("count") or 0)
        piece = f"» `{name}` — **{count:,}** {unit}"
        if gain:
            piece += f" · **+{int(row.get('cowoncy') or 0):,}** cowoncy"
        lines.append(piece)
    if len(rows) > limit:
        lines.append(f"… +{len(rows) - limit} more")

    lines.append(SEP)
    total_piece = f"• **Total** — **{total_count:,}** {unit}"
    if gain:
        total_piece += f" · **+{total_gain:,}** cowoncy"
    lines.append(total_piece)

    meta = _fmt_seconds(took)
    if engine:
        meta += f" · engine {engine}"
    lines.extend(["", f"-# {meta}"])
    return lines


def cancelled_lines(kind: str) -> List[str]:
    info = kind_info(kind)
    return [
        f"## {info['emoji']} {info['title']} · cancel",
        "• **Status** — ❌ kuch nahi chala",
        f"• **Command** — `{info['owo']}` (nahi bheja gaya)",
        "",
        "-# koi bhi account touch nahi hua",
    ]


def failure_lines(kind: str, error: str = "") -> List[str]:
    info = kind_info(kind)
    return [
        f"## {info['emoji']} {info['title']} · fail",
        "• **Status** — 🔴 engine se jawab nahi aaya",
        f"• **Error** — {str(error or 'unknown')[:300]}",
        "",
        f"-# panel se ▶ Start karo, phir `{info['owo']}` dobara try karo",
    ]


def request_payload(kind: str, *, gap_sec: float = 6.0) -> Dict[str, Any]:
    """Engine ko bhejne wala JSON (``action: bulk``)."""
    canonical = normalize_kind(kind) or "sell"
    return {
        "action": "bulk",
        "what": canonical,
        "gap_sec": float(gap_sec),
    }
