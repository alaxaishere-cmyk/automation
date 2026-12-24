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

import animal_prices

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
def clean_name(value: Any) -> str:
    """``i_m_rocky_bhai.`` → ``i_m_rocky_bhai`` (accounts.json ke trailing dot)."""
    text = str(value or "").strip()
    text = text.rstrip(" ._-–—")
    return text or "?"


def _one_line_names(names: Sequence[str], *, limit: int = 12) -> List[str]:
    rows: List[str] = []
    for name in list(names)[:limit]:
        rows.append(f"» `{clean_name(name)}`")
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
        name = clean_name(row.get("name") or row.get("uid"))
        if row.get("error") and not row.get("matched"):
            piece = f"» `{name}` — ⚠️ {row.get('error')}"
            snippet = str(row.get("reply") or "").strip().replace("\n", " ")
            if snippet:
                piece += f" · \"{snippet[:60]}\""
            lines.append(piece)
            continue
        if row.get("empty"):
            lines.append(f"» `{name}` — kuch nahi tha ⚪")
            continue
        if row.get("count") is None:
            # Reply aaya par count nahi mila ("and finds: …") — kaam ho gaya.
            lines.append(f"» `{name}` — ✅ chala (count nahi mila)")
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


def zoo_running_lines(count: int, *, gap_sec: float = 4.0) -> List[str]:
    """Zoo check shuru — kuch nahi bikta."""
    info = kind_info(kind="sell")
    eta = int(round(max(0, count) * (float(gap_sec) + 20.0)))
    return [
        f"## {info['emoji']} SELL ALL · zoo check",
        f"• **Accounts** — {count}",
        "• **Command** — `owo zoo` (kuch nahi becha jayega)",
        f"• **ETA** — ~{eta // 60}m {eta % 60:02d}s",
        "",
        "-# har account ka zoo padha ja raha hai — phir price estimate aayega",
    ]


def preview_total(
    rows: Sequence[Dict[str, Any]], *, prices: Optional[Dict[str, int]] = None
) -> int:
    """Preview card ka ≈ total cowoncy (sirf jinke price pata hain)."""
    total = 0
    for row in rows:
        animals = row.get("animals") or []
        if not animals or row.get("error"):
            continue
        total += int(animal_prices.estimate(animals, prices=prices)["cowoncy"])
    return total


def preview_lines(
    rows: Sequence[Dict[str, Any]],
    *,
    prices: Optional[Dict[str, int]] = None,
    took: Any = 0,
    limit: int = 25,
) -> List[str]:
    """Zoo preview — per account animals + ≈ cowoncy, grand total."""
    ok = failed = 0
    total_animals = 0
    total_cowoncy = 0
    unknown_all: List[str] = []
    top: List[Dict[str, Any]] = []
    body_rows: List[str] = []

    for row in rows:
        name = clean_name(row.get("name") or row.get("uid"))
        animals = row.get("animals") or []
        if row.get("error") or not animals:
            failed += 1
            piece = f"» `{name}` — ⚠️ {row.get('error') or 'zoo khaali / parse nahi hua'}"
            snippet = str(row.get("raw") or "").strip().replace("\n", " ")
            if snippet:
                piece += f" · \"{snippet[:70]}\""
            body_rows.append(piece)
            continue
        ok += 1
        est = animal_prices.estimate(animals, prices=prices)
        total_animals += int(est["total"])
        total_cowoncy += int(est["cowoncy"])
        for missing in est["unknown"]:
            if missing not in unknown_all:
                unknown_all.append(missing)
        for animal in animals:
            unit = animal_prices.price_of(animal.get("name"), prices=prices)
            if unit:
                top.append({"name": str(animal.get("name")), "count": int(animal.get("count") or 0), "unit": unit})
        body_rows.append(
            f"» `{name}` — **{int(est['total']):,}** animals · ≈ **{int(est['cowoncy']):,}** cowoncy"
        )

    lines = [
        "## 🧨 SELL ALL · preview",
        f"• **Accounts** — {len(rows)} ({ok} zoo ok · {failed} fail)",
        "• **Command** — `owo zoo` (kuch nahi becha)",
    ]
    if not rows:
        lines.append("• ⚠️ Engine ne koi account report nahi kiya.")
        return lines

    lines.append(SEP)
    lines.extend(body_rows[:limit])
    if len(body_rows) > limit:
        lines.append(f"… +{len(body_rows) - limit} more")
    lines.append(SEP)
    lines.append(f"• **Total** — **{total_animals:,}** animals · ≈ **{total_cowoncy:,}** cowoncy")

    if top:
        top.sort(key=lambda item: -(item["unit"] * item["count"]))
        best = top[:2]
        pretty = " · ".join(
            f"`{item['name']}` ×{item['count']} ({item['unit'] * item['count']:,})" for item in best
        )
        lines.append(f"• **Top value** — {pretty}")
    if unknown_all:
        lines.append(
            "• **Unknown** — " + ", ".join(f"`{n}`" for n in unknown_all[:6]) + " (total me nahi jode)"
        )

    meta = _fmt_seconds(took)
    lines.extend(["", f"-# ✅ Sell All dabao → asli `owo sell all` chalega · {meta}"])
    return lines


def sold_compare_lines(
    kind: str,
    rows: Sequence[Dict[str, Any]],
    *,
    estimate_cowoncy: int = 0,
    took: Any = 0,
    engine: str = "",
) -> List[str]:
    """Result card + estimate vs actual line (sell ke baad)."""
    lines = result_lines(kind, rows, took=took, engine=engine)
    actual = sum(int(row.get("cowoncy") or 0) for row in rows if not row.get("error"))
    if estimate_cowoncy:
        diff = actual - int(estimate_cowoncy)
        sign = "+" if diff >= 0 else "−"
        lines.insert(
            len(lines) - 2,
            f"• **Estimate** — ≈ {int(estimate_cowoncy):,} · actual **{actual:,}** "
            f"({sign}{abs(diff):,})",
        )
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
