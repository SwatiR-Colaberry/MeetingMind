"""STORY-046 (decision Q3): Start and Stop recording from the menu bar, the watcher's side.

- The watcher leaves a manual recording (the record command's own meeting) alone: before this,
  it ended that meeting after end_silence_s while the other process was still recording.
- A "stop" request from the app ends the detected call now, keeps its audio, and the call is
  not picked up again while the user is still in it.
- Requests are taken once; stale, unreadable and unknown ones never act.
Run with: python3 -m unittest discover -s tests -q"""
import io
import json
import os
import shutil
import sys
import tempfile
import threading
import unittest
from datetime import timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from meetingmind import user_requests  # noqa: E402
from meetingmind.adapters import CallSignal, RECORDING, STOPPED  # noqa: E402
from meetingmind.manual_record import is_manual, manual_call_id  # noqa: E402
from meetingmind.runner import handle_requests, watch_parent  # noqa: E402

from test_detection_engine import EngineCase  # noqa: E402


class ManualMeetingIsLeftAloneTests(EngineCase):
    def test_the_watcher_does_not_end_a_manual_recording(self):
        # Failure path (the bug): no call signal for it, so after 60 s the watcher ended it.
        meeting, _ = self.store.detect_meeting("other", manual_call_id())
        self.run_for(300)
        self.assertIsNone(self.store.meeting(meeting["id"])["ended_at"])
        self.assertNotIn("meeting.ended", self.events(meeting["id"]))

    def test_a_detected_call_still_ends_after_the_silence(self):
        meeting = self.start_call()
        self.detector.signals = []
        self.run_for(120)
        self.assertIsNotNone(self.store.meeting(meeting["id"])["ended_at"])

    def test_is_manual(self):
        self.assertTrue(is_manual({"call_id": manual_call_id()}))
        self.assertFalse(is_manual({"call_id": "zoom-1796821609235"}))
        self.assertFalse(is_manual({"call_id": None}))


class StopByUserTests(EngineCase):
    def test_stop_ends_the_detected_call_now_and_keeps_its_audio(self):
        meeting = self.start_call()
        self.assertEqual(self.capture.state(meeting["id"]), RECORDING)
        self.assertEqual(self.engine.stop_by_user(), [meeting["id"]])
        self.assertEqual(self.capture.state(meeting["id"]), STOPPED)
        self.assertEqual(self.capture.discarded, [])            # kept, unlike "not a meeting"
        ended = self.store.meeting(meeting["id"])
        self.assertIsNotNone(ended["ended_at"])
        self.assertEqual(ended["status"], "processing")         # its transcript is finished
        stopped = self.store.entries(meeting["id"], "capture.stopped")
        self.assertEqual([e["detail"]["reason"] for e in stopped], ["stopped by the user"])
        reason = self.store.entries(meeting["id"], "meeting.ended")[0]["detail"]["reason"]
        self.assertEqual(reason, "stopped by user")

    def test_the_call_is_not_picked_up_again_while_the_user_is_still_in_it(self):
        meeting = self.start_call()
        self.engine.stop_by_user()
        self.run_for(120)                                       # still in the Zoom call
        self.assertEqual(self.store.open_meetings(), [])
        self.assertEqual(self.capture.active(), [])
        self.assertEqual(self.capture.state(meeting["id"]), STOPPED)

    def test_the_next_call_is_detected_again(self):
        self.start_call()
        self.engine.stop_by_user()
        self.detector.signals = []                              # left the call
        self.engine.tick()
        nxt = self.start_call(CallSignal("zoom", "call-2", "zoom.us", in_call=True))
        self.assertIsNotNone(nxt)
        self.assertEqual(self.capture.state(nxt["id"]), RECORDING)

    def test_stop_leaves_a_manual_recording_to_its_own_process(self):
        manual, _ = self.store.detect_meeting("other", manual_call_id())
        self.assertEqual(self.engine.stop_by_user(), [])
        self.assertIsNone(self.store.meeting(manual["id"])["ended_at"])

    def test_stop_with_nothing_recording_does_nothing(self):
        self.assertEqual(self.engine.stop_by_user(), [])


class RequestFilesTests(EngineCase):
    def setUp(self):
        super().setUp()
        self.data = tempfile.mkdtemp(prefix="mm-requests-")
        self.addCleanup(shutil.rmtree, self.data, True)
        self.log = io.StringIO()

    def folder(self):
        return user_requests.requests_dir(self.data)

    def files(self, sub=""):
        try:
            return sorted(os.listdir(os.path.join(self.folder(), sub)))
        except FileNotFoundError:
            return []

    def handle(self):
        return handle_requests(self.engine, self.store, self.data, log=self.log,
                               now=self.clock.now())

    def test_a_stop_request_ends_the_call_and_is_audited_once(self):
        meeting = self.start_call()
        req = user_requests.write_request(self.data, "stop", now=self.clock.now())
        done = self.handle()
        self.assertEqual(done, [{"id": req["id"], "action": "stop", "ended": [meeting["id"]]}])
        self.assertEqual(self.files(), [])                       # taken: never acted on twice
        self.assertEqual(self.handle(), [])
        lines = self.store.entries(event="user.stop_requested")
        self.assertEqual(len(lines), 1)
        self.assertEqual(lines[0]["detail"]["ended"], [meeting["id"]])
        self.assertIn("Stop recording chosen in the menu: ended", self.log.getvalue())

    def test_the_same_request_twice_writes_one_audit_line(self):
        self.start_call()
        req = user_requests.write_request(self.data, "stop", now=self.clock.now())
        with open(os.path.join(self.folder(), req["id"] + ".json")) as f:
            body = f.read()
        self.handle()
        with open(os.path.join(self.folder(), req["id"] + ".json"), "w") as f:
            f.write(body)                                         # delivered a second time
        self.handle()
        self.assertEqual(len(self.store.entries(event="user.stop_requested")), 1)

    def test_a_stop_with_nothing_recording_says_so(self):
        user_requests.write_request(self.data, "stop", now=self.clock.now())
        self.assertEqual(self.handle()[0]["ended"], [])
        self.assertIn("no detected call to act on", self.log.getvalue())

    def test_a_stop_for_a_terminal_recording_tells_the_user_it_did_not_stop(self):
        # Review finding: a `meetingmind record` run in a terminal shows the red dot, so the
        # menu offers Stop; the watcher cannot stop that process, and only logged it. The user
        # must be told, not left believing it stopped.
        manual, _ = self.store.detect_meeting("discord", manual_call_id())
        user_requests.write_request(self.data, "stop", now=self.clock.now())
        self.assertEqual(self.handle()[0]["ended"], [])
        self.assertIsNone(self.store.meeting(manual["id"])["ended_at"])
        [shown] = [a for a in self.alerts.shown if a["kind"] == "recorded_elsewhere"]
        self.assertEqual(shown["meeting_id"], manual["id"])
        self.assertIn("Ctrl+C", shown["message"])
        line = self.store.entries(event="user.stop_requested")[0]
        self.assertEqual(line["detail"]["not_ended"], [manual["id"]])

    def test_an_old_request_is_dropped_and_never_stops_a_later_call(self):
        # Failure path: clicked while the watcher was down; a call starts later.
        user_requests.write_request(self.data, "stop",
                                    now=self.clock.now() - timedelta(seconds=120))
        meeting = self.start_call()
        self.assertEqual(self.handle(), [])
        self.assertEqual(self.capture.state(meeting["id"]), RECORDING)
        self.assertEqual(self.files(), [])
        expired = self.store.entries(event="user.request_expired")
        self.assertEqual(len(expired), 1)
        self.assertEqual(expired[0]["status"], "error")

    def test_an_unreadable_request_is_set_aside_not_looped_on(self):
        os.makedirs(self.folder())
        with open(os.path.join(self.folder(), "x.json"), "w") as f:
            f.write("{not json")
        meeting = self.start_call()
        self.assertEqual(self.handle(), [])
        self.assertEqual(self.handle(), [])
        self.assertEqual(self.files("bad"), ["x.json"])
        self.assertEqual(self.capture.state(meeting["id"]), RECORDING)
        self.assertEqual(len(self.store.entries(event="user.request_rejected")), 1)

    def test_an_unknown_action_is_set_aside(self):
        os.makedirs(self.folder())
        with open(os.path.join(self.folder(), "y.json"), "w") as f:
            json.dump({"id": "y", "action": "delete-everything",
                       "requested_at": "2026-11-30T14:00:00.000Z"}, f)
        self.assertEqual(self.handle(), [])
        self.assertEqual(self.files("bad"), ["y.json"])

    def test_no_folder_means_no_requests(self):
        self.assertEqual(self.handle(), [])

    def test_writing_an_unknown_action_is_refused(self):
        with self.assertRaises(ValueError):
            user_requests.write_request(self.data, "rewind")


class CallsUsingTheMicTests(unittest.TestCase):
    """Q6: the watcher tells the menu which call apps have the microphone running, so Start
    recording is offered only during a call. Discord counts, though it is never auto-detected."""

    def test_the_call_apps_on_the_mic_are_known_after_a_poll(self):
        from test_audio_activity_detector import DISCORD, FakeHelper
        helper = FakeHelper()
        d = helper.detector()
        self.assertIsNone(d.mic_platforms)                      # nothing read yet
        helper.set((DISCORD, True, False), ("com.spotify.client", True, True))
        d.poll()
        self.assertEqual(d.mic_platforms, ["discord"])          # not Spotify
        helper.set((DISCORD, False, True))                      # output only: not on the mic
        d.poll()
        self.assertEqual(d.mic_platforms, [])

    def test_a_failed_reading_means_unknown_not_none(self):
        # Failure path: "no call" must not be claimed when the microphone cannot be read.
        from meetingmind.adapters import DetectorError
        from test_audio_activity_detector import DISCORD, FakeHelper
        helper = FakeHelper()
        d = helper.detector(retries=0)
        helper.set((DISCORD, True, False))
        d.poll()
        helper.fail_next = 1
        with self.assertRaises(DetectorError):
            d.poll()
        self.assertIsNone(d.mic_platforms)

    def test_the_indicator_file_carries_them(self):
        from meetingmind.clock import FakeClock
        from meetingmind.indicator import Indicator
        from meetingmind.store import Store
        folder = tempfile.mkdtemp(prefix="mm-ind-")
        self.addCleanup(shutil.rmtree, folder, True)
        path = os.path.join(folder, "indicator.json")
        store = Store(":memory:", FakeClock())
        self.addCleanup(store.close)
        ind = Indicator(store, path, log=io.StringIO())
        ind.publish("off", calls_using_mic=["discord"])
        with open(path) as f:
            self.assertEqual(json.load(f)["calls_using_mic"], ["discord"])
        ind.publish("off")
        with open(path) as f:
            self.assertIsNone(json.load(f)["calls_using_mic"])
        self.assertEqual(len(store.entries(event="indicator.changed")), 1)   # not audited


class WatchParentTests(unittest.TestCase):
    def test_the_recording_stops_once_the_app_is_gone(self):
        alive = [True]
        stop = threading.Event()
        log = io.StringIO()
        watch_parent(lambda: alive[0], stop, every_s=0.01, log=log)
        self.assertFalse(stop.wait(0.1))
        alive[0] = False
        self.assertTrue(stop.wait(2))
        self.assertIn("parent gone", log.getvalue())

    def test_without_a_parent_nothing_is_watched(self):
        self.assertIsNone(watch_parent(None, threading.Event()))


if __name__ == "__main__":
    unittest.main()
