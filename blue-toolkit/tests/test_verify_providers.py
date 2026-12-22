"""Verify Guard: Captchaly pool khaali ho to bhi solver chale (YesCaptcha etc.).

Purana bug: ``_run`` sirf Captchaly ``KeyPool`` dekhta tha aur ``keys_exhausted``
bol kar ruk jata tha — YesCaptcha key hote hue bhi call hi nahi hota tha.
"""

import tempfile
import unittest
import unittest.mock
from pathlib import Path
from types import SimpleNamespace

import cogs.verify_guard as vg


class FakePool:
    def __init__(self, dry=True):
        self.dry = dry

    def exhausted(self):
        return self.dry

    def summary(self):
        return {"total_keys": 0, "usable_keys": 0}


class FakeSolver:
    def __init__(self, providers, ok=True, dry_pool=True):
        self.key_pool = FakePool(dry_pool)
        self.last_solve_error = None
        self.providers = providers
        self.ok = ok
        self.calls = 0

    def _configured_services(self):
        return list(self.providers)

    async def auto_verify(self, tries=1, page_url=None):
        self.calls += 1
        return self.ok


def fake_bot(base_dir, solver):
    return SimpleNamespace(
        base_dir=base_dir,
        config={"core": {}},
        user=SimpleNamespace(id=4242),
        username="tester",
        web_solver=solver,
        logs=[],
        log=lambda kind, msg: None,
    )


class TestProviderGate(unittest.TestCase):
    def make(self, providers, dry_pool=True):
        tmp = tempfile.mkdtemp()
        solver = FakeSolver(providers, dry_pool=dry_pool)
        cog = vg.VerifyGuard(fake_bot(Path(tmp), solver))
        return cog, solver

    def test_captchaly_empty_but_yescaptcha_present(self):
        cog, _ = self.make(["yescaptcha"])
        self.assertTrue(cog._providers_available())
        self.assertEqual(cog._configured_providers(), ["yescaptcha"])

    def test_captchaly_empty_and_nothing_else(self):
        cog, _ = self.make([])
        self.assertFalse(cog._providers_available())

    def test_captchaly_only_provider_and_pool_empty(self):
        cog, _ = self.make(["captchaly"])
        self.assertFalse(cog._providers_available())

    def test_pool_with_balance_always_ok(self):
        cog, _ = self.make([], dry_pool=False)
        self.assertTrue(cog._providers_available())


class TestRunGates(unittest.IsolatedAsyncioTestCase):
    async def test_run_uses_other_provider_instead_of_aborting(self):
        tmp = Path(tempfile.mkdtemp())
        solver = FakeSolver(["yescaptcha"], ok=True)
        cog = vg.VerifyGuard(fake_bot(tmp, solver))
        emitted = []
        with unittest.mock.patch.object(vg, "emit_event", lambda base, doc: emitted.append(doc)):
            cog._active_prompt = "pid-1"
            await cog._run("pid-1", "https://owobot.com/captcha")
        self.assertEqual(solver.calls, 1, "YesCaptcha ko call hona chahiye")
        self.assertNotIn("keys_exhausted", [e.get("event") for e in emitted])
        self.assertIn("solved", [e.get("event") for e in emitted])

    async def test_run_reports_keys_exhausted_only_when_all_dry(self):
        tmp = Path(tempfile.mkdtemp())
        solver = FakeSolver([], ok=False)
        cog = vg.VerifyGuard(fake_bot(tmp, solver))
        emitted = []
        with unittest.mock.patch.object(vg, "emit_event", lambda base, doc: emitted.append(doc)):
            cog._active_prompt = "pid-2"
            await cog._run("pid-2", "https://owobot.com/captcha")
        self.assertEqual(solver.calls, 0)
        events = [e.get("event") for e in emitted]
        self.assertIn("keys_exhausted", events)


class TestV2Helpers(unittest.TestCase):
    def test_v2_text_and_urls_from_components(self):
        payload = {
            "components": [
                {
                    "type": 17,
                    "components": [
                        {"type": 10, "content": "Please complete your captcha to verify that you are human! (2/5)"},
                        {"type": 1, "components": [
                            {"type": 2, "custom_id": "x", "url": "https://owobot.com/captcha/uuid-1", "label": "Verify"},
                        ]},
                    ],
                }
            ]
        }
        from component_v2_neura import parse_v2_message

        comps = parse_v2_message(payload)
        text = vg.v2_text(comps)
        self.assertIn("verify that you are human", text)
        self.assertEqual(vg.v2_urls(comps), ["https://owobot.com/captcha/uuid-1"])
        self.assertTrue(vg.is_verify_prompt(text, has_url=True))
