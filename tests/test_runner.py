"""STORY-001: the runner that calls Engine.tick() on a timer.
Run with: python3 -m unittest discover -s tests -q"""
import contextlib
import io
import json
import os
import shutil
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from meetingmind import runner  # noqa: E402
from meetingmind.adapters import CaptureError, FakeCapture  # noqa: E402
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

    def test_stops_when_the_menu_bar_app_is_gone(self):
        """STORY-002: no icon, no watching. The quit gap is recorded as on Ctrl+C."""
        engine = RecordingEngine()
        self.capture.start("m1", ["microphone"])
        parent = iter([100, 100, 1])                   # the app dies before the third tick
        ticks = run_loop(engine, self.capture, self.store, 0, threading.Event(), max_ticks=10,
                         log=self.log,
                         parent_alive=runner.parent_check(100, getppid=lambda: next(parent)))
        self.assertEqual((ticks, engine.ticks), (2, 2))
        self.assertTrue(engine.shut)
        self.assertEqual(self.capture.active(), [])
        self.assertIn("parent gone", self.log.getvalue())
        self.assertEqual(self.events(), ["app.parent_gone"])

    def test_without_a_parent_pid_there_is_no_check(self):
        self.assertIsNone(runner.parent_check(None))
        ticks = run_loop(ScriptedEngine([]), self.capture, self.store, 0, threading.Event(),
                         max_ticks=3, log=self.log, parent_alive=runner.parent_check(None))
        self.assertEqual(ticks, 3)


class StartupModeTest(unittest.TestCase):
    """STORY-002 trust criterion: every start logs whether it was manual or automatic."""

    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="mm-start-")
        self.addCleanup(shutil.rmtree, self.dir, True)

    def started(self):
        store = Store(os.path.join(self.dir, "meetingmind.db"), FakeClock())
        try:
            return [e["detail"]["startup"] for e in store.entries(event="app.started")]
        finally:
            store.close()

    def run_with_failing_capture(self, *args):
        """cmd_run up to the point the audio key is read, which fails here. The start must
        already be on record by then."""
        class NoKeychain:
            def prepare(self):
                raise CaptureError("Keychain access denied")
        with mock.patch.object(runner, "_capture", lambda *_: NoKeychain()), \
                contextlib.redirect_stderr(io.StringIO()) as err:
            with self.assertRaises(CaptureError):
                runner.main(["--data-dir", self.dir, "run"] + list(args))
        return err.getvalue()

    def test_a_plain_run_is_logged_as_manual(self):
        err = self.run_with_failing_capture()
        self.assertEqual(self.started(), ["manual"])
        self.assertIn("started (manual)", err)

    def test_the_login_agent_start_is_logged_as_automatic(self):
        self.run_with_failing_capture("--startup", "automatic")
        self.assertEqual(self.started(), ["automatic"])

    def test_each_launch_gets_its_own_line(self):
        self.run_with_failing_capture("--startup", "automatic")
        self.run_with_failing_capture()
        self.assertEqual(self.started(), ["automatic", "manual"])

    def test_an_unknown_mode_is_refused_and_nothing_is_logged(self):
        with contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaises(SystemExit):
                runner.main(["--data-dir", self.dir, "run", "--startup", "boot"])
        self.assertFalse(os.path.exists(os.path.join(self.dir, "meetingmind.db")))
        store = Store(":memory:", FakeClock())
        self.addCleanup(store.close)
        with self.assertRaises(ValueError):
            runner.log_startup(store, "boot", io.StringIO())
        self.assertEqual(store.entries(event="app.started"), [])


@unittest.skipUnless(sys.platform == "darwin", "macOS capture only")
class PermissionsCommandTest(unittest.TestCase):
    """`permissions --json` is what the menu-bar app reads to say "permissions missing"."""
    FAKE = str(Path(__file__).resolve().parent / "fake_mmcapture.py")

    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="mm-perms-")
        self.addCleanup(shutil.rmtree, self.dir, True)

    def run_cmd(self, *extra, perms=None, mode="normal"):
        env = {"FAKE_MMCAPTURE_MODE": mode}
        if perms is not None:
            env["FAKE_MMCAPTURE_PERMS"] = perms
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.dict(os.environ, env), contextlib.redirect_stdout(out), \
                contextlib.redirect_stderr(err):
            code = runner.main(["--data-dir", self.dir, "--helper", self.FAKE,
                                "permissions", "--json"] + list(extra))
        return code, out.getvalue(), err.getvalue()

    def test_prints_one_json_line(self):
        code, out, _ = self.run_cmd(
            perms='{"microphone": "granted", "system_audio": "not_determined"}')
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out), {"microphone": "granted", "system_audio": "denied"})

    def test_a_helper_that_cannot_answer_is_an_error_not_a_guess(self):
        with mock.patch.object(runner.MacCapture, "permissions",
                               side_effect=CaptureError("helper timed out")):
            code, out, err = self.run_cmd()
        self.assertEqual(code, 1)
        self.assertEqual(out, "")                           # never prints "granted"
        self.assertIn("cannot check permissions: helper timed out", err)


if __name__ == "__main__":
    unittest.main()
