# This file is part of blue-toolkit.
# Remote Cowoncy Ops — panel (!stock / !give) ke liye file-based remote control.
#
# Panel ek JSON request likhta hai (<base>/data/remote/<id>.req.json), ye cog
# use utha kar account(s) se OwO commands chalata hai aur <id>.res.json likhta
# deta hai. Koi HTTP port, koi auth, koi cross-process asyncio nahi — isliye
# bot restart hone par bhi queue safe rehti hai.

"""Remote Cowoncy Ops cog (see modules/cowoncy_ops.py for the pure helpers)."""

from __future__ import annotations

import asyncio
import collections
import json
import os
import time
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional

import core.state as state
from discord.ext import commands

try:
    from modules.cowoncy_ops import (
        bulk_command,
        normalize_bulk_kind,
        component_dump,
        describe_components,
        find_confirm_button,
        find_confirm_button_v2,
        format_amount,
        is_give_prompt,
        parse_bulk_reply,
        message_text,
        parse_zoo,
        zoo_pages,
        parse_cash,
        parse_give,
        v2_prompt_text,
    )
except Exception:  # pragma: no cover - path safety
    def format_amount(value: Any) -> str:  # type: ignore
        return str(value)

    def find_confirm_button_v2(components):  # type: ignore
        return {}

    def v2_prompt_text(components):  # type: ignore
        return ""

    def describe_components(components, limit=14):  # type: ignore
        return ""

    def parse_cash(text: str):  # type: ignore
        return None

    def parse_bulk_reply(text: str, kind: str):  # type: ignore
        return {"count": None, "cowoncy": None, "empty": False, "matched": False}

    def parse_zoo(text: str, emoji_names=None):  # type: ignore
        return {}

    def message_text(content, embeds=None):  # type: ignore
        return str(content or "")

    def zoo_pages(text: str):  # type: ignore
        return {}

    def bulk_command(kind: str):  # type: ignore
        return None

    def normalize_bulk_kind(kind: str):  # type: ignore
        return None

    def parse_give(text: str):  # type: ignore
        return {"state": "unknown", "amount": None}

    def is_give_prompt(text: str):  # type: ignore
        return False

    def find_confirm_button(components):  # type: ignore
        return {}

    def component_dump(components, limit=20):  # type: ignore
        return []

REMOTE_DIRNAME = os.path.join("data", "remote")
POLL_SEC = 1.5
CASH_WAIT_SEC = 4.0          # pehle reply ka minimum wait
CASH_MAX_WAIT = 25.0         # sab accounts fresh hone tak max wait
GIVE_WAIT_SEC = 8.0          # owo give ke beech gap (rate-limit friendly)
CONFIRM_WAIT_SEC = 18.0      # "confirm this transaction" prompt ka wait
CONFIRM_SETTLE_SEC = 3.0     # Confirm click ke baad reply ka wait
CONFIRM_RETRY_SEC = 1.5      # fail click ke baad ek retry
CONFIRM_POLL_SEC = 1.5       # HTTP se prompt dhoondhne ka interval (gateway miss ho to bhi)
CONFIRM_ATTEMPTS = 3         # click ke total attempts (har baar fresh prompt)
GIVE_DEBUG_WINDOW = 120.0    # give ke aas-paas OwO payloads dump karo (debug)
GIVE_REPLY_WAIT = 15.0       # give ke baad OwO ke success reply ka max wait
GIVE_POLL_SEC = 0.6          # reply poll interval
CASH_REFRESH_WAIT = 8.0      # give ke baad "owo cash" reply ka max wait
BULK_WAIT_SEC = 25.0         # ek account ke OwO reply ka max wait ("crate all" slow hota hai)
BULK_GAP_SEC = 6.0           # accounts ke beech gap (rate-limit safe)
BULK_MIN_GAP = 3.0
BULK_MAX_GAP = 30.0
BULK_REPLY_POLL_SEC = 0.8
ZOO_WAIT_SEC = 30.0          # `owo zoo` reply (bada zoo = bada message)
ZOO_ENGINE = "zoo-1"
# Bulk/zoo chal raha ho to us account ke SAARE OwO replies inbox me jayein —
# warna "opens 12 weapon crates" jaisa reply keyword filter me drop ho jata tha.
_CAPTURE: Dict[str, float] = {}
_EMOJI_NAMES: Dict[str, str] = {}
_EMOJI_NAMES_LOADED = False
INBOX_KEYWORDS = (
    "cowoncy", "gave", "give",
    "open", "opens", "opened", "sold", "sell",
    "lootbox", "lootboxes", "crate", "crates", "weapon",
    "zoo", "and finds",
)


def capture_open(uid: str, seconds: float) -> None:
    """Is account ke replies ko ``seconds`` tak बिना filter ke inbox me lo."""
    try:
        _CAPTURE[str(uid)] = time.time() + max(5.0, float(seconds))
    except (TypeError, ValueError):
        pass


def capture_close(uid: str) -> None:
    _CAPTURE.pop(str(uid), None)


def capture_active(uid: str, now: Optional[float] = None) -> bool:
    now = time.time() if now is None else now
    until = _CAPTURE.get(str(uid))
    if until is None:
        return False
    if until < now:
        _CAPTURE.pop(str(uid), None)
        return False
    return True


def inbox_keep(uid: str, low: str) -> bool:
    """Reply inbox me daalna chahiye? (capture window ya keyword)."""
    if capture_active(uid):
        return True
    return any(word in low for word in INBOX_KEYWORDS)
# Panel/log par dikhne wala marker — bulk (`!sell all` / `!lb all` / `!wc all`).
BULK_ENGINE = "bulk-1"
GIVE_TERMINAL_STATES = ("ok", "insufficient", "refused", "no_user", "owo_error", "limit")
# OwO ka "there was an error sending cowoncy! Please try again later" — OwO
# khud retry karne bolta hai, isliye ek safe retry (balance na kate hone par).
GIVE_OWO_RETRIES = 1
GIVE_RETRY_DELAY_SEC = 20.0
# Daily give-limit milne par kitni baar chhota amount try karna hai
GIVE_LIMIT_RETRIES = 1
MAX_STEPS = 30
DEFAULT_OWO_ID = "408785106942164992"
# Panel/log par dikhne wala marker — update apply hua ya nahi, isi se pata chalta hai.
CONFIRM_ENGINE = "v2-poll-4"
# Reply/report accuracy ka marker (give card me "via reply / via balance" dikhta hai).
REPORT_ENGINE = "reply-poll-3"
# Join context marker — panel ab engine ke asli give-channel ka guild use karta hai.
JOIN_ENGINE = "info-1"
# One-shot give: `!give` jis channel me chali, wahin se transfer hota hai.
GIVE_ENGINE = "cmd-channel-1"

try:
    from component_v2_neura import parse_v2_message
except Exception:  # pragma: no cover - path safety
    def parse_v2_message(msg_data):  # type: ignore
        return []

# Ek hi poller chahiye — har account ka client isi cog ko load karta hai.
_POLLER_STARTED = False

# OwO replies (per account) — listener bharta hai, poller padhta hai.
# Same process, isliye module-level queue enough hai.
_INBOX: "collections.deque" = collections.deque(maxlen=400)

# OwO ka give-confirm prompt (message + button), per account.
_PROMPTS: "collections.deque" = collections.deque(maxlen=120)

# Ek hi prompt do jagah se aa sakta hai (on_message + raw gateway) — dedupe.
_SEEN_PROMPTS: Dict[str, float] = {}
PROMPT_TTL_SEC = 300.0

# Give chal raha hai? Us window me OwO ke saare button payloads debug file me
# jayenge — agli baar guess nahi, exact custom_id pata chalega.
_GIVE_WINDOW: Dict[str, Any] = {"until": 0.0, "uid": "", "channel_id": ""}


def give_window_active(now: Optional[float] = None) -> bool:
    return (now or time.time()) < float(_GIVE_WINDOW.get("until") or 0.0)


def _prompt_for(uid: str, since: float):
    """``since`` ke baad is account ke liye aaya give-confirm prompt."""
    for item in reversed(list(_PROMPTS)):
        if item["uid"] == str(uid) and item["at"] >= since:
            return item
    return None


def _record_prompt(
    uid: str,
    *,
    source: str,
    custom_id: str,
    button: Any = None,
    message: Any = None,
    message_id: Any = None,
    channel_id: Any = None,
    guild_id: Any = None,
    author_id: Any = None,
    flags: int = 0,
    text: str = "",
    replace: bool = False,
):
    """Ek give-confirm prompt ``_PROMPTS`` me daalo (same message dubara nahi).

    ``replace`` = MESSAGE_UPDATE jaisa event: agar pehle wahi message bina
    button ke record hua tha, ab button mila to purani entry update ho jaati hai.
    """
    key = f"{uid}:{message_id}" if message_id else ""
    now = time.time()
    if key:
        existing = next(
            (
                item
                for item in reversed(list(_PROMPTS))
                if item.get("uid") == str(uid)
                and str(item.get("message_id") or "") == str(message_id)
            ),
            None,
        )
        if existing is not None:
            if not (replace and not existing.get("custom_id") and custom_id):
                return None
            existing.update(
                {
                    "at": now,
                    "source": source,
                    "custom_id": str(custom_id or ""),
                    "button": button,
                    "message": message or existing.get("message"),
                    "flags": int(flags or 0),
                    "text": str(text or existing.get("text") or "")[:300],
                }
            )
            return existing
        _SEEN_PROMPTS[key] = now
        # purane keys hatao (bounded memory)
        if len(_SEEN_PROMPTS) > 400:
            for stale in [k for k, ts in _SEEN_PROMPTS.items() if now - ts > PROMPT_TTL_SEC]:
                _SEEN_PROMPTS.pop(stale, None)
    item = {
        "uid": str(uid),
        "at": now,
        "source": source,
        "message": message,
        "custom_id": str(custom_id or ""),
        "button": button,
        "message_id": str(message_id) if message_id else "",
        "channel_id": str(channel_id) if channel_id else "",
        "guild_id": str(guild_id) if guild_id else "",
        "author_id": str(author_id) if author_id else "",
        "flags": int(flags or 0),
        "text": str(text or "")[:300],
    }
    _PROMPTS.append(item)
    return item



def _owo_texts(uid: str, since: float) -> List[str]:
    """``since`` ke baad is account ke liye aaye OwO replies."""
    return [
        item["text"]
        for item in list(_INBOX)
        if item["uid"] == str(uid) and item["at"] >= since
    ]


def remote_dir(base_dir: Any) -> Path:
    return Path(base_dir) / "data" / "remote"


def _write_json(path: Path, doc: Dict[str, Any]) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_text(json.dumps(doc, indent=2), encoding="utf-8")
        tmp.replace(path)
    except Exception:
        pass


def _read_json(path: Path) -> Optional[Dict[str, Any]]:
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return None
    return doc if isinstance(doc, dict) else None


def _clients() -> List[Any]:
    return [bot for bot in getattr(state, "bot_instances", []) if getattr(bot, "user", None)]


def _client_for(uid: str) -> Optional[Any]:
    for bot in _clients():
        try:
            if str(bot.user.id) == str(uid):
                return bot
        except Exception:
            continue
    return None


def _clamp(value: Any, low: float, high: float) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        number = low
    return max(low, min(high, number))


def _cash_of(uid: str) -> Optional[int]:
    try:
        entry = state.account_stats.get(str(uid)) or {}
        value = entry.get("current_cash")
        return int(value) if value is not None else None
    except Exception:
        return None


class CowoncyOps(commands.Cog):
    """Executes panel requests: ``cash`` (fresh balances) and ``give`` (transfer)."""

    def __init__(self, bot):
        self.bot = bot
        self.dir = remote_dir(getattr(bot, "base_dir", ".") or ".")
        # Sirf pehla instance poller chalaye (ek process mei N clients hote hain).
        global _POLLER_STARTED
        if not _POLLER_STARTED:
            _POLLER_STARTED = True
            self.task = asyncio.create_task(self._poll_loop())
        self._log(
            f"[REMOTE] cowoncy ops ready (confirm engine {CONFIRM_ENGINE}, "
            f"report {REPORT_ENGINE}, join {JOIN_ENGINE}, give {GIVE_ENGINE}, "
            f"bulk {BULK_ENGINE}, zoo {ZOO_ENGINE})"
        )

    # ------------------------------------------------------------- poll loop
    async def _poll_loop(self) -> None:
        await asyncio.sleep(4.0)  # clients ready hone do
        while True:
            try:
                await self._drain_once()
            except Exception as exc:  # never die
                try:
                    self.bot.log("WARN", f"[REMOTE] poll error: {exc}")
                except Exception:
                    pass
            await asyncio.sleep(POLL_SEC)

    async def _drain_once(self) -> None:
        folder = self.dir
        if not folder.is_dir():
            return
        for path in sorted(folder.glob("*.req.json")):
            claimed = path.with_name(path.name.replace(".req.json", ".claimed"))
            try:
                path.replace(claimed)
            except Exception:
                continue  # kisi aur ne utha liya
            request = _read_json(claimed) or {}
            rid = str(request.get("id") or claimed.name.split(".")[0])
            try:
                result = await self._handle(request)
            except Exception as exc:
                result = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
            result.setdefault("ok", True)
            result["id"] = rid
            result["finished_at"] = time.time()
            _write_json(folder / f"{rid}.res.json", result)
            try:
                claimed.unlink(missing_ok=True)
            except Exception:
                pass

    async def _handle(self, request: Dict[str, Any]) -> Dict[str, Any]:
        action = str(request.get("action") or "").lower()
        if action == "cash":
            return await self._action_cash(request)
        if action == "give":
            return await self._action_give(request)
        if action == "info":
            return await self._action_info(request)
        if action == "bulk":
            return await self._action_bulk(request)
        if action == "zoo":
            return await self._action_zoo(request)
        return {"ok": False, "error": f"unknown action '{action}'"}

    # ------------------------------------------------------------------ zoo
    def _emoji_names(self) -> Dict[str, str]:
        """``utils/emojis.json`` → ``{":bee:": "bee", "<:bee:1>": "bee"}``."""
        global _EMOJI_NAMES_LOADED
        if _EMOJI_NAMES_LOADED:
            return _EMOJI_NAMES
        _EMOJI_NAMES_LOADED = True
        base = str(getattr(self.bot, "base_dir", "") or ".")
        candidates = [
            os.path.join("utils", "emojis.json"),
            os.path.join(base, "utils", "emojis.json"),
        ]
        for path in candidates:
            try:
                with open(path, "r", encoding="utf-8") as handle:
                    doc = json.load(handle)
            except Exception:
                continue
            if isinstance(doc, dict):
                for key, meta in doc.items():
                    name = (meta or {}).get("name") if isinstance(meta, dict) else None
                    if not name:
                        continue
                    _EMOJI_NAMES[str(key)] = str(name).lower()
                    _EMOJI_NAMES[f":{str(name).lower()}:"] = str(name).lower()
            break
        return _EMOJI_NAMES

    async def _zoo_once(
        self, bot: Any, uid: str, channel: Any, arg: str, wait: float
    ) -> "tuple[Dict[str, int], str]":
        """Ek ``owo zoo [page]`` → (animals, raw text)."""
        command = "owo zoo" if not arg else f"owo zoo {arg}"
        since = time.time()
        capture_open(uid, wait + 10.0)
        try:
            await bot.send_message(command, target_channel_id=channel)
        except Exception as exc:
            capture_close(uid)
            self._log(f"[REMOTE] zoo send fail ({uid}): {exc}")
            return {}, ""
        animals: Dict[str, int] = {}
        raw = ""
        names = self._emoji_names()
        deadline = time.time() + wait
        saw_zoo_text = False
        while time.time() < deadline:
            texts = _owo_texts(uid, since)
            for text in reversed(texts):
                found = parse_zoo(text, names)
                if found:
                    animals, raw = found, text
                    break
            if animals:
                break
            # Zoo ka reply aa gaya par animals nahi ("zoo khaali") — 30s na ruko.
            if any(
                ("zoo" in str(t).lower()) or ("don't have any animal" in str(t).lower())
                for t in texts
            ):
                if saw_zoo_text and time.time() > since + 4.0:
                    raw = texts[-1] if texts else ""
                    break
                saw_zoo_text = True
            await asyncio.sleep(BULK_REPLY_POLL_SEC)
        capture_close(uid)
        if not raw:
            texts = _owo_texts(uid, since)
            raw = texts[-1] if texts else ""
        return animals, raw

    async def _action_zoo(self, request: Dict[str, Any]) -> Dict[str, Any]:
        """Har account se ``owo zoo`` — animals + counts (sell preview ke liye)."""
        wanted = {str(uid) for uid in (request.get("uids") or [])}
        targets = [
            bot for bot in _clients()
            if not wanted or str(bot.user.id) in wanted
        ]
        if not targets:
            return {"ok": False, "error": "koi account ready nahi hai (engine me account add karo)"}

        gap = _clamp(request.get("gap_sec", 4.0), 2.0, 20.0)
        wait = _clamp(request.get("wait_sec", ZOO_WAIT_SEC), 8.0, 60.0)
        max_pages = int(_clamp(request.get("max_pages", 5), 1.0, 10.0))
        started = time.time()
        rows: List[Dict[str, Any]] = []

        for index, bot in enumerate(targets):
            uid = str(bot.user.id)
            name = str(getattr(bot, "username", "") or uid)
            channel = getattr(bot, "channel_id", None)
            if not channel:
                rows.append({"uid": uid, "name": name, "error": "channel set nahi hai"})
                continue

            animals, raw = await self._zoo_once(bot, uid, channel, "", wait)
            pages = zoo_pages(raw)
            if animals and pages and pages.get("total", 1) > 1:
                for page in range(2, min(int(pages["total"]), max_pages) + 1):
                    await asyncio.sleep(gap)
                    more, raw_page = await self._zoo_once(
                        bot, uid, channel, str(page), wait
                    )
                    if not more:
                        break
                    raw = f"{raw}\n{raw_page}".strip()
                    for key, value in more.items():
                        animals[key] = max(animals.get(key, 0), int(value))

            row: Dict[str, Any] = {"uid": uid, "name": name}
            if animals:
                row["animals"] = [
                    {"name": key, "count": int(value)}
                    for key, value in sorted(animals.items(), key=lambda kv: -kv[1])
                ]
                row["total"] = sum(animals.values())
                row["zoo"] = True
                if pages:
                    row["pages"] = pages
            else:
                row["error"] = "zoo reply nahi mila / parse nahi hua"
                row["raw"] = (raw or "")[:300]
                if pages:
                    row["pages"] = pages
            rows.append(row)
            self._log(f"[REMOTE] zoo · {name}: {row.get('total')} animals")

            if index < len(targets) - 1:
                await asyncio.sleep(gap)

        return {
            "ok": True,
            "accounts": rows,
            "took": round(time.time() - started, 1),
            "engine": ZOO_ENGINE,
        }

    # ----------------------------------------------------------------- bulk
    async def _action_bulk(self, request: Dict[str, Any]) -> Dict[str, Any]:
        """Har account par ek OwO command: ``owo sell all`` / ``lootbox all`` / ``crate all``.

        Panel ke ``!sell all`` / ``!lb all`` / ``!wc all`` yahi action use karte hain.
        Accounts sequentially chalte hain (gap ke saath) taaki OwO rate-limit na lage.
        """
        kind = str(request.get("what") or "").strip()
        canonical = normalize_bulk_kind(kind)
        command = bulk_command(kind) if canonical else None
        if not canonical or not command:
            return {"ok": False, "error": f"unknown bulk kind '{kind}'"}

        wanted = {str(uid) for uid in (request.get("uids") or [])}
        targets = [
            bot for bot in _clients()
            if not wanted or str(bot.user.id) in wanted
        ]
        if not targets:
            return {"ok": False, "error": "koi account ready nahi hai (engine me account add karo)"}

        gap = _clamp(request.get("gap_sec", BULK_GAP_SEC), BULK_MIN_GAP, BULK_MAX_GAP)
        wait = _clamp(request.get("wait_sec", BULK_WAIT_SEC), 5.0, 40.0)

        started = time.time()
        rows: List[Dict[str, Any]] = []
        for index, bot in enumerate(targets):
            uid = str(bot.user.id)
            name = str(getattr(bot, "username", "") or uid)
            channel = getattr(bot, "channel_id", None)
            if not channel:
                rows.append({"uid": uid, "name": name, "error": "channel set nahi hai"})
                continue

            since = time.time()
            capture_open(uid, wait + gap + 10.0)
            try:
                await bot.send_message(command, target_channel_id=channel)
            except Exception as exc:
                capture_close(uid)
                rows.append({"uid": uid, "name": name, "error": f"send fail: {exc}"})
                continue

            reply, matched = await self._wait_bulk_reply(uid, since, canonical, wait)
            capture_close(uid)
            row: Dict[str, Any] = {"uid": uid, "name": name, "cmd": command}
            if reply is None:
                row["error"] = "reply nahi aaya"
            else:
                row.update(parse_bulk_reply(reply, canonical))
                row["matched"] = bool(matched)
                row["reply"] = reply[:280]
                if not matched:
                    row["error"] = "reply samajh nahi aaya"
            rows.append(row)
            self._log(
                f"[REMOTE] bulk {canonical} · {name}: "
                f"{row.get('count')} / {row.get('error') or 'ok'}"
            )

            if index < len(targets) - 1:
                await asyncio.sleep(gap)

        return {
            "ok": True,
            "what": canonical,
            "cmd": command,
            "accounts": rows,
            "took": round(time.time() - started, 1),
            "engine": BULK_ENGINE,
        }

    async def _wait_bulk_reply(
        self, uid: str, since: float, kind: str, wait_sec: float
    ):
        """Is account ka pehla *samajh aane wala* reply; warna latest text.

        Returns ``(text, matched)`` — text ``None`` = koi reply hi nahi aaya.
        """
        deadline = time.time() + max(5.0, float(wait_sec))
        fallback: Optional[str] = None
        while time.time() < deadline:
            texts = _owo_texts(uid, since)
            for text in reversed(texts):
                if parse_bulk_reply(text, kind).get("matched"):
                    return text, True
            if texts and fallback is None:
                fallback = texts[-1]
            await asyncio.sleep(BULK_REPLY_POLL_SEC)
        return fallback, False

    # ----------------------------------------------------------------- info
    async def _action_info(self, request: Dict[str, Any]) -> Dict[str, Any]:
        """Har account ka **asli give channel + guild** — panel isi server me
        membership check aur invite karta hai (command wale server me nahi)."""
        wanted = {str(uid) for uid in (request.get("uids") or [])}
        rows = []
        for client in _clients():
            try:
                uid = str(client.user.id)
            except Exception:
                continue
            if wanted and uid not in wanted:
                continue
            channel = str(getattr(client, "channel_id", "") or "")
            guild = ""
            try:
                chan = client.get_channel(int(channel)) if channel else None
                guild = str(getattr(getattr(chan, "guild", None), "id", "") or "")
            except Exception:
                guild = ""
            rows.append(
                {
                    "uid": uid,
                    "name": str(getattr(client, "username", "") or uid),
                    "channel_id": channel,
                    "guild_id": guild,
                }
            )
        return {"ok": True, "accounts": rows}

    # ----------------------------------------------------------------- cash
    async def _action_cash(self, request: Dict[str, Any]) -> Dict[str, Any]:
        wanted = {str(uid) for uid in (request.get("uids") or [])}
        senders = [
            bot for bot in _clients()
            if not wanted or str(bot.user.id) in wanted
        ]
        started = time.time()
        sent_at: Dict[str, float] = {}
        for bot in senders:
            uid = str(bot.user.id)
            channel = getattr(bot, "channel_id", None)
            if not channel:
                continue
            sent_at[uid] = time.time()
            try:
                await bot.send_message("owo cash", target_channel_id=channel)
            except Exception as exc:
                self._log(f"[REMOTE] cash send failed ({bot.username}): {exc}")
            await asyncio.sleep(1.2)  # stagger — sab ek saath nahi

        # Replies aane do (fresh reply ya updated timestamp jiska bhi pehle aaye)
        await asyncio.sleep(CASH_WAIT_SEC)
        deadline = started + CASH_MAX_WAIT
        while time.time() < deadline and not self._all_fresh(sent_at):
            await asyncio.sleep(1.0)

        rows = []
        for bot in senders:
            uid = str(bot.user.id)
            cash, fresh = self._fresh_cash(uid, sent_at.get(uid, started))
            rows.append(
                {
                    "uid": uid,
                    "name": str(getattr(bot, "username", "") or uid),
                    "cash": cash,
                    "stale": not fresh,
                }
            )
        return {"ok": True, "accounts": rows, "took": round(time.time() - started, 1)}

    def _fresh_cash(self, uid: str, since: float):
        """Reply se parse karo, warna updated ``current_cash`` — dono na ho to stale."""
        for text in reversed(_owo_texts(uid, since)):
            value = parse_cash(text)
            if value is not None:
                return int(value), True
        entry = {}
        try:
            entry = state.account_stats.get(str(uid)) or {}
        except Exception:
            entry = {}
        try:
            updated = float(entry.get("last_cash_update") or 0)
        except (TypeError, ValueError):
            updated = 0.0
        if updated >= since:
            return _cash_of(uid), True
        return _cash_of(uid), False

    def _all_fresh(self, sent_at: Dict[str, float]) -> bool:
        if not sent_at:
            return True
        return all(self._fresh_cash(uid, since)[1] for uid, since in sent_at.items())

    # ----------------------------------------------------------------- give
    async def _action_give(self, request: Dict[str, Any]) -> Dict[str, Any]:
        target = str(request.get("target") or "").strip()
        if not target:
            return {"ok": False, "error": "target uid missing"}
        raw_steps = request.get("steps") or []
        if not isinstance(raw_steps, list) or not raw_steps:
            return {"ok": False, "error": "steps missing"}
        steps = []
        for step in raw_steps[:MAX_STEPS]:
            if not isinstance(step, dict):
                continue
            amount = int(step.get("amount") or 0)
            if amount <= 0:
                continue
            steps.append(
                {
                    "uid": str(step.get("uid") or ""),
                    "name": str(step.get("name") or step.get("uid") or "account"),
                    "amount": amount,
                    "planned": amount,
                }
            )
        if not steps:
            return {"ok": False, "error": "no valid steps"}

        # Panel ne jis server+channel me `!give` chali thi, WAHI use hoti hai —
        # account ka apna grind channel nahi.
        guild_id = str(request.get("guild_id") or "").strip()
        override_channel = str(request.get("channel_id") or "").strip()

        results = []
        for step in steps:
            client = _client_for(step["uid"])
            entry = dict(step)
            if client is None:
                entry.update({"state": "no_client", "detail": "account offline"})
                results.append(entry)
                continue
            channel = override_channel or getattr(client, "channel_id", None)
            entry["channel_id"] = str(channel or "")
            if guild_id:
                entry["guild_id"] = guild_id
            # Give se PEHLE fresh balance — warna `before` stale hota hai aur
            # delta galat nikalta hai (card par "moved 15" jaisa mismatch).
            before = await self._refresh_cash(
                client, step["uid"], time.time() - 0.1, channel_id=channel
            )
            if before is None:
                before = _cash_of(step["uid"])
            confirm = "no_prompt"
            reply: Dict[str, Any] = {"state": "unknown", "amount": None}
            after = before
            attempt = 0
            while True:
                sent_at = time.time()
                # Debug window: is dauran OwO ke saare button payloads dump honge.
                _GIVE_WINDOW.update(
                    {
                        "until": sent_at + GIVE_DEBUG_WINDOW,
                        "uid": str(step["uid"]),
                        "channel_id": str(channel or ""),
                    }
                )
                try:
                    sent = await client.send_message(
                        f"owo give <@{target}> {step['amount']}",
                        target_channel_id=channel,
                    )
                except Exception as exc:
                    entry.update({"state": "send_failed", "detail": str(exc)[:120]})
                    break
                if sent is False:
                    entry.update(
                        {
                            "state": "send_failed",
                            "detail": (
                                "message nahi gaya — account us channel me nahi hai "
                                "ya uske paas Send Messages permission nahi hai"
                            ),
                        }
                    )
                    break

                # OwO naya flow: "you are about to give cowoncy" prompt aata hai —
                # usme ✅ Confirm click karna padta hai, warna transfer nahi hota.
                confirm = await self._confirm_give(
                    client, step["uid"], sent_at, channel_id=channel
                )
                entry["confirm"] = confirm
                if confirm == "clicked":
                    await asyncio.sleep(CONFIRM_SETTLE_SEC)

                # Reply ko poll karo (late reply bhi na chhoote).
                reply = await self._wait_give_reply(
                    step["uid"], sent_at, GIVE_REPLY_WAIT
                )
                entry["reply_state"] = reply["state"]
                if reply["state"] in ("unknown", "owo_error"):
                    raw_reply = reply.get("text") or self._last_owo_text(
                        step["uid"], sent_at
                    )
                    if raw_reply:
                        self._log(
                            f"[REMOTE] give reply {reply['state']} ({step['uid']}): "
                            f"{raw_reply[:200]}"
                        )

                # Balance bhi fresh karo — stale stats se before == after ho jaata hai.
                if confirm == "clicked" or reply["state"] in ("unknown", "owo_error"):
                    await self._refresh_cash(
                        client, step["uid"], sent_at, channel_id=channel
                    )
                after = _cash_of(step["uid"])
                entry["before"] = before
                entry["after"] = after

                # OwO ka catch-all error ("try again later") — OwO khud retry
                # bolta hai. Balance na kata ho to ek hi retry (double-spend
                # ka koi risk nahi, kyunki paisa gaya hi nahi).
                # OwO daily limit: "you can only send N more cowoncy today!"
                # Transfer nahi hua — par N bhej sakte hain. Ek baar chhota
                # amount try karo, taaki poora give fail na ho.
                if reply["state"] == "limit" and attempt < GIVE_LIMIT_RETRIES:
                    allowed = reply.get("amount")
                    kind = str(reply.get("kind") or "send")
                    if kind == "send" and allowed and 0 < int(allowed) < int(step["amount"]):
                        attempt += 1
                        entry["retries"] = attempt
                        entry["limit"] = int(allowed)
                        self._log(
                            f"[REMOTE] give limit ({step['uid']}): aaj sirf "
                            f"{int(allowed)} bhej sakte hain — {int(step['amount'])} ki "
                            f"jagah {int(allowed)} bhej raha hoon"
                        )
                        step["amount"] = int(allowed)
                        await asyncio.sleep(GIVE_RETRY_DELAY_SEC)
                        before = await self._refresh_cash(
                            client, step["uid"], time.time() - 0.1, channel_id=channel
                        )
                        if before is None:
                            before = _cash_of(step["uid"])
                        continue
                    self._log(
                        f"[REMOTE] give limit ({step['uid']}): kind={kind} "
                        f"allowed={allowed} — retry nahi"
                    )

                if reply["state"] == "owo_error" and attempt < GIVE_OWO_RETRIES:
                    moved_now = (
                        before is not None
                        and after is not None
                        and (int(before) - int(after)) == int(step["amount"])
                    )
                    if not moved_now:
                        attempt += 1
                        entry["retries"] = attempt
                        self._log(
                            f"[REMOTE] give owo_error ({step['uid']}) — OwO ne "
                            f"'try again later' bola; retry {attempt}/{GIVE_OWO_RETRIES}"
                        )
                        await asyncio.sleep(GIVE_RETRY_DELAY_SEC)
                        before = await self._refresh_cash(
                            client, step["uid"], time.time() - 0.1, channel_id=channel
                        )
                        if before is None:
                            before = after
                        continue
                break

            if entry.get("state") == "send_failed":
                self._log(
                    f"[REMOTE] give {step['name']} → {format_amount(step['amount'])} "
                    "(send_failed)"
                )
                results.append(entry)
                _GIVE_WINDOW["until"] = 0.0
                continue

            if reply["state"] == "ok":
                entry.update(
                    {
                        "state": "ok",
                        "moved": int(reply["amount"] or step["amount"]),
                        "verified": "reply",
                    }
                )
            elif reply["state"] == "insufficient":
                entry.update({"state": "insufficient", "detail": "OwO: not enough cowoncy"})
            elif reply["state"] == "no_user":
                entry.update(
                    {
                        "state": "no_user",
                        "detail": (
                            "OwO ko target nahi mila — wo us server me nahi hai "
                            "jahan give chali. Usse bulao ya doosre server me try karo."
                        ),
                    }
                )
            elif reply["state"] == "refused":
                entry.update({"state": "refused", "detail": "OwO ne give refuse kiya"})
            elif reply["state"] == "limit":
                allowed = reply.get("amount")
                kind = str(reply.get("kind") or "send")
                if kind == "receive":
                    detail = (
                        "Target ka aaj ka receive limit khatam — OwO: "
                        f"\"can only receive {format_amount(allowed)} more cowoncy today\". "
                        "Kal try karo ya doosra target do."
                    )
                elif allowed:
                    detail = (
                        f"Daily give limit — aaj sirf {format_amount(allowed)} bhej sakte "
                        f"the, {format_amount(step['planned'])} nahi. Kal baaki bhejo."
                    )
                else:
                    detail = (
                        "Aaj ka give limit khatam — OwO: \"already hit your daily "
                        "cowoncy give limit\". Kal reset hoga."
                    )
                entry.update({"state": "limit", "detail": detail, "limit": allowed})
            elif confirm != "clicked":
                # Confirm hi nahi hua → transfer nahi hua. Balance ka chhota
                # farak (hunt/reward) ise "success" nahi bana sakta.
                entry.update(
                    {
                        "state": "unconfirmed",
                        "detail": (
                            "OwO ka ✅ Confirm click nahi hua — transfer NAHI hua "
                            f"(confirm: {confirm}). Prompt pending ho to manually Confirm karo."
                        ),
                    }
                )
            elif (
                before is not None
                and after is not None
                and (int(before) - int(after)) == int(step["amount"])
            ):
                # Confirm hua + balance theek amount se gira → transfer confirm.
                entry.update(
                    {"state": "ok", "moved": int(step["amount"]), "verified": "balance"}
                )
            elif reply["state"] == "owo_error":
                # OwO ne transaction ke andar error khaya → paisa gaya hi nahi.
                entry.update(
                    {
                        "state": "owo_error",
                        "detail": (
                            "OwO ne khud error diya — cowoncy transfer nahi hua "
                            "(OwO: 'try again later'). Aksar target ke OwO profile/"
                            "DM ki wajah se aata hai: target se ek baar `owo daily` "
                            "chalwao (ya doosra target try karo) aur OwO ke DM allow "
                            "karwao, phir 10-20 cowoncy se test karo."
                        ),
                    }
                )
            elif confirm == "failed" and before is not None and after == before:
                entry.update(
                    {
                        "state": "confirm_failed",
                        "detail": "OwO ka Confirm click nahi lag paya — manually Confirm karo",
                    }
                )
            elif before is not None and after is not None and after == before:
                entry.update(
                    {
                        "state": "unchanged",
                        "detail": "OwO reply nahi mili + balance same (give block/cooldown?)",
                    }
                )
            else:
                entry.update(
                    {
                        "state": "unknown",
                        "detail": "Confirm hua par reply/balance se verify nahi hua",
                    }
                )
            extra = ""
            if entry.get("moved"):
                extra = f", moved {format_amount(entry['moved'])}"
            if entry.get("verified"):
                extra += f", via {entry['verified']}"
            self._log(
                f"[REMOTE] give {step['name']} → {format_amount(step['amount'])} "
                f"({entry['state']}{extra})"
            )
            results.append(entry)
            _GIVE_WINDOW["until"] = 0.0

        moved_total = sum(int(row.get("moved") or 0) for row in results if row.get("state") == "ok")
        return {
            "ok": True,
            "target": target,
            "results": results,
            "moved_total": moved_total,
        }

    @staticmethod
    def _snowflake_epoch(message_id: Any) -> float:
        """Discord snowflake → unix seconds (0.0 jab id valid na ho)."""
        try:
            return ((int(message_id) >> 22) + 1420070400000) / 1000.0
        except (TypeError, ValueError):
            return 0.0

    async def _fetch_prompt(
        self,
        client: Any,
        uid: str,
        since: float,
        channel_id: Any = None,
        limit: int = 12,
    ):
        """HTTP se channel ke recent messages me confirm prompt dhoondo.

        Gateway event miss ho jaye (reconnect, cog late load, V2 quirk) to bhi
        prompt milta rahe — ``limit`` thoda bada rakha jata hai kyunki give ke
        baad channel me kai messages aa sakti hain.
        """
        channel = channel_id or getattr(client, "channel_id", None)
        http = getattr(client, "http", None)
        logs_from = getattr(http, "logs_from", None)
        if not channel or not callable(logs_from):
            return None
        try:
            data = await logs_from(int(channel), limit=int(limit))
        except Exception as exc:
            self._log(f"[REMOTE] confirm fetch failed ({uid}): {exc}")
            return None
        owo_id = self._owo_id()
        for msg in list(data or []):
            if not isinstance(msg, dict):
                continue
            if str((msg.get("author") or {}).get("id")) != owo_id:
                continue
            # purane give ka prompt nahi chahiye
            if self._snowflake_epoch(msg.get("id")) + 5 < since:
                continue
            components = parse_v2_message(msg) or []
            raw_components = msg.get("components") or []
            text = str(msg.get("content") or "")
            extra = v2_prompt_text(components) or v2_prompt_text(raw_components)
            if extra:
                text = f"{text}\n{extra}".strip()
            found = find_confirm_button_v2(components, text) or find_confirm_button_v2(
                raw_components, text
            )
            if not found:
                self._dump_prompt_candidate(
                    uid,
                    "fetch-no-button",
                    text,
                    components or raw_components,
                    {"phase": "fetch", "message_id": str(msg.get("id") or "")},
                )
                continue
            if not (is_give_prompt(text) or "cowoncy" in text.lower() or "give" in text.lower()):
                continue
            item = _record_prompt(
                uid,
                source="fetch",
                custom_id=found.get("custom_id", ""),
                button=found.get("button"),
                message_id=msg.get("id"),
                channel_id=msg.get("channel_id") or channel,
                guild_id=msg.get("guild_id"),
                author_id=owo_id,
                flags=int(msg.get("flags") or 0),
                text=text,
            )
            item = item or _prompt_for(uid, since)
            if item:
                self._log(
                    f"[REMOTE] confirm prompt fetched ({uid}) msg={msg.get('id')} "
                    f"[{found.get('custom_id') or 'no id'}]"
                )
            return item
        return None

    # ------------------------------------------------------------ debug dump
    def _debug_path(self) -> Path:
        base = Path(getattr(self.bot, "base_dir", ".") or ".")
        return base / "data" / "give_debug.jsonl"

    def _debug_dump(self, doc: Dict[str, Any]) -> None:
        """Give window me OwO ka payload dump karo (bounded file)."""
        try:
            path = self._debug_path()
            path.parent.mkdir(parents=True, exist_ok=True)
            if path.is_file() and path.stat().st_size > 1_500_000:
                path.replace(path.with_suffix(".jsonl.1"))
            with path.open("a", encoding="utf-8") as handle:
                handle.write(json.dumps(doc, ensure_ascii=False)[:4000] + "\n")
        except Exception:
            pass

    def _dump_prompt_candidate(self, uid: str, source: str, text: str, components, extra=None) -> None:
        """Sirf tab likho jab give chal raha ho (warna file bekaar bharti hai)."""
        if not give_window_active():
            return
        doc = {
            "at": time.time(),
            "uid": str(uid),
            "source": source,
            "text": str(text or "")[:400],
            "components": describe_components(components),
            "buttons": component_dump(components),
        }
        if extra:
            doc.update(extra)
        self._debug_dump(doc)

    # ------------------------------------------------------------- confirm
    async def _confirm_give(
        self,
        client: Any,
        uid: str,
        since: float,
        channel_id: Any = None,
    ) -> str:
        """Give-confirm prompt par ✅ Confirm click karo.

        Prompt **do raste** se aata hai: gateway event (``on_message`` / raw
        ``on_socket_raw_receive``) aur direct HTTP (``logs_from``). Pehle sirf
        gateway par bharosa tha — ek miss hua to ``no_prompt`` ho jata tha aur
        paisa transfer nahi hota tha. Ab dono sources **saath-saath** poll hote
        hain, aur click fail par fresh prompt lekar retry hota hai.

        Returns ``clicked`` / ``no_prompt`` / ``failed`` / ``no_button``.
        """
        channel = channel_id or getattr(client, "channel_id", None)
        deadline = time.time() + CONFIRM_WAIT_SEC
        prompt = None
        while time.time() < deadline:
            prompt = _prompt_for(uid, since)
            if prompt and prompt.get("custom_id"):
                break
            fetched = await self._fetch_prompt(client, uid, since, channel, limit=12)
            if fetched and fetched.get("custom_id"):
                prompt = fetched
                break
            # Button-less prompt mila (V2 wording badli) — dump karke aage dekho.
            if prompt and not prompt.get("custom_id"):
                self._dump_prompt_candidate(
                    uid, "no-button", str(prompt.get("text") or ""), [], {"phase": "confirm"}
                )
            prompt = None
            await asyncio.sleep(CONFIRM_POLL_SEC)
        if not prompt:
            return "no_prompt"

        manager = getattr(client, "interactions", None)
        clicked = False
        via = "none"
        status = "failed"

        for attempt in range(CONFIRM_ATTEMPTS):
            custom_id = str(prompt.get("custom_id") or "")
            message = prompt.get("message")
            message_id = str(prompt.get("message_id") or "")
            channel_id_now = str(prompt.get("channel_id") or channel or "")
            source = str(prompt.get("source") or "")

            async def _via_message() -> bool:
                if manager is None or not custom_id or message is None:
                    return False
                try:
                    return bool(await manager.click_button(custom_id, message))
                except Exception as exc:
                    self._log(f"[REMOTE] confirm click error ({uid}): {exc}")
                    return False

            async def _via_raw() -> bool:
                raw_click = getattr(manager, "click_button_raw", None) if manager else None
                if not callable(raw_click) or not custom_id or not message_id or not channel_id_now:
                    return False
                try:
                    return bool(
                        await raw_click(
                            custom_id=custom_id,
                            message_id=message_id,
                            channel_id=channel_id_now,
                            author_id=prompt.get("author_id") or self._owo_id(),
                            guild_id=prompt.get("guild_id") or None,
                            flags=int(prompt.get("flags") or 0),
                        )
                    )
                except Exception as exc:
                    self._log(f"[REMOTE] confirm raw click error ({uid}): {exc}")
                    return False

            order = (
                (_via_raw, "raw", _via_message, "message")
                if source in ("raw", "fetch")
                else (_via_message, "message", _via_raw, "raw")
            )
            if await order[0]():
                clicked, via = True, order[1]
            elif await order[2]():
                clicked, via = True, order[3]
            else:
                button = prompt.get("button")
                click = getattr(button, "click", None)
                if callable(click):
                    try:
                        await click()
                        clicked, via = True, "button"
                    except Exception as exc:
                        self._log(f"[REMOTE] confirm button.click error ({uid}): {exc}")

            if clicked:
                break
            status = "failed" if custom_id else "no_button"
            if attempt + 1 >= CONFIRM_ATTEMPTS:
                break
            self._log(
                f"[REMOTE] give confirm retry ({uid}) {attempt + 1}/{CONFIRM_ATTEMPTS - 1} "
                f"after failed click [{custom_id or 'no id'}]"
            )
            await asyncio.sleep(CONFIRM_RETRY_SEC)
            fresh = await self._fetch_prompt(client, uid, since, channel, limit=15)
            if fresh and fresh.get("custom_id"):
                prompt = fresh

        self._log(
            f"[REMOTE] give confirm ({uid}): "
            + (f"clicked/{via}" if clicked else status)
            + (f" [{(prompt or {}).get('custom_id') or 'no custom_id'}]")
            + (f" src={(prompt or {}).get('source') or '-'}")
        )
        if not clicked and (prompt or {}).get("text"):
            self._log(f"[REMOTE] confirm prompt text ({uid}): {prompt['text'][:160]}")
            self._dump_prompt_candidate(
                uid,
                "click-failed",
                str(prompt.get("text") or ""),
                [prompt.get("button")] if prompt.get("button") else [],
                {"phase": "click-failed", "custom_id": (prompt or {}).get("custom_id")},
            )
        return "clicked" if clicked else status

    def _give_reply(self, uid: str, since: float) -> Dict[str, Any]:
        """Us account ka latest ``owo give`` reply (prompt text ko chhod kar).

        Har text ``parse_give`` se guzarta hai — isliye ``cannot find that user``
        jaisa jawab (jisme "give"/"cowoncy" word nahi hota) bhi pakda jata hai.
        """
        for text in reversed(_owo_texts(uid, since)):
            if is_give_prompt(text):
                continue  # "you are about to give..." — reply nahi hai
            parsed = parse_give(text)
            if parsed["state"] != "unknown":
                parsed = dict(parsed)
                parsed["text"] = text
                return parsed
        return {"state": "unknown", "amount": None, "text": ""}

    def _last_owo_text(self, uid: str, since: float) -> str:
        texts = _owo_texts(uid, since)
        return texts[-1] if texts else ""

    async def _wait_give_reply(
        self, uid: str, since: float, timeout: float
    ) -> Dict[str, Any]:
        """``timeout`` tak poll karo jab tak give ka final reply na mile."""
        deadline = time.time() + max(0.0, float(timeout))
        last: Dict[str, Any] = {"state": "unknown", "amount": None}
        while True:
            last = self._give_reply(uid, since)
            if last["state"] in GIVE_TERMINAL_STATES:
                return last
            if time.time() >= deadline:
                return last
            await asyncio.sleep(GIVE_POLL_SEC)

    def _store_cash(self, uid: str, value: int) -> None:
        """Fresh balance ``state.account_stats`` me likho (panel/!stock isi se padhta hai)."""
        try:
            entry = state.account_stats.setdefault(str(uid), {})
            entry["current_cash"] = int(value)
            entry["last_cash_update"] = time.time()
            state.save_account_stats()
        except Exception:
            pass

    async def _refresh_cash(
        self,
        client: Any,
        uid: str,
        since: float,
        channel_id: Any = None,
    ) -> Optional[int]:
        """Give ke baad fresh ``owo cash`` — reply se parse, stats update."""
        channel = channel_id or getattr(client, "channel_id", None)
        sent_at = time.time()
        try:
            await client.send_message("owo cash", target_channel_id=channel)
        except Exception as exc:
            self._log(f"[REMOTE] cash refresh send failed ({uid}): {exc}")
            return None
        deadline = time.time() + CASH_REFRESH_WAIT
        while time.time() < deadline:
            for text in reversed(_owo_texts(uid, sent_at)):
                value = parse_cash(text)
                if value is not None:
                    self._store_cash(uid, value)
                    return int(value)
            await asyncio.sleep(GIVE_POLL_SEC)
        return None

    # ------------------------------------------------------------- listeners
    def _uid(self) -> str:
        try:
            return str(self.bot.user.id)
        except Exception:
            return ""

    def _owo_id(self) -> str:
        for owner in ("owo_bot_id", "owo_user", "owo_id"):
            value = getattr(self.bot, owner, None)
            found = getattr(value, "id", value)
            if found:
                return str(found)
        return DEFAULT_OWO_ID

    @staticmethod
    def _flat_components(rows: Any) -> List[Any]:
        """ActionRow list → children ki flat list (dict/obj dono)."""
        flat: List[Any] = []
        for row in list(rows or []):
            children = getattr(row, "children", None)
            if children is None and isinstance(row, dict):
                children = row.get("components")
            if children is None and isinstance(row, dict) and row.get("type") == 2:
                children = [row]
            if children:
                flat.extend(list(children))
            else:
                flat.append(row)
        return flat

    @commands.Cog.listener()
    async def on_message(self, message: Any) -> None:
        """OwO replies ko inbox me daalo (per account + timestamp)."""
        try:
            if str(getattr(getattr(message, "author", None), "id", "")) != self._owo_id():
                return
            content = str(getattr(message, "content", "") or "")
            components = getattr(message, "components", None) or []
            flat = self._flat_components(components)
            # Embed bhi padho — `owo zoo` ka reply embed me aata hai.
            text = message_text(content, getattr(message, "embeds", None))
            extra = v2_prompt_text(flat)
            if extra:
                text = f"{text}\n{extra}".strip()
            low = text.lower()
            uid = self._uid()
            if not uid or not inbox_keep(uid, low):
                return
            _INBOX.append({"uid": uid, "at": time.time(), "text": text})
            self._dump_prompt_candidate(uid, "message", text, flat)
            found = find_confirm_button(components) or find_confirm_button_v2(flat, text)
            if not found or not (is_give_prompt(text) or "cowoncy" in low):
                return
            flags = getattr(getattr(message, "flags", None), "value", 0)
            channel = getattr(message, "channel", None)
            guild = getattr(message, "guild", None)
            _record_prompt(
                uid,
                source="message",
                custom_id=found.get("custom_id", ""),
                button=found.get("button"),
                message=message,
                message_id=getattr(message, "id", None),
                channel_id=getattr(channel, "id", None),
                guild_id=getattr(guild, "id", None),
                author_id=getattr(getattr(message, "author", None), "id", None),
                flags=int(flags or 0),
                text=text,
            )
        except Exception:
            pass

    @commands.Cog.listener()
    async def on_socket_raw_receive(self, msg: Any) -> None:
        """Raw gateway JSON se give-confirm prompt pakdo.

        OwO ka naya prompt Components V2 ``container`` me aata hai — wahan
        ``message.components`` khali hota hai, isliye ``on_message`` use miss
        karta hai. Yahan poora payload milta hai, to ``parse_v2_message`` se
        buttons nikal kar ``click_button_raw`` se click hota hai.
        """
        try:
            if isinstance(msg, (bytes, bytearray)):
                return
            raw = json.loads(msg)
        except Exception:
            return
        if not isinstance(raw, dict):
            return
        if raw.get("t") not in ("MESSAGE_CREATE", "MESSAGE_UPDATE"):
            return
        data = raw.get("d")
        if not isinstance(data, dict):
            return
        try:
            uid = self._uid()
            author_id = str((data.get("author") or {}).get("id") or "")
            if author_id != self._owo_id():
                return
            components = parse_v2_message(data) or []
            content = str(data.get("content") or "")
            text = message_text(content, data.get("embeds"))
            extra = v2_prompt_text(components)
            if extra:
                text = f"{text}\n{extra}".strip()
            low = text.lower()
            if uid and inbox_keep(uid, low):
                _INBOX.append({"uid": uid, "at": time.time(), "text": text})
            self._dump_prompt_candidate(uid, "raw", text, components)
            found = find_confirm_button_v2(components, text)
            if not found:
                if is_give_prompt(text):
                    self._log(
                        f"[REMOTE] give confirm prompt but no button ({uid}): "
                        f"{describe_components(components)}"
                    )
                return
            custom_id = str(found.get("custom_id") or "")
            if not (
                is_give_prompt(text)
                or "cowoncy" in low
                or "give" in custom_id.lower()
            ):
                return
            _record_prompt(
                uid,
                source="raw",
                custom_id=custom_id,
                button=found.get("button"),
                message_id=data.get("id"),
                channel_id=data.get("channel_id"),
                guild_id=data.get("guild_id"),
                author_id=author_id,
                flags=int(data.get("flags") or 0),
                text=text,
                replace=raw.get("t") == "MESSAGE_UPDATE",
            )
        except Exception as exc:
            try:
                self._log(f"[REMOTE] raw prompt parse error: {exc}")
            except Exception:
                pass

    # ---------------------------------------------------------------- utils
    def _log(self, text: str) -> None:
        try:
            self.bot.log("SYS", text)
        except Exception:
            pass


async def setup(bot):
    await bot.add_cog(CowoncyOps(bot))
