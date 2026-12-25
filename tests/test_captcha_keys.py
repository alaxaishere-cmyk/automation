"""Tests for the shared "unlimited Captchaly keys" pool."""

import asyncio
import json
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BT = ROOT / "blue-toolkit"
for path in (str(ROOT), str(BT)):
    if path not in sys.path:
        sys.path.insert(0, path)

from modules.captcha_keys import KeyPool, mask_key  # noqa: E402

KEY_A = "CP_aaaaaaaaaaaaaaaaaaaaaaaaaaaaaa01"
KEY_B = "CP_bbbbbbbbbbbbbbbbbbbbbbbbbbbbbb02"
KEY_C = "CP_cccccccccccccccccccccccccccccc03"


def write_settings(base: Path, key: str) -> None:
    cfg = base / "config"
    cfg.mkdir(parents=True, exist_ok=True)
    (cfg / "settings.json").write_text(
        json.dumps(
            {
                "security": {
                    "captcha_solver": {
                        "service": "captchaly",
                        "enabled": True,
                        "captchaly_api_key": key,
                    }
                }
            },
            indent=2,
        )
        + "\n"
    )


class KeyPoolTests(unittest.TestCase):
    def test_bootstraps_from_settings(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            write_settings(base, KEY_A)
            pool = KeyPool(base)
            self.assertEqual([e["key"] for e in pool.entries], [KEY_A])
            self.assertEqual(pool.current()["key"], KEY_A)

    def test_exhausted_key_switches_and_writes_settings(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            write_settings(base, KEY_A)
            pool = KeyPool(base)
            pool.add_keys([KEY_B, KEY_C])
            pool.set_balance(KEY_A, 0.0109)
            pool.set_balance(KEY_B, 0.1)
            pool.set_balance(KEY_C, 0.1)
            pool.set_active(KEY_A)

            pool.mark_exhausted(KEY_A, "insufficient")
            current = pool.current()

            self.assertEqual(current["key"], KEY_B)
            settings = json.loads((base / "config" / "settings.json").read_text())
            self.assertEqual(
                settings["security"]["captcha_solver"]["captchaly_api_key"], KEY_B
            )
            pool_file = json.loads((base / "config" / "captchaly_keys.json").read_text())
            statuses = {e["key"]: e["status"] for e in pool_file["keys"]}
            self.assertEqual(statuses[KEY_A], "exhausted")
            self.assertEqual(statuses[KEY_B], "active")

    def test_all_keys_exhausted(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            write_settings(base, KEY_A)
            pool = KeyPool(base)
            pool.add_keys([KEY_B])
            for key in (KEY_A, KEY_B):
                pool.mark_exhausted(key, "insufficient")
            self.assertTrue(pool.exhausted())
            self.assertIsNone(pool.current())
            summary = pool.summary()
            self.assertEqual(summary["usable_keys"], 0)
            self.assertEqual(summary["total_keys"], 2)

    def test_mask_key(self):
        self.assertTrue(mask_key(KEY_A).endswith(KEY_A[-4:]))
        self.assertNotIn(KEY_A[6:-4], mask_key(KEY_A))

    def test_summary_reports_solves_left(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            write_settings(base, KEY_A)
            pool = KeyPool(base)
            pool.set_balance(KEY_A, 0.1, email="someone@example.com")
            summary = pool.summary()
            self.assertEqual(summary["active_email"], "someone@example.com")
            self.assertGreater(summary["solves_left"], 10)


class _FakeBot:
    def __init__(self, base: Path, key: str):
        self.base_dir = str(base)
        self.config = {
            "security": {
                "captcha_solver": {
                    "service": "captchaly",
                    "enabled": True,
                    "captchaly_api_key": key,
                }
            }
        }
        self.username = "acc_1"
        self.logs = []
        self.user = type("U", (), {"id": 1})()

    def log(self, level, message):
        self.logs.append((level, message))


class InstantSwitchTests(unittest.TestCase):
    # web_solver imports core.state, which opens ``data/neura_history.db``
    # relative to the CWD -> run these tests inside a throwaway working dir.
    def setUp(self):
        self._cwd = os.getcwd()
        self._workdir = tempfile.mkdtemp()
        os.makedirs(os.path.join(self._workdir, "data"), exist_ok=True)
        os.chdir(self._workdir)

    def tearDown(self):
        os.chdir(self._cwd)
        shutil.rmtree(self._workdir, ignore_errors=True)

    def test_solver_switches_key_without_sleeping(self):
        from modules.web_solver import WebSolver

        async def runner():
            with tempfile.TemporaryDirectory() as tmp:
                base = Path(tmp)
                write_settings(base, KEY_A)
                bot = _FakeBot(base, KEY_A)
                solver = WebSolver(bot)
                solver.key_pool = KeyPool(base)
                solver.key_pool.add_keys([KEY_B])
                # NOTE: provider gate pauses at <= 2 solves left (0.20 USD),
                # so rotation is exercised with healthy balances.
                solver.key_pool.set_balance(KEY_A, 0.35)
                solver.key_pool.set_balance(KEY_B, 1.0)

                async def _no_refresh(stale_after=120.0, force=False):
                    return None

                solver.key_pool.refresh = _no_refresh

                used = []

                async def fake_attempt(service_name, attempt, page_url=None):
                    key = solver.service.api_key
                    used.append(key)
                    if key == KEY_A:
                        solver.last_solve_error = "insufficient"
                        return False
                    solver.last_solve_error = None
                    return True

                solver._attempt_solve = fake_attempt

                ok = await solver.auto_verify(1, page_url="https://owobot.com/captcha/x")

                self.assertTrue(ok)
                self.assertEqual(used, [KEY_A, KEY_B])
                self.assertEqual(solver.key_pool.get(KEY_A)["status"], "exhausted")
                settings = json.loads((base / "config" / "settings.json").read_text())
                self.assertEqual(
                    settings["security"]["captcha_solver"]["captchaly_api_key"], KEY_B
                )
                # Exactly one attempt per key -> no wasted retries on a dead key.
                self.assertEqual(len(used), 2)

        asyncio.run(runner())

    def test_solver_reports_keys_exhausted(self):
        from modules.web_solver import WebSolver

        async def runner():
            with tempfile.TemporaryDirectory() as tmp:
                base = Path(tmp)
                write_settings(base, KEY_A)
                bot = _FakeBot(base, KEY_A)
                solver = WebSolver(bot)
                solver.key_pool = KeyPool(base)

                async def _no_refresh(stale_after=120.0, force=False):
                    return None

                solver.key_pool.refresh = _no_refresh

                async def fake_attempt(service_name, attempt, page_url=None):
                    solver.last_solve_error = "insufficient"
                    return False

                solver._attempt_solve = fake_attempt

                ok = await solver.auto_verify(1)
                self.assertFalse(ok)
                self.assertEqual(solver.last_solve_error, "keys_exhausted")
                self.assertTrue(solver.key_pool.exhausted())

        asyncio.run(runner())


if __name__ == "__main__":
    unittest.main()
