# This file is part of blue-toolkit.
# blue-toolkit is a fork of NeuraSelf-UwU by Routo.
# Copyright (c) 2025-Present Routo (NeuraSelf-UwU)
# Copyright (c) 2025-Present blue (blue-toolkit)
#
# blue-toolkit is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.
#
# You should have received a copy of the GNU General Public License
# along with blue-toolkit. If not, see <https://www.gnu.org/licenses/>.


"""Shared Captchaly key pool — "unlimited free keys" mode.

Free Captchaly keys carry ~$0.10 each (~35 hCaptcha solves). This module keeps
every key in one file that BOTH sides read:

    <neuraself>/config/captchaly_keys.json

The controller (panel) writes keys into it; NeuraSelf reads it before every
solve. When a key runs out (402 / insufficient balance / 401) it is marked
``exhausted`` and the next funded key is used *immediately* — no wasted retries,
no restart, no manual switching.
"""

from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional

import aiohttp

# One hCaptcha solve costs roughly this much; used to decide if a key is still
# worth trying (and to decrement the cached balance after a successful solve).
SOLVE_COST = 0.0027
# Below this a key is considered spent (kept small so free keys are not wasted).
MIN_USABLE = float(os.getenv("CAPTCHALY_MIN_BALANCE", "") or 0.0015)
ACCOUNT_URL = "https://v1.captchaly.com/account"
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36"


def mask_key(key: str) -> str:
    key = key or ""
    if len(key) <= 10:
        return "••••"
    return f"{key[:6]}…{key[-4:]}"


class KeyPool:
    """Persistent, process-shared pool of Captchaly keys."""

    def __init__(self, base_dir: Any) -> None:
        self.base_dir = Path(base_dir)
        self.path = self.base_dir / "config" / "captchaly_keys.json"
        self.settings_path = self.base_dir / "config" / "settings.json"
        self.entries: List[Dict[str, Any]] = []
        self.active: str = ""
        self.updated_at: float = 0.0
        self.load()

    # ------------------------------------------------------------------ storage
    @staticmethod
    def _read_json(path: Path) -> Optional[Dict[str, Any]]:
        try:
            if not path.is_file():
                return None
            doc = json.loads(path.read_text(encoding="utf-8"))
            return doc if isinstance(doc, dict) else None
        except Exception:
            return None

    @staticmethod
    def _write_json(path: Path, doc: Dict[str, Any]) -> None:
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_suffix(".tmp")
            tmp.write_text(json.dumps(doc, indent=2) + "\n", encoding="utf-8")
            os.replace(tmp, path)
        except Exception:
            pass

    def load(self) -> None:
        doc = self._read_json(self.path) or {}
        entries: List[Dict[str, Any]] = []
        for raw in doc.get("keys") or []:
            if isinstance(raw, str):
                raw = {"key": raw}
            if not isinstance(raw, dict):
                continue
            key = str(raw.get("key") or "").strip()
            if not key:
                continue
            entries.append(
                {
                    "key": key,
                    "email": raw.get("email") or "",
                    "balance": raw.get("balance"),
                    "status": raw.get("status") or "ready",
                    "last_checked": raw.get("last_checked") or 0.0,
                    "exhausted_at": raw.get("exhausted_at"),
                    "reason": raw.get("reason") or "",
                }
            )
        self.entries = entries
        self.active = str(doc.get("active") or "")
        self.updated_at = float(doc.get("updated_at") or 0.0)
        if not self.entries:
            self.sync_from_settings()

    def save(self) -> None:
        self.updated_at = time.time()
        self._write_json(
            self.path,
            {"active": self.active, "updated_at": self.updated_at, "keys": self.entries},
        )

    # ------------------------------------------------------------------ settings
    def settings_key(self) -> str:
        doc = self._read_json(self.settings_path) or {}
        solver = ((doc.get("security") or {}).get("captcha_solver") or {})
        return str(solver.get("captchaly_api_key") or "").strip()

    def write_settings_key(self, key: str) -> None:
        """Point NeuraSelf's settings.json at ``key`` (atomic, keeps other keys)."""
        doc = self._read_json(self.settings_path) or {}
        if not doc:
            return
        security = doc.setdefault("security", {})
        solver = security.setdefault("captcha_solver", {})
        if solver.get("captchaly_api_key") == key:
            return
        solver["captchaly_api_key"] = key
        solver.setdefault("service", "captchaly")
        self._write_json(self.settings_path, doc)

    def sync_from_settings(self) -> None:
        """Bootstrap/absorb the key that settings.json currently uses."""
        key = self.settings_key()
        if not key:
            return
        if not any(e["key"] == key for e in self.entries):
            self.entries.append(
                {
                    "key": key,
                    "email": "",
                    "balance": None,
                    "status": "active",
                    "last_checked": 0.0,
                    "exhausted_at": None,
                    "reason": "",
                }
            )
        self.active = key
        self.save()

    # ------------------------------------------------------------------ entries
    def add_keys(self, keys: Iterable[str]) -> int:
        added = 0
        for key in keys:
            key = str(key or "").strip()
            if not key or any(e["key"] == key for e in self.entries):
                continue
            self.entries.append(
                {
                    "key": key,
                    "email": "",
                    "balance": None,
                    "status": "ready",
                    "last_checked": 0.0,
                    "exhausted_at": None,
                    "reason": "",
                }
            )
            added += 1
        if added:
            self.save()
        return added

    def get(self, key: str) -> Optional[Dict[str, Any]]:
        for entry in self.entries:
            if entry["key"] == key:
                return entry
        return None

    def is_usable(self, entry: Dict[str, Any]) -> bool:
        if entry.get("status") in ("exhausted", "invalid"):
            return False
        balance = entry.get("balance")
        if balance is None:
            return True  # unknown -> worth a try
        try:
            return float(balance) > MIN_USABLE
        except (TypeError, ValueError):
            return True

    def usable(self) -> List[Dict[str, Any]]:
        return [e for e in self.entries if self.is_usable(e)]

    def current(self) -> Optional[Dict[str, Any]]:
        """Active key if still funded, else the first funded key in the pool."""
        self.sync_from_settings()
        active = self.get(self.active) if self.active else None
        if active is not None and self.is_usable(active):
            return active
        funded = self.usable()
        if not funded:
            return None
        self.set_active(funded[0]["key"])
        return funded[0]

    def set_active(self, key: str) -> None:
        entry = self.get(key)
        if entry is None:
            return
        # Any other key that claimed "active" is demoted to ready.
        for other in self.entries:
            if other is not entry and other.get("status") == "active":
                other["status"] = "ready"
        entry["status"] = "active"
        self.active = key
        self.write_settings_key(key)
        self.save()

    def set_balance(self, key: str, balance: Optional[float], email: str = "") -> None:
        entry = self.get(key)
        if entry is None:
            return
        if balance is not None:
            entry["balance"] = round(float(balance), 6)
        if email:
            entry["email"] = email
        entry["last_checked"] = time.time()
        if entry.get("status") not in ("exhausted", "invalid"):
            entry["status"] = "active" if key == self.active else "ready"
        self.save()

    def mark_exhausted(self, key: str, reason: str = "insufficient") -> None:
        entry = self.get(key)
        if entry is None:
            return
        entry["status"] = "exhausted" if reason.startswith("insufficient") else "invalid"
        entry["reason"] = reason
        entry["exhausted_at"] = time.time()
        entry["balance"] = 0.0 if reason.startswith("insufficient") else entry.get("balance")
        if self.active == key:
            self.active = ""
            nxt = self.usable()
            if nxt:
                self.set_active(nxt[0]["key"])
            else:
                self.save()
        else:
            self.save()

    def spend(self, key: str) -> None:
        """Deduct one solve from the cached balance after a successful solve."""
        entry = self.get(key)
        if entry is None or entry.get("balance") is None:
            return
        try:
            entry["balance"] = round(max(0.0, float(entry["balance"]) - SOLVE_COST), 6)
        except (TypeError, ValueError):
            return
        self.save()

    # ------------------------------------------------------------------ refresh
    async def refresh(self, stale_after: float = 120.0, force: bool = False) -> None:
        """Refresh balances (and emails) for every key, cheaply and rate-limited."""
        now = time.time()
        due = [
            e
            for e in self.entries
            if force or (now - float(e.get("last_checked") or 0)) >= stale_after
        ]
        if not due:
            return
        timeout = aiohttp.ClientTimeout(total=15)
        async with aiohttp.ClientSession(headers={"User-Agent": UA}) as session:
            for entry in due:
                try:
                    async with session.get(
                        f"{ACCOUNT_URL}?apikey={entry['key']}", timeout=timeout
                    ) as resp:
                        if resp.status == 401:
                            self.mark_exhausted(entry["key"], "invalid_key")
                            continue
                        if resp.status != 200:
                            continue
                        data = await resp.json(content_type=None)
                except Exception:
                    continue
                balance = None
                for field in ("balance", "credits", "amount"):
                    if isinstance(data, dict) and field in data:
                        try:
                            balance = float(data[field])
                        except (TypeError, ValueError):
                            balance = None
                        break
                email = str((data or {}).get("email") or "")
                if balance is not None:
                    self.set_balance(entry["key"], balance, email)
                elif email:
                    self.set_balance(entry["key"], None, email)

    # ------------------------------------------------------------------- summary
    def summary(self) -> Dict[str, Any]:
        usable = self.usable()
        active = self.get(self.active) if self.active else None
        if active is not None and not self.is_usable(active):
            active = None
        total_balance = 0.0
        for entry in usable:
            try:
                total_balance += float(entry.get("balance") or 0)
            except (TypeError, ValueError):
                pass
        return {
            "total_keys": len(self.entries),
            "usable_keys": len(usable),
            "exhausted_keys": len(self.entries) - len(usable),
            "active_key": mask_key(active["key"]) if active else "—",
            "active_email": (active or {}).get("email") or "",
            "active_balance": (active or {}).get("balance"),
            "total_balance": round(total_balance, 4),
            "solves_left": int(total_balance / SOLVE_COST) if total_balance else 0,
        }

    def exhausted(self) -> bool:
        return not self.usable()


def load_pool(base_dir: Any) -> Optional[KeyPool]:
    try:
        return KeyPool(base_dir)
    except Exception:
        return None
