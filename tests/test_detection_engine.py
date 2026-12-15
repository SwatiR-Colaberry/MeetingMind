"""STORY-001: meeting detection and audio capture. Run with: python3 -m unittest discover -s tests -q"""
import subprocess
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from meetingmind.adapters import (CallSignal, DetectorError, FakeAlerts, FakeCapture,  # noqa: E402
                                  FakeDetector, PAUSED, ProcessDetector, RECORDING, STOPPED,
                                  UNSUPPORTED, DENIED)
from meetingmind.clock import FakeClock  # noqa: E402
from meetingmind.engine import ConsentPending, Engine, Settings  # noqa: E402
from meetingmind.store import Store  # noqa: E402

ZOOM = CallSignal("zoom", "call-1", "zoom.us", in_call=True, call_audio=True)


class EngineCase(unittest.TestCase):
    settings = None

    def setUp(self):
        self.clock = FakeClock()
        self.store = Store(":memory:", self.clock)
        self.detector, self.capture, self.alerts = FakeDetector(), FakeCapture(), FakeAlerts()
        self.engine = Engine(self.store, self.detector, self.capture, self.alerts,
                             self.settings or Settings())

    def tearDown(self):
        self.assertEqual(self.store.verify(), [])
        self.store.close()

    def start_call(self, signal=ZOOM):
        self.detector.signals = [signal]
        self.engine.tick()
        return self.store.open_meeting(signal.platform, signal.call_id)

    def run_for(self, seconds, step=5):
        for _ in range(int(seconds // step)):
            self.clock.advance(step)
            self.engine.tick()

    def events(self, meeting_id=None):
        return [e["event"] for e in self.store.entries(meeting_id)]


class MeetingStartTests(EngineCase):
    """Given a supported platform is in use, when a meeting starts, it is detected and capture begins."""

    def test_each_supported_platform_is_detected_and_captured(self):
        for i, platform in enumerate(("zoom", "meet", "teams", "webex", "skype", "whatsapp")):
            self.detector.signals = [CallSignal(platform, "c%d" % i, platform, in_call=True)]
            self.engine.tick()
            meeting = self.store.open_meeting(platform, "c%d" % i)
            self.assertIsNotNone(meeting, platform)
            self.assertEqual(meeting["status"], "capturing", platform)
            self.assertEqual(self.capture.state(meeting["id"]), RECORDING, platform)

    def test_capture_records_microphone_and_system_audio(self):
        meeting = self.start_call()
        self.assertEqual(self.capture.sources[meeting["id"]], ["microphone", "system_audio"])

    def test_where_system_audio_is_unsupported_the_microphone_is_still_recorded(self):
        self.capture.perms["system_audio"] = UNSUPPORTED
        meeting = self.start_call()
        self.assertEqual(self.capture.sources[meeting["id"]], ["microphone"])
        started = self.store.entries(meeting["id"], "capture.started")[0]
        self.assertEqual(started["detail"]["sources"], ["microphone"])

    def test_the_user_sees_a_detection_alert(self):
        self.start_call()
        self.assertEqual(self.alerts.kinds(), ["detected"])

    def test_an_app_that_is_open_but_not_in_a_call_starts_nothing(self):
        self.detector.signals = [CallSignal("teams", "t", "MSTeams", in_call=False)]
        self.engine.tick()
        self.assertEqual(self.store.meetings(), [])
        self.assertEqual(self.capture.calls, [])


class StartTrustLineTests(EngineCase):
    """Trust: when capture starts, the log names the meeting start and the consent verification."""

    def test_capture_started_line_names_meeting_start_and_consent(self):
        meeting = self.start_call()
        self.assertEqual(self.events(meeting["id"]),
                         ["meeting.detected", "consent.verified", "capture.started"])
        consent = self.store.consents(meeting["id"])[0]
        started = self.store.entries(meeting["id"], "capture.started")[0]
        self.assertEqual(started["detail"]["meeting_started_at"], meeting["started_at"])
        self.assertEqual(started["detail"]["consent_record_id"], consent["id"])
        self.assertEqual(consent["os_permission"], "granted")
        self.assertEqual(started["status"], "ok")


class MeetingEndTests(EngineCase):
    """Given a meeting ends, when the system detects this, it stops capturing (D4)."""

    def test_capture_stops_5_seconds_after_call_audio_and_in_call_state_are_gone(self):
        # Zoom keeps the call signal while muted (CptHost), so leaving ends it at once (Q5).
        meeting = self.start_call()
        self.detector.signals = []
        self.run_for(4, step=1)
        self.assertEqual(self.capture.state(meeting["id"]), RECORDING)
        self.run_for(1, step=1)
        ended = self.store.meeting(meeting["id"])
        self.assertEqual(self.capture.state(meeting["id"]), STOPPED)
        self.assertEqual(ended["status"], "processing")
        self.assertEqual(ended["duration_s"], 5)
        self.assertEqual(self.events(meeting["id"])[-2:], ["capture.stopped", "meeting.ended"])
        self.assertEqual(self.store.entries(meeting["id"], "meeting.ended")[0]["detail"]
                         .get("reason"), "no call audio and no in-call state for 5s")

    def test_an_app_that_drops_the_mic_on_mute_keeps_its_call_for_20_seconds(self):
        # A browser call: some call sites switch the microphone off while muted, so a mute
        # of a few seconds must not end the meeting (STORY-046 Q5). The wait was 60 s; the user
        # cut it to 20 s on 2026-12-15 (a longer mute is rejoined by its meeting code).
        meeting = self.start_call(CallSignal("other", "b-1", "Google Chrome", in_call=True))
        self.detector.signals = []
        self.run_for(15)
        self.assertEqual(self.capture.state(meeting["id"]), RECORDING)
        self.detector.signals = [CallSignal("other", "b-1", "Google Chrome", in_call=True)]
        self.run_for(5)                                 # unmuted: the same meeting goes on
        self.assertEqual(self.capture.state(meeting["id"]), RECORDING)
        self.detector.signals = []
        self.run_for(20)
        self.assertEqual(self.capture.state(meeting["id"]), STOPPED)
        self.assertEqual(self.store.meeting(meeting["id"])["duration_s"], 40)

    def test_the_end_delay_is_per_app_and_must_be_positive(self):
        s = Settings()
        self.assertEqual([s.end_delay_s(p) for p in ("zoom", "teams", "other", "WhatsApp")],
                         [5, 5, 20, 20])
        with self.assertRaises(ValueError):
            Settings(end_silence_s=0)
        with self.assertRaises(ValueError):
            Settings(mute_end_silence_s=-1)

    def test_a_window_left_open_after_the_call_still_ends_it(self):
        meeting = self.start_call()
        self.detector.signals = [CallSignal("zoom", "call-1", "zoom.us", in_call=False,
                                            call_audio=False)]
        self.run_for(60)
        self.assertEqual(self.capture.state(meeting["id"]), STOPPED)

    def test_silence_while_still_in_the_call_does_not_end_it(self):
        meeting = self.start_call()
        self.detector.signals = [CallSignal("zoom", "call-1", "zoom.us", in_call=True,
                                            call_audio=False)]
        self.run_for(600)
        self.assertEqual(self.capture.state(meeting["id"]), RECORDING)

    def test_call_audio_after_the_in_call_state_is_gone_keeps_it_going(self):
        meeting = self.start_call()
        self.detector.signals = [CallSignal("zoom", "call-1", "zoom.us", in_call=False,
                                            call_audio=True)]
        self.run_for(120)
        self.assertEqual(self.capture.state(meeting["id"]), RECORDING)

    def test_capture_that_will_not_stop_is_logged_alerted_and_retried(self):
        meeting = self.start_call()
        self.capture.stuck = True
        self.detector.signals = []
        self.run_for(60)
        self.assertEqual(self.store.meeting(meeting["id"])["status"], "processing")
        self.assertEqual(len(self.store.entries(event="capture.stop_failed")), 1)
        self.assertIn("capture_stuck", self.alerts.kinds())
        stops = self.capture.calls.count("stop")
        self.capture.stuck = False
        self.run_for(5)
        self.assertGreater(self.capture.calls.count("stop"), stops)
        self.assertEqual(self.capture.state(meeting["id"]), STOPPED)


class DetectionFailureTests(EngineCase):
    def test_a_failing_detector_is_logged_once_and_leaves_running_calls_alone(self):
        meeting = self.start_call()
        self.detector.fail_next = 24     # every tick of the next two minutes fails
        self.run_for(120)
        self.assertEqual(len(self.store.entries(event="detection.failed")), 1)
        self.assertIn("detection_failed", self.alerts.kinds())
        self.assertEqual(self.capture.state(meeting["id"]), RECORDING)
        self.run_for(5)
        self.assertEqual(len(self.store.entries(event="detection.recovered")), 1)

    def test_process_detector_retries_a_timeout_then_reports_failure(self):
        attempts = []

        def timing_out(timeout_s):
            attempts.append(timeout_s)
            raise subprocess.TimeoutExpired("ps", timeout_s)

        with self.assertRaises(DetectorError):
            ProcessDetector(timing_out, timeout_s=2.0, retries=2).poll()
        self.assertEqual(attempts, [2.0, 2.0, 2.0])

    def test_process_detector_recovers_on_a_retry(self):
        outputs = [OSError("busy"), "/Applications/zoom.us.app/Contents/MacOS/zoom.us\n"
                   "/Applications/zoom.us.app/Contents/Frameworks/cpthost.app/Contents/MacOS/CptHost\n"
                   "/Applications/MSTeams.app/Contents/MacOS/MSTeams\n"]

        def flaky(timeout_s):
            out = outputs.pop(0)
            if isinstance(out, Exception):
                raise out
            return out

        signals = {s.platform: s for s in ProcessDetector(flaky).poll()}
        self.assertTrue(signals["zoom"].in_call)
        self.assertFalse(signals["teams"].in_call)


class CaptureStartFailureTests(EngineCase):
    def test_a_failed_start_is_retried_with_one_consent_record(self):
        self.capture.fail_start = 2
        meeting = self.start_call()
        self.assertEqual(meeting["status"], "detected")
        self.run_for(10)
        meeting = self.store.meeting(meeting["id"])
        self.assertEqual(meeting["status"], "capturing")
        self.assertEqual(len(self.store.entries(event="capture.start_failed")), 2)
        self.assertEqual(len(self.store.consents(meeting["id"])), 1)

    def test_start_gives_up_after_three_attempts_and_tells_the_user(self):
        self.capture.fail_start = 99
        meeting = self.start_call()
        self.run_for(60)
        self.assertEqual(self.capture.calls.count("start"), 3)
        self.assertIn("capture_failed", self.alerts.kinds())
        self.assertEqual(self.store.meeting(meeting["id"])["status"], "detected")

    def test_a_start_that_silently_records_nothing_is_caught(self):
        self.capture.start_silently_fails = True
        meeting = self.start_call()
        line = self.store.entries(meeting["id"], "capture.start_failed")[0]
        self.assertEqual(line["status"], "error")
        self.assertEqual(self.store.entries(meeting["id"], "capture.started"), [])

    def test_missing_os_permission_blocks_capture_and_is_never_worked_around(self):
        self.capture.perms["microphone"] = DENIED
        meeting = self.start_call()
        self.run_for(30)
        self.assertNotIn("start", self.capture.calls)
        refused = self.store.entries(meeting["id"], "consent.refused")
        self.assertEqual(len(refused), 1)
        self.assertEqual(refused[0]["status"], "blocked")
        self.assertIn("permission", self.alerts.kinds())


class LateJoinerTests(EngineCase):
    """C1: a late joiner pauses capture for everyone until the user confirms."""

    def test_default_setting_is_pause_and_alert(self):
        self.assertEqual(Settings().late_joiner, "pause_and_alert")
        with self.assertRaises(ValueError):
            Settings(late_joiner="ignore")

    def test_a_late_joiner_pauses_capture_opens_a_gap_and_alerts(self):
        meeting = self.start_call()
        gap = self.engine.participant_joined(meeting["id"], "Sam")
        self.assertEqual(self.capture.state(meeting["id"]), PAUSED)
        self.assertEqual(gap["cause"], "consent")
        self.assertEqual(gap["caused_by"], "Sam")
        self.assertEqual(self.store.meeting(meeting["id"])["status"], "paused")
        self.assertIn("Sam joined after the consent notice", self.alerts.shown[-1]["message"])

    def test_capture_never_resumes_on_its_own(self):
        meeting = self.start_call()
        self.engine.participant_joined(meeting["id"], "Sam")
        self.run_for(1800)
        self.assertEqual(self.capture.state(meeting["id"]), PAUSED)
        with self.assertRaises(ConsentPending):
            self.engine.resume(self.store.gaps(meeting["id"])[0]["id"], "try")

    def test_confirming_resumes_and_closes_the_gap(self):
        meeting = self.start_call()
        gap = self.engine.participant_joined(meeting["id"], "Sam")
        self.run_for(30)
        closed = self.engine.confirm_participant(meeting["id"], "Sam")
        self.assertEqual(closed["id"], gap["id"])
        self.assertIsNotNone(closed["ended_at"])
        self.assertEqual(self.capture.state(meeting["id"]), RECORDING)
        self.assertEqual(self.store.meeting(meeting["id"])["status"], "capturing")

    def test_two_late_joiners_share_one_gap_and_both_must_be_confirmed(self):
        meeting = self.start_call()
        gap = self.engine.participant_joined(meeting["id"], "Sam")
        again = self.engine.participant_joined(meeting["id"], "Ana")
        self.assertEqual(gap["id"], again["id"])
        self.assertIsNone(self.engine.confirm_participant(meeting["id"], "Sam"))
        self.assertEqual(self.capture.state(meeting["id"]), PAUSED)
        self.engine.confirm_participant(meeting["id"], "Ana")
        self.assertEqual(self.capture.state(meeting["id"]), RECORDING)

    def test_stopping_ends_capture_and_the_gap_closes_when_the_call_ends(self):
        meeting = self.start_call()
        gap = self.engine.participant_joined(meeting["id"], "Sam")
        self.engine.decline_participant(meeting["id"])
        self.assertEqual(self.capture.state(meeting["id"]), STOPPED)
        with self.assertRaises(ConsentPending):
            self.engine.confirm_participant(meeting["id"], "Sam")
        self.detector.signals = []
        self.run_for(60)
        ended = self.store.meeting(meeting["id"])
        self.assertEqual(self.store.gap(gap["id"])["ended_at"], ended["ended_at"])

    def test_a_pause_that_will_not_take_becomes_a_stop(self):
        meeting = self.start_call()
        real_pause = self.capture.pause
        self.capture.pause = lambda mid: None    # pause() returns but audio keeps recording
        self.engine.participant_joined(meeting["id"], "Sam")
        self.assertEqual(self.capture.state(meeting["id"]), STOPPED)
        self.capture.pause = real_pause
        self.engine.confirm_participant(meeting["id"], "Sam")
        self.assertEqual(self.capture.state(meeting["id"]), RECORDING)

    def test_a_late_joiner_before_capture_started_holds_the_start_until_confirmed(self):
        self.capture.fail_start = 1
        meeting = self.start_call()
        self.engine.participant_joined(meeting["id"], "Sam")
        self.run_for(30)
        self.assertNotEqual(self.capture.state(meeting["id"]), RECORDING)
        self.engine.confirm_participant(meeting["id"], "Sam")
        self.assertEqual(self.store.meeting(meeting["id"])["status"], "capturing")
        self.assertEqual(self.capture.state(meeting["id"]), RECORDING)

    def test_a_user_resume_while_consent_is_pending_stays_paused(self):
        meeting = self.start_call()
        user_gap = self.engine.pause(meeting["id"], "user", "you")
        self.engine.participant_joined(meeting["id"], "Sam")
        closed = self.engine.resume(user_gap["id"], "resumed by you")
        self.assertIsNotNone(closed["ended_at"])
        self.assertEqual(self.capture.state(meeting["id"]), PAUSED)
        self.engine.confirm_participant(meeting["id"], "Sam")
        self.assertEqual(self.capture.state(meeting["id"]), RECORDING)


class NoticeCoversLateJoinersTests(EngineCase):
    """C2: with the setting on and a meeting notice, capture continues and the notice is logged."""
    settings = Settings(late_joiner="notice_covers")

    def test_the_notice_is_relied_on_and_recorded(self):
        meeting = self.start_call()
        gap = self.engine.participant_joined(meeting["id"], "Sam",
                                             notice="Invite: this call is transcribed")
        self.assertIsNone(gap)
        self.assertEqual(self.capture.state(meeting["id"]), RECORDING)
        line = self.store.entries(meeting["id"], "consent.verified")[-1]
        self.assertEqual(line["detail"]["notice_relied_on"], "Invite: this call is transcribed")
        self.assertEqual(line["detail"]["participant"], "Sam")

    def test_without_a_notice_to_point_to_it_still_pauses(self):
        meeting = self.start_call()
        self.assertIsNotNone(self.engine.participant_joined(meeting["id"], "Sam"))
        self.assertEqual(self.capture.state(meeting["id"]), PAUSED)


class FalseDetectionTests(EngineCase):
    """D3: excluded apps are never captured; 'Not a meeting' stops and discards."""
    settings = Settings(excluded_apps=("WhatsApp",))

    def test_an_excluded_app_is_never_captured(self):
        self.detector.signals = [CallSignal("whatsapp", "w", "WhatsApp", in_call=True)]
        self.run_for(30)
        self.assertEqual(self.store.meetings(), [])
        self.assertEqual(self.capture.calls, [])

    def test_not_a_meeting_stops_discards_and_is_not_redetected(self):
        meeting = self.start_call()
        self.engine.not_a_meeting(meeting["id"])
        self.assertEqual(self.capture.state(meeting["id"]), STOPPED)
        self.assertEqual(self.capture.discarded, [meeting["id"]])
        self.assertEqual(self.store.meeting(meeting["id"])["status"], "done")
        self.run_for(30)
        self.assertEqual(len(self.store.meetings()), 1)
        self.detector.signals = []
        self.engine.tick()
        self.detector.signals = [ZOOM]
        self.engine.tick()
        self.assertEqual(len(self.store.meetings()), 2)


class RestartTests(EngineCase):
    """The engine's memory is lost on a restart; what matters must come back from the trail."""

    def restart(self, capture=None):
        self.capture = capture or self.capture
        self.engine = Engine(self.store, self.detector, self.capture, self.alerts, Settings())

    def test_a_late_joiner_still_waits_for_confirmation_after_a_restart(self):
        meeting = self.start_call()
        gap = self.engine.participant_joined(meeting["id"], "Sam")
        self.restart()
        with self.assertRaises(ConsentPending):
            self.engine.resume(gap["id"], "resume")
        self.assertEqual(self.capture.state(meeting["id"]), PAUSED)
        self.engine.confirm_participant(meeting["id"], "Sam")
        self.assertEqual(self.capture.state(meeting["id"]), RECORDING)

    def test_a_stopped_call_stays_stopped_after_a_restart(self):
        meeting = self.start_call()
        self.engine.participant_joined(meeting["id"], "Sam")
        self.engine.decline_participant(meeting["id"])
        self.restart()
        with self.assertRaises(ConsentPending):
            self.engine.confirm_participant(meeting["id"], "Sam")
        self.run_for(30)
        self.assertEqual(self.capture.state(meeting["id"]), STOPPED)

    def test_capture_lost_after_a_restart_is_a_gap_and_restarts(self):
        meeting = self.start_call()
        self.restart(FakeCapture())      # the new process's capture is not recording
        self.engine.tick()
        gaps = self.store.gaps(meeting["id"])
        self.assertEqual([(g["cause"], g["ended_at"] is not None) for g in gaps], [("crash", True)])
        self.assertIn("capture_lost", self.alerts.kinds())
        self.assertEqual(self.capture.state(meeting["id"]), RECORDING)
        self.assertEqual(self.capture.sources[meeting["id"]], ["microphone", "system_audio"])
        self.assertEqual(self.store.meeting(meeting["id"])["status"], "capturing")


class CaptureLostMidCallTests(EngineCase):
    def test_capture_that_dies_mid_call_is_never_silent(self):
        meeting = self.start_call()
        self.capture.states[meeting["id"]] = STOPPED     # the device went away
        self.capture.fail_start = 99
        self.run_for(30)
        gaps = self.store.gaps(meeting["id"])
        self.assertEqual(len(gaps), 1)
        self.assertEqual(gaps[0]["cause"], "crash")
        self.assertIsNone(gaps[0]["ended_at"])
        self.assertEqual(self.store.meeting(meeting["id"])["status"], "paused")
        self.assertEqual(len(self.store.entries(meeting["id"], "capture.resume_failed")), 3)
        self.assertEqual(self.alerts.kinds().count("capture_failed"), 1)
        self.detector.signals = []
        self.run_for(60)
        self.assertIsNotNone(self.store.gap(gaps[0]["id"])["ended_at"])

    def test_capture_that_dies_and_comes_back_closes_its_gap(self):
        meeting = self.start_call()
        self.capture.states[meeting["id"]] = STOPPED
        self.capture.fail_start = 1
        self.run_for(10)
        gap = self.store.gaps(meeting["id"])[0]
        self.assertIsNotNone(gap["ended_at"])
        self.assertEqual(self.capture.state(meeting["id"]), RECORDING)


class PlatformRecordingTests(EngineCase):
    def test_the_platforms_own_recording_changes_nothing(self):
        """H4: both run; MeetingMind has no hook into the platform's recorder."""
        meeting = self.start_call()
        self.assertEqual(self.capture.calls, ["start"])
        self.assertEqual(self.capture.state(meeting["id"]), RECORDING)


if __name__ == "__main__":
    unittest.main()


class SeparateCallsAndQuitTests(EngineCase):
    """Found on a live Zoom test, 2026-12-01: a second call after a quit was merged into the
    first meeting, and the 8 minutes without capture showed as a 1-second gap."""

    ZOOM_APP = "  612 /Applications/zoom.us.app/Contents/MacOS/zoom.us\n"

    def in_call(self, pid):
        return self.ZOOM_APP + ("  %d /Applications/zoom.us.app/Contents/Frameworks/cpthost.app"
                                "/Contents/MacOS/CptHost\n" % pid)

    def test_each_zoom_meeting_gets_its_own_call_id(self):
        first = ProcessDetector(lambda t: self.in_call(901)).poll()[0]
        second = ProcessDetector(lambda t: self.in_call(1244)).poll()[0]
        self.assertEqual((first.call_id, second.call_id), ("zoom-call-901", "zoom-call-1244"))
        self.assertTrue(first.in_call)
        idle = ProcessDetector(lambda t: self.ZOOM_APP).poll()[0]
        self.assertEqual((idle.call_id, idle.in_call), ("zoom-active", False))

    def restart(self):
        self.capture = type(self.capture)()               # a new process: nothing recording
        self.engine = Engine(self.store, self.detector, self.capture, self.alerts, Settings())

    def test_quit_opens_a_gap_at_the_moment_of_quitting(self):
        meeting = self.start_call()
        self.clock.advance(30)
        self.assertEqual(self.engine.shutdown(), [meeting["id"]])
        gap = self.store.gaps(meeting["id"], open_only=True)[0]
        self.assertEqual(gap["cause"], "quit")
        self.assertEqual(gap["started_at"], self.store._now())
        self.assertEqual(self.capture.state(meeting["id"]), PAUSED)

    def test_restart_during_the_same_call_resumes_it(self):
        meeting = self.start_call()
        self.engine.shutdown()
        self.clock.advance(20)
        self.restart()
        self.engine.tick()
        self.assertEqual(self.capture.state(meeting["id"]), RECORDING)
        self.assertEqual(self.store.meeting(meeting["id"])["status"], "capturing")
        self.assertEqual(self.store.gaps(meeting["id"], open_only=True), [])

    def test_a_new_call_after_a_quit_is_a_new_meeting_and_the_old_one_ends_honestly(self):
        old = self.start_call(CallSignal("zoom", "zoom-call-901", "zoom.us", in_call=True))
        self.clock.advance(30)
        self.engine.shutdown()
        quit_at = self.store._now()
        self.clock.advance(480)                            # 8 minutes with MeetingMind off
        self.restart()
        new = self.start_call(CallSignal("zoom", "zoom-call-1244", "zoom.us", in_call=True))
        self.assertNotEqual(new["id"], old["id"])
        self.assertEqual(self.capture.state(new["id"]), RECORDING)
        self.assertEqual(self.capture.state(old["id"]), STOPPED)   # never restarted
        self.run_for(70)
        self.assertIsNotNone(self.store.meeting(old["id"])["ended_at"])
        gap = self.store.gaps(old["id"])[0]
        self.assertEqual((gap["cause"], gap["started_at"]), ("quit", quit_at))
        self.assertIsNotNone(gap["ended_at"])
        self.assertIsNone(self.store.meeting(new["id"])["ended_at"])


class ReviewFindingsTests(EngineCase):
    """Close-out review of STORY-001, 2026-12-01."""

    def cpthost(self, pid):
        return ("  612 /Applications/zoom.us.app/Contents/MacOS/zoom.us\n  %d /Applications/zoom.us.app"
                "/Contents/Frameworks/cpthost.app/Contents/MacOS/CptHost\n" % pid)

    def test_zoom_restarting_its_call_process_mid_call_keeps_one_meeting(self):
        outputs = [self.cpthost(500), self.cpthost(812), "  612 /x/zoom.us\n", self.cpthost(900)]
        detector = ProcessDetector(lambda t: outputs.pop(0))
        ids = [detector.poll()[0].call_id for _ in range(4)]
        self.assertEqual(ids, ["zoom-call-500", "zoom-call-500", "zoom-active", "zoom-call-900"])

    def test_resuming_after_a_quit_is_never_silent(self):
        meeting = self.start_call()
        self.engine.shutdown()
        self.capture = FakeCapture()
        self.engine = Engine(self.store, self.detector, self.capture, self.alerts, Settings())
        self.engine.tick()
        self.assertEqual(self.capture.state(meeting["id"]), RECORDING)
        self.assertIn("capture_resumed", self.alerts.kinds())

    def test_shutdown_records_every_meeting_even_if_one_fails(self):
        a = self.start_call(CallSignal("zoom", "zoom-call-1", "zoom.us", in_call=True))
        self.detector.signals = [CallSignal("zoom", "zoom-call-1", "zoom.us", in_call=True),
                                 CallSignal("teams", "teams-call-2", "msteams", in_call=True)]
        self.engine.tick()
        b = self.store.open_meeting("teams", "teams-call-2")
        real_pause = self.engine.pause

        def pause(meeting_id, cause, caused_by):
            if meeting_id == a["id"]:
                raise RuntimeError("store busy")
            return real_pause(meeting_id, cause, caused_by)
        self.engine.pause = pause
        with self.assertRaises(RuntimeError):
            self.engine.shutdown()
        self.assertEqual(self.store.gaps(b["id"], open_only=True)[0]["cause"], "quit")
