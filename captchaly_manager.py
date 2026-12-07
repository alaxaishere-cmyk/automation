import asyncio
import json
import logging
import os
import re
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

import aiohttp

logger = logging.getLogger("nexcord_bot.captchaly")

CAPTCHALY_ACCOUNT_URL = "https://v1.captchaly.com/account"


@dataclass
class CaptchalyVerifyResult:
    valid: bool
    balance: Optional[float] = None
    error: Optional[str] = None


@dataclass
class CaptchalyUpdateResult:
    updated_files: int
    config_dir: Path
    key_paths: List[Tuple[str, ...]]
    masked_key: str
    balance: Optional[float] = None


def mask_api_key(key: Optional[str]) -> str:
    cleaned = (key or "").strip()
    if not cleaned:
        return "NOT SET"
    if len(cleaned) <= 6:
        return "•" * len(cleaned)
    return f"••••••{cleaned[-4:]}"


def detect_neuraself_dir(target_command: str = "") -> Path:
    env_dir = os.getenv("NEURASELF_DIR", "").strip()
    if env_dir:
        return Path(env_dir).expanduser()

    if target_command:
        match = re.search(r"\bcd\s+([^\s&;|]+)", target_command)
        if match:
            raw_path = match.group(1).strip("\"'")
            if raw_path:
                return Path(raw_path).expanduser()

    return Path("/home/noir/neuraself")


def _find_rule_a_paths(
    node: Any, prefix: Tuple[str, ...] = ()
) -> List[Tuple[str, ...]]:
    """Rule A: Explicit key containing 'captchaly' + ('key'|'api'|'token')."""
    found: List[Tuple[str, ...]] = []
    if isinstance(node, dict):
        for k, v in node.items():
            k_low = str(k).lower()
            cur = prefix + (str(k),)
            if isinstance(v, dict):
                found.extend(_find_rule_a_paths(v, cur))
            elif isinstance(v, (str, type(None))):
                if "captchaly" in k_low and (
                    "key" in k_low
                    or "api" in k_low
                    or "token" in k_low
                    or (k_low == "captchaly" and str(v or "").lower() != "captchaly")
                ):
                    found.append(cur)
    return found


def _find_rule_b_paths(
    node: Any, prefix: Tuple[str, ...] = ()
) -> List[Tuple[str, ...]]:
    """Rule B: Nested dict named 'captchaly' containing ('api_key'|'apikey'|'key'|'token')."""
    found: List[Tuple[str, ...]] = []
    if isinstance(node, dict):
        for k, v in node.items():
            k_low = str(k).lower()
            cur = prefix + (str(k),)
            if isinstance(v, dict):
                if k_low == "captchaly":
                    for sub_k, sub_v in v.items():
                        if str(sub_k).lower() in (
                            "api_key",
                            "apikey",
                            "key",
                            "token",
                        ) and isinstance(sub_v, (str, type(None))):
                            found.append(cur + (str(sub_k),))
                found.extend(_find_rule_b_paths(v, cur))
    return found


def _find_rule_c_paths(
    node: Any, prefix: Tuple[str, ...] = ()
) -> List[Tuple[str, ...]]:
    """
    Rule C: Generic ('api_key'|'apikey'|'solver_key'|'captcha_key'|'key') inside a
    captcha / solver / security section when no explicit 'captchaly*' key exists.
    """
    found: List[Tuple[str, ...]] = []
    if isinstance(node, dict):
        ancestor_Str = "/".join(p.lower() for p in prefix)
        sibling_is_captchaly = any(
            str(sk).lower() in ("service", "provider", "solver", "type")
            and isinstance(sv, str)
            and "captchaly" in sv.lower()
            for sk, sv in node.items()
        )
        in_captcha_section = (
            "captcha" in ancestor_Str
            or "solver" in ancestor_Str
            or "security" in ancestor_Str
            or sibling_is_captchaly
        )

        for k, v in node.items():
            k_low = str(k).lower()
            cur = prefix + (str(k),)
            if isinstance(v, dict):
                found.extend(_find_rule_c_paths(v, cur))
            elif in_captcha_section and isinstance(v, (str, type(None))):
                if k_low in ("api_key", "apikey", "solver_key", "captcha_key", "key"):
                    found.append(cur)
    return found


def discover_captchaly_paths_in_obj(data: Dict[str, Any]) -> List[Tuple[str, ...]]:
    paths = _find_rule_a_paths(data)
    if paths:
        return paths
    paths = _find_rule_b_paths(data)
    if paths:
        return paths
    return _find_rule_c_paths(data)


def _discover_key_name_from_source(base_dir: Path) -> Optional[str]:
    """Fallback: inspect Python source files in neuraself for explicit captchaly key names."""
    if not base_dir.is_dir():
        return None
    key_re = re.compile(
        r"""['"]([a-zA-Z0-9_]*captchaly[a-zA-Z0-9_]*(?:key|api|token)[a-zA-Z0-9_]*)['"]""",
        re.IGNORECASE,
    )
    try:
        for py_file in base_dir.rglob("*.py"):
            parts = set(py_file.parts)
            if parts & {"venv", ".venv", "node_modules", "__pycache__", ".git"}:
                continue
            try:
                text = py_file.read_text(encoding="utf-8", errors="ignore")
            except OSError:
                continue
            match = key_re.search(text)
            if match:
                return match.group(1)
    except OSError:
        pass
    return None


def _get_nested(data: Dict[str, Any], path: Sequence[str]) -> Any:
    cur: Any = data
    for key in path:
        if not isinstance(cur, dict) or key not in cur:
            return None
        cur = cur[key]
    return cur


def _set_nested(data: Dict[str, Any], path: Sequence[str], value: str) -> None:
    cur = data
    for key in path[:-1]:
        nxt = cur.get(key)
        if not isinstance(nxt, dict):
            nxt = {}
            cur[key] = nxt
        cur = nxt
    cur[path[-1]] = value

    # If sibling 'service' / 'provider' exists and is empty, set it to 'captchaly'
    for svc_key in ("service", "provider", "solver"):
        if svc_key in cur and (cur[svc_key] is None or str(cur[svc_key]).strip() == ""):
            cur[svc_key] = "captchaly"


def _atomic_write_json(path: Path, data: Dict[str, Any]) -> None:
    serialized = json.dumps(data, indent=4, ensure_ascii=False) + "\n"
    mode = path.stat().st_mode if path.exists() else 0o600
    fd, tmp_name = tempfile.mkstemp(
        prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent)
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(serialized)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(tmp_name, mode)
        os.replace(tmp_name, path)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def _parse_balance_payload(raw_text: str) -> Tuple[bool, Optional[float], Optional[str]]:
    text = raw_text.strip()
    if not text:
        return True, None, None

    try:
        parsed = json.loads(text)
    except json.JSONDecodeError:
        cleaned = text.lstrip("$").strip()
        try:
            return True, float(cleaned), None
        except ValueError:
            if any(w in text.lower() for w in ("invalid", "unauthorized", "bad key")):
                return False, None, text[:120]
            return True, None, None

    if isinstance(parsed, (int, float)):
        return True, float(parsed), None

    if isinstance(parsed, dict):
        err_val = parsed.get("error") or parsed.get("message") or parsed.get("detail")
        status_val = str(parsed.get("status", "")).lower()
        if parsed.get("success") is False or status_val in ("error", "fail", "invalid", "unauthorized"):
            msg = str(err_val or status_val)
            if any(w in msg.lower() for w in ("key", "invalid", "auth", "token", "not found")):
                return False, None, msg[:120]
        if isinstance(err_val, str) and any(
            w in err_val.lower() for w in ("invalid", "unauthorized", "wrong key", "bad key")
        ):
            return False, None, err_val[:120]

        candidates: List[Dict[str, Any]] = [parsed]
        for nested_name in ("data", "account", "user", "result"):
            sub = parsed.get(nested_name)
            if isinstance(sub, dict):
                candidates.append(sub)

        for container in candidates:
            for bal_key in ("balance", "funds", "credit", "credits", "amount", "money"):
                if bal_key in container and container[bal_key] is not None:
                    raw_val = str(container[bal_key]).lstrip("$").strip()
                    try:
                        return True, float(raw_val), None
                    except ValueError:
                        continue

    return True, None, None


async def verify_captchaly_key(
    api_key: str, timeout_sec: float = 8.0
) -> CaptchalyVerifyResult:
    cleaned = (api_key or "").strip()
    if not cleaned:
        return CaptchalyVerifyResult(valid=False, error="API key cannot be empty.")

    try:
        timeout = aiohttp.ClientTimeout(total=timeout_sec)
        async with aiohttp.ClientSession(timeout=timeout) as session:
            async with session.get(
                CAPTCHALY_ACCOUNT_URL, params={"apikey": cleaned}
            ) as resp:
                body = await resp.text()
                if resp.status in (401, 403):
                    return CaptchalyVerifyResult(
                        valid=False,
                        error=f"Captchaly rejected this API key (HTTP {resp.status}).",
                    )
                if resp.status == 200:
                    valid, balance, err = _parse_balance_payload(body)
                    return CaptchalyVerifyResult(
                        valid=valid, balance=balance, error=err
                    )
                # Non-auth HTTP error (e.g. 502/503): allow saving without blocking
                return CaptchalyVerifyResult(valid=True, balance=None)
    except Exception as exc:
        logger.debug("Captchaly live balance check network warning: %s", exc)
        return CaptchalyVerifyResult(valid=True, balance=None)


class CaptchalyConfigManager:
    """
    Manages reading & atomically updating the Captchaly API key across
    `settings.json` and all `settings_<account_id>.json` files, plus live balance caching.
    """

    def __init__(self, base_dir: Path) -> None:
        self.base_dir = base_dir
        self.config_dir = base_dir / "config"
        self.last_balance: Optional[float] = None
        self.last_checked_at: float = 0.0
        self._lock = asyncio.Lock()

    def list_settings_files(self) -> List[Path]:
        if not self.config_dir.is_dir():
            return []
        files: List[Path] = []
        main_settings = self.config_dir / "settings.json"
        if main_settings.is_file():
            files.append(main_settings)
        for path in sorted(self.config_dir.glob("settings_*.json")):
            if path.is_file():
                files.append(path)
        return files

    def get_current_api_key(self) -> Optional[str]:
        files = self.list_settings_files()
        # Prefer per-account settings_<id>.json first since active accounts live there, then settings.json
        ordered = [p for p in files if p.name != "settings.json"] + [
            p for p in files if p.name == "settings.json"
        ]
        for path in ordered:
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
            except Exception:
                continue
            if not isinstance(data, dict):
                continue
            for key_path in discover_captchaly_paths_in_obj(data):
                val = _get_nested(data, key_path)
                if isinstance(val, str) and val.strip():
                    return val.strip()
        return None

    def format_panel_pill(self) -> str:
        key = self.get_current_api_key()
        if not key:
            return "`NOT SET`"
        if self.last_balance is not None:
            state = "LOW" if self.last_balance < 0.05 else "OK"
            return f"`${self.last_balance:.2f} · {state}`"
        return "`KEY SET`"

    async def refresh_balance(self, force: bool = False, max_age: float = 60.0) -> Optional[float]:
        now = time.time()
        if not force and self.last_checked_at > 0 and (now - self.last_checked_at) < max_age:
            return self.last_balance

        key = self.get_current_api_key()
        if not key:
            self.last_balance = None
            self.last_checked_at = now
            return None

        res = await verify_captchaly_key(key)
        self.last_checked_at = time.time()
        if res.balance is not None:
            self.last_balance = res.balance
        return self.last_balance

    async def update_api_key(
        self, new_key: str, verified_balance: Optional[float] = None
    ) -> CaptchalyUpdateResult:
        cleaned = new_key.strip()
        if not cleaned:
            raise ValueError("API key cannot be empty.")

        async with self._lock:
            self.config_dir.mkdir(parents=True, exist_ok=True)
            files = self.list_settings_files()
            if not files:
                # Create default settings.json if none exists yet
                default_file = self.config_dir / "settings.json"
                default_file.write_text("{}\n", encoding="utf-8")
                files = [default_file]

            loaded_docs: List[Tuple[Path, Dict[str, Any]]] = []
            canonical_paths: List[Tuple[str, ...]] = []

            for fpath in files:
                try:
                    obj = json.loads(fpath.read_text(encoding="utf-8"))
                    if isinstance(obj, dict):
                        loaded_docs.append((fpath, obj))
                        for kp in discover_captchaly_paths_in_obj(obj):
                            if kp not in canonical_paths:
                                canonical_paths.append(kp)
                except Exception as exc:
                    logger.warning("Skipping unreadable settings file %s: %s", fpath, exc)

            if not canonical_paths:
                src_key = _discover_key_name_from_source(self.base_dir) or "captchaly_api_key"
                # Check if any loaded doc has a 'security' dict to nest inside
                has_security_dict = any(
                    isinstance(doc.get("security"), dict) for _, doc in loaded_docs
                )
                if has_security_dict:
                    sec_sample = next(
                        doc["security"]
                        for _, doc in loaded_docs
                        if isinstance(doc.get("security"), dict)
                    )
                    if isinstance(sec_sample.get("captcha_solver"), dict):
                        canonical_paths = [("security", "captcha_solver", src_key)]
                    else:
                        canonical_paths = [("security", src_key)]
                else:
                    canonical_paths = [(src_key,)]

            updated_count = 0
            for fpath, doc in loaded_docs:
                file_paths = discover_captchaly_paths_in_obj(doc) or canonical_paths
                for kp in file_paths:
                    _set_nested(doc, kp, cleaned)
                _atomic_write_json(fpath, doc)
                updated_count += 1

            if verified_balance is not None:
                self.last_balance = verified_balance
                self.last_checked_at = time.time()

            return CaptchalyUpdateResult(
                updated_files=updated_count,
                config_dir=self.config_dir,
                key_paths=canonical_paths,
                masked_key=mask_api_key(cleaned),
                balance=self.last_balance,
            )
