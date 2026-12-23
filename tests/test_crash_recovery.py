"""STORY-010: audio recorded but not transcribed when MeetingMind died is filled in after the call."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import io  # noqa: E402
import os  # noqa: E402
import shutil  # noqa: E402
import tempfile  # noqa: E402
import threading  # noqa: E402
from unittest import mock  # noqa: E402

from test_post_meeting import Base, fake_transcribe, tone, write  # noqa: E402
from meetingmind import live_session, live_transcriber, manual_record, post_meeting, transcript  # noqa: E402
from meetingmind.adapters import FakeCapture, RECORDING  # noqa: E402
from meetingmind.engine import Engine, Settings  # noqa: E402
from meetingmind.live_transcriber import TranscriptionFailed  # noqa: E402
from meetingmind.store import Store, format_ts  # noqa: E402
from test_detection_engine import EngineCase  # noqa: E402
from test_live_session import InnerCapture  # noqa: E402
from meetingmind.notify import Notifier, outbox_dir  # noqa: E402
from meetingmind.transcript import make_segment  # noqa: E402


def line(start, end, text):
    return make_segment("microphone", start, end, text)


class MissingAudio(Base):
    def crashed_and_resumed(self):
        """9 s recorded; lines for 0-3 s before the crash, the resumed pass heard 6-9 s."""
        self.record("microphone", 1, tone(6), end=False)
        self.record("microphone", 2, tone(3))
        self.earlier = [line(0, 3000, "before")]
        self.save(self.earlier + [line(6000, 9000, "after")])
        self.store.audit("transcript.gap", "error", self.mid,
                         {"missing": live_session._missing(self.earlier, {"microphone": 6000})})
        self.end()

    def save(self, segments):
        transcript.save(transcript.transcript_path(self.data_dir, self.mid), self.mid,
                        segments, self.store)

    def test_the_missing_stretch_is_transcribed_and_other_lines_are_kept(self):
        self.crashed_and_resumed()
        self.assertEqual(self.job().process(self.mid)["status"], "ready")
        self.assertEqual([(s.start_ms, s.text) for s in self.saved()],
                         [(0, "before"), (3000, "microphone at 3000"), (6000, "after")])
        [done] = self.events(post_meeting.RECOVERED)
        self.assertEqual(done["detail"]["lines_added"], 1)
        self.assertEqual(done["detail"]["ranges_ms"], {"microphone": [[3000, 6000]]})

    def test_a_second_run_adds_nothing(self):
        self.crashed_and_resumed()
        job = self.job()
        job.process(self.mid)
        before = self.saved()
        path = transcript.transcript_path(self.data_dir, self.mid)
        self.assertEqual(job._recover(self.mid, path, before), before)
        self.assertEqual(len(self.calls), 1)

    def test_whisper_failing_is_retried_then_the_meeting_is_shown_as_it_is(self):
        self.crashed_and_resumed()

        def broken(pcm, source, start_ms):
            raise TranscriptionFailed("no answer")

        job = self.job(transcribe=broken)
        for _ in range(post_meeting.MAX_ATTEMPTS - 1):
            self.assertEqual(job.process(self.mid)["status"], "failed")
            self.assertEqual(self.store.meeting(self.mid)["status"], "processing")
        self.assertEqual(job.process(self.mid)["status"], "ready")
        self.assertEqual([s.text for s in self.saved()], ["before", "after"])
        self.assertEqual(len(self.events(post_meeting.RECOVER_FAILED)), post_meeting.MAX_ATTEMPTS)
        self.assertEqual(self.events(post_meeting.RECOVERED), [])

    def test_quit_then_restart_then_crash_keeps_everything(self):
        self.record("microphone", 1, tone(3))
        self.record("microphone", 2, tone(6), end=False)
        self.save([line(0, 3000, "before the quit")])
        live = live_transcriber.live_path(self.data_dir, self.mid)
        os.makedirs(os.path.dirname(live), exist_ok=True)
        transcript.save(live, self.mid, [line(0, 3000, "before the quit"),
                                         line(3000, 6000, "after the restart")], self.store)
        self.end()
        old = self.clock.now().timestamp() + 3600          # the working copy has gone quiet
        self.assertEqual(self.job(wall_time=lambda: old + 10 ** 9).process(self.mid)["status"],
                         "ready")
        self.assertEqual([s.text for s in self.saved()],
                         ["before the quit", "after the restart", "microphone at 6000"])
        self.assertFalse(os.path.exists(live))


class Killed(BaseException):
    """The app dying mid-step: no handler may swallow it."""


class RecoveryIsLogged(Base):
    def die(self, *args):
        raise Killed()

    def test_a_transcription_cut_off_by_a_crash_is_logged_when_taken_up_again(self):
        self.record("microphone", 1, tone(2))
        self.end()
        with self.assertRaises(Killed):
            self.job(transcribe=self.die).process(self.mid)
        self.assertEqual(self.events(post_meeting.RESUMED), [])
        self.assertEqual(self.job().process(self.mid)["status"], "generated")
        [e] = self.events(post_meeting.RESUMED)
        self.assertEqual(e["detail"], {"step": "transcription", "attempt": 2})

    def test_a_retry_after_an_ordinary_failure_is_not_called_a_recovery(self):
        self.record("microphone", 1, tone(2))
        self.end()

        def broken(pcm, source, start_ms):
            raise TranscriptionFailed("no answer")

        self.assertEqual(self.job(transcribe=broken).process(self.mid)["status"], "failed")
        self.assertEqual(self.job().process(self.mid)["status"], "generated")
        self.assertEqual(self.events(post_meeting.RESUMED), [])

    def test_a_voices_step_cut_off_by_a_crash_is_logged_once(self):
        self.record("system_audio", 1, tone(2))
        self.end()
        with self.assertRaises(Killed):
            self.job(diarize=self.die).process(self.mid)
        job = self.job(diarize=lambda pcm: [])
        job.finish_enrichment()
        job.finish_enrichment()
        [e] = self.events(post_meeting.RESUMED)
        self.assertEqual(e["detail"], {"step": "voices"})


class ReviewFindings(Base):
    def test_recovered_lines_that_overlap_each_other_are_all_kept(self):
        self.record("microphone", 1, tone(3))
        transcript.save(transcript.transcript_path(self.data_dir, self.mid), self.mid,
                        [line(5000, 6000, "after")], self.store)
        self.store.audit("transcript.gap", "error", self.mid,
                         {"missing": {"microphone": [0, 3000]}})
        self.end()
        self.job(transcribe=lambda pcm, src, at: [line(0, 1600, "one"), line(1500, 2900, "two")]
                 ).process(self.mid)
        self.assertEqual([s.text for s in self.saved()], ["one", "two", "after"])

    def test_missing_audio_that_cannot_be_read_is_audited(self):
        path = self.record("microphone", 1, tone(3))
        write(path, b"not audio", "wb")
        transcript.save(transcript.transcript_path(self.data_dir, self.mid), self.mid,
                        [line(0, 1000, "before")], self.store)
        self.store.audit("transcript.gap", "error", self.mid,
                         {"missing": {"microphone": [1000, 3000]}})
        self.end()
        self.job().process(self.mid)
        self.assertTrue([e for e in self.events("transcript.gap")
                         if e["detail"].get("during") == "recovery" and "part" in e["detail"]])

    def test_an_ordinary_failure_after_an_earlier_crash_is_not_logged_as_another(self):
        self.record("microphone", 1, tone(2))
        self.end()

        def die(*a):
            raise Killed()

        def broken(*a):
            raise TranscriptionFailed("no answer")

        with self.assertRaises(Killed):
            self.job(transcribe=die).process(self.mid)
        self.job(transcribe=broken).process(self.mid)
        self.job().process(self.mid)
        self.assertEqual([e["detail"]["attempt"] for e in self.events(post_meeting.RESUMED)], [2])

    def capture_with(self, inner):
        """A file database: the live pass opens its own connection on its own thread."""
        db = os.path.join(self.data_dir, "live.db")
        self.store.close()
        self.store = Store(db, self.clock)
        self.notifier = Notifier(self.store, outbox_dir(self.data_dir), log=self.log)
        self.mid = self.store.detect_meeting("zoom", "call-1")[0]["id"]

        def factory():
            return Store(db, self.clock)

        return live_session.TranscribingCapture(
            inner, self.data_dir, factory,
            lambda m: live_transcriber.LiveTranscriber(
                m, self.data_dir, fake_transcribe(self.calls), factory,
                show_indicator=False, log=self.log, window_s=3.0), log=self.log)

    def test_a_crash_just_after_a_restart_still_has_a_working_copy(self):
        inner = InnerCapture()
        cap = self.capture_with(inner)
        transcript.save(transcript.transcript_path(self.data_dir, self.mid), self.mid,
                        [line(0, 3000, "before")], self.store)
        self.record("microphone", 1, tone(3))
        cap.start(self.mid, ["microphone"])          # killed now: no new window yet
        self.assertTrue(os.path.exists(live_transcriber.live_path(self.data_dir, self.mid)))
        cap.close(timeout_s=10)

    def test_a_progress_copy_that_cannot_be_saved_is_said_and_made_from_the_audio(self):
        inner = InnerCapture()
        cap = self.capture_with(inner)
        self.record("microphone", 1, tone(4))
        with mock.patch.object(live_transcriber.LiveTranscriber, "_write_live",
                               side_effect=OSError("disk full")):
            cap.start(self.mid, ["microphone"])
            inner.emit(self.mid, "microphone", tone(4))
            cap.stop(self.mid)
            cap.close(timeout_s=10)
        self.assertEqual(len(self.events("transcript.save_failed")), 1)
        self.end()
        self.assertEqual(self.job().process(self.mid)["status"], "generated")
        self.assertTrue(self.saved())


class AbandonedRecording(EngineCase):
    """A manual recording whose own process was killed: the watcher finishes it."""

    def setUp(self):
        super().setUp()
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir)
        self.meeting, _ = self.store.detect_meeting("discord", manual_record.manual_call_id())
        self.mid = self.meeting["id"]
        consent = self.store.record_consent(self.mid, "granted", "own_voice_only", {})
        self.store.capture_started(self.mid, consent["id"], ["microphone"])

    def close(self):
        return manual_record.close_abandoned(self.store, self.capture, self.dir, log=io.StringIO())

    def test_it_is_ended_where_its_audio_stops_once(self):
        with manual_record.alive(self.dir, self.mid):
            pass                                             # the process is gone
        self.clock.advance(30)
        last = format_ts(self.clock.now())
        self.capture.last_audio_at = lambda mid: last
        self.clock.advance(600)
        self.assertEqual(self.close(), [self.mid])
        self.assertEqual(self.close(), [])
        meeting = self.store.meeting(self.mid)
        self.assertEqual((meeting["status"], meeting["ended_at"]), ("processing", last))
        self.assertEqual([g["cause"] for g in self.store.gaps(self.mid)], ["crash"])
        self.assertEqual(len(self.store.entries(self.mid, "recovery.resumed")), 1)

    def test_a_recording_still_running_is_left_alone(self):
        with manual_record.alive(self.dir, self.mid):
            self.assertEqual(self.close(), [])
        self.assertIsNone(self.store.meeting(self.mid)["ended_at"])

    def test_a_meeting_without_a_lock_file_is_left_alone(self):
        self.assertEqual(self.close(), [])

    def test_record_holds_the_lock_while_it_runs(self):
        stop, seen = threading.Event(), []

        class Watching(FakeCapture):
            def start(cap, mid, sources):
                super().start(mid, sources)
                seen.append(manual_record.close_abandoned(self.store, cap, self.dir))
                stop.set()

        manual_record.record(self.store, Watching(), stop, data_dir=self.dir, poll_s=0.01,
                             log=io.StringIO())
        self.assertEqual(seen, [[]])


class CrashGapAfterAPause(EngineCase):
    def test_the_gap_does_not_overlap_an_earlier_pause(self):
        meeting = self.start_call()
        self.clock.advance(10)
        last = format_ts(self.clock.now())
        gap = self.engine.pause(meeting["id"], "user", "test")
        self.clock.advance(60)
        self.engine.resume(gap["id"], "test")
        resumed = format_ts(self.clock.now())
        self.capture.last_audio_at = lambda mid: last       # nothing written since the resume
        self.capture.states[meeting["id"]] = "stopped"
        self.clock.advance(5)
        self.engine.tick()
        crash = [g for g in self.store.gaps(meeting["id"]) if g["cause"] == "crash"]
        self.assertEqual([g["started_at"] for g in crash], [resumed])


class CrashGap(EngineCase):
    """The gap starts when audio stopped reaching the disk, not when the app came back."""

    def crash_after(self, recorded_s, down_s):
        meeting = self.start_call()
        self.clock.advance(recorded_s)
        last = format_ts(self.clock.now())
        self.clock.advance(down_s)
        self.capture = FakeCapture()                        # the new process: nothing recording
        self.capture.last_audio_at = lambda mid: last
        self.engine = Engine(self.store, self.detector, self.capture, self.alerts, Settings())
        return meeting["id"], last

    def test_call_still_on_after_the_restart(self):
        mid, last = self.crash_after(30, 120)
        self.engine.tick()
        [gap] = self.store.gaps(mid)
        self.assertEqual((gap["cause"], gap["started_at"]), ("crash", last))
        self.assertEqual(gap["ended_at"], format_ts(self.clock.now()))
        self.assertEqual(self.capture.state(mid), RECORDING)

    def test_call_over_before_the_restart_still_records_the_gap_once(self):
        mid, last = self.crash_after(30, 600)
        self.detector.signals = []
        self.run_for(120)
        [gap] = self.store.gaps(mid)
        self.assertEqual((gap["cause"], gap["started_at"]), ("crash", last))
        self.assertIsNotNone(gap["ended_at"])
        self.assertIsNotNone(self.store.meeting(mid)["ended_at"])
        self.assertIn("gap_reminder", self.alerts.kinds())

    def test_a_time_before_the_meeting_is_not_believed(self):
        mid, _ = self.crash_after(30, 60)
        self.capture.last_audio_at = lambda _id: "2000-01-01T00:00:00.000Z"
        self.engine.tick()
        [gap] = self.store.gaps(mid)
        self.assertEqual(gap["started_at"], self.store.meeting(mid)["started_at"])


if __name__ == "__main__":
    unittest.main()
