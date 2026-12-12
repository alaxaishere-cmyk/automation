import asyncio
import json
import logging
import os
import re
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

import aiohttp

logger = logging.getLogger("nexcord_bot.captchaly")

CAPTCHALY_ACCOUNT_URL = "https://v1.captchaly.com/account"
DEFAULT_MIN_BALANCE = 0.002  # Free keys start at $0.10 (~$0.001/solve); <= $0.002 means out of credits
VERIFY_CONCURRENCY = 10      # Max parallel HTTP checks when bulk-importing dozens of keys


@dataclass
class CaptchalyVerifyResult:
    valid: bool
    balance: Optional[float] = None
    error: Optional[str] = None


@dataclass
class PoolKeyEntry:
    key: str
    balance: Optional[float] = None
    status: str = "ready"  # "active" | "ready"
    last_checked: float = 0.0

    def to_dict(self) -> Dict[str, Any]:
        return {
            "key": self.key,
            "balance": self.balance,
            "status": self.status,
            "last_checked": self.last_checked,
        }

    @classmethod
    def from_dict(cls, raw: Dict[str, Any]) -> Optional["PoolKeyEntry"]:
        k = str(raw.get("key", "")).strip()
        if not k:
            return None
        bal_raw = raw.get("balance")
        bal: Optional[float] = None
        if bal_raw is not None:
            try:
                bal = float(bal_raw)
            except (TypeError, ValueError):
                bal = None
        return cls(
            key=k,
            balance=bal,
            status=str(raw.get("status", "ready")),
            last_checked=float(raw.get("last_checked", 0.0) or 0.0),
        )


@dataclass
class BulkSaveResult:
    added_or_updated: int
    total_pool_size: int
    funded_count: int
    removed_empty_or_invalid: int = 0
    active_key: Optional[str] = None
    active_balance: Optional[float] = None
    switched_active: bool = False
    updated_settings_files: int = 0
    entries: List[PoolKeyEntry] = field(default_factory=list)


@dataclass
class RotationResult:
    rotated: bool
    previous_key: Optional[str] = None
    new_key: Optional[str] = None
    new_balance: Optional[float] = None
    removed_count: int = 0
    remaining_keys: int = 0
    updated_files: int = 0
    all_exhausted: bool = False


def mask_api_key(key: Optional[str]) -> str:
    cleaned = (key or "").strip()
    if not cleaned:
        return "NONE"
    if len(cleaned) <= 6:
        return "•" * len(cleaned)
    return f"••••{cleaned[-4:]}"


def parse_bulk_keys(raw_text: str) -> List[str]:
    """
    Extract unlimited unique API keys from multi-line / comma / space separated text.
    Strips accidental numbering like '1. key' or '- key' and quotes.
    """
    results: List[str] = []
    seen = set()
    for raw_line in (raw_text or "").splitlines():
        line = raw_line.strip()
        if not line:
            continue
        line = re.sub(r"^(?:\d+[\.\)\-:]\s+|[-•*]\s+)", "", line).strip()
        for token in re.split(r"[\s,;]+", line):
            cleaned = token.strip().strip("\"'`")
            if len(cleaned) >= 4 and cleaned not in seen:
                seen.add(cleaned)
                results.append(cleaned)
    return results


def _safe_is_dir(path: Path) -> bool:
    try:
        return path.is_dir()
    except OSError:
        return False


def detect_neuraself_dir(target_command: str = "") -> Path:
    env_dir = os.getenv("NEURASELF_DIR", "").strip()
    if env_dir:
        return Path(env_dir).expanduser()

    parsed_path: Optional[Path] = None
    if target_command:
        match = re.search(r"\bcd\s+([^\s&;|]+)", target_command)
        if match:
            raw_path = match.group(1).strip("\"'")
            if raw_path:
                parsed_path = Path(raw_path).expanduser()
                if _safe_is_dir(parsed_path):
                    return parsed_path

    for candidate in ("/root/neuraself", "/home/noir/neuraself", "/root/neura-self"):
        cand_path = Path(candidate)
        if _safe_is_dir(cand_path):
            return cand_path

    return parsed_path if parsed_path is not None else Path("/home/noir/neuraself")


def detect_min_balance_threshold(base_dir: Path) -> float:
    env_val = os.getenv("CAPTCHALY_MIN_BALANCE", "").strip()
    if env_val:
        try:
            return max(0.0, float(env_val))
        except ValueError:
            pass

    captchaly_py = base_dir / "modules" / "services" / "captchaly.py"
    if captchaly_py.is_file():
        try:
            src = captchaly_py.read_text(encoding="utf-8", errors="ignore")
            match = re.search(
                r"balance\s*<=?\s*(0\.\d+|0)\b[\s\S]{0,160}Captchaly balance too low",
                src,
                re.IGNORECASE,
            )
            if match:
                detected = float(match.group(1))
                if 0.0 < detected <= 0.02:
                    return max(DEFAULT_MIN_BALANCE, detected)
        except Exception:
            pass

    return DEFAULT_MIN_BALANCE


def _find_rule_a_paths(
    node: Any, prefix: Tuple[str, ...] = ()
) -> List[Tuple[str, ...]]:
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
    found: List[Tuple[str, ...]] = []
    if isinstance(node, dict):
        ancestor_str = "/".join(p.lower() for p in prefix)
        sibling_is_captchaly = any(
            str(sk).lower() in ("service", "provider", "solver", "type")
            and isinstance(sv, str)
            and "captchaly" in sv.lower()
            for sk, sv in node.items()
        )
        in_captcha_section = (
            "captcha" in ancestor_str
            or "solver" in ancestor_str
            or "security" in ancestor_str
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

    for svc_key in ("service", "provider", "solver"):
        if svc_key in cur and (cur[svc_key] is None or str(cur[svc_key]).strip() == ""):
            cur[svc_key] = "Captchaly"
    if "enabled" in cur and isinstance(cur["enabled"], bool):
        cur["enabled"] = True
    if isinstance(data.get("security"), dict) and isinstance(
        data["security"].get("enabled"), bool
    ):
        data["security"]["enabled"] = True


def _atomic_write_json(path: Path, data: Dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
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
        if parsed.get("success") is False or status_val in (
            "error",
            "fail",
            "invalid",
            "unauthorized",
        ):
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
                        error=f"Captchaly rejected API key (HTTP {resp.status}).",
                    )
                if resp.status == 200:
                    valid, balance, err = _parse_balance_payload(body)
                    return CaptchalyVerifyResult(
                        valid=valid, balance=balance, error=err
                    )
                return CaptchalyVerifyResult(valid=True, balance=None)
    except Exception as exc:
        logger.debug("Captchaly live balance check network warning: %s", exc)
        return CaptchalyVerifyResult(valid=True, balance=None)


async def _verify_many_keys(keys: Sequence[str]) -> List[CaptchalyVerifyResult]:
    sem = asyncio.Semaphore(VERIFY_CONCURRENCY)

    async def _bounded_check(k: str) -> CaptchalyVerifyResult:
        async with sem:
            return await verify_captchaly_key(k)

    return list(await asyncio.gather(*(_bounded_check(k) for k in keys)))


class CaptchalyConfigManager:
    """
    Unlimited Captchaly API Vault:
    - Stores an unlimited queue of API keys at `/home/noir/neuraself/.nexcord_captchaly_pool.json`
      (outside the bot repo folder so bot updates NEVER reset or overwrite saved keys).
    - Checks the active key's credits every 1 minute.
    - Automatically removes (`pop`) any key whose credits hit $0.00 (<= min_balance)
      and seamlessly switches all `settings*.json` files to the next funded key.
    """

    def __init__(
        self,
        base_dir: Path,
        min_balance: Optional[float] = None,
    ) -> None:
        self.base_dir = base_dir
        self.config_dir = base_dir / "config"
        self.pool_file = base_dir / ".nexcord_captchaly_pool.json"
        self.min_balance = (
            min_balance
            if min_balance is not None
            else detect_min_balance_threshold(base_dir)
        )
        self.pool: List[PoolKeyEntry] = []
        self.active_key: Optional[str] = None
        self.last_checked_at: float = 0.0
        self._lock = asyncio.Lock()
        self._load_pool_from_disk()

    def reload_from_disk(self) -> None:
        """Reload pool & active key from disk after a backup restore."""
        self._load_pool_from_disk()

    def _is_funded_balance(self, bal: Optional[float]) -> bool:
        if bal is None:
            return True
        return bal > self.min_balance

    def _load_pool_from_disk(self) -> None:
        """
        Safely load all saved keys from `.nexcord_captchaly_pool.json` without
        truncating or resetting existing keys on update.
        """
        loaded_entries: List[PoolKeyEntry] = []
        saved_active: Optional[str] = None

        if self.pool_file.is_file():
            try:
                raw = json.loads(self.pool_file.read_text(encoding="utf-8"))
                if isinstance(raw, dict):
                    saved_active = str(raw.get("active_key", "")).strip() or None
                    for item in raw.get("keys", []):
                        if isinstance(item, dict):
                            entry = PoolKeyEntry.from_dict(item)
                            if (
                                entry
                                and entry.status != "invalid"
                                and self._is_funded_balance(entry.balance)
                                and all(e.key != entry.key for e in loaded_entries)
                            ):
                                loaded_entries.append(entry)
            except Exception as exc:
                logger.warning("Could not read Captchaly pool file: %s", exc)

        # Bootstrap from existing settings*.json if not yet in pool
        disk_key = self._read_key_from_settings_files()
        if disk_key and all(e.key != disk_key for e in loaded_entries):
            loaded_entries.insert(0, PoolKeyEntry(key=disk_key, status="active"))
            if not saved_active:
                saved_active = disk_key

        self.pool = loaded_entries
        if saved_active and any(e.key == saved_active for e in self.pool):
            self.active_key = saved_active
        elif disk_key and any(e.key == disk_key for e in self.pool):
            self.active_key = disk_key
        elif self.pool:
            self.active_key = self.pool[0].key
        else:
            self.active_key = None

        self._normalize_statuses()

    def _normalize_statuses(self) -> None:
        # Prune any dead/exhausted keys automatically so only live keys remain
        self.pool = [
            e
            for e in self.pool
            if e.status != "invalid" and self._is_funded_balance(e.balance)
        ]
        if self.active_key and all(e.key != self.active_key for e in self.pool):
            self.active_key = self.pool[0].key if self.pool else None

        for entry in self.pool:
            entry.status = "active" if entry.key == self.active_key else "ready"

    def _save_pool_to_disk(self) -> None:
        if not self.base_dir.exists() and not self.pool:
            return
        payload = {
            "active_key": self.active_key,
            "keys": [e.to_dict() for e in self.pool],
        }
        try:
            _atomic_write_json(self.pool_file, payload)
        except Exception as exc:
            logger.warning("Could not persist Captchaly pool file: %s", exc)
        # Keep NeuraSelf's shared pool in sync (instant key switching there).
        try:
            self._sync_pool_files()
        except Exception as exc:
            logger.debug("Pool mirror failed: %s", exc)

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

    def _read_key_from_settings_files(self) -> Optional[str]:
        files = self.list_settings_files()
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

    def get_current_api_key(self) -> Optional[str]:
        if self.active_key:
            return self.active_key
        return self._read_key_from_settings_files()

    def get_active_entry(self) -> Optional[PoolKeyEntry]:
        if self.active_key:
            for entry in self.pool:
                if entry.key == self.active_key:
                    return entry
        return self.pool[0] if self.pool else None

    def funded_keys_count(self) -> int:
        return len(self.pool)

    def total_pool_credits(self) -> float:
        return sum(
            e.balance for e in self.pool if e.balance is not None and e.balance > 0
        )

    def format_panel_pill(self) -> str:
        total = len(self.pool)
        if total == 0:
            return "`0 KEYS`"
        active = self.get_active_entry()
        if active and active.balance is not None:
            return f"`${active.balance:.2f} · {total} KEYS`"
        return f"`{total} KEYS`"

    def _write_key_to_all_settings(self, new_key: str) -> int:
        self.config_dir.mkdir(parents=True, exist_ok=True)
        files = self.list_settings_files()
        if not files:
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
                _set_nested(doc, kp, new_key)
            _atomic_write_json(fpath, doc)
            updated_count += 1

        return updated_count

    def _sync_pool_files(self) -> int:
        """Mirror the whole key pool into NeuraSelf's shared pool file.

        NeuraSelf (blue-toolkit) reads ``config/captchaly_keys.json`` before every
        solve, so writing all keys here is what makes "unlimited keys" work: when
        one key runs out it instantly switches without a restart.
        """
        import os as _os
        import time as _time

        active_key = self.get_current_api_key() or ""
        entries = []
        for entry in self.pool:
            entries.append(
                {
                    "key": entry.key,
                    "email": getattr(entry, "email", "") or "",
                    "balance": entry.balance,
                    "status": "exhausted" if (entry.balance is not None and entry.balance <= self.min_balance) else ("active" if entry.key == active_key else "ready"),
                    "last_checked": getattr(entry, "last_checked", 0.0) or 0.0,
                }
            )
        if not entries and active_key:
            entries = [{"key": active_key, "email": "", "balance": None, "status": "active", "last_checked": 0.0}]

        payload = {
            "active": active_key,
            "updated_at": _time.time(),
            "keys": entries,
        }

        written = 0
        targets = [self.config_dir / "captchaly_keys.json"]
        for fpath in self.list_settings_files():
            partner = fpath.parent / "captchaly_keys.json"
            if partner not in targets:
                targets.append(partner)
        for path in targets:
            try:
                path.parent.mkdir(parents=True, exist_ok=True)
                tmp = path.with_suffix(".tmp")
                tmp.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
                _os.replace(tmp, path)
                written += 1
            except Exception as exc:
                logger.debug("Pool sync failed for %s: %s", path, exc)
        return written

    async def add_keys_bulk(self, raw_keys: Sequence[str]) -> BulkSaveResult:
        """
        Validate and save an UNLIMITED number of API keys into the pool.
        Any empty ($0.00) or invalid keys are automatically discarded/removed.
        """
        unique_keys: List[str] = []
        seen = set()
        for k in raw_keys:
            cleaned = (k or "").strip()
            if cleaned and cleaned not in seen:
                seen.add(cleaned)
                unique_keys.append(cleaned)

        if not unique_keys:
            raise ValueError("No API keys found in input.")

        cur_active_pre = (
            next((e for e in self.pool if e.key == self.active_key), None)
            if self.active_key
            else None
        )
        extra_active_key: Optional[str] = None
        if (
            cur_active_pre is not None
            and cur_active_pre.balance is None
            and cur_active_pre.key not in seen
        ):
            extra_active_key = cur_active_pre.key

        keys_to_verify = unique_keys + ([extra_active_key] if extra_active_key else [])
        checks = await _verify_many_keys(keys_to_verify)

        async with self._lock:
            now = time.time()
            removed_empty_or_invalid = 0

            if extra_active_key:
                extra_res = checks[-1]
                checks = checks[:-1]
                act_e = next((e for e in self.pool if e.key == extra_active_key), None)
                if act_e is not None:
                    act_e.last_checked = now
                    if not extra_res.valid or (
                        extra_res.balance is not None
                        and extra_res.balance <= self.min_balance
                    ):
                        self.pool = [e for e in self.pool if e.key != extra_active_key]
                        if self.active_key == extra_active_key:
                            self.active_key = None
                        removed_empty_or_invalid += 1
                    else:
                        act_e.balance = extra_res.balance

            added_or_updated = 0

            for k, res in zip(unique_keys, checks):
                is_dead = (not res.valid) or (
                    res.balance is not None and res.balance <= self.min_balance
                )
                existing = next((e for e in self.pool if e.key == k), None)

                if is_dead:
                    removed_empty_or_invalid += 1
                    if existing is not None:
                        self.pool = [e for e in self.pool if e.key != k]
                        if self.active_key == k:
                            self.active_key = None
                    continue

                if existing is not None:
                    existing.balance = res.balance
                    existing.last_checked = now
                    added_or_updated += 1
                else:
                    self.pool.append(
                        PoolKeyEntry(
                            key=k,
                            balance=res.balance,
                            status="ready",
                            last_checked=now,
                        )
                    )
                    added_or_updated += 1

            prev_active = self.active_key
            self._normalize_statuses()
            disk_key = self._read_key_from_settings_files()

            switched_active = False
            updated_files = 0

            if self.active_key is None and self.pool:
                self.active_key = self.pool[0].key
                self._normalize_statuses()

            if self.active_key and (
                self.active_key != prev_active or disk_key != self.active_key
            ):
                updated_files = self._write_key_to_all_settings(self.active_key)
                switched_active = True

            self._save_pool_to_disk()
            self.last_checked_at = now

            cur_active = self.get_active_entry()
            return BulkSaveResult(
                added_or_updated=added_or_updated,
                total_pool_size=len(self.pool),
                funded_count=len(self.pool),
                removed_empty_or_invalid=removed_empty_or_invalid,
                active_key=cur_active.key if cur_active else None,
                active_balance=cur_active.balance if cur_active else None,
                switched_active=switched_active,
                updated_settings_files=updated_files,
                entries=list(self.pool),
            )

    async def check_and_rotate(self, force: bool = False) -> RotationResult:
        """
        Runs every 1 minute (and on instant Not-Enough-Funds log trigger):
        - Checks active API key's remaining credits.
        - If credits > min_balance: keeps active key running untouched.
        - If credits <= min_balance ($0.00) or invalid: AUTOMATICALLY REMOVES that
          key from the pool and switches all `settings*.json` files to the next
          funded key in the queue!
        """
        async with self._lock:
            if not self.pool:
                return RotationResult(rotated=False, remaining_keys=0)

            now = time.time()
            if not force and self.last_checked_at > 0 and (now - self.last_checked_at) < 15.0:
                cur = self.get_active_entry()
                return RotationResult(
                    rotated=False,
                    new_key=cur.key if cur else None,
                    new_balance=cur.balance if cur else None,
                    remaining_keys=len(self.pool),
                )

            active_entry = self.get_active_entry()
            if active_entry is None:
                return RotationResult(rotated=False, remaining_keys=0)

            prev_key = active_entry.key
            res = await verify_captchaly_key(active_entry.key)
            self.last_checked_at = time.time()

            active_still_funded = res.valid and (
                res.balance is None or res.balance > self.min_balance
            )

            if active_still_funded:
                active_entry.last_checked = self.last_checked_at
                if res.balance is not None:
                    active_entry.balance = res.balance
                active_entry.status = "active"
                if self._read_key_from_settings_files() != active_entry.key:
                    self._write_key_to_all_settings(active_entry.key)
                self._save_pool_to_disk()
                return RotationResult(
                    rotated=False,
                    new_key=active_entry.key,
                    new_balance=active_entry.balance,
                    remaining_keys=len(self.pool),
                )

            # Active key has $0.00 credits (or invalid) -> AUTO-REMOVE it from pool!
            self.pool = [e for e in self.pool if e.key != prev_key]
            self.active_key = None
            removed_count = 1
            logger.info(
                "Auto-removed exhausted Captchaly API key %s from pool.",
                mask_api_key(prev_key),
            )

            # Find next funded key in remaining queue (auto-removing any other $0.00 keys encountered)
            while self.pool:
                cand = self.pool[0]
                cand_res = await verify_captchaly_key(cand.key)
                cand.last_checked = time.time()

                cand_ok = cand_res.valid and (
                    cand_res.balance is None or cand_res.balance > self.min_balance
                )
                if not cand_ok:
                    self.pool.pop(0)
                    removed_count += 1
                    logger.info(
                        "Auto-removed empty queued Captchaly API key %s.",
                        mask_api_key(cand.key),
                    )
                    continue

                if cand_res.balance is not None:
                    cand.balance = cand_res.balance
                self.active_key = cand.key
                self._normalize_statuses()
                updated_files = self._write_key_to_all_settings(cand.key)
                self._save_pool_to_disk()
                logger.info(
                    "Auto-switched to next Captchaly key %s (balance=%s); %d key(s) left in pool.",
                    mask_api_key(cand.key),
                    cand.balance,
                    len(self.pool),
                )
                return RotationResult(
                    rotated=True,
                    previous_key=prev_key,
                    new_key=cand.key,
                    new_balance=cand.balance,
                    removed_count=removed_count,
                    remaining_keys=len(self.pool),
                    updated_files=updated_files,
                    all_exhausted=False,
                )

            # Pool is now completely empty
            self._save_pool_to_disk()
            logger.warning("Captchaly API pool is now empty — all keys finished credits.")
            return RotationResult(
                rotated=False,
                previous_key=prev_key,
                removed_count=removed_count,
                remaining_keys=0,
                all_exhausted=True,
            )

    async def refresh_all_balances(self) -> RotationResult:
        """
        Check every key in the pool concurrently, automatically remove all $0.00/invalid
        keys, and switch active key if the previous active key was removed.
        """
        async with self._lock:
            if not self.pool:
                return RotationResult(rotated=False, remaining_keys=0)

            prev_active = self.active_key
            checks = await _verify_many_keys([e.key for e in self.pool])
            now = time.time()

            surviving: List[PoolKeyEntry] = []
            removed_count = 0

            for entry, res in zip(self.pool, checks):
                entry.last_checked = now
                if not res.valid:
                    removed_count += 1
                    continue
                if res.balance is not None:
                    entry.balance = res.balance
                if entry.balance is not None and entry.balance <= self.min_balance:
                    removed_count += 1
                    continue
                surviving.append(entry)

            self.pool = surviving
            self.last_checked_at = now

            if not self.pool:
                self.active_key = None
                self._save_pool_to_disk()
                return RotationResult(
                    rotated=False,
                    previous_key=prev_active,
                    removed_count=removed_count,
                    remaining_keys=0,
                    all_exhausted=(prev_active is not None),
                )

            if prev_active and any(e.key == prev_active for e in self.pool):
                self.active_key = prev_active
                self._normalize_statuses()
                self._save_pool_to_disk()
                cur = self.get_active_entry()
                return RotationResult(
                    rotated=False,
                    new_key=cur.key if cur else None,
                    new_balance=cur.balance if cur else None,
                    removed_count=removed_count,
                    remaining_keys=len(self.pool),
                )

            # Previous active key was exhausted & removed -> switch to new head of queue!
            new_head = self.pool[0]
            self.active_key = new_head.key
            self._normalize_statuses()
            updated_files = self._write_key_to_all_settings(new_head.key)
            self._save_pool_to_disk()
            return RotationResult(
                rotated=True,
                previous_key=prev_active,
                new_key=new_head.key,
                new_balance=new_head.balance,
                removed_count=removed_count,
                remaining_keys=len(self.pool),
                updated_files=updated_files,
                all_exhausted=False,
            )
