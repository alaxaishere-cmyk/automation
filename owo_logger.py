"""OwO cowoncy-transfer logging for Nexcord Digital Service.

Two sources feed the log channel:

1. **Live channel messages** — the controller bot is already in your server, so
   it reads OwO's public transfer messages (``**A** sent **500** cowoncy to
   **B**!``) and mirrors them into the channel you set with
   ``/owologs set #channel``.
2. **DM transfers** — accounts that transfer inside OwO DMs are invisible to the
   controller.  A tiny hook on the NeuraSelf side can append one JSON object per
   line to ``data/owo_transfers.jsonl``; this module tails that feed and posts
   the same embeds::

       {"sender": "acc_1", "target": "r0han", "amount": 500, "ts": 1733900000.0,
        "sender_id": "123", "target_id": "456", "source": "dm"}

This file holds only parsing + persistence so it can be unit-tested without a
live Discord connection.
"""

from __future__ import annotations

import json
import re
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

# Official OwO bot application id (same on every server).
OWO_BOT_ID = 408785106942164992

CONFIG_FILENAME = "owologs.json"
DM_FEED_FILENAME = "owo_transfers.jsonl"
MAX_FEED_CHUNK_BYTES = 512 * 1024

# OwO transfer confirmation, e.g.
#   **blue** sent **5,000** cowoncy to **tanziro**!
#   **blue** gave **500** <:cowoncy:416043450337853441> to **tanziro**
# A "party" is either a real mention (<@123>) or a bold display name (**blue**).
_PARTY_TEMPLATE = (
    r"(?:<@!?(?P<{role}_id>\d{{15,25}})>|\*\*(?P<{role}_name>[^*\n]{{1,80}})\*\*"
    r"|@(?P<{role}_at>[^\s,<!]{{1,80}}))"
)

_TRANSFER_RE = re.compile(
    _PARTY_TEMPLATE.format(role="sender")
    + r"\s+(?:sent|gave|paid|transferred)\s+"
    r"(?:\*\*(?P<amount>[\d,]+)\*\*|(?P<amount_plain>[\d,]{1,15}))\s*"
    r"(?:cowoncy|<a?:cowoncy:\d+>|:cowoncy:)?\s*to\s+"
    + _PARTY_TEMPLATE.format(role="target"),
    re.IGNORECASE,
)

# Placed as a whole message in some OwO builds.
_ARROW_RE = re.compile(
    r"\*\*(?P<sender>[^*\n]{1,80})\*\*\s*(?:→|->)\s*"
    r"\*\*(?P<amount>[\d,]+)\*\*\s*"
    r"(?:cowoncy)?\s*(?:→|->)\s*\*\*(?P<target>[^*\n]{1,80})\*\*",
    re.IGNORECASE,
)

NOISE_PHRASES = (
    "don't have enough",
    "dont have enough",
    "not enough cowoncy",
    "you can't send",
    "you cannot send",
    "can't send cowoncy to yourself",
    "invalid user",
)


def parse_transfer(text: str) -> Optional[Dict[str, Any]]:
    """Return ``{"sender", "target", "amount"}`` for a transfer line, else None."""
    if not text:
        return None
    clean = str(text).strip()
    if not clean or len(clean) > 600:
        return None
    lowered = clean.lower()
    if any(phrase in lowered for phrase in NOISE_PHRASES):
        return None

    match = _TRANSFER_RE.search(clean) or _ARROW_RE.search(clean)
    if not match:
        return None

    groups = match.groupdict()
    raw_amount = groups.get("amount") or groups.get("amount_plain") or ""
    try:
        amount = int(str(raw_amount).replace(",", ""))
    except (TypeError, ValueError):
        return None
    if amount <= 0:
        return None

    def _party(role: str) -> Tuple[str, Optional[str]]:
        pid = groups.get(f"{role}_id")
        name = (
            groups.get(f"{role}_name")
            or groups.get(f"{role}_at")
            or groups.get(role)
            or ""
        ).strip()
        if pid:
            return pid, pid
        return name, None

    sender, sender_id = _party("sender")
    target, target_id = _party("target")
    if not sender or not target:
        return None
    return {
        "sender": sender,
        "target": target,
        "amount": amount,
        "sender_id": sender_id,
        "target_id": target_id,
    }


class OwologsStore:
    """Persisted OwO-log settings (``config/owologs.json`` in the NeuraSelf dir)."""

    def __init__(self, base_dir: Path) -> None:
        self.base_dir = Path(base_dir)
        self.path = self.base_dir / "config" / CONFIG_FILENAME
        self.enabled: bool = False
        self.channel_id: Optional[int] = None
        self.mode: str = "all"  # "all" = every visible transfer, "mine" = only our accounts
        self.count: int = 0
        self.last_event_ts: float = 0.0
        self.load()

    # ── persistence ──────────────────────────────────────────────────────
    def load(self) -> None:
        if not self.path.is_file():
            return
        try:
            doc = json.loads(self.path.read_text(encoding="utf-8"))
        except Exception:
            return
        if not isinstance(doc, dict):
            return
        channel_id = doc.get("channel_id")
        self.enabled = bool(doc.get("enabled")) and isinstance(channel_id, int)
        self.channel_id = channel_id if isinstance(channel_id, int) else None
        mode = str(doc.get("mode") or "all").lower()
        self.mode = mode if mode in ("all", "mine") else "all"
        try:
            self.count = int(doc.get("count") or 0)
        except (TypeError, ValueError):
            self.count = 0
        try:
            self.last_event_ts = float(doc.get("last_event_ts") or 0.0)
        except (TypeError, ValueError):
            self.last_event_ts = 0.0

    def save(self) -> None:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            payload = {
                "enabled": bool(self.enabled),
                "channel_id": self.channel_id,
                "mode": self.mode,
                "count": int(self.count),
                "last_event_ts": float(self.last_event_ts),
            }
            self.path.write_text(
                json.dumps(payload, indent=2) + "\n", encoding="utf-8"
            )
        except Exception:
            pass

    # ── mutators ─────────────────────────────────────────────────────────
    def set_channel(self, channel_id: int) -> None:
        self.channel_id = int(channel_id)
        self.enabled = True
        self.save()

    def disable(self) -> None:
        self.enabled = False
        self.save()

    def set_mode(self, mode: str) -> str:
        self.mode = "mine" if str(mode).lower().startswith("m") else "all"
        self.save()
        return self.mode

    def record_event(self) -> None:
        self.count += 1
        self.last_event_ts = time.time()
        self.save()

    @property
    def dm_feed_path(self) -> Path:
        return self.base_dir / "data" / DM_FEED_FILENAME


def read_dm_events(path: Path, offset: int) -> Tuple[List[Dict[str, Any]], int]:
    """Read complete JSON lines from ``path`` starting at ``offset``.

    A half-written trailing line is left for the next call, so the returned
    offset always points at a line boundary.
    """
    path = Path(path)
    if not path.is_file():
        return [], 0
    try:
        size = path.stat().st_size
    except OSError:
        return [], offset
    if offset < 0 or offset > size:  # file rotated / truncated
        offset = 0
    try:
        with path.open("rb") as handle:
            handle.seek(offset)
            chunk = handle.read(MAX_FEED_CHUNK_BYTES)
            end_offset = handle.tell()
    except OSError:
        return [], offset
    if not chunk:
        return [], size

    text = chunk.decode("utf-8", "ignore")
    if not text.endswith("\n"):
        cut = text.rfind("\n")
        if cut == -1:
            return [], offset  # nothing complete yet
        text = text[: cut + 1]
        end_offset = offset + len(text.encode("utf-8"))

    events: List[Dict[str, Any]] = []
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            doc = json.loads(line)
        except Exception:
            continue
        if isinstance(doc, dict):
            events.append(doc)
    return events, end_offset


def normalise_dm_event(doc: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """Validate one JSONL record; returns a clean event or None."""
    if not isinstance(doc, dict):
        return None
    sender = str(doc.get("sender") or "").strip()
    target = str(doc.get("target") or "").strip()
    if not sender or not target:
        return None
    try:
        amount = int(float(doc.get("amount")))
    except (TypeError, ValueError):
        return None
    if amount <= 0:
        return None
    try:
        ts = float(doc.get("ts"))
    except (TypeError, ValueError):
        ts = time.time()
    return {
        "sender": sender,
        "target": target,
        "amount": amount,
        "ts": ts,
        "sender_id": doc.get("sender_id"),
        "target_id": doc.get("target_id"),
        "source": str(doc.get("source") or "dm"),
        "event_id": str(doc.get("event_id") or f"dm:{sender}:{target}:{amount}:{int(ts)}"),
    }
