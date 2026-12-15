# This file is part of blue-toolkit.
# blue-toolkit is a fork of NeuraSelf-UwU by Routo.
#
# Jitter helpers — 9 accounts must never act on the same beat. Anything that
# looks like a metronome (same second, same interval, same offset) is exactly
# the pattern OwO/Discord flag as "macros or botting".
"""Small, dependency-free jitter helpers."""

from __future__ import annotations

import os
import random
from typing import Tuple

DEFAULT_STAGGER = "6,18"


def start_stagger_range(raw: str | None = None) -> Tuple[float, float]:
    """Seconds to wait between two accounts starting.

    Override with ``BLUE_START_STAGGER="6,18"`` (min,max). Bad input falls back
    to the defaults instead of crashing a 9-account startup.
    """
    value = DEFAULT_STAGGER if raw is None else raw
    try:
        parts = [part.strip() for part in str(value).split(",") if part.strip()]
        low = float(parts[0])
        high = float(parts[1]) if len(parts) > 1 else low
    except Exception:
        low, high = 6.0, 18.0
    low = max(0.0, low)
    high = max(low, high)
    return low, high


def start_stagger_delay(raw: str | None = None) -> float:
    """Random delay for the next account start."""
    low, high = start_stagger_range(raw if raw is not None else os.environ.get("BLUE_START_STAGGER"))
    return random.uniform(low, high)


def command_interval(base: float = 2.2, spread: float = 1.8) -> float:
    """Per-account command interval (base + random spread)."""
    base = max(0.0, float(base))
    spread = max(0.0, float(spread))
    return base + random.uniform(0.0, spread)
