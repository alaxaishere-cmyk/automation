import asyncio
import base64
import copy
import json
import logging
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

logger = logging.getLogger("nexcord_bot.accounts")

SNOWFLAKE_RE = re.compile(r"^\d{17,21}$")
LINE_PREFIX_RE = re.compile(r"^\s*(?:\d+[\.\)\-:]\s*|[-*•]\s*|token\s*[:=]\s*)", re.IGNORECASE)


def mask_discord_token(token: str) -> str:
    clean = (token or "").strip()
    if len(clean) <= 10:
        return "••••••••"
    return f"{clean[:4]}••••{clean[-4:]}"


def extract_user_id_from_token(token: str) -> Optional[str]:
    """
    Decode the Discord User Snowflake ID from the first segment of a user token
    (<base64_user_id>.<timestamp>.<hmac>). Returns None if non-standard.
    """
    clean = (token or "").strip()
    if "." not in clean:
        return None
    first_part = clean.split(".", 1)[0].strip()
    if not first_part:
        return None
    padded = first_part + ("=" * (-len(first_part) % 4))
    for decoder in (base64.urlsafe_b64decode, base64.b64decode):
        try:
            raw = decoder(padded.encode("ascii")).decode("utf-8", errors="strict").strip()
            if SNOWFLAKE_RE.match(raw):
                return raw
        except Exception:
            continue
    return None


def looks_like_discord_token(candidate: str) -> bool:
    """Validate plausible Discord user token format and reject Captchaly keys / snowflakes."""
    s = (candidate or "").strip()
    if len(s) < 24 or any(ch.isspace() for ch in s):
        return False
    if s.upper().startswith("CP_"):
        return False
    if SNOWFLAKE_RE.match(s):
        return False
    # Standard 3-part token or mfa.* token
    if s.startswith("mfa.") and len(s) >= 30:
        return True
    parts = s.split(".")
    if len(parts) >= 3 and all(len(p) >= 4 for p in parts[:3]):
        return True
    return len(s) >= 45


def parse_channel_ids(raw: str) -> List[str]:
    """Extract valid 17-21 digit Discord channel snowflake IDs in order, deduplicated."""
    if not raw:
        return []
    seen = set()
    result: List[str] = []
    for tok in re.split(r"[\s,|;:]+", raw.strip()):
        cleaned = tok.strip().strip("\"'<>#")
        if SNOWFLAKE_RE.match(cleaned) and cleaned not in seen:
            seen.add(cleaned)
            result.append(cleaned)
    return result


@dataclass
class ParsedAccountInput:
    token: str
    name: Optional[str] = None
    channels: List[str] = field(default_factory=list)
    user_id: Optional[str] = None


def parse_bulk_account_lines(raw_text: str) -> Tuple[List[ParsedAccountInput], int]:
    """
    Parse flexible multi-line account/token submissions.
    Supported per-line formats:
      - TOKEN
      - TOKEN CHANNEL_ID [CHANNEL_ID_2 ...]
      - TOKEN : CHANNEL_ID
      - TOKEN | CHANNEL_ID
      - NAME | TOKEN | CHANNEL_ID
      - NAME : TOKEN
    Returns (valid_parsed_list, skipped_invalid_count).
    """
    if not raw_text:
        return [], 0

    parsed: List[ParsedAccountInput] = []
    seen_tokens = set()
    invalid_count = 0

    for raw_line in raw_text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue

        line = LINE_PREFIX_RE.sub("", line).strip()
        if not line:
            continue

        # Tokenize by pipes, colons, commas, or whitespace
        segments = [
            seg.strip().strip("\"'`")
            for seg in re.split(r"[\s,|;:]+", line)
            if seg.strip().strip("\"'`")
        ]
        if not segments:
            continue

        token_val: Optional[str] = None
        token_idx: int = -1
        for idx, seg in enumerate(segments):
            if looks_like_discord_token(seg):
                token_val = seg
                token_idx = idx
                break

        if token_val is None:
            invalid_count += 1
            continue

        if token_val in seen_tokens:
            continue
        seen_tokens.add(token_val)

        custom_name: Optional[str] = None
        line_channels: List[str] = []

        for idx, seg in enumerate(segments):
            if idx == token_idx:
                continue
            clean_seg = seg.lstrip("#")
            if SNOWFLAKE_RE.match(clean_seg):
                if clean_seg not in line_channels:
                    line_channels.append(clean_seg)
            elif idx < token_idx and custom_name is None:
                custom_name = seg[:32]

        parsed.append(
            ParsedAccountInput(
                token=token_val,
                name=custom_name,
                channels=line_channels,
                user_id=extract_user_id_from_token(token_val),
            )
        )

    return parsed, invalid_count


@dataclass
class AccountBulkResult:
    added: int = 0
    updated: int = 0
    skipped_invalid: int = 0
    total_accounts: int = 0
    enabled_accounts: int = 0
    provisioned_settings: int = 0
    inherited_channels: List[str] = field(default_factory=list)


class NeuraAccountsManager:
    """
    Manages /home/noir/neuraself/config/accounts.json and per-account
    settings_<uid>.json files safely and atomically from Discord.
    """

    def __init__(self, base_dir: Path) -> None:
        self.base_dir = Path(base_dir)
        self.config_dir = self.base_dir / "config"
        self.accounts_file = self.config_dir / "accounts.json"
        self._lock = asyncio.Lock()

    def _read_doc_sync(self) -> Dict[str, Any]:
        if not self.accounts_file.is_file():
            return {"accounts": []}
        try:
            doc = json.loads(self.accounts_file.read_text(encoding="utf-8"))
            if isinstance(doc, dict):
                if not isinstance(doc.get("accounts"), list):
                    doc["accounts"] = []
                return doc
            if isinstance(doc, list):
                return {"accounts": doc}
        except Exception as exc:
            logger.warning("Could not parse %s: %s", self.accounts_file, exc)
        return {"accounts": []}

    def _write_doc_sync(self, doc: Dict[str, Any]) -> None:
        self.config_dir.mkdir(parents=True, exist_ok=True)
        tmp_path = self.accounts_file.with_name(".accounts.json.nexcord.tmp")
        tmp_path.write_text(
            json.dumps(doc, indent=4, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )
        os.replace(tmp_path, self.accounts_file)

    def load_accounts(self) -> List[Dict[str, Any]]:
        doc = self._read_doc_sync()
        return [a for a in doc.get("accounts", []) if isinstance(a, dict)]

    def counts(self) -> Tuple[int, int]:
        """Return (enabled_count, total_count)."""
        accs = self.load_accounts()
        total = len(accs)
        enabled = sum(1 for a in accs if a.get("enabled", True))
        return enabled, total

    def get_default_channels(self) -> List[str]:
        """Return the channel ID list from the first existing account that has channels."""
        for acc in self.load_accounts():
            chans = acc.get("channels")
            if isinstance(chans, list) and chans:
                cleaned = [
                    str(c).strip()
                    for c in chans
                    if c and "PLACEHOLDER" not in str(c) and "YOUR_CHANNEL" not in str(c)
                ]
                if cleaned:
                    return cleaned
        return []

    @staticmethod
    def _detect_channel_type_use_int(accounts: Sequence[Dict[str, Any]]) -> bool:
        for acc in accounts:
            chans = acc.get("channels")
            if isinstance(chans, list) and chans:
                return isinstance(chans[0], int)
        return False

    @staticmethod
    def _format_channels(channels: Sequence[str], as_int: bool) -> List[Any]:
        if as_int:
            out: List[Any] = []
            for ch in channels:
                out.append(int(ch) if str(ch).isdigit() else str(ch))
            return out
        return [str(ch) for ch in channels]

    @staticmethod
    def _next_unique_name(existing_names: set, prefix: str, start_num: int) -> str:
        num = max(1, start_num)
        while True:
            candidate = f"{prefix}{num}"
            if candidate not in existing_names:
                existing_names.add(candidate)
                return candidate
            num += 1

    def _ensure_user_settings_file_sync(
        self, user_id: str, active_captchaly_key: Optional[str] = None
    ) -> bool:
        """
        If config/settings.json exists and config/settings_<user_id>.json does not yet
        exist, clone settings.json (and inject active Captchaly key if present) so the
        new account immediately inherits the exact grind & captcha setup.
        """
        if not user_id or not SNOWFLAKE_RE.match(user_id):
            return False
        user_cfg = self.config_dir / f"settings_{user_id}.json"
        base_cfg = self.config_dir / "settings.json"
        if user_cfg.is_file() or not base_cfg.is_file():
            return False

        try:
            template = json.loads(base_cfg.read_text(encoding="utf-8"))
            if not isinstance(template, dict):
                return False
            doc = copy.deepcopy(template)
            if active_captchaly_key:
                sec = doc.setdefault("security", {})
                if isinstance(sec, dict):
                    sec["enabled"] = True
                    solver = sec.get("captcha_solver")
                    if isinstance(solver, dict):
                        solver["enabled"] = True
                        # Active service ko override mat karo: agar admin ne
                        # YesCaptcha chuna hai to naya account bhi usi par chale.
                        if not str(solver.get("service") or "").strip():
                            solver["service"] = "Captchaly"
                        solver["captchaly_api_key"] = active_captchaly_key
                    elif "captchaly_api_key" in sec:
                        sec["captchaly_api_key"] = active_captchaly_key

            tmp_cfg = user_cfg.with_name(f".settings_{user_id}.json.tmp")
            tmp_cfg.write_text(
                json.dumps(doc, indent=4, ensure_ascii=False) + "\n",
                encoding="utf-8",
            )
            os.replace(tmp_cfg, user_cfg)
            return True
        except Exception as exc:
            logger.warning("Could not pre-create settings_%s.json: %s", user_id, exc)
            return False

    async def add_accounts_bulk(
        self,
        raw_tokens_text: str,
        default_channels_raw: str = "",
        name_prefix: str = "acc",
        active_captchaly_key: Optional[str] = None,
    ) -> AccountBulkResult:
        parsed_items, invalid_count = parse_bulk_account_lines(raw_tokens_text)
        explicit_default_channels = parse_channel_ids(default_channels_raw)
        clean_prefix = (name_prefix or "acc").strip()[:20] or "acc"

        async with self._lock:
            doc = self._read_doc_sync()
            accounts: List[Dict[str, Any]] = [
                a for a in doc.get("accounts", []) if isinstance(a, dict)
            ]
            use_int_channels = self._detect_channel_type_use_int(accounts)

            # Inherit existing grind channels if user left channel input empty
            fallback_channels = explicit_default_channels or self.get_default_channels()

            existing_names = {str(a.get("name", "")).strip() for a in accounts}
            added = 0
            updated = 0
            provisioned = 0

            for item in parsed_items:
                chosen_channels = item.channels or fallback_channels

                # Match existing account either by exact token OR same decoded Discord User ID
                match_idx: Optional[int] = None
                for idx, existing in enumerate(accounts):
                    ex_tok = str(existing.get("token", "")).strip()
                    if ex_tok == item.token:
                        match_idx = idx
                        break
                    if item.user_id:
                        ex_uid = extract_user_id_from_token(ex_tok)
                        if ex_uid and ex_uid == item.user_id:
                            match_idx = idx
                            break

                if match_idx is not None:
                    target = accounts[match_idx]
                    target["token"] = item.token
                    target["enabled"] = True
                    if item.name:
                        target["name"] = item.name
                    if item.channels or explicit_default_channels:
                        target["channels"] = self._format_channels(
                            chosen_channels, use_int_channels
                        )
                    elif not target.get("channels") and fallback_channels:
                        target["channels"] = self._format_channels(
                            fallback_channels, use_int_channels
                        )
                    updated += 1
                else:
                    acc_name = item.name or self._next_unique_name(
                        existing_names, clean_prefix, len(accounts) + 1
                    )
                    existing_names.add(acc_name)
                    accounts.append(
                        {
                            "name": acc_name,
                            "token": item.token,
                            "channels": self._format_channels(
                                chosen_channels, use_int_channels
                            ),
                            "enabled": True,
                            "proxy_id": None,
                        }
                    )
                    added += 1

                if item.user_id:
                    if self._ensure_user_settings_file_sync(
                        item.user_id, active_captchaly_key=active_captchaly_key
                    ):
                        provisioned += 1

            if added > 0 or updated > 0:
                doc["accounts"] = accounts
                self._write_doc_sync(doc)

            enabled_cnt = sum(1 for a in accounts if a.get("enabled", True))
            return AccountBulkResult(
                added=added,
                updated=updated,
                skipped_invalid=invalid_count,
                total_accounts=len(accounts),
                enabled_accounts=enabled_cnt,
                provisioned_settings=provisioned,
                inherited_channels=fallback_channels if not explicit_default_channels else [],
            )

    async def toggle_account(self, index: int) -> Optional[Tuple[str, bool]]:
        """Toggle enabled state of 0-based account index. Returns (name, new_enabled)."""
        async with self._lock:
            doc = self._read_doc_sync()
            accounts = [a for a in doc.get("accounts", []) if isinstance(a, dict)]
            if not (0 <= index < len(accounts)):
                return None
            new_state = not bool(accounts[index].get("enabled", True))
            accounts[index]["enabled"] = new_state
            name = str(accounts[index].get("name") or f"acc{index + 1}")
            doc["accounts"] = accounts
            self._write_doc_sync(doc)
            return name, new_state

    async def remove_account(self, index: int) -> Optional[Dict[str, Any]]:
        """Remove a single 0-based account from accounts.json (never touches others)."""
        async with self._lock:
            doc = self._read_doc_sync()
            accounts = [a for a in doc.get("accounts", []) if isinstance(a, dict)]
            if not (0 <= index < len(accounts)):
                return None
            removed = accounts.pop(index)
            doc["accounts"] = accounts
            self._write_doc_sync(doc)
            return removed

    async def update_channels(
        self, raw_channels: str, target_spec: str = "all"
    ) -> Tuple[int, List[str]]:
        """
        Update grind channel IDs for 'all' accounts or 1-based indices (e.g. '1,3,5').
        Returns (updated_account_count, parsed_channels).
        """
        channels = parse_channel_ids(raw_channels)
        if not channels:
            return 0, []

        spec = (target_spec or "all").strip().lower()
        target_indices: Optional[set] = None
        if spec and spec != "all":
            nums = {
                int(part.strip()) - 1
                for part in re.split(r"[\s,]+", spec)
                if part.strip().isdigit() and int(part.strip()) >= 1
            }
            target_indices = nums

        async with self._lock:
            doc = self._read_doc_sync()
            accounts = [a for a in doc.get("accounts", []) if isinstance(a, dict)]
            if not accounts:
                return 0, channels
            use_int = self._detect_channel_type_use_int(accounts)
            formatted = self._format_channels(channels, use_int)

            updated_count = 0
            for idx, acc in enumerate(accounts):
                if target_indices is None or idx in target_indices:
                    acc["channels"] = list(formatted)
                    updated_count += 1

            if updated_count > 0:
                doc["accounts"] = accounts
                self._write_doc_sync(doc)
            return updated_count, channels
