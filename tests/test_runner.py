"""STORY-001: the runner that calls Engine.tick() on a timer.
Run with: python3 -m unittest discover -s tests -q"""
import io
import sys
import threading
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from meetingmind.adapters import FakeCapture  # noqa: E402
from meetingmind.clock import FakeClock  # noqa: E402
from meetingmind.runner import run_loop  # noqa: E402
from meetingmind.store import Store  # noqa: E402


class ScriptedEngine:
    def __init__(self, outcomes):
        self.outcomes = list(outcomes)
        self.ticks = 0

    def tick(self):
        self.ticks += 1
        outcome = self.outcomes.pop(0) if self.outcomes else None
        if outcome is not None:
            raise outcome

    def shutdown(self):
        return []


class RecordingEngine(ScriptedEngine):
    def __init__(self):
        super().__init__([])
        self.shut = False

    def shutdown(self):
        self.shut = True
        return ["m1"]


class RunnerTest(unittest.TestCase):
    def setUp(self):
        self.store = Store(":memory:", FakeClock())
        self.addCleanup(self.store.close)
        self.capture = FakeCapture()
        self.log = io.StringIO()

    def events(self):
        return [e["event"] for e in self.store.entries()]

    def test_ticks_until_told_to_stop(self):
        engine = ScriptedEngine([])
        ticks = run_loop(engine, self.capture, self.store, 0, threading.Event(), max_ticks=5,
                         log=self.log)
        self.assertEqual((ticks, engine.ticks), (5, 5))
        self.assertEqual(self.events(), [])

    def test_failing_tick_is_audited_once_and_the_loop_carries_on(self):
        boom = RuntimeError("database locked")
        engine = ScriptedEngine([boom, boom, boom, None])
        run_loop(engine, self.capture, self.store, 0, threading.Event(), max_ticks=5,
                 log=self.log)
        self.assertEqual(engine.ticks, 5)
        self.assertEqual(self.events(), ["engine.tick_failed", "engine.tick_recovered"])
        self.assertEqual(self.log.getvalue().count("tick failed"), 3)

    def test_says_when_capture_starts_and_stops(self):
        capture = self.capture

        class Engine:
            n = 0

            def tick(self):
                self.n += 1
                if self.n == 2:
                    capture.start("m1", ["microphone"])
                if self.n == 4:
                    capture.stop("m1")

            def shutdown(self):
                return []
        run_loop(Engine(), capture, self.store, 0, threading.Event(), max_ticks=5, log=self.log)
        lines = [l for l in self.log.getvalue().splitlines() if "capture" in l]
        self.assertEqual(lines, ["[MeetingMind] capture started for m1",
                                 "[MeetingMind] capture stopped for m1"])

    def test_a_failing_audit_trail_does_not_stop_the_loop(self):
        def broken_audit(*a, **k):
            raise RuntimeError("disk full")
        self.store.audit = broken_audit
        engine = ScriptedEngine([RuntimeError("database locked")])
        ticks = run_loop(engine, self.capture, self.store, 0, threading.Event(), max_ticks=4,
                         log=self.log)
        self.assertEqual((ticks, engine.ticks), (4, 4))
        self.assertIn("could not write the failure to the audit trail", self.log.getvalue())

    def test_quitting_stops_every_running_capture(self):
        self.capture.start("m1", ["microphone"])
        stop = threading.Event()
        stop.set()
        run_loop(ScriptedEngine([]), self.capture, self.store, 0, stop, log=self.log)
        self.assertEqual(self.capture.active(), [])
        self.assertIn("quitting", self.log.getvalue())

    def test_quitting_records_the_gap_before_stopping_capture(self):
        engine = RecordingEngine()
        stop = threading.Event()
        stop.set()
        run_loop(engine, self.capture, self.store, 0, stop, log=self.log)
        self.assertTrue(engine.shut)
        self.assertIn("m1: gap recorded from now", self.log.getvalue())


if __name__ == "__main__":
    unittest.main()
