"""STORY-001 criterion 1: a call is detected by a call app (or browser) using the microphone.

Run with: python3 -m unittest discover -s tests -q"""
import io
import json
import subprocess
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from meetingmind import runner  # noqa: E402
from meetingmind.adapters import (AudioActivityDetector, DetectorError, FakeAlerts,  # noqa: E402
                                  FakeCapture, ProcessDetector, RECORDING, STOPPED,
                                  platform_for_bundle)
from meetingmind.clock import FakeClock  # noqa: E402
from meetingmind.engine import Engine, Settings  # noqa: E402
from meetingmind.store import Store  # noqa: E402

DISCORD = "com.hnc.Discord.helper.Renderer"


class FakeHelper:
    """Stands in for `mmcapture audio-activity`, with a clock the test moves."""

    def __init__(self):
        self.rows = []
        self.t = 1000.0
        self.fail_next = 0
        self.calls = 0

    def set(self, *rows):
        self.rows = [{"pid": 10 + i, "bundle": b, "input": i_, "output": o}
                     for i, (b, i_, o) in enumerate(rows)]

    def run(self, helper, timeout_s):
        self.calls += 1
        if self.fail_next:
            self.fail_next -= 1
            raise subprocess.TimeoutExpired(helper, timeout_s)
        return json.dumps(self.rows)

    def detector(self, **kw):
        return AudioActivityDetector("mmcapture", runner=self.run, monotonic=lambda: self.t,
                                     wall=lambda: self.t, **kw)


class BundleMappingTest(unittest.TestCase):
    def test_helpers_map_to_their_app_and_lookalikes_do_not(self):
        self.assertEqual(platform_for_bundle(DISCORD), ("discord", "com.hnc.Discord"))
        self.assertEqual(platform_for_bundle("us.zoom.xos")[0], "zoom")
        self.assertEqual(platform_for_bundle("com.microsoft.teams2")[0], "teams")
        self.assertEqual(platform_for_bundle("com.google.Chrome.helper"), ("other", "Google Chrome"))
        self.assertIsNone(platform_for_bundle("com.hnc.Discordia"))
        self.assertIsNone(platform_for_bundle("com.spotify.client"))
        self.assertIsNone(platform_for_bundle(""))


class AudioActivityDetectorTest(unittest.TestCase):
    def setUp(self):
        self.h = FakeHelper()
        self.d = self.h.detector(grace_s=60)

    def test_mic_use_by_a_call_app_is_a_call(self):
        self.h.set((DISCORD, True, True), ("com.spotify.client", False, True))
        [s] = self.d.poll()
        self.assertEqual((s.platform, s.in_call, s.call_audio), ("discord", True, True))

    def test_sound_without_a_microphone_is_not_a_call(self):
        self.h.set((DISCORD, False, True), ("com.google.Chrome.helper", False, True))
        self.assertEqual(self.d.poll(), [])       # a video, a notification sound

    def test_a_mute_keeps_the_same_call_id(self):
        self.h.set((DISCORD, True, True))
        first = self.d.poll()[0].call_id
        self.h.set((DISCORD, False, True))       # muted: input stops, others still heard
        self.h.t += 30
        [s] = self.d.poll()
        self.assertEqual(s.call_id, first)
        self.assertFalse(s.in_call)
        self.assertTrue(s.call_audio)
        self.h.set((DISCORD, True, True))
        self.h.t += 30
        self.assertEqual(self.d.poll()[0].call_id, first)

    def test_after_the_grace_period_the_next_mic_use_is_a_new_call(self):
        self.h.set((DISCORD, True, True))
        first = self.d.poll()[0].call_id
        self.h.set()
        self.h.t += 61
        self.assertEqual(self.d.poll(), [])
        self.h.set((DISCORD, True, True))
        self.h.t += 1
        self.assertNotEqual(self.d.poll()[0].call_id, first)

    def test_the_grace_period_is_per_app_when_the_settings_give_it(self):
        # STORY-046 Q5: Teams keeps the microphone on while muted, so its call closes after
        # 5 s; a browser call may have its microphone off while muted, so it keeps 60 s.
        d = self.h.detector(grace_for=Settings().end_delay_s)
        self.h.set(("com.microsoft.teams2", True, True), ("com.google.Chrome.helper", True, True))
        ids = {s.platform: s.call_id for s in d.poll()}
        self.h.set()
        self.h.t += 4
        self.assertEqual(sorted(s.platform for s in d.poll()), ["other", "teams"])
        self.h.t += 1
        self.assertEqual([s.platform for s in d.poll()], ["other"])
        self.h.set(("com.google.Chrome.helper", True, True))    # unmuted after 50 s
        self.h.t += 45
        [s] = d.poll()
        self.assertEqual(s.call_id, ids["other"])

    def test_two_platforms_at_once_are_two_calls(self):
        self.h.set((DISCORD, True, True), ("us.zoom.xos", True, True))
        self.assertEqual(sorted(s.platform for s in self.d.poll()), ["discord", "zoom"])

    def test_zoom_in_call_process_counts_even_when_muted(self):
        procs = ProcessDetector(runner=lambda _t: "  42 /Applications/zoom.us.app/x/CptHost\n")
        d = self.h.detector(processes=procs)
        self.h.set(("us.zoom.xos", False, True))
        [s] = d.poll()
        self.assertEqual((s.platform, s.in_call), ("zoom", True))

    def test_helper_failures_are_retried_then_reported(self):
        self.h.set((DISCORD, True, True))
        self.h.fail_next = 2
        self.assertEqual(len(self.d.poll()), 1)   # third attempt succeeds
        self.h.fail_next = 3
        with self.assertRaises(DetectorError):
            self.d.poll()

    def test_garbled_output_is_a_detector_error(self):
        d = AudioActivityDetector("mmcapture", runner=lambda *_: '{"not": "a list"}', retries=0)
        with self.assertRaises(DetectorError):
            d.poll()


class EngineWithMicDetectionTest(unittest.TestCase):
    """The whole of criterion 1: a call starts -> detected -> capture begins; ends -> stops."""

    def test_discord_call_is_detected_captured_and_ended(self):
        h = FakeHelper()
        clock = FakeClock()
        store = Store(":memory:", clock)
        self.addCleanup(store.close)
        capture = FakeCapture()
        engine = Engine(store, h.detector(grace_s=60), capture, FakeAlerts(),
                        Settings(excluded_apps=()))    # opted in: Discord is off by default

        h.set((DISCORD, False, False))          # Discord open, no call
        engine.tick()
        self.assertEqual(store.meetings(), [])

        h.set((DISCORD, True, True))            # joins a voice channel
        engine.tick()
        [m] = store.open_meetings()
        self.assertEqual(m["platform"], "discord")
        self.assertEqual(capture.state(m["id"]), RECORDING)
        events = [e["event"] for e in store.entries(m["id"])]
        self.assertIn("consent.verified", events)
        self.assertIn("capture.started", events)

        h.set((DISCORD, False, False))          # leaves the call
        for _ in range(15):
            h.t += 5
            clock.advance(5)
            engine.tick()
        self.assertEqual(store.open_meetings(), [])
        self.assertEqual(capture.state(m["id"]), STOPPED)
        self.assertEqual(store.verify(), [])


class DiscordManualOnlyTest(unittest.TestCase):
    def test_an_always_on_muted_discord_room_is_never_recorded_by_default(self):
        h = FakeHelper()
        store = Store(":memory:", FakeClock())
        self.addCleanup(store.close)
        capture = FakeCapture()
        engine = Engine(store, h.detector(), capture, FakeAlerts())
        h.set((DISCORD, True, True))            # muted in a voice room: input still running
        for _ in range(3):
            engine.tick()
        self.assertEqual(store.meetings(), [])
        h.set((DISCORD, True, True), ("us.zoom.xos", True, True))   # a Zoom call meanwhile
        engine.tick()
        self.assertEqual([m["platform"] for m in store.open_meetings()], ["zoom"])


class ChooseDetectorTest(unittest.TestCase):
    def test_falls_back_to_the_process_list_and_says_so(self):
        log = io.StringIO()
        d = runner.choose_detector("/nonexistent/mmcapture", log=log)
        self.assertIsInstance(d, ProcessDetector)
        self.assertIn("unavailable", log.getvalue())


if __name__ == "__main__":
    unittest.main()


class ReviewFindingsTest(unittest.TestCase):
    """Found in the STORY-001 close-out review."""

    def test_restart_mid_call_resumes_the_same_meeting(self):
        h = FakeHelper()
        clock = FakeClock()
        store = Store(":memory:", clock)
        self.addCleanup(store.close)
        capture = FakeCapture()
        h.set(("us.zoom.xos", True, True))
        Engine(store, h.detector(), capture, FakeAlerts()).tick()
        [before] = store.open_meetings()
        # MeetingMind restarts during the call: a new detector and engine, same store.
        h.t += 5
        clock.advance(5)
        d2 = h.detector(open_calls={m["platform"]: m["call_id"] for m in store.open_meetings()})
        engine2 = Engine(store, d2, capture, FakeAlerts())
        for _ in range(15):
            h.t += 5
            clock.advance(5)
            engine2.tick()
        self.assertEqual([m["id"] for m in store.open_meetings()], [before["id"]])
        self.assertEqual(len(store.meetings()), 1)

    def test_a_list_of_non_objects_is_a_detector_error(self):
        d = AudioActivityDetector("mmcapture", runner=lambda *_: "[1, 2]", retries=0)
        with self.assertRaises(DetectorError):
            d.poll()
