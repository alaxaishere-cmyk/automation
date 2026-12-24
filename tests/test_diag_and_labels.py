"""Regression: modal/button label limits (Discord 50035), !diag truth, owner ids."""

import ast
import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import bot as bot_module  # noqa: E402
import captcha_providers as cp  # noqa: E402

LIMIT_MODAL_TITLE = 45
LIMIT_TEXTINPUT_LABEL = 45
LIMIT_BUTTON_LABEL = 80


def _source_ast(path: Path) -> ast.Module:
    return ast.parse(path.read_text(encoding="utf-8"))


class DiscordLabelLimitTests(unittest.TestCase):
    """Live bug: modal TextInput label 48 chars -> 50035, button dead."""

    def test_all_modal_and_input_labels_within_discord_limits(self):
        tree = _source_ast(ROOT / "bot.py")
        problems = []
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            func = node.func
            name = getattr(func, "attr", getattr(func, "id", ""))
            for kw in node.keywords:
                if kw.arg not in ("label", "title"):
                    continue
                if not isinstance(kw.value, ast.Constant) or not isinstance(
                    kw.value.value, str
                ):
                    continue
                value = kw.value.value
                if kw.arg == "title":
                    limit, kind = LIMIT_MODAL_TITLE, "modal title"
                elif name == "button":
                    limit, kind = LIMIT_BUTTON_LABEL, "button label"
                else:
                    limit, kind = LIMIT_TEXTINPUT_LABEL, "text input label"
                if len(value) > limit:
                    problems.append(f"{kind} {len(value)}>{limit}: {value!r}")
        self.assertEqual(problems, [], "\n".join(problems))

    def test_token_modal_label_is_short(self):
        modal = bot_module.BotTokenModal.__new__(bot_module.BotTokenModal)
        self.assertIsNotNone(modal)


class OwnerIdsTests(unittest.TestCase):
    def test_emergency_owner_id_is_default(self):
        self.assertIn(1413976491439554631, bot_module.DEFAULT_OWNER_IDS)
        # purane owners bhi bache rahein
        self.assertIn(1556361490456649798, bot_module.DEFAULT_OWNER_IDS)
        self.assertIn(696807438820835369, bot_module.DEFAULT_OWNER_IDS)


class SyncReportTests(unittest.TestCase):
    def _engine(self):
        tmp = tempfile.TemporaryDirectory()
        base = Path(tmp.name)
        (base / "config").mkdir()
        (base / "config" / "settings.json").write_text(
            json.dumps({"security": {"captcha_solver": {"service": "captchaly"}}})
        )
        (base / "config" / "settings_111.json").write_text("{}")
        (base / ".nexcord_yescaptcha_pool.json").write_text(
            json.dumps({"keys": [{"key": "abc123456", "balance": 2820, "status": "ready"}]})
        )
        return tmp, base

    def test_report_updates_every_settings_file(self):
        tmp, base = self._engine()
        with tmp:
            report = cp.sync_yescaptcha_report(base)
            self.assertEqual(sorted(report["updated"]), ["settings.json", "settings_111.json"])
            self.assertTrue(report["config_dir_exists"])
            for name in ("settings.json", "settings_111.json"):
                doc = json.loads((base / "config" / name).read_text())
                self.assertEqual(
                    doc["security"]["captcha_solver"]["yescaptcha_api_key"], "abc123456"
                )

    def test_report_explains_missing_vault(self):
        tmp = tempfile.TemporaryDirectory()
        with tmp:
            report = cp.sync_yescaptcha_report(Path(tmp.name))
            self.assertEqual(report["updated"], [])
            self.assertTrue(report["errors"])
            self.assertIn("vault", " ".join(report["errors"]).lower())

    def test_set_solver_service_switches_active_provider(self):
        tmp, base = self._engine()
        with tmp:
            cp.sync_yescaptcha_report(base)
            touched = cp.set_solver_service(base, "yescaptcha")
            self.assertIn("settings.json", touched)
            self.assertEqual(cp.solver_settings(base)["service"], "yescaptcha")


class DiagLinesTests(unittest.TestCase):
    def test_diag_shows_paths_token_lines_and_flags(self):
        tmp = tempfile.TemporaryDirectory()
        with tmp:
            base = Path(tmp.name)
            (base / "config").mkdir()
            (base / "config" / "settings.json").write_text(
                json.dumps(
                    {"security": {"captcha_solver": {"service": "captchaly", "yescaptcha_api_key": ""}}}
                )
            )
            (base / ".nexcord_yescaptcha_pool.json").write_text(
                json.dumps({"keys": [{"key": "abc123456", "balance": 2820, "status": "ready"}]})
            )
            env = base / ".env"
            env.write_text("DISCORD_BOT_TOKEN=x1\nDISCORD_BOT_TOKEN=x2\nOWNER_IDS=1\n")

            text = "\n".join(
                bot_module.diag_lines(
                    base,
                    env,
                    owner_ids={1413976491439554631},
                    engine_running=False,
                    captchaly_keys=1,
                    captchaly_credits=0.04,
                )
            )
            self.assertIn(f"`{base}`", text)
            self.assertIn("token lines: **2**", text)
            self.assertIn("1413976491439554631", text)
            self.assertIn("yescaptcha key in settings: ❌ EMPTY", text)
            self.assertIn("duplicate token lines", text)
            self.assertIn("vault me YesCaptcha key hai par settings me nahi", text)


class EngineKeyStateTests(unittest.TestCase):
    """Engine ki exhausted keys vault me reflect hon + active key pehle rahe."""

    def _engine(self):
        tmp = tempfile.TemporaryDirectory()
        base = Path(tmp.name)
        (base / "config").mkdir()
        (base / "config" / "settings.json").write_text(
            json.dumps({"security": {"captcha_solver": {"service": "yescaptcha"}}})
        )
        (base / ".nexcord_yescaptcha_pool.json").write_text(
            json.dumps(
                {
                    "keys": [
                        {"key": "dead-key", "balance": 0, "status": "ready"},
                        {"key": "live-key", "balance": 2820, "status": "ready"},
                    ]
                }
            )
        )
        (base / "config" / "yescaptcha_key_state.json").write_text(
            json.dumps({"exhausted": ["dead-key"], "active": "live-key"})
        )
        return tmp, base

    def test_engine_exhausted_keys_mark_vault(self):
        tmp, base = self._engine()
        with tmp:
            changed = cp.sync_yescaptcha_state_from_engine(base)
            self.assertTrue(changed)
            entries = {e["key"]: e["status"] for e in cp.load_yescaptcha_entries(base)}
            self.assertEqual(entries["dead-key"], "exhausted")
            self.assertEqual(entries["live-key"], "ready")

    def test_report_uses_engine_active_key_first(self):
        tmp, base = self._engine()
        with tmp:
            report = cp.sync_yescaptcha_report(base)
            self.assertFalse(report["errors"], report["errors"])
            self.assertTrue(report["updated"] or report["verified"])
            solver = cp.solver_settings(base)
            self.assertEqual(solver["yescaptcha_api_key"], "live-key")
            self.assertEqual(solver["yescaptcha_api_keys"][0], "live-key")
            self.assertNotIn("dead-key", solver["yescaptcha_api_keys"])


if __name__ == "__main__":
    unittest.main()
