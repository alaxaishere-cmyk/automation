"""Uptime accounting for the Nexcord node.

Keeps a tiny JSON document (``data/uptime_stats.json``) that survives restarts:

    {
      "total_online_sec": 123456.0,   # all-time accumulated (while running)
      "sessions": 42,                 # how many runs were started
      "last_tick": 1765000000.0,      # epoch of the last observation
      "last_running": true,
      "days": {"2026-12-14": 43210.0} # per-day online seconds (kept 30 days)
    }

The controller calls :meth:`UptimeTracker.tick` from its watchdog loop, so the
numbers keep growing even when nobody looks at the panel.
"""

from __future__ import annotations

import json
import os
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

STATE_FILENAME = "uptime_stats.json"
KEEP_DAYS = 30


def format_duration(seconds: float) -> str:
    """``3725`` -> ``1h 02m 05s``; ``372500`` -> ``4d 07h 28m``."""
    seconds = max(0, int(seconds))
    days, rem = divmod(seconds, 86400)
    hours, rem = divmod(rem, 3600)
    minutes, secs = divmod(rem, 60)
    if days:
        return f"{days}d {hours:02d}h {minutes:02d}m"
    if hours:
        return f"{hours}h {minutes:02d}m {secs:02d}s"
    if minutes:
        return f"{minutes}m {secs:02d}s"
    return f"{secs}s"


def format_duration_parts(seconds: float) -> Dict[str, str]:
    """Split a duration for big-number rendering."""
    seconds = max(0, int(seconds))
    days, rem = divmod(seconds, 86400)
    hours, rem = divmod(rem, 3600)
    minutes, secs = divmod(rem, 60)
    return {
        "days": f"{days:02d}",
        "hours": f"{hours:02d}",
        "minutes": f"{minutes:02d}",
        "seconds": f"{secs:02d}",
    }


class UptimeTracker:
    """Persistent online-time accounting."""

    def __init__(self, base_dir: Any, *, clock=time.time) -> None:
        self.base_dir = Path(base_dir)
        self.path = self.base_dir / "data" / STATE_FILENAME
        self._clock = clock
        self.total_online_sec: float = 0.0
        self.sessions: int = 0
        self.last_tick: float = 0.0
        self.last_running: bool = False
        self.days: Dict[str, float] = {}
        self.load()

    # ------------------------------------------------------------------ storage
    def load(self) -> None:
        try:
            if not self.path.is_file():
                return
            doc = json.loads(self.path.read_text(encoding="utf-8"))
        except Exception:
            return
        if not isinstance(doc, dict):
            return
        try:
            self.total_online_sec = float(doc.get("total_online_sec") or 0.0)
            self.sessions = int(doc.get("sessions") or 0)
            self.last_tick = float(doc.get("last_tick") or 0.0)
            self.last_running = bool(doc.get("last_running"))
            days = doc.get("days")
            if isinstance(days, dict):
                self.days = {
                    str(k): float(v or 0.0) for k, v in days.items() if isinstance(k, str)
                }
        except (TypeError, ValueError):
            pass

    def save(self) -> None:
        payload = {
            "total_online_sec": round(self.total_online_sec, 3),
            "sessions": self.sessions,
            "last_tick": self.last_tick,
            "last_running": self.last_running,
            "days": {k: round(v, 3) for k, v in sorted(self.days.items())},
        }
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
            os.replace(tmp, self.path)
        except Exception:
            pass

    # -------------------------------------------------------------------- ticks
    def tick(self, running: bool) -> None:
        """Accumulate online time since the previous tick."""
        now = float(self._clock())
        if self.last_tick:
            delta = max(0.0, now - self.last_tick)
            # Ignore absurd gaps (host suspended/clock jump) beyond 30 min.
            delta = min(delta, 1800.0)
            if self.last_running:
                self.total_online_sec += delta
                day = self._day_key(self.last_tick)
                self.days[day] = self.days.get(day, 0.0) + delta
        if running and not self.last_running:
            self.sessions += 1
        self.last_tick = now
        self.last_running = bool(running)
        self._prune()
        self.save()

    def _prune(self) -> None:
        cutoff = datetime.now(timezone.utc) - timedelta(days=KEEP_DAYS)
        cutoff_key = cutoff.strftime("%Y-%m-%d")
        self.days = {k: v for k, v in self.days.items() if k >= cutoff_key}

    @staticmethod
    def _day_key(epoch: float) -> str:
        return datetime.fromtimestamp(epoch, tz=timezone.utc).strftime("%Y-%m-%d")

    # ----------------------------------------------------------------- snapshot
    def last_days(self, count: int = 7) -> List[Dict[str, Any]]:
        """Most recent days with a 0..1 online fraction (for the dot bar)."""
        today = datetime.now(timezone.utc).date()
        rows: List[Dict[str, Any]] = []
        for offset in range(count - 1, -1, -1):
            day = today - timedelta(days=offset)
            key = day.strftime("%Y-%m-%d")
            seconds = float(self.days.get(key, 0.0))
            rows.append(
                {
                    "day": key,
                    "label": day.strftime("%a")[:2],
                    "seconds": seconds,
                    "fraction": min(1.0, seconds / 86400.0),
                }
            )
        return rows

    def snapshot(
        self,
        *,
        session_seconds: float,
        session_started_at: Optional[float],
        pid: Optional[int],
        running: bool,
        restarting: bool = False,
        node_id: str = "",
        build: str = "",
    ) -> Dict[str, Any]:
        total = self.total_online_sec + (session_seconds if running else 0.0)
        days = self.last_days(7)
        tracked = sum(1 for row in days if row["seconds"] > 0)
        uptime_pct = (
            sum(row["fraction"] for row in days) / len(days) * 100.0 if days else 0.0
        )
        return {
            "session_seconds": session_seconds,
            "session_text": format_duration(session_seconds),
            "session_parts": format_duration_parts(session_seconds),
            "total_seconds": total,
            "total_text": format_duration(total),
            "sessions": self.sessions,
            "pid": pid,
            "running": running,
            "restarting": restarting,
            "started_at": session_started_at,
            "started_text": (
                datetime.fromtimestamp(session_started_at).strftime("%d %b, %H:%M")
                if session_started_at
                else "—"
            ),
            "days": days,
            "tracked_days": tracked,
            "uptime_pct": round(uptime_pct, 1),
            "node_id": node_id,
            "build": build,
        }
