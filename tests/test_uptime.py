"""Uptime accounting + `/uptime` card."""

import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock

from PIL import Image

import uptime_tracker
from banner_panel import UPTIME_H, CANVAS_W, render_uptime_card
from uptime_tracker import UptimeTracker, format_duration, format_duration_parts


class FormatTests(unittest.TestCase):
    def test_duration_formats(self):
        self.assertEqual(format_duration(0), "0s")
        self.assertEqual(format_duration(59), "59s")
        self.assertEqual(format_duration(65), "1m 05s")
        self.assertEqual(format_duration(3725), "1h 02m 05s")
        self.assertEqual(format_duration(4 * 86400 + 7 * 3600 + 28 * 60), "4d 07h 28m")

    def test_duration_parts(self):
        parts = format_duration_parts(3725)
        self.assertEqual(parts, {"days": "00", "hours": "01", "minutes": "02", "seconds": "05"})


class TrackerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.now = [1_700_000_000.0]

    def _tracker(self):
        return UptimeTracker(self.tmp, clock=lambda: self.now[0])

    def test_running_time_accumulates_and_counts_sessions(self):
        tracker = self._tracker()
        tracker.tick(False)              # boot observation, not running
        self.assertEqual(tracker.sessions, 0)
        self.now[0] += 60
        tracker.tick(True)               # session #1 starts
        self.assertEqual(tracker.sessions, 1)
        self.now[0] += 600
        tracker.tick(True)               # +10 min online
        self.assertAlmostEqual(tracker.total_online_sec, 600.0, places=3)

    def test_stopped_time_is_not_counted(self):
        tracker = self._tracker()
        tracker.tick(True)               # running from here
        self.now[0] += 120
        tracker.tick(True)               # +120s online
        self.now[0] += 300
        tracker.tick(False)              # process went down during these 300s -> counted
        self.now[0] += 500
        tracker.tick(False)              # fully offline -> not counted
        self.assertAlmostEqual(tracker.total_online_sec, 420.0, places=3)

    def test_state_survives_restart(self):
        tracker = self._tracker()
        tracker.tick(True)
        self.now[0] += 600
        tracker.tick(True)
        reloaded = UptimeTracker(self.tmp, clock=lambda: self.now[0])
        self.assertAlmostEqual(reloaded.total_online_sec, 600.0, places=3)
        self.assertEqual(reloaded.sessions, 1)
        self.assertTrue(reloaded.path.is_file())

    def test_absurd_clock_jump_is_clamped(self):
        tracker = self._tracker()
        tracker.tick(True)
        self.now[0] += 86_400            # host suspended for a day
        tracker.tick(True)
        self.assertLessEqual(tracker.total_online_sec, 1800.0)

    def test_snapshot_shape(self):
        tracker = self._tracker()
        tracker.tick(True)
        self.now[0] += 3600
        tracker.tick(True)
        snap = tracker.snapshot(
            session_seconds=3600,
            session_started_at=self.now[0] - 3600,
            pid=123,
            running=True,
            node_id="ABC",
            build="b",
        )
        self.assertEqual(snap["session_text"], "1h 00m 00s")
        self.assertEqual(len(snap["days"]), 7)
        self.assertEqual(snap["sessions"], 1)
        self.assertTrue(0.0 <= snap["uptime_pct"] <= 100.0)
        json.dumps(snap)  # must be serialisable for feed/embed reuse


class UptimeCardTests(unittest.TestCase):
    def test_card_renders(self):
        png = render_uptime_card(
            session_text="1h 02m 05s",
            session_parts=format_duration_parts(3725),
            session_started_text="14 Dec, 14:02",
            total_text="9d 14h",
            sessions=6,
            pid=42,
            running=True,
            days=[{"label": "Mo", "fraction": 1.0}, {"label": "Tu", "fraction": 0.4}],
            uptime_pct=87.5,
            theme="candy",
            node_id="ABC",
            build="banner-1.1",
        )
        self.assertEqual(Image.open(io.BytesIO(png)).size, (CANVAS_W, UPTIME_H))

    def test_card_handles_offline_without_pid(self):
        png = render_uptime_card(running=False, pid=None, days=None)
        self.assertEqual(Image.open(io.BytesIO(png)).size, (CANVAS_W, UPTIME_H))


class BotUptimePayloadTests(unittest.TestCase):
    def test_payload_uses_manager_state(self):
        from bot import VPSControllerBot

        bot = object.__new__(VPSControllerBot)
        bot.uptime = UptimeTracker(Path(tempfile.mkdtemp()))
        bot._connection = MagicMock(user=MagicMock(id=999))
        bot.manager = MagicMock()
        bot.manager.is_running = True
        bot.manager.started_at = 1_700_000_000.0
        bot.manager.ended_at = None
        bot.manager.pid = 4321
        payload = bot.uptime_payload()
        self.assertIn("session_text", payload)
        self.assertEqual(payload["pid"], 4321)
        self.assertTrue(payload["running"])


if __name__ == "__main__":
    unittest.main()
