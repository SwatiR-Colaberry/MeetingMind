"""STORY-046 criteria 2 and 3 (decision Q7): the user pauses recording, then resumes it, and it
goes on in the same meeting from where it left off. Both kinds of recording:

- a call the watcher detected (a "pause" / "resume" request from the menu, like Stop);
- a recording started from the menu (the record command; the app sends SIGUSR1 / SIGUSR2).

Failure paths: forgetting to resume (one reminder after 5 minutes, P1), a pause that does
not take (stops instead: never "paused" while audio is kept), a resume that fails (stays
paused and says so), and a recording in a terminal the menu cannot pause.
Run with: python3 -m unittest discover -s tests -q"""
import io
import os
import shutil
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from queue import SimpleQueue

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from meetingmind import manual_record, user_requests  # noqa: E402
from meetingmind.adapters import (CaptureError, CallSignal, FakeAlerts, FakeCapture,  # noqa: E402
                                  PAUSED, RECORDING, STOPPED)
from meetingmind.clock import FakeClock  # noqa: E402
from meetingmind.indicator import (PAUSED_STATE, RECORDING_STATE, current_state,  # noqa: E402
                                   running_activities)
from meetingmind.runner import handle_requests  # noqa: E402
from meetingmind.store import Store  # noqa: E402

from test_detection_engine import EngineCase  # noqa: E402


class DetectedCallPauseTests(EngineCase):
    def setUp(self):
        super().setUp()
        self.data = tempfile.mkdtemp(prefix="mm-pause-")
        self.addCleanup(shutil.rmtree, self.data, True)
        self.log = io.StringIO()

    def request(self, action):
        user_requests.write_request(self.data, action, now=self.clock.now())
        return handle_requests(self.engine, self.store, self.data, log=self.log,
                               now=self.clock.now())[0]

    def test_pause_stops_recording_until_resumed(self):
        # Criterion 2.
        meeting = self.start_call()
        self.assertEqual(self.request("pause")["paused"], [meeting["id"]])
        self.assertEqual(self.capture.state(meeting["id"]), PAUSED)
        self.assertEqual(current_state(self.store, self.capture, self.data), PAUSED_STATE)
        self.run_for(120)                         # the call goes on; nothing resumes it
        self.assertEqual(self.capture.state(meeting["id"]), PAUSED)
        [gap] = self.store.gaps(meeting["id"], open_only=True)
        self.assertEqual((gap["cause"], gap["caused_by"]),
                         ("user", "paused by the user from the menu"))

    def test_resume_goes_on_in_the_same_meeting_from_where_it_left_off(self):
        # Criterion 3 (Trust): one meeting, one closed gap where the pause was.
        meeting = self.start_call()
        self.request("pause")
        self.run_for(30)
        self.assertEqual(self.request("resume")["resumed"], [meeting["id"]])
        self.assertEqual(self.capture.state(meeting["id"]), RECORDING)
        self.assertEqual(len(self.store.meetings()), 1)
        [gap] = self.store.gaps(meeting["id"])
        self.assertIsNotNone(gap["ended_at"])
        self.assertEqual(self.store.meeting(meeting["id"])["status"], "capturing")
        self.assertEqual(self.capture.calls[-2:], ["pause", "resume"])     # not a new start
        self.assertEqual(self.events(meeting["id"])[-2:], ["capture.paused", "capture.resumed"])

    def test_pausing_twice_opens_one_gap(self):
        meeting = self.start_call()
        self.request("pause")
        self.assertEqual(self.request("pause")["paused"], [])
        self.assertEqual(len(self.store.gaps(meeting["id"])), 1)

    def test_a_forgotten_pause_reminds_once_after_5_minutes(self):
        # Failure path: "User pauses transcription and forgets to resume."
        meeting = self.start_call()
        self.request("pause")
        self.run_for(295)
        self.assertNotIn("pause_reminder", self.alerts.kinds())
        self.run_for(10)
        self.run_for(600)
        self.assertEqual(self.alerts.kinds().count("pause_reminder"), 1)
        self.assertEqual(len(self.store.entries(meeting["id"], "pause.reminded")), 1)
        self.assertEqual(self.capture.state(meeting["id"]), PAUSED)    # reminded, not resumed

    def test_a_resume_that_fails_stays_paused_and_says_so(self):
        meeting = self.start_call()
        self.request("pause")

        def broken(mid):
            raise CaptureError("audio device gone")
        self.capture.resume = broken
        result = self.request("resume")
        self.assertEqual(result["resumed"], [])
        self.assertIn("audio device gone", result["failed"][0]["error"])
        self.assertEqual(self.capture.state(meeting["id"]), PAUSED)
        self.assertEqual(len(self.store.gaps(meeting["id"], open_only=True)), 1)
        self.assertIn("resume_failed", self.alerts.kinds())
        line = self.store.entries(event="user.resume_requested")[0]
        self.assertEqual(line["status"], "error")

    def test_stop_while_paused_ends_the_meeting_and_does_not_come_back(self):
        # Failure path: "User stops transcription and expects it to resume automatically."
        meeting = self.start_call()
        self.request("pause")
        self.request("stop")
        self.assertIsNotNone(self.store.meeting(meeting["id"])["ended_at"])
        self.run_for(60)                              # still in the call
        self.assertEqual(self.store.open_meetings(), [])
        self.assertEqual([g["ended_at"] is not None for g in self.store.gaps(meeting["id"])],
                         [True])

    def test_a_terminal_recording_is_not_paused_from_the_menu_and_the_user_is_told(self):
        manual, _ = self.store.detect_meeting("discord", manual_record.manual_call_id())
        result = self.request("pause")
        self.assertEqual(result["paused"], [])
        self.assertEqual(self.store.gaps(manual["id"]), [])
        [shown] = [a for a in self.alerts.shown if a["kind"] == "recorded_elsewhere"]
        self.assertIn("Not paused", shown["message"])

    def test_resume_with_nothing_paused_does_nothing(self):
        meeting = self.start_call()
        self.assertEqual(self.request("resume")["resumed"], [])
        self.assertEqual(self.capture.state(meeting["id"]), RECORDING)


class Script(threading.Event):
    """A stop event whose wait() runs the next step instead of sleeping: one step per turn of
    the record loop, then stop. Makes the loop's order of events exact."""

    def __init__(self, steps):
        super().__init__()
        self.steps = list(steps)

    def wait(self, timeout=None):
        if self.steps:
            self.steps.pop(0)()
        else:
            self.set()
        return self.is_set()


class MenuRecordingPauseTests(unittest.TestCase):
    def setUp(self):
        self.clock = FakeClock()
        self.store = Store(":memory:", self.clock)
        self.addCleanup(self.store.close)
        self.capture, self.alerts, self.log = FakeCapture(), FakeAlerts(), io.StringIO()
        self.data = tempfile.mkdtemp(prefix="mm-rec-pause-")
        self.addCleanup(shutil.rmtree, self.data, True)
        self.requests = SimpleQueue()
        self.seen = []

    def record(self, *steps):
        return manual_record.record(self.store, self.capture, Script(steps), log=self.log,
                                    data_dir=self.data, requests=self.requests,
                                    alerts=self.alerts, platform="other")

    def ask(self, action):
        return lambda: self.requests.put(action)

    def note(self):
        """What the menu-bar icon would show now, and whether audio is being kept."""
        def look():
            [m] = self.store.meetings()
            self.seen.append((current_state(self.store, FakeCapture(), self.data),
                              self.capture.state(m["id"])))
        return look

    def advance(self, s):
        return lambda: self.clock.advance(s)

    def test_pause_then_resume_in_the_same_meeting(self):
        # Criteria 2 and 3 for a recording started from the menu.
        ended = self.record(self.note(), self.ask("pause"), self.note(), self.ask("resume"),
                            self.note())
        self.assertEqual(self.seen, [(RECORDING_STATE, RECORDING), (PAUSED_STATE, PAUSED),
                                     (RECORDING_STATE, RECORDING)])
        self.assertEqual(len(self.store.meetings()), 1)
        [gap] = self.store.gaps(ended["id"])
        self.assertEqual(gap["cause"], "user")
        self.assertEqual(self.capture.calls, ["start", "pause", "resume", "stop"])
        self.assertIn("PAUSED", self.log.getvalue())
        self.assertIn("RECORDING again", self.log.getvalue())
        self.assertEqual(running_activities(self.data), set())       # job file gone at the end

    def test_a_forgotten_pause_reminds_once_after_5_minutes(self):
        self.record(self.ask("pause"), self.advance(299), self.advance(2), self.advance(600),
                    self.note())
        self.assertEqual(self.alerts.kinds().count("pause_reminder"), 1)
        self.assertEqual(self.seen, [(PAUSED_STATE, PAUSED)])

    def test_a_pause_that_does_not_take_stops_the_recording(self):
        self.capture.stuck = True                 # pause() returns, audio keeps recording
        ended = self.record(self.ask("pause"))
        self.assertIsNotNone(ended["ended_at"])
        self.assertEqual(self.store.gaps(ended["id"]), [])           # never "paused"
        self.assertIn("could not pause", self.log.getvalue())
        self.assertIn("capture.halt_error", [e["event"] for e in self.store.entries(ended["id"])])

    def test_a_resume_that_fails_stays_paused_and_says_so(self):
        def broken(mid):
            raise CaptureError("audio device gone")
        self.capture.resume = broken
        ended = self.record(self.ask("pause"), self.ask("resume"), self.note())
        self.assertEqual(self.seen, [(PAUSED_STATE, PAUSED)])
        self.assertIn("resume_failed", self.alerts.kinds())
        self.assertIn("still paused", self.log.getvalue())
        self.assertEqual(len(self.store.entries(ended["id"], "capture.resume_failed")), 1)

    def test_no_crash_restart_while_paused_and_resume_restarts_a_lost_helper(self):
        def helper_dies():
            [m] = self.store.meetings()
            self.capture.states[m["id"]] = STOPPED
        self.record(self.ask("pause"), helper_dies, self.advance(1), self.advance(1),
                    self.ask("resume"), self.note())
        self.assertEqual(self.capture.calls, ["start", "pause", "start", "stop"])
        self.assertEqual(self.seen, [(RECORDING_STATE, RECORDING)])
        self.assertEqual([g["cause"] for g in self.store.gaps(self.store.meetings()[0]["id"])],
                         ["user"])

    def test_resume_without_a_pause_is_said_and_changes_nothing(self):
        self.record(self.ask("resume"), self.note())
        self.assertIn("resume chosen: already recording", self.log.getvalue())
        self.assertEqual(self.seen, [(RECORDING_STATE, RECORDING)])



class RecordCommandSignalTests(unittest.TestCase):
    def test_sigusr1_pauses_and_sigusr2_resumes(self):
        import signal
        from meetingmind.runner import pause_resume_signals
        before = (signal.getsignal(signal.SIGUSR1), signal.getsignal(signal.SIGUSR2))
        self.addCleanup(signal.signal, signal.SIGUSR1, before[0])
        self.addCleanup(signal.signal, signal.SIGUSR2, before[1])
        q = pause_resume_signals()
        os.kill(os.getpid(), signal.SIGUSR1)
        os.kill(os.getpid(), signal.SIGUSR2)
        self.assertEqual([q.get(timeout=2), q.get(timeout=2)], ["pause", "resume"])
