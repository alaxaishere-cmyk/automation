# This file is part of blue-toolkit.
# blue-toolkit is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.

"""Engine log file — ``data/engine.log``.

Engine panel ke PTY ke andar chalta hai, isliye uska output na journald me
jata hai na kahin save hota hai. ``[REMOTE]``/``[GUARD]`` jaisi lines debug ke
liye zaroori hoti hain, isliye har log line ek chhoti file me bhi likhi jati
hai (5 MB par rotate, ``.1`` backup).
"""

from __future__ import annotations

import os
import time
from pathlib import Path
from typing import Any

MAX_BYTES = 5_000_000
_lock_depth = 0


def log_path(base_dir: Any) -> Path:
    return Path(base_dir or ".") / "data" / "engine.log"


def write(base_dir: Any, kind: str, message: str, name: str = "") -> None:
    """Ek line append karo — koi exception bahar nahi jati."""
    if not base_dir:
        return
    try:
        path = log_path(base_dir)
        if path.is_file() and path.stat().st_size > MAX_BYTES:
            backup = path.with_suffix(".log.1")
            try:
                if backup.is_file():
                    backup.unlink()
                path.replace(backup)
            except OSError:
                pass
        path.parent.mkdir(parents=True, exist_ok=True)
        stamp = time.strftime("%Y-%m-%d %H:%M:%S")
        who = f" {name}" if name else ""
        line = f"{stamp} [{str(kind or 'LOG').upper()}]{who} {message}\n"
        with path.open("a", encoding="utf-8", errors="ignore") as handle:
            handle.write(line)
    except Exception:
        pass


def tail(base_dir: Any, lines: int = 60) -> str:
    """Panel/diag ke liye last ``lines`` (file na ho to khaali)."""
    try:
        path = log_path(base_dir)
        if not path.is_file():
            return ""
        data = path.read_text(encoding="utf-8", errors="ignore").splitlines()
        return "\n".join(data[-max(1, int(lines)):])
    except Exception:
        return ""
