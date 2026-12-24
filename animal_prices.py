"""Animal prices — `!sell all` ke preview/estimate ke liye.

Do source use hote hain:

1. **Bundled** table (neeche) — engine ke ``utils/emojis.json`` se generate hui
   hai (OwO ke asli sell prices: bee=1, cat=10, dragon=5000, gowl=15000,
   gpanda=30000, dgorilla=250000, hlizard=1000000 …).
2. **Overrides** — ``<engine>/data/animal_prices.json`` (``{"bee": 1, "myanimal": 500}``)
   aur ``<engine>/utils/emojis.json`` (runtime par fresh prices).

Rank table OwO wiki se: Common 1, Uncommon 3, Rare 10, Epic 250, Mythical 5,000,
Special 6,000, Legendary 15,000, Gem 30,000, Bot 50,000, Fabled 250,000,
Distorted 300,000, Hidden 1,000,000. Jo animal table me nahi mila use **guess
nahi** karte — panel "unknown" dikhata hai.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional

# ---------------------------------------------------------------- rank prices
RANK_SELL: Dict[str, int] = {
    "common": 1,
    "uncommon": 3,
    "rare": 10,
    "epic": 250,
    "mythical": 5_000,
    "special": 6_000,
    "legendary": 15_000,
    "gem": 30_000,
    "bot": 50_000,
    "patreon": 1_000,
    "custompatreon": 50_000,
    "fabled": 250_000,
    "distorted": 300_000,
    "hidden": 1_000_000,
}

# ------------------------------------------------------------- bundled prices
BUNDLED_PRICES: Dict[str, int] = {
    "baby_chick": 3,
    "bee": 1,
    "bug": 1,
    "butterfly": 1,
    "cat": 10,
    "chipmunk": 3,
    "cow": 10,
    "crocodile": 250,
    "dboar": 250000,
    "deagle": 250000,
    "dfrog": 250000,
    "dgorilla": 250000,
    "dog": 10,
    "dove": 5000,
    "dragon": 5000,
    "dwolf": 250000,
    "elephant": 250,
    "gcamel": 30000,
    "gdeer": 15000,
    "gfish": 30000,
    "gfox": 15000,
    "ghost": 5000,
    "glion": 15000,
    "gowl": 15000,
    "gpanda": 30000,
    "gshrimp": 30000,
    "gspider": 30000,
    "gsquid": 15000,
    "hkoala": 1000000,
    "hlizard": 1000000,
    "hmonkey": 1000000,
    "hsnake": 1000000,
    "hsquid": 1000000,
    "lady_beetle": 1,
    "mouse": 3,
    "penguin": 250,
    "pig": 10,
    "rabbit": 3,
    "rooster": 3,
    "sheep": 10,
    "snail": 1,
    "snowman": 5000,
    "tiger": 250,
    "unicorn": 5000,
    "whale": 250,
}

# --------------------------------------------------------------- rank mapping
ANIMAL_RANKS: Dict[str, str] = {}


def _add(rank: str, names: Iterable[str]) -> None:
    for name in names:
        ANIMAL_RANKS[name.strip().lower()] = rank


_add("common", ["bee", "bug", "snail", "beetle", "lady_beetle", "butterfly"])
_add("uncommon", ["chick", "baby_chick", "mouse", "chicken", "rooster", "rabbit", "chipmunk"])
_add("rare", ["sheep", "pig", "cow", "dog", "cat"])
_add("epic", ["crocodile", "tiger", "penguin", "elephant", "whale"])
_add("mythical", ["dragon", "unicorn", "snowman", "ghost", "dove"])
_add("legendary", ["deer", "fox", "lion", "owl", "squid"])
_add("fabled", ["boar", "eagle", "frog", "gorilla", "wolf"])
_add("gem", ["camel", "fish", "panda", "shrimp", "spider"])
_add("hidden", ["koala", "lizard", "monkey", "snake", "octopus"])
_add("bot", ["dinobot", "giraffbot", "slothbot", "hedgebot", "lobbot"])
_add("patreon", ["pbird", "pdolphin", "pogre", "pscorpion", "ptiger"])
_add(
    "distorted",
    [
        "glitchparrot",
        "glitchotter",
        "glitchraccoon",
        "glitchflamingo",
        "glitchzebra",
    ],
)

# Zoo me kabhi "Glitchparrot" aata hai, table me "d..." prefix — dono chalane do.
for name, rank in list(ANIMAL_RANKS.items()):
    ANIMAL_RANKS.setdefault(f"g{name}", rank)
    ANIMAL_RANKS.setdefault(f"d{name}", rank)

MAX_ESTIMATE_ANIMALS = 500  # safety cap (galat parse se bada number na aaye)


# ------------------------------------------------------------------- helpers
def normalize_name(name: Any) -> str:
    """``Bee`` / ``baby chick`` / ``baby-chick`` → ``baby_chick``."""
    text = str(name or "").strip().lower().replace("-", "_").replace(" ", "_")
    return "".join(ch for ch in text if ch.isalnum() or ch == "_")


def _plural_variants(key: str) -> List[str]:
    if key.endswith("ies"):
        return [key[:-3] + "y", key[:-1]]
    if key.endswith("es"):
        return [key[:-2], key[:-1]]
    if key.endswith("s"):
        return [key[:-1]]
    return []


def price_of(name: Any, *, prices: Optional[Dict[str, int]] = None) -> Optional[int]:
    """Ek animal ka sell price (``None`` = table me nahi mila)."""
    key = normalize_name(name)
    if not key:
        return None
    table = prices if prices is not None else BUNDLED_PRICES
    if key in table:
        return int(table[key])
    for variant in _plural_variants(key):
        if variant in table:
            return int(table[variant])
    rank = ANIMAL_RANKS.get(key) or ANIMAL_RANKS.get(_plural_variants(key)[0] if _plural_variants(key) else "")
    if rank and rank in RANK_SELL:
        return int(RANK_SELL[rank])
    return None


def load_json_prices(path: Any) -> Dict[str, int]:
    """``{"bee": 1}`` ya ``{"<:bee:123>": {"name": "bee", "sell_price": 1}}``."""
    try:
        doc = json.loads(Path(path).read_text(encoding="utf-8"))
    except Exception:
        return {}
    if not isinstance(doc, dict):
        return {}
    out: Dict[str, int] = {}
    for key, value in doc.items():
        if isinstance(value, dict):
            name = value.get("name")
            price = value.get("sell_price", value.get("price"))
            if name and price is not None:
                out[normalize_name(name)] = int(price)
        elif isinstance(value, (int, float)):
            out[normalize_name(key)] = int(value)
    return out


def price_table(base_dir: Any = None) -> Dict[str, int]:
    """Bundled + engine ke ``utils/emojis.json`` + ``data/animal_prices.json``."""
    table = dict(BUNDLED_PRICES)
    if base_dir:
        base = Path(base_dir)
        table.update(load_json_prices(base / "utils" / "emojis.json"))
        table.update(load_json_prices(base / "data" / "animal_prices.json"))
    return table


def estimate(
    animals: Iterable[Dict[str, Any]],
    *,
    prices: Optional[Dict[str, int]] = None,
) -> Dict[str, Any]:
    """``[{"name","count"}]`` → ``{cowoncy, known, unknown, total}``."""
    table = prices if prices is not None else BUNDLED_PRICES
    cowoncy = 0
    total = 0
    known = 0
    unknown: List[str] = []
    for row in animals or []:
        name = row.get("name")
        try:
            count = int(row.get("count") or 0)
        except (TypeError, ValueError):
            count = 0
        if count <= 0:
            continue
        total += count
        unit = price_of(name, prices=table)
        if unit is None:
            if str(name) not in unknown:
                unknown.append(str(name))
            continue
        known += count
        cowoncy += unit * count
        if total > MAX_ESTIMATE_ANIMALS:
            break
    return {
        "cowoncy": int(cowoncy),
        "total": int(total),
        "known": int(known),
        "unknown": unknown[:8],
        "unknown_count": len(unknown),
    }
