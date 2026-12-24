"""Pinggy / Cloudflare SSH tunnel manager for the engine dashboard (`!web`).

Engine ka Flask dashboard `0.0.0.0:8000` par chalta hai par VPS public nahi
hota — isliye reverse SSH tunnel use karte hain:

    ssh -p 443 -R0:localhost:8000 a.pinggy.io

Pinggy ka banner apne marketing links (`https://dashboard.pinggy.io/`) bhi
print karta hai — pehle wahi galti se tunnel URL samajh liya gaya tha, isliye
ab host **whitelist** + HTTP verify dono lagaye gaye hain.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import signal
import socket
import subprocess
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urlparse

DEFAULT_PORT = 8000
DEFAULT_TTL_MIN = 55
DEFAULT_CMD = (
    "ssh -p 443 -R0:localhost:{port} a.pinggy.io "
    "-o StrictHostKeyChecking=no -o ServerAliveInterval=30 -o ServerAliveCountMax=3"
)

# Sirf ye hosts asli tunnel ho sakte hain.
TUNNEL_HOST_SUFFIXES: Tuple[str, ...] = (
    ".pinggy.link",
    ".pinggy.net",
    ".trycloudflare.com",
    ".lhr.life",
    ".serveo.net",
    ".ngrok-free.app",
    ".ngrok-free.dev",
    ".ngrok.io",
    ".tunnelmole.net",
)

# Ye pinggy ke apne pages hain — tunnel nahi (yahi bug tha).
BLOCKED_HOSTS = {
    "pinggy.io",
    "www.pinggy.io",
    "dashboard.pinggy.io",
    "docs.pinggy.io",
    "blog.pinggy.io",
    "localhost",
    "127.0.0.1",
    "0.0.0.0",
}
BLOCKED_PREFIXES = ("dashboard.", "docs.", "www.", "blog.", "help.")

URL_RE = re.compile(r"https?://[^\s\"'<>`\\]+")
TRAILING = ".,);:]'\""


# ------------------------------------------------------------------- url parse
def is_valid_tunnel_url(url: str) -> bool:
    """Kya ye URL asli tunnel host hai (pinggy marketing page nahi)?"""
    text = str(url or "").strip()
    if not text.startswith(("http://", "https://")):
        return False
    try:
        host = (urlparse(text).hostname or "").lower()
    except Exception:
        return False
    if not host or host in BLOCKED_HOSTS:
        return False
    if host.startswith(BLOCKED_PREFIXES):
        return False
    return any(host.endswith(suffix) for suffix in TUNNEL_HOST_SUFFIXES)


def candidate_urls(text: str) -> List[str]:
    """Text se saare valid tunnel URLs (marketing links chhod kar)."""
    found: List[str] = []
    for raw in URL_RE.findall(text or ""):
        url = raw.rstrip(TRAILING)
        if is_valid_tunnel_url(url) and url not in found:
            found.append(url)
    return found


def parse_tunnel_url(text: str) -> Optional[str]:
    """Pehla **valid** tunnel URL, warna ``None``."""
    urls = candidate_urls(text)
    return urls[0] if urls else None


def verify_url(url: str, timeout: float = 12.0) -> bool:
    """URL actually khulta hai? (login page bhi 200/302 deta hai)."""
    if not is_valid_tunnel_url(url):
        return False
    try:
        req = urllib.request.Request(
            url, headers={"User-Agent": "Mozilla/5.0 (nexcord-panel)"}
        )
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return int(getattr(resp, "status", 200)) < 400
    except urllib.error.HTTPError as exc:
        # login required / forbidden bhi "reachable" hai
        return exc.code in (401, 403, 404)
    except Exception:
        return False


# ---------------------------------------------------------------------- state
def state_path(base_dir: Any) -> Path:
    return Path(base_dir) / "data" / "web_url.json"


def read_state(base_dir: Any) -> Dict[str, Any]:
    try:
        doc = json.loads(state_path(base_dir).read_text(encoding="utf-8"))
    except Exception:
        return {}
    if not isinstance(doc, dict):
        return {}
    url = str(doc.get("url") or "")
    if url and not is_valid_tunnel_url(url):
        return {}  # purana galat URL (dashboard.pinggy.io) — ignore
    return doc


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


def process_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def needs_refresh(
    state: Dict[str, Any], *, ttl_min: int = DEFAULT_TTL_MIN, now: Optional[float] = None
) -> bool:
    now = time.time() if now is None else now
    if not state.get("url") or not is_valid_tunnel_url(str(state["url"])):
        return True
    if not process_alive(int(state.get("pid") or 0)):
        return True
    started = float(state.get("started_at") or 0)
    return bool(started) and (now - started) > expire_after_sec(ttl_min)


def port_open(port: int, host: str = "127.0.0.1", timeout: float = 1.5) -> bool:
    try:
        with socket.create_connection((host, int(port)), timeout=timeout):
            return True
    except OSError:
        return False


class WebTunnel:
    """Tunnel manager — start / stop / status (koi third-party package nahi)."""

    def __init__(
        self,
        base_dir: Any,
        *,
        port: int = DEFAULT_PORT,
        cmd: str = "",
        verify: bool = True,
    ) -> None:
        self.base_dir = Path(base_dir)
        self.port = int(port or DEFAULT_PORT)
        self.cmd_template = (cmd or DEFAULT_CMD).strip()
        self.verify = verify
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
    def start(self, *, wait_sec: float = 25.0) -> Dict[str, Any]:
        with self._lock:
            if not port_open(self.port):
                return {
                    "ok": False,
                    "error": f"dashboard port {self.port} band hai — pehle engine **▶ Start** karo",
                }
            if not self.ssh_available():
                return {"ok": False, "error": "`ssh` binary nahi mila (apt install openssh-client)"}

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

            deadline = time.time() + max(5.0, wait_sec)
            seen: List[str] = []
            checked: List[str] = []
            chosen = ""
            while time.time() < deadline:
                line = proc.stdout.readline() if proc.stdout else ""
                if not line:
                    if proc.poll() is not None:
                        break
                    time.sleep(0.1)
                    continue
                for url in candidate_urls(line):
                    if url in checked:
                        continue
                    checked.append(url)
                    seen.append(url)
                    if not self.verify or verify_url(url):
                        chosen = url
                        break
                if chosen:
                    break

            if not chosen:
                try:
                    proc.terminate()
                except Exception:
                    pass
                hint = f" (mile the: {', '.join(seen[:3])})" if seen else ""
                return {
                    "ok": False,
                    "error": "asli tunnel URL nahi mila" + hint,
                }

            doc = {
                "url": chosen,
                "port": self.port,
                "pid": proc.pid,
                "started_at": time.time(),
                "verified": True,
                "command": self.command(),
            }
            write_state(self.base_dir, doc)
            self._proc = proc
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


# ------------------------------------------------------------------- manual run
def _main() -> None:
    """`python3 web_tunnel.py --port 8000 --base /root/neuraself` (tmux ki zaroorat nahi)."""
    import argparse

    parser = argparse.ArgumentParser(description="Start a tunnel and print the public URL")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    parser.add_argument("--base", default=os.getcwd())
    parser.add_argument("--cmd", default="")
    parser.add_argument("--no-verify", action="store_true")
    args = parser.parse_args()

    tunnel = WebTunnel(args.base, port=args.port, cmd=args.cmd, verify=not args.no_verify)
    result = tunnel.start()
    if not result.get("ok"):
        print("FAIL:", result.get("error"))
        raise SystemExit(1)
    print("URL:", result["url"])
    print("pid:", result["pid"], "| Ctrl+C = stop")
    try:
        while process_alive(int(result["pid"])):
            time.sleep(5)
        print("tunnel process khatam ho gaya")
    except KeyboardInterrupt:
        tunnel.stop()
        print("stopped")


if __name__ == "__main__":
    _main()
