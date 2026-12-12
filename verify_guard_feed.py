"""Controller-side helpers for the Verify Guard.

The NeuraSelf side (``blue-toolkit/cogs/verify_guard.py``) writes one JSON object
per line into ``data/verify_events.jsonl`` whenever an OwO "are you a real
human?" challenge starts, escalates, is solved, fails, or a ban notice appears.
This module reads that feed for the Nexcord controller and keeps the shared
settings file (``config/verifyguard.json``) that both sides honour.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, Optional

CONFIG_FILENAME = "verifyguard.json"
DEFAULT_DM_USER_ID = 1556361490456649798

EVENT_LABELS = {
    "detected": "Real-human check detected",
    "escalate": "Still unsolved — your help needed",
    "solved": "Verified automatically",
    "failed": "Verification failed",
    "ban": "OwO ban notice",
}


class VerifyGuardStore:
    """Shared settings + counters for ``/verifyguard``."""

    DEFAULTS: Dict[str, Any] = {
        "enabled": True,
        "auto_solve": True,
        "retry_sec": 25,
        "max_attempts": 24,
        "notify_after_attempt": 7,
        "dm_user_id": DEFAULT_DM_USER_ID,
        "ban_alerts": True,
        "detected_count": 0,
        "solved_count": 0,
        "failed_count": 0,
        "ban_count": 0,
        "last_event_ts": 0.0,
    }

    def __init__(self, base_dir: Path) -> None:
        self.base_dir = Path(base_dir)
        self.path = self.base_dir / "config" / CONFIG_FILENAME
        self.values: Dict[str, Any] = dict(self.DEFAULTS)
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
        for key, default in self.DEFAULTS.items():
            if key not in doc:
                continue
            value = doc[key]
            if isinstance(default, bool):
                self.values[key] = bool(value)
            elif isinstance(default, int):
                try:
                    self.values[key] = int(value)
                except (TypeError, ValueError):
                    pass
            elif isinstance(default, float):
                try:
                    self.values[key] = float(value)
                except (TypeError, ValueError):
                    pass
            else:
                self.values[key] = value

    def save(self) -> None:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.path.write_text(
                json.dumps(self.values, indent=2) + "\n", encoding="utf-8"
            )
        except Exception:
            pass

    def __getitem__(self, key: str) -> Any:
        return self.values.get(key, self.DEFAULTS.get(key))

    def set(self, key: str, value: Any) -> None:
        self.values[key] = value
        self.save()

    def bump(self, event: str) -> None:
        key = {
            "detected": "detected_count",
            "solved": "solved_count",
            "failed": "failed_count",
            "ban": "ban_count",
        }.get(event)
        if key:
            self.values[key] = int(self.values.get(key) or 0) + 1
        self.save()

    @property
    def dm_user_id(self) -> int:
        try:
            return int(self.values.get("dm_user_id") or DEFAULT_DM_USER_ID)
        except (TypeError, ValueError):
            return DEFAULT_DM_USER_ID

    @property
    def feed_path(self) -> Path:
        return self.base_dir / "data" / "verify_events.jsonl"


def event_key(event: Dict[str, Any]) -> str:
    """Unique id so one stage never produces two DMs."""
    return "|".join(
        str(event.get(part) or "")
        for part in ("event", "prompt", "attempt", "account")
    )


def normalise_event(doc: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    if not isinstance(doc, dict):
        return None
    kind = str(doc.get("event") or "").strip().lower()
    if kind not in EVENT_LABELS:
        return None
    try:
        ts = float(doc.get("ts"))
    except (TypeError, ValueError):
        return None
    out = dict(doc)
    out["event"] = kind
    out["ts"] = ts
    out["account"] = str(doc.get("account") or "account")
    out["url"] = str(doc.get("url") or "")
    return out
