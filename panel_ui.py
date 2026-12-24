"""Light, boxed (Components V2 Container) cards for the panel.

Discord's newer "container" look — bordered card, bullet lines, separators and
muted footer — is available through Components V2 (discord.py >= 2.6). Ye module
sirf **naye** cards banata hai (`!stock`, `!web`); purane renderer/embeds ko
chhoota nahi.

Design rules (jaisa user ne choose kiya):
* light + minimal: thin accent bar, dark slate text, muted meta line
* bullets `•`, right side numbers, `»` rows for per-account data
* har builder ke do roop: Components V2 view (agar available) aur embed fallback
"""

from __future__ import annotations

import os
import time
from typing import Any, Dict, Iterable, List, Optional, Sequence

import discord

# --------------------------------------------------------------------- palette
ACCENT_BLUE = 0x2F6BFF
ACCENT_GREEN = 0x1DB954
ACCENT_AMBER = 0xF5A524
ACCENT_RED = 0xE5484D

LIGHT_PALETTE = {
    "bg": 0xF7F8FA,
    "text": 0x1F2430,
    "muted": 0x6B7280,
    "border": 0xE3E7EE,
}

# Baju wali rangeen line (container accent). User ne plain box maanga tha —
# default OFF. Wapas chahiye to CARD_ACCENT_BAR=1 karo.
def accent_bar_enabled() -> bool:
    raw = str(os.getenv("CARD_ACCENT_BAR", "0")).strip().lower()
    return raw not in ("", "0", "false", "no", "off")


STATE_DOT = {
    "ok": "🟢",
    "low": "🟡",
    "empty": "🔴",
    "unknown": "⚪",
}


def components_v2_available() -> bool:
    """discord.py 2.6+ me Components V2 (Container/LayoutView) hota hai."""
    return all(
        hasattr(discord.ui, name)
        for name in ("LayoutView", "Container", "TextDisplay")
    )


# ----------------------------------------------------------------- text lines
def stock_card_lines(
    rows: Sequence[Dict[str, Any]],
    *,
    total: int = 0,
    limit: int = 20,
    hidden_old: int = 0,
    data_note: str = "",
    now: Optional[float] = None,
) -> List[str]:
    """`!stock` ke box ke andar ki lines (pure — testable).

    ``hidden_old`` = stats.json me pade purane accounts (jo ab configured nahi),
    ``data_note`` = "live" ya "3h purana" jaisa source hint.
    """
    fresh = sum(1 for row in rows if not row.get("stale") and row.get("has_data", True))
    lines = [
        "## 📦 NEXCORD STOCK",
        f"• **Total** — {total:,} cowoncy",
        f"• **Accounts** — {len(rows)} ({fresh} fresh · {len(rows) - fresh} purane)",
    ]
    if hidden_old:
        lines.append(f"• **Old** — {hidden_old} purane accounts hidden (configured nahi)")
    if not rows:
        lines.append("• Koi balance nahi mila — 🔄 Refresh (live) dabao.")
    else:
        lines.extend(["", "─────────────────────────────"])
        for row in rows[:limit]:
            name = str(row.get("name") or row.get("uid") or "?")
            if row.get("has_data") is False:
                lines.append(f"» `{name}` — — *(no data)*")
                continue
            cash = int(row.get("cash") or 0)
            mark = " ⚠️" if row.get("stale") else ""
            lines.append(f"» `{name}` — **{cash:,}**{mark}")
        if len(rows) > limit:
            lines.append(f"… +{len(rows) - limit} more")
    footer = "-# refresh (live) = har account se `owo cash`"
    if data_note:
        footer += f" · data: {data_note}"
    lines.extend(["", footer])
    return lines


def web_card_lines(
    state: Dict[str, Any],
    *,
    port: int = 8000,
    ttl_min: int = 55,
    now: Optional[float] = None,
) -> List[str]:
    """`!web` ke box ke andar ki lines (pure — testable)."""
    now = time.time() if now is None else now
    url = str(state.get("url") or "")
    started = float(state.get("started_at") or 0)
    alive = bool(url) and float(state.get("pid") or 0) > 0
    lines = ["## 🌐 DASHBOARD"]
    if not alive:
        lines.extend(
            [
                f"• **Status** — 🔴 tunnel off",
                f"• **Port** — {port} (localhost)",
                "• **Next** — **▶ Start Tunnel** dabao (pinggy link banega)",
            ]
        )
        lines.extend(["", "-# pinggy free link har restart par badalta hai"])
        return lines

    up = max(0, int(now - started)) if started else 0
    left = max(0, int(round(ttl_min - up / 60.0)))
    lines.extend(
        [
            f"• **URL** — {url}",
            f"• **Port** — {port} (localhost)",
            f"• **Uptime** — {up // 60:02d}:{up % 60:02d} · link ~{left} min aur",
            "• **Login** — `config/auth.json` ka username/password",
        ]
    )
    lines.extend(["", "-# owner-only tunnel · pinggy"])
    return lines


def provider_card_lines(
    providers: Iterable[Dict[str, Any]],
    *,
    active: str = "",
    order: Sequence[str] = (),
    min_credits: int = 2,
) -> List[str]:
    """Providers card (boxed) — sentences ki jagah aligned rows."""
    lines = ["## 🔑 CAPTCHA PROVIDERS"]
    rows = list(providers)
    for row in rows:
        name = str(row.get("name") or "?")
        state = str(row.get("state") or "unknown")
        dot = STATE_DOT.get(state, "⚪")
        detail = str(row.get("detail") or "")
        tick = " ◦ *active*" if name.lower() == active.lower() else ""
        lines.append(f"{dot} **{name}** — {detail}{tick}")
    if order:
        lines.append("")
        lines.append("• **Order** — " + " → ".join(str(n) for n in order))
        lines.append(f"• **Min credits** — {min_credits} solve floor")
    return lines


# ------------------------------------------------------------------- building
def _clean(lines: Sequence[str]) -> str:
    return "\n".join(line for line in lines if line is not None)


def build_box_view(
    title_lines: Sequence[str],
    *,
    accent: Optional[int] = None,
    buttons: Optional[Sequence[discord.ui.Item]] = None,
    timeout: Optional[float] = None,
) -> Optional["discord.ui.LayoutView"]:
    """Components V2 container; agar version support nahi karta to ``None``.

    ``accent`` sirf tab lagta hai jab ``CARD_ACCENT_BAR=1`` ho — warna box
    bilkul plain rehta hai (koi left line nahi).
    """
    if not components_v2_available():
        return None
    view = discord.ui.LayoutView(timeout=timeout)
    if accent is not None and accent_bar_enabled():
        container = discord.ui.Container(accent_colour=discord.Colour(accent))
    else:
        container = discord.ui.Container()
    container.add_item(discord.ui.TextDisplay(_clean(title_lines)))
    if buttons:
        container.add_item(discord.ui.ActionRow(*buttons))
    view.add_item(container)
    return view


def build_fallback_embed(
    lines: Sequence[str],
    *,
    accent: int = ACCENT_BLUE,
    title: str = "NEXCORD DIGITAL SERVICE",
) -> discord.Embed:
    """Purana embed — jab Components V2 available na ho."""
    body = _clean(lines)
    # heading markdown embed me kaam nahi karta — saaf plain text bhejo
    body = body.replace("## ", "").replace("-# ", "")
    embed = discord.Embed(title=title, description=body[:4000], colour=discord.Colour(accent))
    return embed


class CallbackButton(discord.ui.Button):
    """Chhota helper — box ke andar handler wala button (ya link button)."""

    def __init__(
        self,
        label: str,
        handler=None,
        *,
        url: str = "",
        style: discord.ButtonStyle = discord.ButtonStyle.primary,
        emoji: str = "",
    ) -> None:
        if url:
            super().__init__(label=label, style=discord.ButtonStyle.link, url=url)
        else:
            super().__init__(label=label, style=style)
        if emoji and not url:
            self.emoji = emoji
        self._handler = handler

    async def callback(self, interaction: discord.Interaction) -> None:
        if self._handler is None:
            await interaction.response.defer()
            return
        await self._handler(interaction)
