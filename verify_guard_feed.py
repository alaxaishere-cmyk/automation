"""Controller-side helpers for the Verify Guard.

The NeuraSelf side (``blue-toolkit/cogs/verify_guard.py``) writes one JSON object
per line into ``data/verify_events.jsonl`` whenever an OwO "are you a real
human?" challenge starts, escalates, is solved, fails, or a ban notice appears.
This module reads that feed for the Nexcord controller and keeps the shared
settings file (``config/verifyguard.json``) that both sides honour.
"""

from __future__ import annotations

import json
import os
import time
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
    "paused": "Account paused (grind stopped)",
    "keys_exhausted": "Captchaly keys exhausted",
    "error": "Solve failed",
}


class VerifyGuardStore:
    """Shared settings (``config/verifyguard.json``) + counters.

    Counters live in their own file (``config/verifyguard_stats.json``) so the
    controller saving a counter can never overwrite the *settings* the NeuraSelf
    side is reading at the same moment.
    """

    SETTINGS: Dict[str, Any] = {
        "enabled": True,
        "auto_solve": True,
        "retry_sec": 25,
        "max_attempts": 40,
        "deadline_sec": 540,
        "notify_after_attempt": 7,
        "dm_user_id": DEFAULT_DM_USER_ID,
        "ban_alerts": True,
    }
    STATS: Dict[str, Any] = {
        "detected_count": 0,
        "solved_count": 0,
        "failed_count": 0,
        "ban_count": 0,
        "keys_exhausted_count": 0,
        "error_count": 0,
        "last_event_ts": 0.0,
    }
    DEFAULTS: Dict[str, Any] = {**SETTINGS, **STATS}

    def __init__(self, base_dir: Path) -> None:
        self.base_dir = Path(base_dir)
        self.path = self.base_dir / "config" / CONFIG_FILENAME
        self.stats_path = self.base_dir / "config" / "verifyguard_stats.json"
        self.values: Dict[str, Any] = dict(self.DEFAULTS)
        self.load()

    # ── persistence ──────────────────────────────────────────────────────
    @staticmethod
    def _read(path: Path) -> Optional[Dict[str, Any]]:
        if not path.is_file():
            return None
        try:
            doc = json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            return None
        return doc if isinstance(doc, dict) else None

    @staticmethod
    def _write(path: Path, doc: Dict[str, Any]) -> None:
        """Atomic write: readers never see a half-written file."""
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_suffix(".tmp")
            tmp.write_text(json.dumps(doc, indent=2) + "\n", encoding="utf-8")
            os.replace(tmp, path)
        except Exception:
            pass

    def _coerce(self, key: str, value: Any) -> Any:
        default = self.DEFAULTS.get(key)
        if isinstance(default, bool):
            return bool(value)
        if isinstance(default, int):
            try:
                return int(value)
            except (TypeError, ValueError):
                return default
        if isinstance(default, float):
            try:
                return float(value)
            except (TypeError, ValueError):
                return default
        return value

    def load(self) -> None:
        for doc in (self._read(self.path), self._read(self.stats_path)):
            if not doc:
                continue
            for key in self.DEFAULTS:
                if key in doc:
                    self.values[key] = self._coerce(key, doc[key])

    def save(self) -> None:
        self._write(self.path, {k: self.values[k] for k in self.SETTINGS})
        self._write(self.stats_path, {k: self.values[k] for k in self.STATS})

    def __getitem__(self, key: str) -> Any:
        return self.values.get(key, self.DEFAULTS.get(key))

    def set(self, key: str, value: Any) -> None:
        self.values[key] = self._coerce(key, value)
        self.save()

    def record(self, event: str, ts: Any = None) -> None:
        """Count one guard event and remember when it happened."""
        key = {
            "detected": "detected_count",
            "solved": "solved_count",
            "failed": "failed_count",
            "ban": "ban_count",
            "keys_exhausted": "keys_exhausted_count",
            "error": "error_count",
        }.get(event)
        if key:
            self.values[key] = int(self.values.get(key) or 0) + 1
        try:
            self.values["last_event_ts"] = float(ts) if ts else time.time()
        except (TypeError, ValueError):
            self.values["last_event_ts"] = time.time()
        self.save()

    def bump(self, event: str) -> None:  # backwards compatible alias
        self.record(event)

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
