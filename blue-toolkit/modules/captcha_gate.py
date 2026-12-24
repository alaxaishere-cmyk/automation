# This file is part of blue-toolkit.
# blue-toolkit is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.

"""Captcha provider gate — order, low-credit pause, auto-switch.

Pure logic (no Discord, no network) so the panel and the solver can both trust
it and it can be unit-tested:

* which provider should solve next (``select_provider``)
* when has a provider run out of paid credits (``provider_state``)
* when every provider is out, so the bot must auto-pause
  (``should_pause``)
* whether a captcha even needs a *paid* solve or it was just OwO saying
  "nothing to do" (``needs_paid_solve``)

Costs are per solve, in the provider's own unit:

    captchaly  -> USD balance, ~0.10 per hCaptcha solve
    yescaptcha -> credits,    ~30   per hCaptcha solve

So ``min_credits`` means "how many solves must stay in the tank"; with the
default of 2 a provider pauses as soon as only 2 solves are left (the
operator's "1–2 credits bachne par pause" rule).
"""

from __future__ import annotations

import os

import time
from typing import Any, Dict, Iterable, List, Optional, Sequence

PROVIDERS: tuple = ("captchaly", "yescaptcha")

#: Approximate price of one hCaptcha solve, in that provider's unit.
# Captchaly ka asli rate ~$0.003 per hCaptcha solve hai (~$0.10 = 35 solves).
# Pehle $0.10 likha tha (33x zyada), isliye balance $0.30 par hi provider "low"
# ho kar pause ho jata tha — jabki 100+ solves bache hote the.
_CAPTCHALY_COST = os.environ.get("CAPTCHALY_SOLVE_COST", "").strip()
try:
    _CAPTCHALY_COST = float(_CAPTCHALY_COST) if _CAPTCHALY_COST else 0.003
except ValueError:
    _CAPTCHALY_COST = 0.003

SOLVE_COST: Dict[str, float] = {"captchaly": _CAPTCHALY_COST, "yescaptcha": 30.0}

DEFAULT_MIN_CREDITS = 2

#: Solver errors that mean "there is no captcha" — spending money cannot help.
NO_CHALLENGE_REASONS = frozenset(
    {
        "no_challenge",
        "no_active_challenge",
        "no_captcha_token",
        "already_verified",
        "already_solved",
        "nothing_to_solve",
    }
)

STATE_OK = "ok"
STATE_LOW = "low"
STATE_EMPTY = "empty"
STATE_UNKNOWN = "unknown"


# ------------------------------------------------------------------ ordering
def normalize_order(
    raw: Any, default: Sequence[str] = PROVIDERS
) -> List[str]:
    """``"yescaptcha,captchaly"`` / ``["captchaly"]`` → clean provider list."""
    if isinstance(raw, str):
        items: Iterable[str] = raw.replace(";", ",").replace(" ", ",").split(",")
    elif isinstance(raw, (list, tuple, set)):
        items = [str(item) for item in raw]
    else:
        items = []

    order: List[str] = []
    for item in items:
        name = str(item or "").strip().lower()
        if name in PROVIDERS and name not in order:
            order.append(name)
    # Failover must always be possible: configured providers first, the rest after.
    for name in PROVIDERS:
        if name not in order:
            order.append(name)
    if not order:
        order = [name for name in default if name in PROVIDERS]
    return order


def next_provider(order: Sequence[str], current: Optional[str]) -> Optional[str]:
    order = normalize_order(order)
    if not order:
        return None
    current = str(current or "").strip().lower()
    if current not in order:
        return order[0]
    index = (order.index(current) + 1) % len(order)
    return order[index]


# ------------------------------------------------------------------- credits
def solve_cost(provider: str) -> float:
    return SOLVE_COST.get(str(provider or "").strip().lower(), 0.0)


def credit_floor(provider: str, min_credits: int = DEFAULT_MIN_CREDITS) -> float:
    """Balance (in provider units) that still counts as "enough".

    ``min_credits=2`` on captchaly → 0.20 USD; on yescaptcha → 60 credits.
    """
    try:
        wanted = max(0, int(min_credits))
    except (TypeError, ValueError):
        wanted = DEFAULT_MIN_CREDITS
    return round(solve_cost(provider) * wanted, 6)


def provider_state(
    balance: Optional[float],
    provider: str = "",
    min_credits: int = DEFAULT_MIN_CREDITS,
) -> str:
    """``ok`` / ``low`` / ``empty`` / ``unknown`` for one provider balance."""
    if balance is None:
        return STATE_UNKNOWN
    try:
        value = float(balance)
    except (TypeError, ValueError):
        return STATE_UNKNOWN
    if value <= 0:
        return STATE_EMPTY
    if value <= credit_floor(provider, min_credits):
        return STATE_LOW
    return STATE_OK


def solves_left(
    balance: Optional[float], provider: str = ""
) -> Optional[int]:
    if balance is None:
        return None
    cost = solve_cost(provider)
    if cost <= 0:
        return None
    try:
        return max(0, int(float(balance) / cost))
    except (TypeError, ValueError):
        return None


def usable_states() -> tuple:
    return (STATE_OK, STATE_UNKNOWN)


def select_provider(
    states: Dict[str, str],
    order: Sequence[str] = PROVIDERS,
) -> Optional[str]:
    """First provider in ``order`` that may still pay for a solve."""
    for name in normalize_order(order):
        if states.get(name, STATE_UNKNOWN) in usable_states():
            return name
    return None


def should_pause(
    states: Dict[str, str],
    order: Sequence[str] = PROVIDERS,
) -> bool:
    """True when no provider can pay for another solve → auto-pause."""
    if not normalize_order(order):
        return False
    return select_provider(states, order) is None


def summarize(
    states: Dict[str, str],
    balances: Optional[Dict[str, Optional[float]]] = None,
    min_credits: int = DEFAULT_MIN_CREDITS,
) -> str:
    balances = balances or {}
    marks = {STATE_OK: "🟢", STATE_LOW: "🟡", STATE_EMPTY: "🔴", STATE_UNKNOWN: "⚪"}
    parts = []
    for name in PROVIDERS:
        state = states.get(name, STATE_UNKNOWN)
        balance = balances.get(name)
        text = marks.get(state, "•")
        text += f" {name}"
        if balance is not None:
            text += f" {_fmt(balance)}"
            left = solves_left(balance, name)
            if left is not None:
                text += f" (~{left} solve)"
        elif state == STATE_UNKNOWN:
            text += " —"
        if state == STATE_LOW:
            text += f" · low (floor {_fmt(credit_floor(name, min_credits))})"
        parts.append(text)
    return " · ".join(parts)


def _fmt(value: Any) -> str:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return str(value)
    if number == int(number):
        return str(int(number))
    return f"{number:.2f}"


# --------------------------------------------------------------------- pause
def needs_paid_solve(reason: Optional[str]) -> bool:
    """False when the failure was "no captcha here" (credits must not be spent)."""
    text = str(reason or "").strip().lower()
    if not text:
        return True
    if text in NO_CHALLENGE_REASONS:
        return False
    return not any(part in text for part in NO_CHALLENGE_REASONS)


# ------------------------------------------------------------- runtime state
class CaptchaGate:
    """Small in-memory state machine used by ``WebSolver``.

    ``note()`` records a fresh balance, ``state_of()`` classifies it, and
    ``pick()`` answers "who solves this captcha?". Nothing here touches the
    network — the caller refreshes balances and feeds them in.
    """

    def __init__(
        self,
        order: Optional[Sequence[str]] = None,
        min_credits: int = DEFAULT_MIN_CREDITS,
        ttl: float = 120.0,
    ) -> None:
        self.order: List[str] = normalize_order(order)
        self.min_credits: int = max(0, int(min_credits or 0))
        self.ttl: float = max(5.0, float(ttl or 120.0))
        self._balances: Dict[str, Optional[float]] = {}
        self._checked: Dict[str, float] = {}
        self._keys: Dict[str, str] = {}
        self.last_switch: Optional[Dict[str, str]] = None

    # -- config
    def configure(
        self,
        order: Optional[Sequence[str]] = None,
        min_credits: Optional[int] = None,
    ) -> bool:
        """Returns True when the effective config changed."""
        new_order = normalize_order(order if order is not None else self.order)
        try:
            new_min = self.min_credits if min_credits is None else max(0, int(min_credits))
        except (TypeError, ValueError):
            new_min = self.min_credits
        changed = new_order != self.order or new_min != self.min_credits
        self.order, self.min_credits = new_order, new_min
        return changed

    # -- balances
    def note(
        self,
        provider: str,
        balance: Optional[float],
        key: Optional[str] = None,
    ) -> str:
        name = str(provider or "").strip().lower()
        if name not in PROVIDERS:
            return STATE_UNKNOWN
        try:
            value = None if balance is None else float(balance)
        except (TypeError, ValueError):
            value = None
        self._balances[name] = value
        self._checked[name] = time.time()
        if key is not None:
            self._keys[name] = str(key)
        return self.state_of(name)

    def state_of(self, provider: str) -> str:
        name = str(provider or "").strip().lower()
        return provider_state(self._balances.get(name), name, self.min_credits)

    def states(self) -> Dict[str, str]:
        return {name: self.state_of(name) for name in PROVIDERS}

    def balances(self) -> Dict[str, Optional[float]]:
        return dict(self._balances)

    def is_fresh(self, provider: str) -> bool:
        name = str(provider or "").strip().lower()
        stamp = self._checked.get(name)
        return bool(stamp) and (time.time() - stamp) < self.ttl

    def stale_providers(self, candidates: Sequence[str] = PROVIDERS) -> List[str]:
        return [name for name in candidates if not self.is_fresh(name)]

    def mark_empty(self, provider: str) -> None:
        """Provider said "insufficient funds" → treat as empty right away."""
        name = str(provider or "").strip().lower()
        if name in PROVIDERS:
            self._balances[name] = 0.0
            self._checked[name] = time.time()

    def mark_low(self, provider: str) -> None:
        name = str(provider or "").strip().lower()
        if name in PROVIDERS:
            self._balances[name] = credit_floor(name, self.min_credits)
            self._checked[name] = time.time()

    # -- decisions
    def usable(self) -> List[str]:
        return [
            name
            for name in self.order
            if self.state_of(name) in usable_states()
        ]

    def pick(self, prefer: Optional[str] = None) -> Optional[str]:
        """Preferred provider if it can pay, else the next usable one."""
        prefer = str(prefer or "").strip().lower()
        usable = self.usable()
        if prefer in usable:
            return prefer
        chosen = select_provider(self.states(), self.order)
        if chosen and prefer and chosen != prefer:
            self.last_switch = {"from": prefer, "to": chosen}
        return chosen

    def exhausted(self) -> bool:
        return should_pause(self.states(), self.order)

    def summary(self) -> str:
        return summarize(self.states(), self._balances, self.min_credits)

    def snapshot(self) -> Dict[str, Any]:
        return {
            "order": list(self.order),
            "min_credits": self.min_credits,
            "balances": dict(self._balances),
            "states": self.states(),
            "exhausted": self.exhausted(),
            "at": time.time(),
        }
