"""Pinggy SSH tunnel manager for the engine dashboard (`!web`).

Engine ka Flask dashboard `0.0.0.0:8000` par chalta hai par VPS public nahi
hota — isliye `pinggy.io` ka SSH reverse tunnel use karte hain:

    ssh -p 443 -R0:localhost:8000 a.pinggy.io

Ye module tunnel ko start/stop karta hai, stdout se public URL parse karta hai
aur state ko ``<engine>/data/web_url.json`` me likhta hai (panel + engine dono
padh sakte hain). Koi third-party package nahi — sirf stdlib + ssh binary.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import signal
import subprocess
import threading
import time
from pathlib import Path
from typing import Any, Dict, Optional

DEFAULT_PORT = 8000
DEFAULT_TTL_MIN = 55
DEFAULT_CMD = (
    "ssh -p 443 -R0:localhost:{port} a.pinggy.io "
    "-o StrictHostKeyChecking=no -o ServerAliveInterval=30 -o ServerAliveCountMax=3"
)

# pinggy URLs: https://xyz.a.free.pinggy.link · https://xyz.pinggy.link · http://...
URL_RE = re.compile(
    r"https?://[a-zA-Z0-9._-]*(?:pinggy|pinggy\.link)[a-zA-Z0-9._/-]*",
    re.IGNORECASE,
)
LOOSE_URL_RE = re.compile(r"https?://[a-zA-Z0-9._-]+\.(?:link|io|dev)[a-zA-Z0-9._/-]*")


def parse_tunnel_url(text: str) -> Optional[str]:
    """SSH output se public URL nikalo (pinggy ke kai formats)."""
    if not text:
        return None
    match = URL_RE.search(text)
    if match:
        return match.group(0).rstrip(".,)")
    match = LOOSE_URL_RE.search(text)
    if match:
        return match.group(0).rstrip(".,)")
    return None


def state_path(base_dir: Any) -> Path:
    return Path(base_dir) / "data" / "web_url.json"


def read_state(base_dir: Any) -> Dict[str, Any]:
    try:
        doc = json.loads(state_path(base_dir).read_text(encoding="utf-8"))
    except Exception:
        return {}
    return doc if isinstance(doc, dict) else {}


def write_state(base_dir: Any, doc: Dict[str, Any]) -> None:
    path = state_path(base_dir)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_text(json.dumps(doc, indent=2) + "\n", encoding="utf-8")
        os.replace(tmp, path)
    except Exception:
        pass


def expire_after_sec(ttl_min: int = DEFAULT_TTL_MIN) -> float:
    return max(1, int(ttl_min)) * 60.0


def needs_refresh(state: Dict[str, Any], *, ttl_min: int = DEFAULT_TTL_MIN, now: Optional[float] = None) -> bool:
    """Tunnel purana ho gaya / band ho gaya to naya link chahiye."""
    now = time.time() if now is None else now
    if not state.get("url"):
        return True
    if not process_alive(int(state.get("pid") or 0)):
        return True
    started = float(state.get("started_at") or 0)
    return bool(started) and (now - started) > expire_after_sec(ttl_min)


def process_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def port_open(port: int, host: str = "127.0.0.1", timeout: float = 1.5) -> bool:
    import socket

    try:
        with socket.create_connection((host, int(port)), timeout=timeout):
            return True
    except OSError:
        return False


class WebTunnel:
    """Pinggy tunnel ka chhota manager (start / stop / status)."""

    def __init__(self, base_dir: Any, *, port: int = DEFAULT_PORT, cmd: str = "") -> None:
        self.base_dir = Path(base_dir)
        self.port = int(port or DEFAULT_PORT)
        self.cmd_template = (cmd or DEFAULT_CMD).strip()
        self._proc: Optional[subprocess.Popen] = None
        self._lock = threading.Lock()

    # ------------------------------------------------------------------ helpers
    def command(self) -> str:
        return self.cmd_template.replace("{port}", str(self.port))

    def state(self) -> Dict[str, Any]:
        doc = read_state(self.base_dir)
        doc.setdefault("port", self.port)
        return doc

    def ssh_available(self) -> bool:
        return shutil.which("ssh") is not None

    # -------------------------------------------------------------------- start
    def start(self, *, wait_sec: float = 20.0) -> Dict[str, Any]:
        """Tunnel start karo aur URL ka intezaar karo."""
        with self._lock:
            if not port_open(self.port):
                return {
                    "ok": False,
                    "error": f"dashboard port {self.port} band hai — engine Start karo",
                }
            if not self.ssh_available():
                return {"ok": False, "error": "`ssh` binary nahi mila"}

            self.stop()
            try:
                proc = subprocess.Popen(
                    self.command(),
                    shell=True,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    text=True,
                    bufsize=1,
                    start_new_session=True,
                )
            except Exception as exc:
                return {"ok": False, "error": f"ssh start fail: {exc}"}

            url = ""
            deadline = time.time() + max(3.0, wait_sec)
            buffer: list = []
            while time.time() < deadline:
                line = proc.stdout.readline() if proc.stdout else ""
                if not line:
                    if proc.poll() is not None:
                        break
                    time.sleep(0.1)
                    continue
                buffer.append(line.rstrip())
                found = parse_tunnel_url(line)
                if found:
                    url = found
                    break

            if not url:
                try:
                    proc.terminate()
                except Exception:
                    pass
                return {
                    "ok": False,
                    "error": "URL nahi mila — `ssh -p 443 -R0:localhost:%d a.pinggy.io` manually try karo"
                    % self.port,
                    "log": buffer[-5:],
                }

            doc = {
                "url": url,
                "port": self.port,
                "pid": proc.pid,
                "started_at": time.time(),
                "command": self.command(),
            }
            write_state(self.base_dir, doc)
            self._proc = proc
            # baaki output discard karo (blocking na ho)
            threading.Thread(target=self._drain, args=(proc,), daemon=True).start()
            return {"ok": True, **doc}

    @staticmethod
    def _drain(proc: subprocess.Popen) -> None:
        try:
            if proc.stdout is None:
                return
            for _ in proc.stdout:
                pass
        except Exception:
            pass

    # --------------------------------------------------------------------- stop
    def stop(self) -> bool:
        doc = read_state(self.base_dir)
        killed = False
        pid = int(doc.get("pid") or 0)
        if pid > 0 and process_alive(pid):
            try:
                os.killpg(os.getpgid(pid), signal.SIGTERM)
                killed = True
            except Exception:
                try:
                    os.kill(pid, signal.SIGTERM)
                    killed = True
                except Exception:
                    pass
        proc = self._proc
        if proc is not None and proc.poll() is None:
            try:
                proc.terminate()
                killed = True
            except Exception:
                pass
        self._proc = None
        if doc:
            write_state(self.base_dir, {})
        return killed

    # ------------------------------------------------------------------- status
    def status(self, *, ttl_min: int = DEFAULT_TTL_MIN) -> Dict[str, Any]:
        doc = self.state()
        doc["alive"] = bool(doc.get("url")) and process_alive(int(doc.get("pid") or 0))
        doc["needs_refresh"] = needs_refresh(doc, ttl_min=ttl_min)
        doc["port_open"] = port_open(self.port)
        return doc
