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
        find_confirm_button,
        format_amount,
        is_give_prompt,
        parse_cash,
        parse_give,
    )
except Exception:  # pragma: no cover - path safety
    def format_amount(value: Any) -> str:  # type: ignore
        return str(value)

    def parse_cash(text: str):  # type: ignore
        return None

    def parse_give(text: str):  # type: ignore
        return {"state": "unknown", "amount": None}

    def is_give_prompt(text: str):  # type: ignore
        return False

    def find_confirm_button(components):  # type: ignore
        return {}

REMOTE_DIRNAME = os.path.join("data", "remote")
POLL_SEC = 1.5
CASH_WAIT_SEC = 4.0          # pehle reply ka minimum wait
CASH_MAX_WAIT = 25.0         # sab accounts fresh hone tak max wait
GIVE_WAIT_SEC = 8.0          # owo give ke beech gap (rate-limit friendly)
CONFIRM_WAIT_SEC = 12.0      # "confirm this transaction" prompt ka wait
CONFIRM_SETTLE_SEC = 3.0     # Confirm click ke baad reply ka wait
MAX_STEPS = 30
DEFAULT_OWO_ID = "408785106942164992"

# Ek hi poller chahiye — har account ka client isi cog ko load karta hai.
_POLLER_STARTED = False

# OwO replies (per account) — listener bharta hai, poller padhta hai.
# Same process, isliye module-level queue enough hai.
_INBOX: "collections.deque" = collections.deque(maxlen=400)

# OwO ka give-confirm prompt (message + button), per account.
_PROMPTS: "collections.deque" = collections.deque(maxlen=120)


def _prompt_for(uid: str, since: float):
    """``since`` ke baad is account ke liye aaya give-confirm prompt."""
    for item in reversed(list(_PROMPTS)):
        if item["uid"] == str(uid) and item["at"] >= since:
            return item
    return None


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
        return {"ok": False, "error": f"unknown action '{action}'"}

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
                }
            )
        if not steps:
            return {"ok": False, "error": "no valid steps"}

        results = []
        for step in steps:
            client = _client_for(step["uid"])
            entry = dict(step)
            if client is None:
                entry.update({"state": "no_client", "detail": "account offline"})
                results.append(entry)
                continue
            channel = getattr(client, "channel_id", None)
            before = _cash_of(step["uid"])
            sent_at = time.time()
            try:
                await client.send_message(
                    f"owo give <@{target}> {step['amount']}",
                    target_channel_id=channel,
                )
            except Exception as exc:
                entry.update({"state": "send_failed", "detail": str(exc)[:120]})
                results.append(entry)
                continue
            # OwO naya flow: "you are about to give cowoncy" prompt aata hai —
            # usme ✅ Confirm click karna padta hai, warna transfer nahi hota.
            confirm = await self._confirm_give(client, step["uid"], sent_at)
            entry["confirm"] = confirm
            if confirm == "clicked":
                await asyncio.sleep(CONFIRM_SETTLE_SEC)
            elif confirm == "no_prompt":
                await asyncio.sleep(GIVE_WAIT_SEC)

            after = _cash_of(step["uid"])
            entry["before"] = before
            entry["after"] = after

            reply = self._give_reply(step["uid"], sent_at)
            if reply["state"] == "ok":
                entry.update({"state": "ok", "moved": int(reply["amount"] or step["amount"])})
            elif reply["state"] == "insufficient":
                entry.update({"state": "insufficient", "detail": "OwO: not enough cowoncy"})
            elif reply["state"] == "refused":
                entry.update({"state": "refused", "detail": "OwO ne give refuse kiya"})
            elif before is not None and after is not None and before != after:
                # Reply parse nahi hua par balance gir gaya — transfer ho gaya
                moved = before - after
                entry.update({"state": "ok", "moved": abs(moved)})
            elif confirm == "failed" and before is not None and after == before:
                entry.update(
                    {
                        "state": "confirm_failed",
                        "detail": "OwO ka Confirm click nahi lag paya — manually Confirm karo",
                    }
                )
            elif before is not None and after is not None and after == before:
                entry.update(
                    {"state": "unchanged", "detail": "no reply + balance same (cooldown?)"}
                )
            else:
                entry.update({"state": "unknown", "detail": "balance not tracked"})
            self._log(
                f"[REMOTE] give {step['name']} → {format_amount(step['amount'])} "
                f"({entry['state']})"
            )
            results.append(entry)

        moved_total = sum(int(row.get("moved") or 0) for row in results if row.get("state") == "ok")
        return {
            "ok": True,
            "target": target,
            "results": results,
            "moved_total": moved_total,
        }

    async def _confirm_give(self, client: Any, uid: str, since: float) -> str:
        """Give-confirm prompt par ✅ Confirm click karo.

        Returns ``clicked`` / ``no_prompt`` / ``failed`` / ``no_button``.
        """
        deadline = time.time() + CONFIRM_WAIT_SEC
        prompt = None
        while time.time() < deadline:
            prompt = _prompt_for(uid, since)
            if prompt:
                break
            await asyncio.sleep(0.6)
        if not prompt:
            return "no_prompt"

        message = prompt.get("message")
        custom_id = str(prompt.get("custom_id") or "")
        clicked = False

        manager = getattr(client, "interactions", None)
        if manager is not None and custom_id:
            try:
                clicked = bool(await manager.click_button(custom_id, message))
            except Exception as exc:
                self._log(f"[REMOTE] confirm click error ({uid}): {exc}")
                clicked = False

        if not clicked:
            button = prompt.get("button")
            click = getattr(button, "click", None)
            if callable(click):
                try:
                    await click()
                    clicked = True
                except Exception as exc:
                    self._log(f"[REMOTE] confirm button.click error ({uid}): {exc}")

        self._log(
            f"[REMOTE] give confirm ({uid}): "
            + ("clicked" if clicked else "fail")
            + (f" [{custom_id}]" if custom_id else " [no custom_id]")
        )
        return "clicked" if clicked else ("failed" if custom_id else "no_button")

    def _give_reply(self, uid: str, since: float) -> Dict[str, Any]:
        """Us account ka latest ``owo give`` reply."""
        for text in reversed(_owo_texts(uid, since)):
            low = text.lower()
            if "give" in low or "gave" in low or "cowoncy" in low:
                return parse_give(text)
        return {"state": "unknown", "amount": None}

    # ------------------------------------------------------------- listener
    @commands.Cog.listener()
    async def on_message(self, message: Any) -> None:
        """OwO replies ko inbox me daalo (per account + timestamp)."""
        try:
            owo_id = str(getattr(getattr(self.bot, "owo_user", None), "id", "") or DEFAULT_OWO_ID)
            if str(getattr(getattr(message, "author", None), "id", "")) != owo_id:
                return
            content = str(getattr(message, "content", "") or "")
            low = content.lower()
            if not any(word in low for word in ("cowoncy", "gave", "give")):
                return
            uid = str(self.bot.user.id)
            _INBOX.append({"uid": uid, "at": time.time(), "text": content})
            if is_give_prompt(content):
                found = find_confirm_button(getattr(message, "components", None))
                if found:
                    _PROMPTS.append(
                        {
                            "uid": uid,
                            "at": time.time(),
                            "message": message,
                            "custom_id": found.get("custom_id", ""),
                            "button": found.get("button"),
                        }
                    )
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
