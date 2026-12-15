import hashlib
import io
import json
import logging
import os
import re
import tempfile
import zipfile
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

logger = logging.getLogger("nexcord_bot.backup")

MAX_BACKUP_ZIP_BYTES = 25 * 1024 * 1024  # 25 MB safety cap
MAX_SINGLE_FILE_BYTES = 5 * 1024 * 1024  # 5 MB per JSON file
SAFE_JSON_NAME_RE = re.compile(r"^[A-Za-z0-9_.-]+\.json$")
MANIFEST_NAME = "nexcord_manifest.json"


@dataclass
class BackupBundle:
    zip_bytes: bytes
    filename: str
    fingerprint: str
    accounts_total: int
    accounts_enabled: int
    captchaly_keys_count: int
    captchaly_total_usd: float
    settings_files_count: int
    file_count: int


@dataclass
class RestoreReport:
    restored_files: int
    accounts_total: int
    accounts_enabled: int
    captchaly_keys: int
    settings_files: int


def _atomic_write_bytes(target: Path, data: bytes, mode: int = 0o600) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_path = tempfile.mkstemp(
        prefix=f".{target.name}.", suffix=".tmp", dir=str(target.parent)
    )
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(tmp_path, mode)
        os.replace(tmp_path, target)
    except Exception:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass
        raise


SENSITIVE_DATA_FILES = {
    "owo_cookies.json",
    "owo_oauth_cooldown.json",
    "owo_oauth.lock",
    # Verify Guard runtime state: meaningless on another box and would restore
    # stale "paused / already-notified" markers.
    "verifyguard_pause.json",
    "verify_seen.json",
}


def _collect_backup_files(base_dir: Path) -> List[Tuple[str, bytes]]:
    """
    Return sorted list of (arcname, raw_bytes) for all portable NeuraSelf + Nexcord
    vault/config/data JSON files inside `base_dir`.
    """
    collected: List[Tuple[str, bytes]] = []
    if not base_dir.exists():
        return collected

    pool_file = base_dir / ".nexcord_captchaly_pool.json"
    if pool_file.is_file() and pool_file.stat().st_size <= MAX_SINGLE_FILE_BYTES:
        collected.append((".nexcord_captchaly_pool.json", pool_file.read_bytes()))

    config_dir = base_dir / "config"
    if config_dir.is_dir():
        for p in sorted(config_dir.glob("*.json")):
            if (
                p.is_file()
                and not p.name.startswith(".")
                and SAFE_JSON_NAME_RE.match(p.name)
                and p.stat().st_size <= MAX_SINGLE_FILE_BYTES
            ):
                collected.append((f"config/{p.name}", p.read_bytes()))

    data_dir = base_dir / "data"
    if data_dir.is_dir():
        for p in sorted(data_dir.glob("*.json")):
            if p.name in SENSITIVE_DATA_FILES:
                continue  # live owobot sessions / oauth state never leave the box
            if (
                p.is_file()
                and not p.name.startswith(".")
                and SAFE_JSON_NAME_RE.match(p.name)
                and p.stat().st_size <= MAX_SINGLE_FILE_BYTES
            ):
                collected.append((f"data/{p.name}", p.read_bytes()))

    collected.sort(key=lambda item: item[0])
    return collected


def create_backup_zip(base_dir: Path) -> BackupBundle:
    """
    Package all NeuraSelf IDs/Tokens, Grind Channels, Unlimited Captchaly Vault keys,
    per-account settings_*.json, proxies, and stats into an in-memory ZIP archive.
    """
    base_dir = Path(base_dir)
    files = _collect_backup_files(base_dir)

    hasher = hashlib.sha256()
    accounts_total = 0
    accounts_enabled = 0
    captchaly_keys_count = 0
    captchaly_total_usd = 0.0
    settings_files_count = 0

    for arcname, raw in files:
        hasher.update(arcname.encode("utf-8"))
        hasher.update(b"\x00")
        hasher.update(raw)
        hasher.update(b"\x00")

        if arcname == "config/accounts.json":
            try:
                doc = json.loads(raw.decode("utf-8"))
                accs = doc.get("accounts", []) if isinstance(doc, dict) else []
                accounts_total = len(accs)
                accounts_enabled = sum(
                    1 for a in accs if isinstance(a, dict) and a.get("enabled", True)
                )
            except Exception:
                pass
        elif arcname == ".nexcord_captchaly_pool.json":
            try:
                doc = json.loads(raw.decode("utf-8"))
                keys = doc.get("keys", []) if isinstance(doc, dict) else []
                captchaly_keys_count = len(keys)
                for k in keys:
                    if isinstance(k, dict) and k.get("balance") is not None:
                        try:
                            captchaly_total_usd += max(0.0, float(k["balance"]))
                        except (TypeError, ValueError):
                            pass
            except Exception:
                pass
        elif arcname.startswith("config/settings") and arcname.endswith(".json"):
            settings_files_count += 1

    fingerprint = hasher.hexdigest()
    now_utc = datetime.now(timezone.utc)
    stamp = now_utc.strftime("%Y%m%d_%H%M%S")
    filename = f"nexcord_backup_{stamp}.zip"

    manifest = {
        "schema_version": 1,
        "brand": "Nexcord Digital Service",
        "created_at_utc": now_utc.isoformat(),
        "fingerprint": fingerprint,
        "accounts_total": accounts_total,
        "accounts_enabled": accounts_enabled,
        "captchaly_keys_count": captchaly_keys_count,
        "captchaly_total_usd": round(captchaly_total_usd, 4),
        "settings_files_count": settings_files_count,
        "files": [arc for arc, _ in files],
    }

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, mode="w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(MANIFEST_NAME, json.dumps(manifest, indent=2) + "\n")
        for arcname, raw in files:
            zf.writestr(arcname, raw)

    return BackupBundle(
        zip_bytes=buf.getvalue(),
        filename=filename,
        fingerprint=fingerprint,
        accounts_total=accounts_total,
        accounts_enabled=accounts_enabled,
        captchaly_keys_count=captchaly_keys_count,
        captchaly_total_usd=captchaly_total_usd,
        settings_files_count=settings_files_count,
        file_count=len(files),
    )


def _is_allowed_restore_member(arcname: str) -> Optional[Path]:
    """
    Validate archive member path against strict whitelist to block Zip-Slip.
    Returns relative Path if allowed, else None.
    """
    normalized = arcname.replace("\\", "/").lstrip("/")
    if not normalized or normalized == MANIFEST_NAME:
        return None
    if ".." in normalized.split("/"):
        return None

    if normalized == ".nexcord_captchaly_pool.json":
        return Path(".nexcord_captchaly_pool.json")

    parts = normalized.split("/")
    if len(parts) == 2 and parts[0] in ("config", "data"):
        if SAFE_JSON_NAME_RE.match(parts[1]) and not parts[1].startswith("."):
            return Path(parts[0]) / parts[1]

    return None


def restore_backup_zip(base_dir: Path, zip_bytes: bytes) -> RestoreReport:
    """
    Validate and atomically restore a Nexcord Backup ZIP into `base_dir`, then
    ensure Captchaly solver flags & active key are synced across all settings files.
    """
    if not zip_bytes or len(zip_bytes) > MAX_BACKUP_ZIP_BYTES:
        raise ValueError("Backup file is empty or exceeds the 25 MB safety limit.")

    stream = io.BytesIO(zip_bytes)
    if not zipfile.is_zipfile(stream):
        raise ValueError("Uploaded file is not a valid `.zip` backup archive.")
    stream.seek(0)

    staged_writes: List[Tuple[Path, bytes]] = []
    total_uncompressed = 0

    with zipfile.ZipFile(stream, mode="r") as zf:
        for info in zf.infolist():
            if info.is_dir():
                continue
            rel_path = _is_allowed_restore_member(info.filename)
            if rel_path is None:
                continue
            if info.file_size > MAX_SINGLE_FILE_BYTES:
                raise ValueError(f"File `{info.filename}` inside archive is too large.")
            total_uncompressed += info.file_size
            if total_uncompressed > MAX_BACKUP_ZIP_BYTES:
                raise ValueError("Uncompressed archive exceeds safety limit.")

            raw = zf.read(info.filename)
            try:
                parsed = json.loads(raw.decode("utf-8"))
            except Exception as exc:
                raise ValueError(f"Corrupt JSON in `{info.filename}`: {exc}") from exc

            if not isinstance(parsed, (dict, list)):
                raise ValueError(f"Unexpected JSON root in `{info.filename}`.")

            staged_writes.append((rel_path, raw))

    if not staged_writes:
        raise ValueError(
            "No valid Nexcord backup files (`accounts.json`, `settings*.json`, or API pool) found in this ZIP."
        )

    base_dir = Path(base_dir)
    base_dir.mkdir(parents=True, exist_ok=True)
    (base_dir / "config").mkdir(parents=True, exist_ok=True)

    for rel_path, raw in staged_writes:
        _atomic_write_bytes(base_dir / rel_path, raw, mode=0o600)

    # Ensure active Captchaly key + solver enabled flags are synced across settings*.json
    active_key = ""
    pool_path = base_dir / ".nexcord_captchaly_pool.json"
    captchaly_keys = 0
    if pool_path.is_file():
        try:
            pdoc = json.loads(pool_path.read_text(encoding="utf-8"))
            if isinstance(pdoc, dict):
                keys_list = pdoc.get("keys", [])
                captchaly_keys = len(keys_list) if isinstance(keys_list, list) else 0
                active_key = str(pdoc.get("active_key") or "").strip()
                if not active_key and captchaly_keys > 0 and isinstance(keys_list[0], dict):
                    active_key = str(keys_list[0].get("key") or "").strip()
        except Exception:
            pass

    settings_files = 0
    cfg_dir = base_dir / "config"
    for sf in [cfg_dir / "settings.json", *sorted(cfg_dir.glob("settings_*.json"))]:
        if not sf.is_file():
            continue
        settings_files += 1
        try:
            sdoc: Dict[str, Any] = json.loads(sf.read_text(encoding="utf-8"))
            if isinstance(sdoc, dict):
                sec = sdoc.setdefault("security", {})
                if isinstance(sec, dict):
                    sec["enabled"] = True
                    for k, v in list(sec.items()):
                        if isinstance(v, dict) and (
                            "captcha" in k.lower() or "solver" in k.lower()
                        ):
                            v["enabled"] = True
                            if "service" in v and not str(v["service"]).strip():
                                v["service"] = "Captchaly"
                            if active_key:
                                for sk in list(v.keys()):
                                    if "captchaly" in sk.lower():
                                        v[sk] = active_key
                        elif "captchaly" in k.lower() and active_key:
                            sec[k] = active_key
                _atomic_write_bytes(
                    sf,
                    (json.dumps(sdoc, indent=4, ensure_ascii=False) + "\n").encode("utf-8"),
                    mode=0o600,
                )
        except Exception as exc:
            logger.warning("Post-restore settings sync warning on %s: %s", sf, exc)

    accounts_total = 0
    accounts_enabled = 0
    acc_file = cfg_dir / "accounts.json"
    if acc_file.is_file():
        try:
            adoc = json.loads(acc_file.read_text(encoding="utf-8"))
            accs = adoc.get("accounts", []) if isinstance(adoc, dict) else []
            accounts_total = len(accs)
            accounts_enabled = sum(
                1 for a in accs if isinstance(a, dict) and a.get("enabled", True)
            )
        except Exception:
            pass

    return RestoreReport(
        restored_files=len(staged_writes),
        accounts_total=accounts_total,
        accounts_enabled=accounts_enabled,
        captchaly_keys=captchaly_keys,
        settings_files=settings_files,
    )
