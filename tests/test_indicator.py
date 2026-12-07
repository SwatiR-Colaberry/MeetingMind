"""STORY-004: the activity indicator. Run with: python3 -m unittest discover -s tests -q"""
import io
import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from meetingmind import manual_record  # noqa: E402
from meetingmind.adapters import (PAUSED, RECORDING, STOPPED, CaptureError,  # noqa: E402
                                  FakeCapture)
from meetingmind.clock import FakeClock  # noqa: E402
from meetingmind.indicator import (EVENT, Indicator, activity, current_state,  # noqa: E402
                                   indicator_path, jobs_dir, transcribing,
                                   transcription_running)
from meetingmind.runner import run_loop  # noqa: E402
from meetingmind.store import Store  # noqa: E402


class IndicatorCase(unittest.TestCase):
    def setUp(self):
        self.clock = FakeClock()
        self.store = Store(":memory:", self.clock)
        self.capture = FakeCapture()
        self.data_dir = tempfile.mkdtemp()
        self.log = io.StringIO()
        self.meeting, _ = self.store.detect_meeting("zoom", "call-1")
        self.mid = self.meeting["id"]

    def tearDown(self):
        self.store.close()

    def state(self):
        return current_state(self.store, self.capture, self.data_dir, log=self.log)

    def dead_pid(self):
        p = subprocess.Popen([sys.executable, "-c", "pass"])
        p.wait()
        return p.pid


class StateTests(IndicatorCase):
    def test_off_when_nothing_runs(self):
        self.assertEqual(self.state(), "off")

    def test_recording_when_capture_runs(self):
        self.capture.states[self.mid] = RECORDING
        self.assertEqual(self.state(), "recording")

    def test_paused_when_meeting_paused(self):
        self.store.set_status(self.mid, "paused", "capture.paused")
        self.capture.states[self.mid] = PAUSED
        self.assertEqual(self.state(), "paused")

    def test_paused_meeting_whose_audio_still_runs_shows_recording(self):
        # The audio is the truth: a stuck capture must never be shown as paused.
        self.store.set_status(self.mid, "paused", "capture.paused")
        self.capture.states[self.mid] = RECORDING
        self.assertEqual(self.state(), "recording")

    def test_transcribing_while_a_job_runs(self):
        with transcribing(self.data_dir):
            self.assertEqual(self.state(), "transcribing")
        self.assertEqual(self.state(), "off")

    def test_recording_wins_over_transcribing(self):
        self.capture.states[self.mid] = RECORDING
        with transcribing(self.data_dir):
            self.assertEqual(self.state(), "recording")

    def test_off_after_capture_stops(self):
        # Failure path: indicator remains on after activity stops.
        self.capture.states[self.mid] = RECORDING
        self.assertEqual(self.state(), "recording")
        self.capture.states[self.mid] = STOPPED
        self.assertEqual(self.state(), "off")

    def test_job_file_removed_even_if_the_job_raises(self):
        with self.assertRaises(RuntimeError):
            with transcribing(self.data_dir):
                raise RuntimeError("whisper failed")
        self.assertEqual(os.listdir(jobs_dir(self.data_dir)), [])
        self.assertEqual(self.state(), "off")

    def test_job_left_by_a_crashed_process_is_ignored_and_removed(self):
        # Failure path: a crash must not leave "transcribing" on forever.
        folder = jobs_dir(self.data_dir)
        os.makedirs(folder)
        with open(os.path.join(folder, "transcribing-crashed.json"), "w") as f:
            json.dump({"pid": self.dead_pid()}, f)
        self.assertFalse(transcription_running(self.data_dir, log=self.log))
        self.assertEqual(os.listdir(folder), [])
        self.assertIn("ended without cleaning up", self.log.getvalue())

    def test_unreadable_job_file_counts_as_running(self):
        # Cannot prove the job is over, so do not claim "off".
        folder = jobs_dir(self.data_dir)
        os.makedirs(folder)
        with open(os.path.join(folder, "transcribing-bad.json"), "w") as f:
            f.write("{not json")
        self.assertEqual(self.state(), "transcribing")
        self.assertIn("unreadable job file", self.log.getvalue())

    def test_job_file_of_unknown_kind_counts_as_recording(self):
        folder = jobs_dir(self.data_dir)
        os.makedirs(folder)
        with open(os.path.join(folder, "mystery.json"), "w") as f:
            json.dump({"pid": os.getpid()}, f)
        self.assertEqual(self.state(), "recording")
        self.assertIn("no known kind", self.log.getvalue())

    def test_recording_in_another_process_shows_recording(self):
        # Failure path: indicator does not appear when audio capture is active (the
        # `record` command captures in its own process, not the watcher's).
        with activity(self.data_dir, "recording"):
            self.assertEqual(self.state(), "recording")
        self.assertEqual(self.state(), "off")

    def test_recording_left_by_a_crashed_record_command_is_removed(self):
        folder = jobs_dir(self.data_dir)
        os.makedirs(folder)
        with open(os.path.join(folder, "recording-crashed.json"), "w") as f:
            json.dump({"pid": self.dead_pid(), "kind": "recording"}, f)
        self.assertEqual(self.state(), "off")
        self.assertEqual(os.listdir(folder), [])

    def test_job_whose_file_was_already_removed_still_ends_cleanly(self):
        # Review bug B: the file of a job run for another (now dead) process is removed by
        # the indicator; the job's own exit must not then crash with FileNotFoundError.
        with transcribing(self.data_dir, pid=self.dead_pid(), log=self.log):
            self.assertEqual(self.state(), "off")           # dead pid: its file is removed
        self.assertIn("already removed", self.log.getvalue())

    def test_unknown_activity_kind_refused(self):
        with self.assertRaises(ValueError):
            with activity(self.data_dir, "paused"):
                pass


class PublishTests(IndicatorCase):
    def setUp(self):
        super().setUp()
        self.path = indicator_path(self.data_dir)
        self.ind = Indicator(self.store, self.path, log=self.log)

    def published(self):
        with open(self.path, encoding="utf-8") as f:
            return json.load(f)

    def test_change_writes_file_and_one_audit_line(self):
        entry = self.ind.publish("recording")
        self.assertEqual(entry["event"], EVENT)
        self.assertEqual(entry["detail"], {"state": "recording", "previous": None})
        data = self.published()
        self.assertEqual(data["state"], "recording")
        self.assertEqual(data["since"], entry["recorded_at"])
        self.assertEqual(data["written_at"], entry["recorded_at"])

    def test_same_state_twice_writes_no_second_line_but_refreshes_file(self):
        self.ind.publish("recording")
        self.clock.advance(5)
        self.assertIsNone(self.ind.publish("recording"))
        self.assertEqual(len(self.store.entries(event=EVENT)), 1)
        data = self.published()
        self.assertNotEqual(data["written_at"], data["since"])

    def test_each_change_is_logged_with_state_and_time(self):
        for s in ("recording", "paused", "recording", "off"):
            self.clock.advance(1)
            self.ind.publish(s)
        lines = self.store.entries(event=EVENT)
        self.assertEqual([e["detail"]["state"] for e in lines],
                         ["recording", "paused", "recording", "off"])
        self.assertEqual([e["detail"]["previous"] for e in lines],
                         [None, "recording", "paused", "recording"])
        self.assertEqual(len({e["recorded_at"] for e in lines}), 4)

    def test_restart_with_same_state_writes_no_line(self):
        self.ind.publish("recording")
        again = Indicator(self.store, self.path, log=self.log)
        self.assertIsNone(again.publish("recording"))
        self.assertEqual(len(self.store.entries(event=EVENT)), 1)

    def test_no_meeting_details_in_the_audit_line(self):
        entry = self.ind.publish("recording")
        self.assertIsNone(entry["meeting_id"])
        self.assertEqual(set(entry["detail"]), {"state", "previous"})

    def test_unknown_state_refused(self):
        with self.assertRaises(ValueError):
            self.ind.publish("on")

    def test_unwritable_path_raises_and_logs(self):
        blocker = os.path.join(self.data_dir, "not-a-dir")
        open(blocker, "w").close()
        ind = Indicator(self.store, os.path.join(blocker, "indicator.json"), log=self.log)
        with self.assertRaises(OSError):
            ind.publish("recording")
        self.assertIn("could not write", self.log.getvalue())


class CallScript:
    """An engine whose ticks start and stop capture by a script: one entry per tick."""
    def __init__(self, capture, mid, script):
        self.capture, self.mid, self.script = capture, mid, list(script)

    def tick(self):
        if self.script:
            self.capture.states[self.mid] = self.script.pop(0)

    def shutdown(self):
        return []


class WatcherTests(IndicatorCase):
    """The watcher loop publishes the indicator after every tick (runner.run_loop)."""
    def setUp(self):
        super().setUp()
        self.path = indicator_path(self.data_dir)
        self.ind = Indicator(self.store, self.path, log=self.log)
        self.seen = []

    def show(self):
        state = current_state(self.store, self.capture, self.data_dir, log=self.log)
        self.ind.publish(state)
        self.seen.append(state)

    def watch(self, engine, ticks, show=None):
        run_loop(engine, self.capture, self.store, 0, threading.Event(),
                 max_ticks=ticks, log=self.log, show_state=show or self.show)

    def audited(self):
        return [e["detail"]["state"] for e in self.store.entries(event=EVENT)]

    def test_call_starts_and_ends(self):
        engine = CallScript(self.capture, self.mid, [STOPPED, RECORDING, RECORDING, STOPPED])
        self.watch(engine, 4)
        self.assertEqual(self.seen[:4], ["off", "recording", "recording", "off"])
        self.assertEqual(self.audited(), ["off", "recording", "off"])

    def test_quit_while_recording_ends_off(self):
        # Failure path: the indicator must not stay on after capture is stopped on quit.
        engine = CallScript(self.capture, self.mid, [RECORDING])
        self.watch(engine, 2)
        self.assertEqual(self.capture.state(self.mid), STOPPED)
        self.assertEqual(self.seen[-1], "off")
        with open(self.path) as f:
            self.assertEqual(json.load(f)["state"], "off")

    def test_failing_indicator_is_logged_once_and_the_loop_goes_on(self):
        def broken():
            raise OSError("disk full")
        engine = CallScript(self.capture, self.mid, [RECORDING, RECORDING, RECORDING])
        self.watch(engine, 3, show=broken)
        self.assertEqual(engine.script, [])          # every tick still ran
        self.assertEqual(self.log.getvalue().count("could not update the indicator"), 1)
        self.assertEqual(len(self.store.entries(event="indicator.publish_failed")), 1)


class ManualRecordTests(IndicatorCase):
    """The `record` command records in its own process; its job file makes it visible."""
    def test_indicator_on_while_recording_and_off_after(self):
        stop = threading.Event()
        seen = []

        def look_then_stop():
            # Runs inside record()'s loop, i.e. while it is recording.
            seen.append(current_state(self.store, FakeCapture(), self.data_dir, log=self.log))
            stop.set()
            return 0.0

        manual_record.record(self.store, self.capture, stop, log=self.log, poll_s=0,
                             monotonic=look_then_stop, data_dir=self.data_dir)
        # FakeCapture() above is empty: the watcher's own capture knows nothing of this call.
        self.assertIn("recording", seen)
        self.assertEqual(self.state(), "off")
        self.assertEqual(os.listdir(jobs_dir(self.data_dir)), [])

    def test_job_file_that_cannot_be_written_records_nothing_and_leaves_nothing_open(self):
        # Review bug A: the meeting was created before the job file, so a failing job file
        # left an open meeting behind. Without an indicator there is no recording (REQ-019).
        blocker = os.path.join(self.data_dir, "blocker")
        open(blocker, "w").close()
        before = len(self.store.open_meetings())
        with self.assertRaises(OSError):
            manual_record.record(self.store, self.capture, threading.Event(), log=self.log,
                                 data_dir=blocker)
        self.assertEqual(len(self.store.open_meetings()), before)
        self.assertEqual(self.capture.calls, [])           # capture never started

    def test_capture_that_cannot_start_leaves_no_job_file(self):
        self.capture.fail_start = 1
        with self.assertRaises(CaptureError):
            manual_record.record(self.store, self.capture, threading.Event(), log=self.log,
                                 data_dir=self.data_dir)
        self.assertEqual(os.listdir(jobs_dir(self.data_dir)), [])
        self.assertEqual(self.state(), "off")


if __name__ == "__main__":
    unittest.main()
