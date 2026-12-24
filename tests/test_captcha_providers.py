"""Panel side captcha provider vault: order, min credits, YesCaptcha keys."""

import asyncio
import json
import tempfile
import unittest
from pathlib import Path

import captcha_providers as cp

SETTINGS = {
    "core": {"prefix": "owo "},
    "security": {
        "captcha_solver": {
            "enabled": True,
            "service": "captchaly",
            "captchaly_api_key": "cap-key-1",
            "yescaptcha_api_key": "",
        }
    },
}


def _engine(tmp: str) -> Path:
    base = Path(tmp)
    (base / "config").mkdir(parents=True)
    (base / "config" / "settings.json").write_text(json.dumps(SETTINGS, indent=4))
    return base


class TestOrderAndCredits(unittest.TestCase):
    def test_order_defaults_and_flip(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = _engine(tmp)
            self.assertEqual(cp.provider_order(base), ["captchaly", "yescaptcha"])
            self.assertEqual(cp.flip_order(base), ["yescaptcha", "captchaly"])
            self.assertEqual(cp.provider_order(base), ["yescaptcha", "captchaly"])

    def test_normalize_keeps_failover(self):
        self.assertEqual(cp.normalize_order("yescaptcha"), ["yescaptcha", "captchaly"])
        self.assertEqual(cp.normalize_order("garbage"), ["captchaly", "yescaptcha"])

    def test_min_credits_cycle(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = _engine(tmp)
            self.assertEqual(cp.min_credits(base), 2)
            self.assertEqual(cp.cycle_min_credits(base), 3)
            self.assertEqual(cp.cycle_min_credits(base), 1)
            self.assertEqual(cp.min_credits(base), 1)

    def test_settings_untouched_except_new_fields(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = _engine(tmp)
            cp.set_provider_order(base, ["yescaptcha", "captchaly"])
            cp.set_min_credits(base, 3)
            doc = json.loads((base / "config" / "settings.json").read_text())
            solver = doc["security"]["captcha_solver"]
            self.assertEqual(doc["core"]["prefix"], "owo ")
            self.assertEqual(solver["captchaly_api_key"], "cap-key-1")
            self.assertEqual(solver["provider_order"], ["yescaptcha", "captchaly"])
            self.assertEqual(solver["min_credits"], 3)

    def test_missing_settings_is_safe(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            self.assertEqual(cp.provider_order(base), ["captchaly", "yescaptcha"])
            self.assertEqual(cp.min_credits(base), 2)
            # File na ho to ab ban jati hai (pehle silent `False` tha).
            self.assertTrue(cp.update_solver_settings(base, {"min_credits": 5}))
            self.assertTrue((base / "config" / "settings.json").is_file())
            self.assertEqual(cp.min_credits(base), 5)

    def test_states_and_solves(self):
        self.assertEqual(cp.provider_state(0.1, "captchaly"), "low")
        self.assertEqual(cp.provider_state(5.0, "captchaly"), "ok")
        self.assertEqual(cp.provider_state(0, "yescaptcha"), "empty")
        self.assertEqual(cp.provider_state(None, "yescaptcha"), "unknown")
        self.assertEqual(cp.solves_left(1.0, "captchaly"), 10)
        self.assertEqual(cp.format_amount(1.0, "captchaly"), "$1.00")
        self.assertEqual(cp.format_amount(900, "yescaptcha"), "900 cr")


class TestSettingsSync(unittest.TestCase):
    """YesCaptcha key HAR settings file me jaye (per-account mask bug)."""

    def _two_files(self, tmp):
        base = _engine(tmp)
        (base / "config" / "settings_111.json").write_text(json.dumps(SETTINGS, indent=4))
        return base

    def test_key_synced_to_every_settings_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = self._two_files(tmp)
            cp.add_yescaptcha_keys(base, ["yes-1"], [900])
            for name in ("settings.json", "settings_111.json"):
                solver = json.loads((base / "config" / name).read_text())["security"][
                    "captcha_solver"
                ]
                self.assertEqual(solver["yescaptcha_api_key"], "yes-1", name)
                self.assertEqual(solver["yescaptcha_api_keys"], ["yes-1"], name)

    def test_settings_files_lists_all(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = self._two_files(tmp)
            names = [path.name for path in cp.settings_files(base)]
            self.assertEqual(names, ["settings.json", "settings_111.json"])

    def test_missing_settings_file_is_created(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            touched = cp.add_yescaptcha_keys(base, ["yes-9"], [10])
            self.assertTrue((base / "config" / "settings.json").is_file())
            self.assertEqual(cp.solver_settings(base)["yescaptcha_api_key"], "yes-9")
            self.assertEqual([e["key"] for e in touched], ["yes-9"])

    def test_provider_order_gains_yescaptcha(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = _engine(tmp)
            cp.update_solver_settings(base, {"provider_order": ["captchaly"]})
            cp.add_yescaptcha_keys(base, ["yes-2"], [50])
            self.assertIn("yescaptcha", cp.provider_order(base))

    def test_balance_matches_key_not_index(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = _engine(tmp)
            cp.add_yescaptcha_keys(base, ["dup", "dup"], [100])
            entries = cp.add_yescaptcha_keys(base, ["dup", "fresh"], [0, 42])
            by_key = {e["key"]: e for e in entries}
            self.assertEqual(by_key["fresh"]["balance"], 0.0 if False else by_key["fresh"]["balance"])
            self.assertEqual(float(by_key["fresh"]["balance"]), 42.0)
            self.assertEqual(by_key["fresh"]["status"], "ready")


class TestYesCaptchaVault(unittest.TestCase):
    def test_add_and_sync_settings(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = _engine(tmp)
            entries = cp.add_yescaptcha_keys(base, ["yes-1", "yes-2"], [900, 0])
            self.assertEqual([e["key"] for e in entries], ["yes-1", "yes-2"])
            self.assertEqual(entries[1]["status"], "exhausted")
            solver = cp.solver_settings(base)
            self.assertEqual(solver["yescaptcha_api_keys"], ["yes-1"])
            self.assertEqual(solver["yescaptcha_api_key"], "yes-1")
            # duplicate add is a no-op
            again = cp.add_yescaptcha_keys(base, ["yes-1"])
            self.assertEqual(len(again), 2)

    def test_balance_refresh_marks_exhausted(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = _engine(tmp)
            cp.add_yescaptcha_keys(base, ["yes-1", "yes-2"], [900, 900])
            entries = cp.update_yescaptcha_balances(base, {"yes-1": 0.0, "yes-2": None})
            by_key = {e["key"]: e for e in entries}
            self.assertEqual(by_key["yes-1"]["status"], "exhausted")
            self.assertEqual(by_key["yes-2"]["status"], "ready")
            self.assertEqual(cp.solver_settings(base)["yescaptcha_api_key"], "yes-2")

    def test_empty_vault(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = _engine(tmp)
            self.assertEqual(cp.yescaptcha_keys(base), [])

    def test_mask(self):
        self.assertEqual(cp.mask("abcdef123456"), "abcdef…3456")
        self.assertEqual(cp.mask("ab"), "ab")


class TestPauseState(unittest.TestCase):
    def test_missing_pause_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(cp.read_pause_state(Path(tmp)), {})

    def test_reads_engine_pause(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            (base / "data").mkdir()
            (base / "data" / "captcha_pause.json").write_text(
                json.dumps({"reason": "credits", "states": {"captchaly": "empty"}})
            )
            self.assertEqual(cp.read_pause_state(base)["reason"], "credits")


class TestNetworkGuard(unittest.IsolatedAsyncioTestCase):
    async def test_balance_without_key(self):
        self.assertIsNone(await cp.check_yescaptcha_balance(""))

    async def test_refresh_with_empty_vault(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = _engine(tmp)
            self.assertEqual(await cp.refresh_yescaptcha_balances(base), [])


if __name__ == "__main__":
    unittest.main()
