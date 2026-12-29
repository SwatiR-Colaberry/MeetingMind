"""STORY-004: the menu-bar app shows the activity indicator (native/macos/menubar.swift).

Reuses the STORY-002 harness (tests/test_menubar.py): the app is built into a temp folder and
started with a fake watcher that records nothing. The test plays the watcher's part by writing
<data dir>/indicator.json, and reads what the app showed from its log ("indicator shown",
"icon", "status" lines). Needs macOS with swiftc and a logged-in session.
Run with: python3 -m unittest discover -s tests -q"""
import json
import os
import re
import signal
import time
import unittest
from datetime import datetime, timedelta, timezone

import test_menubar
from test_menubar import wait_for


def stamp(seconds_ago=0.0):
    t = datetime.now(timezone.utc) - timedelta(seconds=seconds_ago)
    return t.strftime("%Y-%m-%dT%H:%M:%S.") + "%03dZ" % (t.microsecond // 1000)


class MenuBarIndicatorTest(unittest.TestCase):
    # The harness's set-up only, not its tests: subclassing it, or holding it in a module
    # variable, would make unittest run STORY-002's tests a second time.
    Harness = test_menubar.MenuBarAppTest
    setUpClass = Harness.__dict__["setUpClass"]
    tearDownClass = Harness.__dict__["tearDownClass"]
    setUp = Harness.setUp
    start = Harness.start
    stop = Harness.__dict__["stop"]
    log_text = Harness.log_text

    def write(self, state, seconds_ago=0.0, raw=None):
        os.makedirs(self.data, exist_ok=True)
        tmp = os.path.join(self.data, ".indicator.json.tmp")
        with open(tmp, "w") as f:
            f.write(raw if raw is not None else json.dumps(
                {"state": state, "since": stamp(seconds_ago), "written_at": stamp(seconds_ago)}))
        os.replace(tmp, os.path.join(self.data, "indicator.json"))

    def started(self):
        self.start()
        self.assertTrue(wait_for(lambda: "permissions: all granted" in self.log_text()),
                        self.log_text())

    def shows(self, text):
        self.assertTrue(wait_for(lambda: text in self.log_text(), timeout=10), self.log_text())

    def icons(self, after=None):
        """The icon lines setIcon logged, whole ("waveform with red dot"), in order; with
        after, only those logged after the last line containing that text."""
        text = self.log_text()
        if after is not None:
            text = text.rsplit(after, 1)[1] if after in text else ""
        return re.findall(r"icon: (.+)$", text, re.MULTILINE)

    def shows_icon(self, icon, after=None):
        self.assertTrue(wait_for(lambda: icon in self.icons(after), timeout=10), self.log_text())

    # The waveform always stays; each activity state adds a small marker to its left.

    def write_mic(self, kept, seconds_ago=0.0, pid=None):
        tmp = os.path.join(self.data, "mic.json.tmp")
        with open(tmp, "w") as f:
            json.dump({"kept": kept, "written_at": stamp(seconds_ago),
                       "pid": pid or os.getpid()}, f)
        os.replace(tmp, os.path.join(self.data, "mic.json"))

    def test_recording_says_whether_the_microphone_is_kept(self):
        # STORY-L08
        self.started()
        self.write("recording")
        self.write_mic(True)
        self.shows("status: ● Recording · mic kept")
        self.write_mic(False)
        self.shows("status: ● Recording · mic not kept")

    def test_an_old_microphone_report_never_says_kept(self):
        # STORY-L08, failure path: the recorder stopped reporting.
        self.started()
        self.write_mic(True, seconds_ago=60)
        self.write("recording")
        self.shows("status: ● Recording · mic unknown")
        self.assertNotIn("mic kept", self.log_text())

    def test_recording_shows_a_red_dot_beside_the_waveform(self):
        self.started()
        self.write("recording")
        self.shows("indicator shown: recording")
        self.shows_icon("waveform with red dot")
        self.shows("status: ● Recording")

    def test_paused_and_transcribing_are_shown(self):
        self.started()
        self.write("paused")
        self.shows("status: Paused: not recording")
        self.shows_icon("waveform with pause mark")
        self.write("transcribing")
        self.shows("status: Transcribing on this Mac")
        self.shows_icon("waveform with grey dot")

    def test_the_waveform_is_never_replaced_while_active(self):
        self.started()
        for state, marker in (("recording", "red dot"), ("paused", "pause mark"),
                              ("transcribing", "grey dot")):
            self.write(state)
            self.shows_icon("waveform with " + marker)
        for icon in self.icons(after="permissions: all granted"):
            self.assertTrue(icon == "waveform" or icon.startswith("waveform with "), icon)

    def test_indicator_goes_off_when_activity_stops(self):
        # Failure path: indicator remains on after activity stops.
        self.started()
        self.write("recording")
        self.shows("indicator shown: recording")
        self.shows_icon("waveform with red dot")
        self.write("off")
        self.shows("indicator shown: off")
        # The plain waveform, matched as a whole line: "waveform with red dot" must not count.
        self.shows_icon("waveform", after="indicator shown: off")
        after = self.log_text().rsplit("indicator shown: off", 1)[1]
        self.assertNotIn("indicator shown: recording", after)
        self.assertEqual(self.icons()[-1], "waveform")

    def test_no_marker_is_left_beside_the_warning_when_the_state_is_unknown(self):
        # Failure path: the watcher stops reporting mid-recording. The red dot must not stay
        # (it would claim a recording nobody confirms): the triangle replaces the whole icon.
        self.started()
        self.write("recording")
        self.shows_icon("waveform with red dot")
        self.write("recording", seconds_ago=60)
        self.shows("indicator shown: unknown")
        self.shows_icon("exclamationmark.triangle", after="indicator shown: unknown")
        self.assertEqual(self.icons()[-1], "exclamationmark.triangle")

    def test_a_stale_file_shows_unknown_never_off(self):
        # The watcher stopped reporting while recording: the app must not claim "off".
        self.started()
        self.write("recording")
        self.shows("indicator shown: recording")
        self.write("recording", seconds_ago=60)
        self.shows("indicator shown: unknown")
        self.shows("status: State unknown: the watcher is not reporting (see log)")

    def test_an_unreadable_file_shows_unknown(self):
        self.started()
        self.write(None, raw="{not json")
        self.shows("indicator shown: unknown (indicator.json cannot be read)")

    def test_a_leftover_file_from_a_previous_run_is_ignored_while_starting(self):
        self.env["MM_INDICATOR_STALE_S"] = "3"
        self.write("recording", seconds_ago=3600)           # last run quit without cleaning up
        self.started()
        self.assertNotIn("indicator shown: recording", self.log_text())
        self.assertNotIn("indicator shown: unknown", self.log_text())
        # After the grace period nobody has reported: unknown, not off.
        self.shows("indicator shown: unknown")

    # ---- D3: when the icon is hidden, a badge (left out of screen shares) repeats the state

    def test_badge_follows_the_state_while_the_icon_is_hidden(self):
        self.env["MM_FORCE_ICON_HIDDEN"] = "1"
        self.started()
        self.write("recording")
        self.shows("badge shown: recording")
        self.write("paused")
        self.shows("badge shown: paused")
        self.write("off")
        self.shows("badge removed (state is off)")

    def test_no_badge_while_off(self):
        self.env["MM_FORCE_ICON_HIDDEN"] = "1"
        self.started()
        self.write("off")
        self.shows("indicator shown: off")
        self.assertNotIn("badge shown", self.log_text())

    def test_no_badge_when_the_icon_can_be_seen(self):
        self.started()
        self.write("recording")
        self.shows("indicator shown: recording")
        self.assertTrue(wait_for(lambda: "icon is now" in self.log_text()), self.log_text())
        if "icon is now hidden" in self.log_text():
            self.skipTest("the icon is really hidden on this screen (notch or full menu bar)")
        self.assertNotIn("badge shown", self.log_text())

    def test_the_indicator_updates_while_the_hidden_icon_window_is_open(self):
        """The indicator and badge keep working while the hidden-icon window is open.

        Found in the STORY-004 demo: launched from a shell, with that window open (runModal),
        the timer stopped and a recording was never shown, not even on the badge; the fix
        (timer in the .common run-loop modes) made it show within 1 s. Under this test
        harness the freeze does NOT reproduce, so this test passes with or without the fix:
        it guards the behaviour, not the bug. See docs/decisions/STORY-004-indicator.md, D4.
        Shows a real window for a few seconds."""
        del self.env["MM_NO_ALERTS"]
        self.env["MM_FORCE_ICON_HIDDEN"] = "1"
        app = self.start()
        self.shows("WARNING: menu bar icon is hidden")
        time.sleep(1)                                       # the window is up
        self.write("recording")
        self.shows("indicator shown: recording")            # with the window still open
        self.shows("badge shown: recording")
        app.send_signal(signal.SIGTERM)
        self.assertEqual(app.wait(5), 0)

if __name__ == "__main__":
    unittest.main()
