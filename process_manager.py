import asyncio
import errno
import fcntl
import logging
import os
import pty
import re
import signal
import struct
import subprocess
import termios
import time
from collections import deque
from typing import Callable, Deque, List, Optional

import psutil

logger = logging.getLogger("vps_bot.process")

DEFAULT_TARGET_COMMAND = (
    "apt update && apt install -y python3-venv python3-full && "
    "cd /home/noir/neuraself && python3 -m venv venv && "
    "source venv/bin/activate && pip install rich && python3 neura_setup.py"
)

# ANSI escape sequence matchers
ANSI_ERASE_LINE_RE = re.compile(r"\x1b\[[0-2]?K")
ANSI_ESCAPE_RE = re.compile(
    r"\x1b\[[0-9;?]*[ -/]*[@-~]"  # CSI sequences
    r"|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)"  # OSC sequences
    r"|\x1b[@-_]"  # 2-byte escapes
)

# Prompt detection patterns (evaluated on ANSI-stripped text)
EXPLICIT_YN_RE = re.compile(
    r"(?:"
    r"[\[\(\{<]\s*(?:y\s*/\s*n|yes\s*/\s*no|y\s*\|\s*n)\s*[\]\)\}>]"
    r"|\b(?:y/n|yes/no)\b\s*[:\?>\]]*\s*$"
    r"|please\s+enter\s+y\s+or\s+n"
    r")",
    re.IGNORECASE | re.MULTILINE,
)

PRESS_ENTER_RE = re.compile(
    r"(?:"
    r"(?:press|hit|tap)\s+(?:\[?enter\]?|\[?return\]?|any\s+key)"
    r"|enter\s+to\s+(?:continue|proceed|start|finish|confirm|exit)"
    r"|[\[\(]enter[\]\)]\s*[:>]?\s*$"
    r")",
    re.IGNORECASE | re.MULTILINE,
)

CONFIRM_QUESTION_RE = re.compile(
    r"(?:continue|proceed|install|confirm|agree|overwrite|start|enable|setup|sure|want|allow|accept|update|run|kya)"
    r"[^\n]{0,120}\?\s*(?:[\[\(][yYnN][\]\)])?\s*[:>]?\s*$",
    re.IGNORECASE,
)


def strip_ansi(text: str) -> str:
    """Remove ANSI escape sequences from text."""
    return ANSI_ESCAPE_RE.sub("", text)


class TerminalBuffer:
    """Maintains a clean, readable terminal log handling ANSI codes and carriage returns."""

    def __init__(self, max_lines: int = 400) -> None:
        self.lines: Deque[str] = deque(maxlen=max_lines)
        self.current_line: str = ""
        self._overwrite_next: bool = False

    def clear(self) -> None:
        self.lines.clear()
        self.current_line = ""
        self._overwrite_next = False

    def feed(self, raw_text: str) -> None:
        if not raw_text:
            return

        # Convert ANSI erase-line sequences after \r into clean line resets
        text = ANSI_ERASE_LINE_RE.sub("", raw_text)
        text = strip_ansi(text)

        i = 0
        n = len(text)
        while i < n:
            ch = text[i]
            if ch == "\r":
                # \r\n is a standard PTY newline
                if i + 1 < n and text[i + 1] == "\n":
                    self.lines.append(self.current_line.rstrip())
                    self.current_line = ""
                    self._overwrite_next = False
                    i += 2
                    continue
                # Standalone \r resets cursor to start of current line
                self._overwrite_next = True
                i += 1
            elif ch == "\n":
                self.lines.append(self.current_line.rstrip())
                self.current_line = ""
                self._overwrite_next = False
                i += 1
            elif ch == "\x08":
                # Backspace
                if self.current_line:
                    self.current_line = self.current_line[:-1]
                i += 1
            elif ch == "\x07":
                # Bell character
                i += 1
            elif ch >= " " or ch == "\t":
                if self._overwrite_next:
                    self.current_line = ""
                    self._overwrite_next = False
                self.current_line += "    " if ch == "\t" else ch
                i += 1
            else:
                i += 1

    def append_system_line(self, message: str) -> None:
        if self.current_line:
            self.lines.append(self.current_line.rstrip())
            self.current_line = ""
            self._overwrite_next = False
        self.lines.append(message)

    def get_tail(self, max_lines: int = 18, max_chars: int = 1500) -> str:
        all_lines: List[str] = list(self.lines)
        if self.current_line.strip():
            all_lines.append(self.current_line.rstrip())

        if not all_lines:
            return "(Waiting for output...)"

        selected = all_lines[-max_lines:]
        joined = "\n".join(selected)
        if len(joined) > max_chars:
            joined = "...\n" + joined[-(max_chars - 4) :]
        return joined

    def get_full_log(self) -> str:
        all_lines: List[str] = list(self.lines)
        if self.current_line:
            all_lines.append(self.current_line.rstrip())
        return "\n".join(all_lines) if all_lines else "(No logs recorded)"


def _can_passwordless_sudo() -> bool:
    if os.geteuid() == 0:
        return True
    try:
        res = subprocess.run(
            ["sudo", "-n", "true"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=2,
        )
        return res.returncode == 0
    except Exception:
        return False


def prepare_vps_command(command: str) -> str:
    """
    If running as non-root with passwordless sudo available, transparently prefix
    `apt` / `apt-get` commands with `sudo -n DEBIAN_FRONTEND=noninteractive NEEDRESTART_MODE=a`
    so `apt update && apt install -y ...` works whether the bot runs as root or a sudo user.
    """
    if os.geteuid() == 0:
        return command
    if not _can_passwordless_sudo():
        return command

    return re.sub(
        r"(^|&&\s*|;\s*)(apt(?:-get)?\b)",
        r"\1sudo -n DEBIAN_FRONTEND=noninteractive NEEDRESTART_MODE=a \2",
        command,
    )


def is_pty_waiting_on_stdin(master_fd: Optional[int]) -> bool:
    """
    Inspect Linux /proc for foreground processes in the PTY to determine if an
    interactive process (e.g. python3 / bash) is actively blocked reading stdin (fd 0).
    """
    if master_fd is None:
        return False
    try:
        fg_pgrp = os.tcgetpgrp(master_fd)
    except OSError:
        return False
    if fg_pgrp <= 0:
        return False

    try:
        entries = os.listdir("/proc")
    except OSError:
        return False

    for entry in entries:
        if not entry.isdigit():
            continue
        try:
            with open(f"/proc/{entry}/stat", "r", encoding="utf-8", errors="ignore") as sf:
                stat = sf.read()
            rparen = stat.rfind(")")
            if rparen == -1:
                continue
            comm = stat[stat.find("(") + 1 : rparen].lower()
            fields = stat[rparen + 2 :].split()
            state = fields[0]
            pgrp = int(fields[2])
            if pgrp != fg_pgrp or state != "S":
                continue

            # Ignore package managers doing their own internal pipes/downloads
            if comm in ("apt", "apt-get", "dpkg", "http", "https", "gpgv"):
                continue

            # Check /proc/<pid>/syscall when accessible
            try:
                with open(f"/proc/{entry}/syscall", "r", encoding="utf-8") as scf:
                    sc_text = scf.read().strip()
                if sc_text and sc_text != "running":
                    parts = sc_text.split()
                    sc_num = int(parts[0])
                    arg0 = int(parts[1], 16) if len(parts) > 1 else -1
                    # SYS_read (0 on x86_64, 63 on aarch64) reading from fd 0 (stdin)
                    if sc_num in (0, 63) and arg0 == 0:
                        return True
                    # select/pselect6 waiting solely on nfds=1 (stdin fd 0, e.g. Python readline)
                    if sc_num in (23, 270, 72) and arg0 == 1:
                        return True
            except OSError:
                pass

            # Fallback to wchan check
            try:
                with open(f"/proc/{entry}/wchan", "r", encoding="utf-8") as wf:
                    wchan = wf.read().strip()
                if "tty_read" in wchan:
                    return True
            except OSError:
                pass
        except Exception:
            continue

    return False


class VPSProcessManager:
    """Manages starting, auto-answering prompts, streaming logs, and stopping the VPS command."""

    def __init__(
        self,
        command: str = DEFAULT_TARGET_COMMAND,
        auto_confirm: bool = True,
        auto_yes_value: str = "y",
        on_update: Optional[Callable[[], None]] = None,
    ) -> None:
        self.command: str = command
        self.auto_confirm: bool = auto_confirm
        self.auto_yes_value: str = auto_yes_value
        self.on_update: Optional[Callable[[], None]] = on_update

        self.buffer: TerminalBuffer = TerminalBuffer()
        self.process: Optional[subprocess.Popen] = None
        self.master_fd: Optional[int] = None
        self.pgid: Optional[int] = None

        self.started_at: Optional[float] = None
        self.ended_at: Optional[float] = None
        self.exit_code: Optional[int] = None
        self.stopped_by_user: bool = False

        self.auto_answers_count: int = 0
        self.waiting_for_manual_input: bool = False
        self.last_output_at: float = 0.0
        self.version: int = 0  # Increments whenever logs or status change

        self._unresponded_chunk: str = ""
        self._last_prompt_sig: str = ""
        self._same_prompt_retries: int = 0
        self._monitor_task: Optional[asyncio.Task] = None
        self._lock: asyncio.Lock = asyncio.Lock()

    @property
    def is_running(self) -> bool:
        return self.process is not None and self.process.poll() is None

    @property
    def pid(self) -> Optional[int]:
        return self.process.pid if self.process is not None else None

    def get_uptime_str(self) -> str:
        if self.started_at is None:
            return "—"
        end = self.ended_at if self.ended_at is not None else time.time()
        elapsed = max(0, int(end - self.started_at))
        hours, rem = divmod(elapsed, 3600)
        minutes, seconds = divmod(rem, 60)
        if hours > 0:
            return f"{hours}h {minutes:02d}m {seconds:02d}s"
        if minutes > 0:
            return f"{minutes}m {seconds:02d}s"
        return f"{seconds}s"

    def _bump_version(self) -> None:
        self.version += 1
        if self.on_update:
            try:
                self.on_update()
            except Exception:
                pass

    async def start(self) -> bool:
        """Start the configured VPS command inside a PTY. Returns False if already running."""
        async with self._lock:
            if self.is_running:
                return False

            # Clean up any leftover fd
            self._close_master_fd()

            self.buffer.clear()
            self.started_at = time.time()
            self.ended_at = None
            self.exit_code = None
            self.stopped_by_user = False
            self.auto_answers_count = 0
            self.waiting_for_manual_input = False
            self._unresponded_chunk = ""
            self._last_prompt_sig = ""
            self._same_prompt_retries = 0
            self.last_output_at = time.time()

            effective_cmd = prepare_vps_command(self.command)
            self.buffer.append_system_line(f"[SYSTEM] Starting command on VPS...")

            master_fd, slave_fd = pty.openpty()
            # Set generous 40x120 terminal size so `rich` panels/tables render cleanly
            winsize = struct.pack("HHHH", 40, 120, 0, 0)
            try:
                fcntl.ioctl(slave_fd, termios.TIOCSWINSZ, winsize)
            except OSError:
                pass

            os.set_blocking(master_fd, False)

            env = os.environ.copy()
            env.update(
                {
                    "DEBIAN_FRONTEND": "noninteractive",
                    "NEEDRESTART_MODE": "a",
                    "PYTHONUNBUFFERED": "1",
                    "TERM": "xterm-256color",
                    "COLUMNS": "120",
                    "LINES": "40",
                }
            )

            def _child_setup() -> None:
                os.setsid()
                try:
                    fcntl.ioctl(0, termios.TIOCSCTTY, 0)
                except OSError:
                    pass

            try:
                proc = subprocess.Popen(
                    ["/bin/bash", "-c", effective_cmd],
                    stdin=slave_fd,
                    stdout=slave_fd,
                    stderr=slave_fd,
                    env=env,
                    preexec_fn=_child_setup,
                    close_fds=True,
                )
            except Exception as exc:
                os.close(slave_fd)
                os.close(master_fd)
                self.ended_at = time.time()
                self.exit_code = -1
                self.buffer.append_system_line(f"[ERROR] Failed to start process: {exc}")
                self._bump_version()
                raise

            os.close(slave_fd)
            self.master_fd = master_fd
            self.process = proc
            self.pgid = proc.pid
            self._bump_version()

            self._monitor_task = asyncio.create_task(self._monitor_loop())
            return True

    async def stop(self) -> bool:
        """Immediately stop the running command and its entire descendant process tree."""
        async with self._lock:
            proc = self.process
            if proc is None or proc.poll() is not None:
                self._close_master_fd()
                return False

            self.stopped_by_user = True
            self.waiting_for_manual_input = False

            # Gather all descendant processes before signaling so nothing escapes
            descendants: List[psutil.Process] = []
            try:
                parent_ps = psutil.Process(proc.pid)
                descendants = parent_ps.children(recursive=True)
            except psutil.NoSuchProcess:
                pass
            except Exception as exc:
                logger.debug("psutil children lookup error: %s", exc)

            # 1. Send SIGTERM to process group and all descendants
            if self.pgid:
                try:
                    os.killpg(self.pgid, signal.SIGTERM)
                except ProcessLookupError:
                    pass
                except Exception as exc:
                    logger.debug("killpg SIGTERM error: %s", exc)

            for child in descendants:
                try:
                    child.terminate()
                except psutil.NoSuchProcess:
                    pass
                except Exception:
                    pass

            try:
                proc.terminate()
            except Exception:
                pass

            # Wait up to 1.5s for graceful exit
            deadline = time.time() + 1.5
            while time.time() < deadline:
                if proc.poll() is not None:
                    break
                await asyncio.sleep(0.08)

            # 2. Force SIGKILL anything still alive in the group or descendant list
            if proc.poll() is None and self.pgid:
                try:
                    os.killpg(self.pgid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                except Exception:
                    pass

            for child in descendants:
                try:
                    if child.is_running():
                        child.kill()
                except psutil.NoSuchProcess:
                    pass
                except Exception:
                    pass

            if proc.poll() is None:
                try:
                    proc.kill()
                except Exception:
                    pass

            # Reap child process without blocking event loop indefinitely
            for _ in range(15):
                if proc.poll() is not None:
                    break
                await asyncio.sleep(0.05)

            self.exit_code = proc.poll()
            self.ended_at = time.time()
            self._close_master_fd()
            self.buffer.append_system_line("[SYSTEM] Process stopped by user.")
            self._bump_version()

        # Let monitor task finish cleanly if still winding down
        if self._monitor_task and not self._monitor_task.done():
            try:
                await asyncio.wait_for(self._monitor_task, timeout=1.0)
            except asyncio.TimeoutError:
                self._monitor_task.cancel()
        return True

    def send_input(
        self,
        text: str,
        add_newline: bool = True,
        reset_retry_counter: bool = True,
    ) -> bool:
        """Write input string directly into the live PTY stdin."""
        if not self.is_running or self.master_fd is None:
            return False

        payload = f"{text}\n" if add_newline else text
        try:
            os.write(self.master_fd, payload.encode("utf-8"))
            self._unresponded_chunk = ""
            self.waiting_for_manual_input = False
            if reset_retry_counter:
                self._same_prompt_retries = 0
                self._last_prompt_sig = ""
            self.last_output_at = time.time()
            self._bump_version()
            return True
        except OSError as exc:
            logger.warning("Failed writing to PTY: %s", exc)
            return False

    def _close_master_fd(self) -> None:
        if self.master_fd is not None:
            try:
                os.close(self.master_fd)
            except OSError:
                pass
            self.master_fd = None

    def _read_available_pty(self) -> bool:
        """Read any available bytes from master_fd. Returns True if new bytes were read."""
        if self.master_fd is None:
            return False

        chunks: List[bytes] = []
        while True:
            try:
                data = os.read(self.master_fd, 4096)
                if not data:
                    break
                chunks.append(data)
            except BlockingIOError:
                break
            except OSError as exc:
                if exc.errno in (errno.EIO, errno.EBADF):
                    # Child closed slave PTY
                    break
                break

        if not chunks:
            return False

        decoded = b"".join(chunks).decode("utf-8", errors="replace")
        self.buffer.feed(decoded)
        self._unresponded_chunk = (self._unresponded_chunk + decoded)[-2500:]
        self.last_output_at = time.time()
        self.waiting_for_manual_input = False
        self._bump_version()
        return True

    def _maybe_auto_respond(self) -> None:
        """
        Inspect recent unresponded terminal output and stdin state to automatically
        answer y/n, Press Enter, or interactive setup prompts.
        """
        if not self.auto_confirm or not self.is_running or self.master_fd is None:
            return

        now = time.time()
        idle_for = now - self.last_output_at
        # Wait briefly so prompt text finishes printing before sending input
        if idle_for < 0.35:
            return

        clean_chunk = strip_ansi(ANSI_ERASE_LINE_RE.sub("", self._unresponded_chunk))
        # Normalize \r overwrites inside the recent chunk
        normalized_lines: List[str] = []
        for raw_line in clean_chunk.replace("\r\n", "\n").split("\n"):
            if "\r" in raw_line:
                parts = [p for p in raw_line.split("\r") if p]
                raw_line = parts[-1] if parts else ""
            if raw_line.strip():
                normalized_lines.append(raw_line.strip())

        tail_context = "\n".join(normalized_lines[-3:])
        last_line = normalized_lines[-1] if normalized_lines else ""

        response_to_send: Optional[str] = None
        is_explicit_prompt = False

        # 1. Explicit [y/n], (Y/n), yes/no, or "Please enter Y or N"
        if tail_context and EXPLICIT_YN_RE.search(tail_context):
            response_to_send = self.auto_yes_value
            is_explicit_prompt = True

        # 2. Explicit "Press Enter to continue..." / "[Enter]"
        elif tail_context and PRESS_ENTER_RE.search(tail_context):
            response_to_send = ""
            is_explicit_prompt = True

        # 3. Confirmation question ending in '?' (when prompt did not end with newline or stdin is waiting)
        elif last_line and CONFIRM_QUESTION_RE.search(last_line):
            waiting_stdin = is_pty_waiting_on_stdin(self.master_fd)
            ends_without_nl = not clean_chunk.endswith("\n")
            if waiting_stdin or ends_without_nl:
                response_to_send = self.auto_yes_value
                is_explicit_prompt = True

        # 4. Generic interactive stdin wait (e.g. input("...: ") without y/n in text)
        elif idle_for >= 0.55 and is_pty_waiting_on_stdin(self.master_fd):
            if self.waiting_for_manual_input:
                return
            prompt_sig = last_line[-120:] if last_line else "<empty_prompt>"
            if prompt_sig == self._last_prompt_sig:
                self._same_prompt_retries += 1
            else:
                self._last_prompt_sig = prompt_sig
                self._same_prompt_retries = 0

            if self._same_prompt_retries == 0:
                # First try: if it's a question '?', send y + Enter; otherwise direct Enter
                response_to_send = self.auto_yes_value if "?" in last_line else ""
            elif self._same_prompt_retries == 1:
                # Second try if bare Enter wasn't accepted: try sending 'y' + Enter
                response_to_send = self.auto_yes_value
            else:
                # Prompt rejected both Enter and 'y' (likely asking for custom text like a token)
                self.waiting_for_manual_input = True
                self.buffer.append_system_line(
                    "[AUTO] Custom input required — click 'Custom Input' on Discord to type a value."
                )
                self._bump_version()
                return

        if response_to_send is None:
            return

        # Safety cap for explicit prompts in case a broken script loops infinitely
        if is_explicit_prompt:
            prompt_sig = f"explicit:{last_line[-100:]}"
            if prompt_sig == self._last_prompt_sig:
                self._same_prompt_retries += 1
            else:
                self._last_prompt_sig = prompt_sig
                self._same_prompt_retries = 0

            if self._same_prompt_retries >= 25 or self.auto_answers_count >= 60:
                if not self.waiting_for_manual_input:
                    self.waiting_for_manual_input = True
                    self.buffer.append_system_line(
                        "[AUTO] Paused auto-confirm after repeated identical prompts."
                    )
                    self._bump_version()
                return

        if self.send_input(
            response_to_send, add_newline=True, reset_retry_counter=False
        ):
            self.auto_answers_count += 1
            label = f"'{response_to_send}' + Enter" if response_to_send else "Enter"
            logger.info("Auto-answered prompt #%d with %s (prompt: %r)", self.auto_answers_count, label, last_line)
            self._bump_version()

    async def _monitor_loop(self) -> None:
        """Background task reading PTY output, triggering auto-confirm, and detecting exit."""
        try:
            while True:
                self._read_available_pty()

                if self.process is None:
                    break

                ret = self.process.poll()
                if ret is not None:
                    # Drain any remaining bytes from PTY buffer
                    self._read_available_pty()
                    self.exit_code = ret
                    if self.ended_at is None:
                        self.ended_at = time.time()
                    self._close_master_fd()
                    if not self.stopped_by_user:
                        self.buffer.append_system_line(
                            f"[SYSTEM] Process finished with exit code {ret}."
                        )
                    self._bump_version()
                    break

                self._maybe_auto_respond()
                await asyncio.sleep(0.1)
        except asyncio.CancelledError:
            pass
        except Exception as exc:
            logger.exception("Unexpected error in PTY monitor loop: %s", exc)
            self._bump_version()
