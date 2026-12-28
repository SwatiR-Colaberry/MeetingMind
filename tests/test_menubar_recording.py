"""STORY-046 (decisions Q3, Q4): Start and Stop recording from the menu bar, the app's side.

Reuses the STORY-002 harness (tests/test_menubar.py): the app is built into a temp folder and
runs with a fake python3, whose "record" only notes its arguments and waits for SIGTERM, so
nothing is recorded. A test chooses a menu item by writing <data dir>/test-menu-action
(MM_TEST_HOOKS) and answers the consent window with MM_TEST_RECORD_CHOICE.
Needs macOS with swiftc and a logged-in session.
Run with: python3 -m unittest discover -s tests -q"""
import json
import os
import signal
import sys
import unittest
from datetime import datetime, timezone

import test_menubar
from test_menubar import wait_for

sys.path.insert(0, str(test_menubar.REPO))
from meetingmind import user_requests  # noqa: E402
from meetingmind.clock import FakeClock  # noqa: E402
from meetingmind.store import Store  # noqa: E402
from test_menubar_indicator import stamp  # noqa: E402


class MenuBarRecordingTest(unittest.TestCase):
    Harness = test_menubar.MenuBarAppTest
    setUpClass = Harness.__dict__["setUpClass"]
    tearDownClass = Harness.__dict__["tearDownClass"]
    start = Harness.start
    stop = Harness.__dict__["stop"]
    log_text = Harness.log_text

    def setUp(self):
        self.Harness.setUp(self)
        self.env["MM_TEST_HOOKS"] = "1"
        self.record_file = self.args_file + ".record"

    def started(self):
        app = self.start()
        self.assertTrue(wait_for(lambda: "permissions: all granted" in self.log_text()),
                        self.log_text())
        return app

    def choose(self, action):
        with open(os.path.join(self.data, "test-menu-action"), "w") as f:
            f.write(action)
        self.shows("test hook: " + action)

    def shows(self, text, timeout=10):
        self.assertTrue(wait_for(lambda: text in self.log_text(), timeout=timeout),
                        self.log_text())

    def record_calls(self):
        try:
            with open(self.record_file) as f:
                return f.read().splitlines()
        except FileNotFoundError:
            return []

    def say(self, state, calls_using_mic=None):
        os.makedirs(self.data, exist_ok=True)
        tmp = os.path.join(self.data, ".indicator.json.tmp")
        with open(tmp, "w") as f:
            json.dump({"state": state, "since": stamp(), "written_at": stamp(),
                       "calls_using_mic": calls_using_mic}, f)
        os.replace(tmp, os.path.join(self.data, "indicator.json"))

    def say_recording(self):
        self.say("recording")
        self.shows("indicator shown: recording")

    # ---- Q6: Start only while a call app uses the microphone ---------------------------------

    def test_start_is_refused_when_no_call_app_uses_the_microphone(self):
        # Failure path (STORY-046): starting without a call.
        self.env["MM_TEST_RECORD_CHOICE"] = "both"
        self.started()
        self.say("off", calls_using_mic=[])
        self.shows("call apps using the microphone: none")
        self.choose("start")
        self.shows("Start recording refused: no call app is using the microphone")
        self.assertEqual(self.record_calls(), [])

    def test_start_works_during_a_discord_call(self):
        self.env["MM_TEST_RECORD_CHOICE"] = "mine"
        self.started()
        self.say("off", calls_using_mic=["discord"])
        self.shows("call apps using the microphone: discord")
        self.choose("start")
        self.shows("recording started from the menu (only my voice)")

    def test_start_is_allowed_when_the_watcher_cannot_tell(self):
        # Unknown is not "no call": an older watcher, or the microphone cannot be read.
        self.env["MM_TEST_RECORD_CHOICE"] = "mine"
        self.started()
        self.say("off", calls_using_mic=[])
        self.shows("call apps using the microphone: none")
        self.say("off", calls_using_mic=None)
        self.shows("call apps using the microphone: unknown")
        self.choose("start")
        self.shows("recording started from the menu (only my voice)")

    # ---- Start -------------------------------------------------------------------------------

    def test_start_both_sides_runs_the_manual_recording_tied_to_the_app(self):
        self.env["MM_TEST_RECORD_CHOICE"] = "both"
        app = self.started()
        self.choose("start")
        self.shows("recording started from the menu (both sides)")
        self.assertTrue(wait_for(lambda: self.record_calls()), self.log_text())
        args = self.record_calls()[0].split()
        self.assertEqual(args[4:7], ["record", "--platform", "other"])
        self.assertIn("--parent-pid", args)
        self.assertEqual(args[args.index("--parent-pid") + 1], str(app.pid))
        self.assertNotIn("--mic-only", args)

    def test_start_discord_call_records_it_as_discord(self):
        # STORY-L08: only a recording marked discord follows Discord's mute.
        self.env["MM_TEST_RECORD_CHOICE"] = "discord"
        self.started()
        self.choose("start")
        self.shows("recording started from the menu (both sides)")
        self.assertTrue(wait_for(lambda: self.record_calls()), self.log_text())
        args = self.record_calls()[0].split()
        self.assertEqual(args[4:7], ["record", "--platform", "discord"])
        self.assertNotIn("--mic-only", args)

    def test_start_only_my_voice_records_the_microphone_alone(self):
        self.env["MM_TEST_RECORD_CHOICE"] = "mine"
        self.started()
        self.choose("start")
        self.shows("recording started from the menu (only my voice)")
        self.assertTrue(wait_for(lambda: self.record_calls()), self.log_text())
        self.assertIn("--mic-only", self.record_calls()[0].split())

    def test_no_answer_records_nothing(self):
        # Failure path: the consent window was not answered "both" or "mine".
        self.started()
        self.choose("start")
        self.shows("Start recording cancelled; nothing recorded")
        self.assertEqual(self.record_calls(), [])

    def test_start_while_a_call_is_recording_starts_nothing(self):
        self.env["MM_TEST_RECORD_CHOICE"] = "both"
        self.started()
        self.say_recording()
        self.choose("start")
        self.shows("Start recording chosen while already recording; nothing started")
        self.assertEqual(self.record_calls(), [])

    def test_a_recording_that_cannot_start_is_reported(self):
        # Failure path: e.g. a permission is missing; the record command exits 1.
        self.env["MM_TEST_RECORD_CHOICE"] = "both"
        self.env["MM_TEST_RECORD_FAIL"] = "1"
        self.started()
        self.choose("start")
        self.shows("recording from the menu ended (exit 1)")
        self.assertNotIn("stopped by the user", self.log_text())

    # ---- Stop --------------------------------------------------------------------------------

    def test_stop_ends_the_recording_started_from_the_menu(self):
        self.env["MM_TEST_RECORD_CHOICE"] = "both"
        self.started()
        self.choose("start")
        self.assertTrue(wait_for(lambda: self.record_calls()), self.log_text())
        self.choose("stop")
        self.shows("recording from the menu ended (exit 0, stopped by the user)")
        self.assertEqual(self.record_calls()[-1], "TERM")
        self.assertFalse(os.path.exists(user_requests.requests_dir(self.data)))

    def test_stop_asks_the_watcher_to_end_a_detected_call(self):
        self.started()
        self.say_recording()
        self.choose("stop")
        self.shows("Stop recording: asked the watcher to end the call")
        folder = user_requests.requests_dir(self.data)
        names = [n for n in os.listdir(folder) if n.endswith(".json")]
        self.assertEqual(len(names), 1)
        # The watcher can read what the app wrote (the two sides share one format).
        store = Store(":memory:", FakeClock(datetime.now(timezone.utc)))
        try:
            taken = user_requests.take_requests(self.data, store)
        finally:
            store.close()
        self.assertEqual([t["action"] for t in taken], ["stop"])
        self.assertEqual(taken[0]["id"] + ".json", names[0])

    # ---- Pause and Resume (Q7) ----------------------------------------------------------------

    def test_pause_and_resume_signal_the_recording_started_from_the_menu(self):
        self.env["MM_TEST_RECORD_CHOICE"] = "both"
        self.started()
        self.choose("start")
        self.assertTrue(wait_for(lambda: self.record_calls()), self.log_text())
        self.choose("pause")
        self.shows("asked the recording started from the menu to pause")
        self.assertTrue(wait_for(lambda: self.record_calls()[-1:] == ["USR1"]),
                        self.record_calls())
        self.choose("resume")
        self.shows("asked the recording started from the menu to resume")
        self.assertTrue(wait_for(lambda: self.record_calls()[-1:] == ["USR2"]),
                        self.record_calls())
        self.assertFalse(os.path.exists(user_requests.requests_dir(self.data)))

    def test_pause_and_resume_ask_the_watcher_for_a_detected_call(self):
        self.started()
        self.say_recording()
        self.choose("pause")
        self.shows("Pause recording: asked the watcher")
        self.choose("resume")
        self.shows("Resume recording: asked the watcher")
        store = Store(":memory:", FakeClock(datetime.now(timezone.utc)))
        try:
            taken = user_requests.take_requests(self.data, store)
        finally:
            store.close()
        self.assertEqual(sorted(t["action"] for t in taken), ["pause", "resume"])

    def test_quitting_stops_the_recording_started_from_the_menu(self):
        self.env["MM_TEST_RECORD_CHOICE"] = "mine"
        app = self.started()
        self.choose("start")
        self.assertTrue(wait_for(lambda: self.record_calls()), self.log_text())
        app.send_signal(signal.SIGTERM)
        self.assertEqual(app.wait(10), 0)
        self.assertTrue(wait_for(lambda: self.record_calls()[-1:] == ["TERM"]),
                        self.record_calls())


if __name__ == "__main__":
    unittest.main()
