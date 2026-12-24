"""Captcha provider management (panel side).

Do do cheezein sambhalta hai — bilkul additive:

1. **YesCaptcha key vault** — ``<engine>/.nexcord_yescaptcha_pool.json``
   (Captchaly ka pool pehle se ``.nexcord_captchaly_pool.json`` me hai; usse
   chhua nahi jata).
2. **Provider settings** — ``config/settings.json`` ke andar
   ``security.captcha_solver`` me sirf teen naye field likhe jate hain:
   ``provider_order``, ``min_credits`` aur ``yescaptcha_api_keys``.
   Baaki saara settings file jaisa hai waisa hi rehta hai.

Engine inhi fields ko padhta hai (``modules/captcha_gate.py``), isliye panel
badalne par engine restart ki zaroorat nahi — web_solver settings ka mtime
dekhkar khud reload kar leta hai.
"""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

PROVIDERS = ("captchaly", "yescaptcha")
DEFAULT_ORDER = ["captchaly", "yescaptcha"]
DEFAULT_MIN_CREDITS = 2
SOLVE_COST = {"captchaly": 0.10, "yescaptcha": 30.0}
YESCOPTCHA_POOL_FILENAME = ".nexcord_yescaptcha_pool.json"
YESCOPTCHA_BALANCE_URL = "https://api.yescaptcha.com/getBalance"
PAUSE_FILE = ("data", "captcha_pause.json")


# --------------------------------------------------------------------- paths
def engine_dir(base_dir: Any) -> Path:
    return Path(base_dir)


def settings_path(base_dir: Any) -> Path:
    return engine_dir(base_dir) / "config" / "settings.json"


def yescaptcha_pool_path(base_dir: Any) -> Path:
    return engine_dir(base_dir) / YESCOPTCHA_POOL_FILENAME


def pause_path(base_dir: Any) -> Path:
    return engine_dir(base_dir).joinpath(*PAUSE_FILE)


def _read_json(path: Path) -> Dict[str, Any]:
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {}
    return doc if isinstance(doc, dict) else {}


def _atomic_write(path: Path, doc: Dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(doc, indent=4), encoding="utf-8")
    tmp.replace(path)


# ------------------------------------------------------------------ settings
def solver_settings(base_dir: Any) -> Dict[str, Any]:
    cfg = _read_json(settings_path(base_dir))
    security = cfg.get("security")
    if not isinstance(security, dict):
        return {}
    solver = security.get("captcha_solver")
    return solver if isinstance(solver, dict) else {}


def settings_files(base_dir: Any) -> List[Path]:
    """``config/settings.json`` + har ``config/settings_<uid>.json``."""
    folder = engine_dir(base_dir) / "config"
    files: List[Path] = []
    main = folder / "settings.json"
    if main.is_file():
        files.append(main)
    try:
        for path in sorted(folder.glob("settings_*.json")):
            if path.is_file():
                files.append(path)
    except Exception:
        pass
    return files


def update_solver_settings(base_dir: Any, patch: Dict[str, Any]) -> bool:
    """Sirf diye gaye fields update karta hai; baaki file as-is rehti hai.

    File na ho to bana deta hai — pehle yahan chupchap ``False`` return hota
    tha aur panel "key added" dikha kar kuch save nahi karta tha.
    """
    path = settings_path(base_dir)
    cfg = _read_json(path)
    if not cfg:
        cfg = {}
    security = cfg.setdefault("security", {})
    if not isinstance(security, dict):
        security = {}
        cfg["security"] = security
    solver = security.setdefault("captcha_solver", {})
    if not isinstance(solver, dict):
        solver = {}
        security["captcha_solver"] = solver
    changed = False
    for key, value in patch.items():
        if solver.get(key) != value:
            solver[key] = value
            changed = True
    if changed or not path.is_file():
        _atomic_write(path, cfg)  # file na ho to bana do (silent fail band)
    return changed


def provider_order(base_dir: Any) -> List[str]:
    raw = solver_settings(base_dir).get("provider_order")
    return normalize_order(raw)


def normalize_order(raw: Any) -> List[str]:
    if isinstance(raw, str):
        items: Sequence[str] = raw.replace(";", ",").replace(" ", ",").split(",")
    elif isinstance(raw, (list, tuple)):
        items = [str(item) for item in raw]
    else:
        items = []
    order: List[str] = []
    for item in items:
        name = str(item or "").strip().lower()
        if name in PROVIDERS and name not in order:
            order.append(name)
    for name in DEFAULT_ORDER:
        if name not in order:
            order.append(name)
    return order


def set_provider_order(base_dir: Any, order: Sequence[str]) -> List[str]:
    clean = normalize_order(list(order))
    update_solver_settings(base_dir, {"provider_order": clean})
    return clean


def flip_order(base_dir: Any) -> List[str]:
    current = provider_order(base_dir)
    return set_provider_order(base_dir, list(reversed(current)))


def min_credits(base_dir: Any) -> int:
    raw = solver_settings(base_dir).get("min_credits")
    try:
        return max(0, int(raw))
    except (TypeError, ValueError):
        return DEFAULT_MIN_CREDITS


def set_min_credits(base_dir: Any, value: int) -> int:
    clean = max(0, min(10, int(value)))
    update_solver_settings(base_dir, {"min_credits": clean})
    return clean


def cycle_min_credits(base_dir: Any, options: Sequence[int] = (1, 2, 3)) -> int:
    current = min_credits(base_dir)
    options = list(options) or [DEFAULT_MIN_CREDITS]
    nxt = options[(options.index(current) + 1) % len(options)] if current in options else options[0]
    return set_min_credits(base_dir, nxt)


# ------------------------------------------------------------------ yescaptcha
def load_yescaptcha_entries(base_dir: Any) -> List[Dict[str, Any]]:
    doc = _read_json(yescaptcha_pool_path(base_dir))
    raw = doc.get("keys") if isinstance(doc.get("keys"), list) else doc.get("pool")
    entries: List[Dict[str, Any]] = []
    for item in raw or []:
        if isinstance(item, str):
            key, balance, status = item.strip(), None, "ready"
        elif isinstance(item, dict):
            key = str(item.get("key") or "").strip()
            balance = item.get("balance")
            status = str(item.get("status") or "ready")
            try:
                balance = None if balance is None else float(balance)
            except (TypeError, ValueError):
                balance = None
        else:
            continue
        if not key:
            continue
        entries.append(
            {
                "key": key,
                "balance": balance,
                "status": status,
                "last_checked": float((item.get("last_checked") if isinstance(item, dict) else 0) or 0),
            }
        )
    return entries


def yescaptcha_keys(base_dir: Any) -> List[str]:
    return [entry["key"] for entry in load_yescaptcha_entries(base_dir)]


def save_yescaptcha_entries(base_dir: Any, entries: Sequence[Dict[str, Any]]) -> None:
    doc = {
        "provider": "yescaptcha",
        "updated_at": time.time(),
        "keys": [
            {
                "key": entry["key"],
                "balance": entry.get("balance"),
                "status": entry.get("status", "ready"),
                "last_checked": entry.get("last_checked", 0),
            }
            for entry in entries
        ],
    }
    _atomic_write(yescaptcha_pool_path(base_dir), doc)
    _sync_yescaptcha_settings(base_dir, entries)


def solver_patch_for_entries(entries: Sequence[Dict[str, Any]]) -> Dict[str, Any]:
    """Vault entries → settings patch (ready keys pehle)."""
    ready = [e["key"] for e in entries if str(e.get("status") or "ready") != "exhausted"]
    keys = ready or [e["key"] for e in entries]
    return {
        "yescaptcha_api_keys": keys,
        "yescaptcha_api_key": keys[0] if keys else "",
    }


def _sync_yescaptcha_settings(base_dir: Any, entries: Sequence[Dict[str, Any]]) -> List[str]:
    """``yescaptcha_*`` ko **har** settings file me likho (engine inhi ko padhta hai).

    Engine pehle ``settings_<uid>.json`` load karta hai aur usse global settings
    par **deep-merge** karta hai. Pehle hum sirf global file likhte the, isliye
    per-account file me pada khaali ``yescaptcha_api_key: ""`` nayi key ko
    hamesha ke liye mask kar deta tha (panel "added" dikhata rehta tha).
    """
    patch = solver_patch_for_entries(entries)
    if patch.get("yescaptcha_api_key"):
        order = provider_order(base_dir)
        if "yescaptcha" not in order:
            set_provider_order(base_dir, ["yescaptcha"] + order)
    touched: List[str] = []
    for path in settings_files(base_dir) or [settings_path(base_dir)]:
        if update_solver_settings_for(path, dict(patch)):
            touched.append(path.name)
    return touched


def update_solver_settings_for(path: Path, patch: Dict[str, Any]) -> bool:
    """``update_solver_settings`` ka per-file version (create-if-missing)."""
    doc = _read_json(path)
    security = doc.setdefault("security", {})
    if not isinstance(security, dict):
        security = {}
        doc["security"] = security
    solver = security.setdefault("captcha_solver", {})
    if not isinstance(solver, dict):
        solver = {}
        security["captcha_solver"] = solver
    changed = False
    for key, value in patch.items():
        if solver.get(key) != value:
            solver[key] = value
            changed = True
    if changed or not path.is_file():
        _atomic_write(path, doc)
    return changed or not path.is_file()


def sync_yescaptcha_to_settings(base_dir: Any) -> List[str]:
    """Vault → settings files sync (panel card ke liye file names return)."""
    return sync_yescaptcha_report(base_dir).get("updated") or []


def engine_yescaptcha_state(base_dir: Any) -> Dict[str, Any]:
    """Engine ka key-state (``config/yescaptcha_key_state.json``)."""
    return _read_json(engine_dir(base_dir) / "config" / "yescaptcha_key_state.json")


def sync_yescaptcha_state_from_engine(base_dir: Any) -> List[str]:
    """Engine ne jo keys exhausted mark ki hain, vault me bhi mark karo.

    Warna panel card "1 key · 2820 cr" dikhata rehta hai jabki engine us key
    ko already dead maan chuka hota hai (aur agli key use kar raha hota hai).
    """
    state = engine_yescaptcha_state(base_dir)
    exhausted = {str(k) for k in (state.get("exhausted") or []) if str(k or "").strip()}
    active = str(state.get("active") or "").strip()
    if not exhausted and not active:
        return []
    try:
        entries = load_yescaptcha_entries(base_dir)
    except Exception:
        return []
    changed: List[str] = []
    for entry in entries:
        key = entry.get("key") or ""
        if key in exhausted and entry.get("status") != "exhausted":
            entry["status"] = "exhausted"
            entry["last_checked"] = time.time()
            changed.append(mask(key))
        elif key == active and entry.get("status") == "exhausted":
            entry["status"] = "ready"
            entry["last_checked"] = time.time()
            changed.append(mask(key))
    if changed:
        save_yescaptcha_entries(base_dir, entries)
    return changed


def sync_yescaptcha_report(base_dir: Any) -> Dict[str, Any]:
    """Vault → settings sync, **asli wajah ke saath**.

    Pehle ``_sync_yescaptcha_settings`` exceptions chupchap nigal jata tha aur
    panel bas "⚠️ settings file update nahi hui" dikha deta tha — engine dir
    galat hone par bhi koi clue nahi milta tha. Ye report dir, files, updated
    aur har file ka error return karti hai, taaki panel sach bata sake.
    """
    base = Path(base_dir)
    config_dir = base / "config"
    report: Dict[str, Any] = {
        "dir": str(base),
        "config_dir": str(config_dir),
        "config_dir_exists": config_dir.is_dir(),
        "keys": 0,
        "settings_files": [],
        "updated": [],
        "verified": [],
        "errors": [],
        "service": "",
        "order": [],
    }
    try:
        entries = load_yescaptcha_entries(base)
    except Exception as exc:  # vault padha hi nahi ja saka
        report["errors"].append(f"vault read: {exc}")
        return report
    report["keys"] = len(entries)
    if not entries:
        report["errors"].append("vault me koi YesCaptcha key nahi mili")
        return report

    try:
        try:
            sync_yescaptcha_state_from_engine(base)
            entries = load_yescaptcha_entries(base)
        except Exception:
            pass
        patch = solver_patch_for_entries(entries)
        active = str(engine_yescaptcha_state(base).get("active") or "").strip()
        keys = list(patch.get("yescaptcha_api_keys") or [])
        if active and active in keys:
            keys = [active] + [k for k in keys if k != active]
        if keys:
            patch["yescaptcha_api_keys"] = keys
            patch["yescaptcha_api_key"] = keys[0]
        targets = settings_files(base) or [settings_path(base)]
        report["settings_files"] = [p.name for p in targets]
        for path in targets:
            try:
                changed = update_solver_settings_for(path, dict(patch))
            except Exception as exc:
                report["errors"].append(f"{path.name}: {exc}")
                continue
            if changed:
                report["updated"].append(path.name)
                continue
            # Naya kuch nahi likha, par file pehle se sahi hai? Wo failure nahi hai.
            try:
                solver = (_read_json(path).get("security") or {}).get("captcha_solver") or {}
                if all(solver.get(k) == v for k, v in patch.items()):
                    report["verified"].append(path.name)
                else:
                    report["errors"].append(f"{path.name}: patch apply nahi hua")
            except Exception as exc:
                report["errors"].append(f"{path.name}: verify {exc}")
        if patch.get("yescaptcha_api_key"):
            order = provider_order(base)
            if "yescaptcha" not in order:
                order = set_provider_order(base, ["yescaptcha"] + order)
            report["order"] = order
        report["service"] = str(solver_settings(base).get("service") or "")
    except Exception as exc:
        report["errors"].append(f"sync: {exc}")
    return report


def set_solver_service(
    base_dir: Any, name: str, *, include_accounts: bool = True
) -> List[str]:
    """Engine ka active solver ``service`` set karo (har settings file me).

    Panel jab naya provider key add karta hai aur purana provider khaali hai to
    engine ko usi waqt switch karna padta hai — warna engine purane khaali
    provider par hi captcha fail karta rehta hai.
    """
    clean = str(name or "").strip().lower()
    if clean not in PROVIDERS:
        return []
    base = Path(base_dir)
    targets = settings_files(base) or [settings_path(base)]
    if not include_accounts:
        targets = [settings_path(base)]
    touched: List[str] = []
    for path in targets:
        try:
            if update_solver_settings_for(path, {"service": clean, "enabled": True}):
                touched.append(path.name)
        except Exception:
            continue
    return touched


def add_yescaptcha_keys(
    base_dir: Any,
    keys: Sequence[str],
    balances: Optional[Sequence[Optional[float]]] = None,
) -> List[Dict[str, Any]]:
    """Naye keys add karo (duplicate skip), balances optional."""
    existing = load_yescaptcha_entries(base_dir)
    seen = {entry["key"] for entry in existing}
    given = [str(raw or "").strip() for raw in keys]
    for raw, key in zip(keys, given):
        if not key or key in seen:
            continue
        balance = None
        if balances is not None:
            # Balance ko *is key* se match karo (duplicate skip par index shift
            # na ho) — warna galat key ka balance/status lag jata tha.
            try:
                index = given.index(key)
            except ValueError:
                index = -1
            if 0 <= index < len(balances):
                balance = balances[index]
        existing.append(
            {
                "key": key,
                "balance": balance,
                "status": "ready" if (balance is None or float(balance) > 0) else "exhausted",
                "last_checked": time.time(),
            }
        )
        seen.add(key)
    save_yescaptcha_entries(base_dir, existing)
    return existing


def update_yescaptcha_balances(base_dir: Any, balances: Dict[str, Optional[float]]) -> List[Dict[str, Any]]:
    entries = load_yescaptcha_entries(base_dir)
    for entry in entries:
        if entry["key"] in balances:
            entry["balance"] = balances[entry["key"]]
            entry["last_checked"] = time.time()
            if entry["balance"] is None:
                # Network/unknown — status ko waisa hi rehne do
                continue
            entry["status"] = "exhausted" if float(entry["balance"]) <= 0 else "ready"
    save_yescaptcha_entries(base_dir, entries)
    return entries


async def check_yescaptcha_balance(api_key: str, timeout_sec: float = 10.0) -> Optional[float]:
    """YesCaptcha ``getBalance`` — error par ``None`` (unknown), crash nahi."""
    key = str(api_key or "").strip()
    if not key:
        return None
    try:
        import aiohttp

        timeout = aiohttp.ClientTimeout(total=timeout_sec)
        async with aiohttp.ClientSession(timeout=timeout) as session:
            async with session.post(
                YESCOPTCHA_BALANCE_URL, json={"clientKey": key}
            ) as resp:
                if resp.status != 200:
                    return None
                doc = await resp.json(content_type=None)
    except Exception:
        return None
    if not isinstance(doc, dict) or doc.get("errorId") not in (0, "0"):
        return None
    for field in ("balance", "credit", "credits"):
        if field in doc:
            try:
                return float(doc[field])
            except (TypeError, ValueError):
                return None
    return None


async def refresh_yescaptcha_balances(base_dir: Any) -> List[Dict[str, Any]]:
    entries = load_yescaptcha_entries(base_dir)
    if not entries:
        return entries
    import asyncio

    results = await asyncio.gather(
        *(check_yescaptcha_balance(entry["key"]) for entry in entries),
        return_exceptions=True,
    )
    balances: Dict[str, Optional[float]] = {}
    for entry, result in zip(entries, results):
        balances[entry["key"]] = None if isinstance(result, BaseException) else result
    return update_yescaptcha_balances(base_dir, balances)


# ------------------------------------------------------------------- helpers
def solve_cost(provider: str) -> float:
    return SOLVE_COST.get(str(provider or "").strip().lower(), 0.0)


def credit_floor(provider: str, minimum: int = DEFAULT_MIN_CREDITS) -> float:
    return round(solve_cost(provider) * max(0, int(minimum)), 6)


def solves_left(balance: Optional[float], provider: str) -> Optional[int]:
    cost = solve_cost(provider)
    if balance is None or cost <= 0:
        return None
    try:
        return max(0, int(float(balance) / cost))
    except (TypeError, ValueError):
        return None


def provider_state(balance: Optional[float], provider: str, minimum: int = DEFAULT_MIN_CREDITS) -> str:
    if balance is None:
        return "unknown"
    try:
        value = float(balance)
    except (TypeError, ValueError):
        return "unknown"
    if value <= 0:
        return "empty"
    if value <= credit_floor(provider, minimum):
        return "low"
    return "ok"


def format_amount(value: Optional[float], provider: str) -> str:
    if value is None:
        return "—"
    if provider == "captchaly":
        return f"${float(value):.2f}"
    try:
        return f"{int(float(value)):,} cr"
    except (TypeError, ValueError):
        return "—"


def read_pause_state(base_dir: Any) -> Dict[str, Any]:
    """Engine ne auto-pause kiya to uska record (``data/captcha_pause.json``)."""
    return _read_json(pause_path(base_dir))


DISPLAY_NAMES = {"captchaly": "Captchaly", "yescaptcha": "YesCaptcha"}


def display_name(provider: str) -> str:
    name = str(provider or "").strip().lower()
    return DISPLAY_NAMES.get(name, name.capitalize())


def mask(key: str) -> str:
    text = str(key or "")
    if not text:
        return ""
    if len(text) <= 6:
        return text
    return f"{text[:6]}…{text[-4:]}"
