"""STORY-008: a transcript after the call when the live pass did not make one (REQ-085)."""
import io
import json
import math
import os
import shutil
import struct
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from meetingmind import live_transcriber, post_meeting, transcript  # noqa: E402
from meetingmind.audio_store import EncryptedAudioWriter, MemoryKeyStore, segment_path  # noqa: E402
from meetingmind.clock import FakeClock  # noqa: E402
from meetingmind.live_transcriber import TranscriptionFailed, is_silent, window_ms  # noqa: E402
from meetingmind.notify import Notifier, outbox_dir  # noqa: E402
from meetingmind.store import Store  # noqa: E402
from meetingmind.transcript import Segment, make_segment  # noqa: E402
from meetingmind import transcript as _transcript_for_keys  # noqa: E402
from meetingmind.audio_store import MemoryKeyStore as _MemoryKeys  # noqa: E402
_transcript_for_keys.set_key_store(_MemoryKeys())   # STORY-009: transcripts are saved encrypted

RATE = 16000


def tone(seconds):
    return b"".join(struct.pack("<h", int(8000 * math.sin(2 * math.pi * 440 * i / RATE)))
                    for i in range(int(RATE * seconds)))


def fake_transcribe(calls):
    """One line per window that is not silent, covering the whole window."""
    def transcribe(pcm, source, start_ms):
        calls.append((source, start_ms, len(pcm)))
        if is_silent(pcm):
            return []
        return [make_segment(source, start_ms, start_ms + window_ms(pcm),
                             "%s at %d" % (source, start_ms))]
    return transcribe


def read(path, mode="r"):
    with open(path, mode) as f:
        return f.read()


def write(path, data, mode="w"):
    with open(path, mode) as f:
        f.write(data)


class Base(unittest.TestCase):
    def setUp(self):
        self.clock = FakeClock()
        self.store = Store(":memory:", self.clock)
        self.data_dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.data_dir)
        self.keystore = MemoryKeyStore()
        self.log = io.StringIO()
        self.notifier = Notifier(self.store, outbox_dir(self.data_dir), log=self.log)
        self.calls = []
        self.meeting, _ = self.store.detect_meeting("zoom", "call-1")
        self.mid = self.meeting["id"]

    def tearDown(self):
        self.store.close()

    def job(self, transcribe=None, make_transcribe=None, is_busy=lambda _id: False, **kw):
        if make_transcribe is None:
            t = transcribe or fake_transcribe(self.calls)
            make_transcribe = lambda: t  # noqa: E731
        return post_meeting.PostMeeting(self.store, self.data_dir, self.keystore,
                                        notifier=self.notifier, make_transcribe=make_transcribe,
                                        is_busy=is_busy, log=self.log, window_s=3.0,
                                        **dict({"one_pass": False}, **kw))

    def record(self, source, part, pcm, end=True):
        path = segment_path(os.path.join(self.data_dir, "audio"), self.mid, source, part)
        w = EncryptedAudioWriter(path, self.keystore.get_or_create(), self.mid, source, part)
        w.write(pcm)
        if end:
            w.close()
        else:                       # a crash: records written, no end record
            w._file.close()
        return path

    def end(self, after_s=60):
        self.clock.advance(after_s)
        self.store.end_meeting(self.mid, "call ended")

    def notes(self):
        folder = outbox_dir(self.data_dir)
        if not os.path.isdir(folder):
            return []
        return [json.loads(read(os.path.join(folder, n))) for n in sorted(os.listdir(folder))]

    def saved(self):
        return transcript.load(transcript.transcript_path(self.data_dir, self.mid))[1]

    def events(self, event):
        return self.store.entries(self.mid, event)


class Generates(Base):
    def test_ended_meeting_without_live_transcript_is_transcribed_and_marked_done(self):
        self.record("microphone", 1, tone(4))
        self.record("system_audio", 1, tone(4))
        self.store.audit("transcript.unavailable", "error", self.mid,
                         {"reason": "whisper-cli not found"},
                         event_key="transcript.unavailable:%s" % self.mid)
        self.end()

        result = self.job().process(self.mid)

        self.assertEqual(result["status"], "generated")
        segs = self.saved()
        self.assertEqual({s.speaker for s in segs}, {"You", "Remote"})
        for s in segs:                                   # criterion 3: time and speaker
            self.assertEqual(transcript.SPEAKERS[s.source], s.speaker)
            self.assertLessEqual(0, s.start_ms)
            self.assertLessEqual(s.start_ms, s.end_ms)
        self.assertEqual(self.store.meeting(self.mid)["status"], "done")
        gen = self.events("transcript.generated")
        self.assertEqual(len(gen), 1)
        self.assertEqual(gen[0]["detail"]["mode"], "post_meeting")
        self.assertIn("whisper-cli not found", gen[0]["detail"]["why"])
        self.assertEqual(gen[0]["detail"]["speakers"], ["Remote", "You"])
        self.assertEqual(len(self.events("transcript.saved")), 1)
        notes = self.notes()
        self.assertEqual([n["type"] for n in notes], ["transcript_ready"])
        self.assertEqual(notes[0]["channel"], "system")

    def test_times_run_on_across_parts_like_the_live_pass(self):
        self.record("microphone", 1, tone(2))
        self.record("microphone", 2, tone(2))
        self.end()
        self.job().process(self.mid)
        starts = sorted(s.start_ms for s in self.saved())
        self.assertEqual(starts[0], 0)
        self.assertGreaterEqual(max(s.end_ms for s in self.saved()), 3900)

    def test_running_it_twice_changes_nothing_the_second_time(self):
        self.record("microphone", 1, tone(2))
        self.end()
        job = self.job()
        self.assertEqual(job.process(self.mid)["status"], "generated")
        self.assertEqual(job.process(self.mid)["status"], "skipped")
        self.assertEqual(job.run_pending(), [])
        self.assertEqual(len(self.events("transcript.saved")), 1)
        self.assertEqual(len(self.events("transcript.post_started")), 1)
        self.assertEqual(len(self.notes()), 1)

    def test_live_transcript_already_saved_is_only_marked_ready(self):
        self.record("microphone", 1, tone(2))
        transcript.save(transcript.transcript_path(self.data_dir, self.mid), self.mid,
                        [make_segment("microphone", 0, 900, "hello")], self.store)
        self.end()
        result = self.job().process(self.mid)
        self.assertEqual(result["status"], "ready")
        self.assertEqual(self.calls, [])                  # whisper not run again
        self.assertEqual(self.store.meeting(self.mid)["status"], "done")
        ready = self.events("meeting.transcript_ready")
        self.assertEqual(ready[0]["detail"]["how"], "live")
        self.assertEqual(len(self.notes()), 1)

    def test_a_stale_working_copy_from_a_crash_is_replaced(self):
        live = live_transcriber.live_path(self.data_dir, self.mid)
        os.makedirs(os.path.dirname(live), exist_ok=True)
        with open(live, "w") as f:
            json.dump(transcript.to_dict(self.mid, [make_segment("microphone", 0, 500, "a")]), f)
        self.record("microphone", 1, tone(4), end=False)    # crashed mid-meeting
        self.end()
        self.assertEqual(self.job().process(self.mid)["status"], "generated")
        self.assertFalse(os.path.exists(live))
        self.assertGreater(len(self.saved()), 1)

    def test_old_meetings_are_caught_up_without_a_notification(self):
        self.record("microphone", 1, tone(2))
        self.end()
        self.clock.advance(post_meeting.NOTIFY_WITHIN_S + 60)
        self.assertEqual(self.job().process(self.mid)["status"], "generated")
        self.assertEqual(self.notes(), [])
        self.assertEqual(self.store.meeting(self.mid)["status"], "done")


class Waits(Base):
    def test_meeting_not_ended_is_left_alone(self):
        self.record("microphone", 1, tone(2))
        self.assertEqual(self.job().process(self.mid)["status"], "skipped")
        self.assertEqual(self.calls, [])

    def test_live_pass_still_finishing_is_waited_for(self):
        self.record("microphone", 1, tone(2))
        self.end()
        self.assertEqual(self.job(is_busy=lambda _id: True).process(self.mid)["status"], "busy")
        self.assertEqual(self.events("transcript.post_started"), [])

    def test_from_another_process_a_fresh_working_copy_means_busy(self):
        live = live_transcriber.live_path(self.data_dir, self.mid)
        os.makedirs(os.path.dirname(live), exist_ok=True)
        write(live, "{}")
        self.end()
        job = post_meeting.PostMeeting(self.store, self.data_dir, self.keystore,
                                       make_transcribe=lambda: fake_transcribe(self.calls),
                                       log=self.log)
        self.assertEqual(job.process(self.mid)["status"], "busy")
        job.wall_time = lambda: time.time() + post_meeting.LIVE_QUIET_S + 1
        self.assertNotEqual(job.process(self.mid)["status"], "busy")

    def test_an_attempt_claimed_by_another_process_is_not_run_twice(self):
        self.record("microphone", 1, tone(2))
        self.end()
        job = self.job()
        job._attempt = lambda _mid: 1
        self.store.audit("transcript.post_started", "ok", self.mid, {"attempt": 1},
                         event_key="transcript.post_started:%s:1" % self.mid)
        self.assertEqual(job.process(self.mid)["status"], "busy")
        self.assertEqual(self.calls, [])


class Failures(Base):
    def test_no_audio_closes_the_meeting_with_the_reason_and_no_retry(self):
        self.end()
        result = self.job().process(self.mid)
        self.assertEqual(result["status"], "gave_up")
        self.assertEqual(self.store.meeting(self.mid)["status"], "done")
        why = self.events("meeting.no_transcript")
        self.assertIn("no readable audio", why[0]["detail"]["reason"])
        self.assertEqual(self.job().run_pending(), [])
        self.assertEqual(self.notes(), [])
        row = post_meeting.history(self.store, self.data_dir)[0]
        self.assertEqual(row["transcript"], "none")
        self.assertIn("no readable audio", row["note"])

    def test_a_damaged_part_ends_that_source_there_and_is_a_gap(self):
        self.record("microphone", 1, tone(2))
        bad = self.record("microphone", 2, tone(2))
        self.record("microphone", 3, tone(2))
        data = bytearray(read(bad, "rb"))
        data[-20] ^= 0xFF                                 # one flipped byte
        write(bad, bytes(data), "wb")
        self.end()
        self.assertEqual(self.job().process(self.mid)["status"], "generated")
        self.assertLessEqual(max(s.end_ms for s in self.saved()), 2000)
        gaps = [g["detail"] for g in self.events("transcript.gap")]
        self.assertEqual(gaps[0]["part"], "microphone-002.mma")
        self.assertEqual(gaps[0]["after_ms"], 2000)

    def test_every_part_damaged_is_no_audio(self):
        path = self.record("microphone", 1, tone(2))
        write(path, b"not audio", "wb")
        self.end()
        self.assertEqual(self.job().process(self.mid)["status"], "gave_up")
        self.assertFalse(os.path.exists(transcript.transcript_path(self.data_dir, self.mid)))

    def test_whisper_missing_is_retried_then_given_up(self):
        self.record("microphone", 1, tone(2))
        self.end()

        def missing():
            raise TranscriptionFailed("whisper-cli not found")
        job = self.job(make_transcribe=missing)
        for attempt in range(1, post_meeting.MAX_ATTEMPTS):
            r = job.process(self.mid)
            self.assertEqual((r["status"], r["attempt"]), ("failed", attempt))
            self.assertEqual(self.store.meeting(self.mid)["status"], "processing")
            self.assertEqual(post_meeting.history(self.store, self.data_dir)[0]["transcript"],
                             "being made")
        self.assertEqual(job.process(self.mid)["status"], "gave_up")
        self.assertEqual(self.store.meeting(self.mid)["status"], "done")
        self.assertEqual(len(self.events("transcript.post_failed")), post_meeting.MAX_ATTEMPTS)
        self.assertEqual(job.process(self.mid)["status"], "skipped")

    def test_whisper_failing_on_every_window_saves_nothing(self):
        self.record("microphone", 1, tone(4))
        self.end()

        def broken(pcm, source, start_ms):
            raise TranscriptionFailed("whisper-cli exited 1")
        self.assertEqual(self.job(transcribe=broken).process(self.mid)["status"], "failed")
        self.assertFalse(os.path.exists(transcript.transcript_path(self.data_dir, self.mid)))
        self.assertEqual(self.notes(), [])

    def test_one_failing_window_is_a_gap_and_the_rest_is_kept(self):
        self.record("microphone", 1, tone(7))
        self.end()
        good = fake_transcribe(self.calls)

        def flaky(pcm, source, start_ms):
            if start_ms == 0:
                raise TranscriptionFailed("timeout")
            return good(pcm, source, start_ms)
        r = self.job(transcribe=flaky).process(self.mid)
        self.assertEqual((r["status"], r["gaps"]), ("generated", 1))
        self.assertTrue(all(s.start_ms > 0 for s in self.saved()))
        self.assertEqual(self.events("transcript.gap")[0]["detail"]["start_ms"], 0)

    def test_a_line_without_its_speaker_is_refused(self):
        self.record("microphone", 1, tone(2))
        self.end()

        def no_speaker(pcm, source, start_ms):
            return [Segment(start_ms, start_ms + 500, source, "", "hello")]
        r = self.job(transcribe=no_speaker).process(self.mid)
        self.assertEqual(r["status"], "failed")
        self.assertIn("speaker", r["error"])
        self.assertFalse(os.path.exists(transcript.transcript_path(self.data_dir, self.mid)))

    def test_a_saved_transcript_that_fails_its_check_is_kept_not_shown_ready(self):
        path = transcript.transcript_path(self.data_dir, self.mid)
        os.makedirs(os.path.dirname(path))
        write(path, '{"version": 99}')
        self.end()
        self.assertEqual(self.job().process(self.mid)["status"], "failed")
        self.assertTrue(os.path.exists(path))
        self.assertEqual(self.events("meeting.transcript_ready"), [])
        self.assertEqual(len(self.events("transcript.check_failed")), 1)


class History(Base):
    def test_generated_transcript_is_in_the_history(self):
        self.record("microphone", 1, tone(2))
        self.end()
        self.job().process(self.mid)
        other, _ = self.store.detect_meeting("meet", "call-2")
        rows = post_meeting.history(self.store, self.data_dir)
        self.assertEqual([r["id"] for r in rows], [other["id"], self.mid])   # newest first
        self.assertEqual(rows[0]["transcript"], "recording")
        self.assertEqual((rows[1]["transcript"], rows[1]["note"]), ("ready", "made after the call"))
        self.assertEqual(rows[1]["path"], transcript.transcript_path(self.data_dir, self.mid))
        text = post_meeting.render_history(rows)
        self.assertIn("transcript: ready (made after the call)", text)
        self.assertIn(self.mid, text)

    def test_an_empty_transcript_says_no_speech_was_heard(self):
        self.record("microphone", 1, bytes(RATE * 2 * 4))       # 4 s of silence
        self.end()
        self.assertEqual(self.job().process(self.mid)["status"], "generated")
        row = post_meeting.history(self.store, self.data_dir)[0]
        self.assertEqual(row["note"], "made after the call; no speech heard")

    def test_deleted_meetings_are_not_listed(self):
        self.end()
        self.store.set_status(self.mid, "deleted", "meeting.deleted")
        self.assertEqual(post_meeting.history(self.store, self.data_dir), [])
        self.assertEqual(post_meeting.render_history([]), "No meetings yet.")


class StoreStatusOnce(Base):
    def test_set_status_with_a_key_writes_one_line(self):
        a = self.store.set_status(self.mid, "done", "x", event_key="k")
        b = self.store.set_status(self.mid, "processing", "x", event_key="k")
        self.assertEqual(a["seq"], b["seq"])
        self.assertEqual(self.store.meeting(self.mid)["status"], "done")


class WorkerRuns(unittest.TestCase):
    def test_worker_runs_the_job_and_logs_a_repeating_error_once(self):
        db = os.path.join(tempfile.mkdtemp(), "t.db")
        ran = threading.Event()
        count = [0]

        class Job:
            def __init__(self):
                self.store = Store(db, FakeClock())     # made on the worker's thread

            def run_pending(self):
                count[0] += 1
                if count[0] >= 3:
                    ran.set()
                raise RuntimeError("disk full")
        log = io.StringIO()

        def make_job():
            job = Job()
            return job, job.store.close
        w = post_meeting.Worker(make_job, sweep_s=0.01, log=log).start()
        self.assertTrue(ran.wait(5))
        w.stop()
        self.assertEqual(log.getvalue().count("disk full"), 1)
        store = Store(db, FakeClock())
        self.assertEqual(len(store.entries(event="transcript.post_job_failed")), 1)
        store.close()


class Windows(unittest.TestCase):
    def test_windows_cover_the_audio_exactly_once(self):
        pcm = tone(7.3)
        parts = list(post_meeting.windows(pcm, 3.0))
        self.assertEqual(b"".join(p for _, p in parts), pcm)
        self.assertEqual(parts[0][0], 0)
        self.assertTrue(all(len(p) % 2 == 0 for _, p in parts))


class OnePass(Base):
    """STORY-L04: sending each source to whisper whole. Off by default since 2026-12-21: on a
    real meeting it lost most of the call audio's words."""

    def test_the_default_is_window_by_window(self):
        transcribe = fake_transcribe(self.calls)
        post_meeting.transcribe_audio({"system_audio": tone(7)}, transcribe, window_s=3.0)
        self.assertEqual(len(self.calls), 3)                 # 7 s in windows of 3 s
        job = post_meeting.PostMeeting(self.store, self.data_dir, self.keystore)
        self.assertFalse(job.one_pass)

    def test_each_source_is_sent_whole_in_one_run(self):
        pcm = tone(7)
        self.record("microphone", 1, pcm)
        self.record("system_audio", 1, tone(5))
        self.end()
        r = self.job(one_pass=True).process(self.mid)
        self.assertEqual(r["status"], "generated")
        self.assertEqual(sorted(self.calls), [("microphone", 0, len(pcm)),
                                              ("system_audio", 0, len(tone(5)))])

    def test_a_failed_whole_run_falls_back_to_windows_with_no_gap(self):
        self.record("microphone", 1, tone(7))
        self.end()
        good = fake_transcribe(self.calls)

        def only_short(pcm, source, start_ms):
            if len(pcm) > 4 * RATE * 2:               # the whole 7 s: whisper fails on it
                raise TranscriptionFailed("timeout")
            return good(pcm, source, start_ms)
        r = self.job(transcribe=only_short, one_pass=True).process(self.mid)
        self.assertEqual((r["status"], r["gaps"]), ("generated", 0))
        self.assertGreater(len(self.saved()), 1)       # made from windows
        self.assertEqual(self.events("transcript.gap"), [])

    def test_the_fallback_is_logged(self):
        good = fake_transcribe([])

        def only_short(pcm, source, start_ms):
            if len(pcm) > 4 * RATE * 2:
                raise TranscriptionFailed("timeout")
            return good(pcm, source, start_ms)
        lines = []
        segs, gaps = post_meeting.transcribe_audio({"microphone": tone(7)}, only_short,
                                                   window_s=3.0, one_pass=True,
                                                   log=lines.append)
        self.assertEqual(gaps, [])
        self.assertTrue(segs)
        self.assertEqual(len(lines), 1)
        self.assertIn("whole-recording transcription of microphone failed", lines[0])
        self.assertIn("timeout", lines[0])

    def test_a_whole_run_gets_time_in_proportion_to_its_length(self):
        from unittest import mock
        seen = []
        fake = lambda pcm, source, start_ms, **kw: seen.append(kw["timeout_s"]) or []  # noqa: E731
        with mock.patch.object(post_meeting.transcription_settings, "load",
                               return_value={"engine": "x", "model": "m"}), \
             mock.patch.object(post_meeting.transcription_settings, "find_engine",
                               return_value="/bin/whisper"), \
             mock.patch.object(post_meeting.transcription_settings, "candidates",
                               return_value=[("m", 1)]), \
             mock.patch.object(post_meeting.transcription_settings, "model_path",
                               return_value="/m.bin"), \
             mock.patch.object(post_meeting.live_transcriber, "transcribe_window", fake):
            run = post_meeting.default_transcribe("/nowhere")
            run(b"\0" * (post_meeting.audio_store.BYTES_PER_SECOND * 5), "microphone", 0)
            hour = int(post_meeting.WINDOW_TIMEOUT_S + 3600)
            run(b"\0" * (post_meeting.audio_store.BYTES_PER_SECOND * hour), "microphone", 0)
        self.assertEqual(seen[0], post_meeting.WINDOW_TIMEOUT_S)
        self.assertEqual(seen[1], hour)

    def test_the_fallback_still_records_a_gap_for_a_window_that_fails(self):
        self.record("microphone", 1, tone(7))
        self.end()
        good = fake_transcribe(self.calls)

        def flaky(pcm, source, start_ms):
            if len(pcm) > 4 * RATE * 2 or start_ms == 0:
                raise TranscriptionFailed("timeout")
            return good(pcm, source, start_ms)
        r = self.job(transcribe=flaky, one_pass=True).process(self.mid)
        self.assertEqual((r["status"], r["gaps"]), ("generated", 1))
        self.assertEqual(self.events("transcript.gap")[0]["detail"]["start_ms"], 0)


if __name__ == "__main__":
    unittest.main()


class HistoryCommand(unittest.TestCase):
    def test_history_command_lists_the_transcript(self):
        from meetingmind import runner
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d)
        store = Store(os.path.join(d, "meetingmind.db"), FakeClock())
        m, _ = store.detect_meeting("zoom", "c")
        store.end_meeting(m["id"], "call ended")
        transcript.save(transcript.transcript_path(d, m["id"]), m["id"],
                        [make_segment("microphone", 0, 500, "hi")], store)
        store.close()
        out = io.StringIO()
        old, sys.stdout = sys.stdout, out
        try:
            self.assertEqual(runner.main(["--data-dir", d, "history", "--json"]), 0)
        finally:
            sys.stdout = old
        rows = json.loads(out.getvalue())
        self.assertEqual((rows[0]["id"], rows[0]["transcript"], rows[0]["note"]),
                         (m["id"], "ready", "made live"))


class SoftSpeech(unittest.TestCase):
    def test_two_soft_seconds_in_a_quiet_30_s_window_are_not_skipped(self):
        soft = b"".join(struct.pack("<h", int(600 * math.sin(2 * math.pi * 440 * i / RATE)))
                        for i in range(RATE * 2))
        pcm = bytes(RATE * 2 * 28) + soft            # average far below the silence level
        self.assertFalse(is_silent(pcm))
        self.assertTrue(is_silent(bytes(RATE * 2 * 30)))


class Order(Base):
    def test_saved_ones_first_then_the_most_recently_ended(self):
        self.record("microphone", 1, tone(2))
        self.end()                                            # oldest, needs whisper
        order = []
        mids = [self.mid]
        for call in ("c2", "c3"):
            m, _ = self.store.detect_meeting("zoom", call)
            self.mid = m["id"]
            self.record("microphone", 1, tone(2))
            self.end()
            mids.append(m["id"])
        saved = mids[1]                                       # middle one: live transcript saved
        transcript.save(transcript.transcript_path(self.data_dir, saved), saved,
                        [make_segment("microphone", 0, 500, "hi")], self.store)
        job = self.job()
        real = job.process
        job.process = lambda mid: order.append(mid) or real(mid)
        job.run_pending()
        self.assertEqual(order, [mids[1], mids[2], mids[0]])


class Review(Base):
    """Found in the STORY-008 close-out review; each failed before its fix."""

    def test_a_meeting_being_transcribed_by_another_process_is_not_started_again(self):
        import fcntl
        self.record("microphone", 1, tone(2))
        self.end()
        job = self.job()
        os.makedirs(job.lock_dir(), exist_ok=True)
        with open(job.lock_path(self.mid), "w") as other:       # the app, mid-whisper
            fcntl.flock(other, fcntl.LOCK_EX | fcntl.LOCK_NB)
            self.assertEqual(job.process(self.mid)["status"], "busy")
            self.assertEqual(self.calls, [])
            self.assertEqual(self.events("transcript.post_started"), [])
        self.assertEqual(job.process(self.mid)["status"], "generated")   # lock gone with it

    def test_one_meeting_that_blows_up_does_not_stop_the_others(self):
        self.record("microphone", 1, tone(2))
        self.end()
        first = self.mid
        m, _ = self.store.detect_meeting("zoom", "call-2")
        self.mid = m["id"]
        self.record("microphone", 1, tone(2))
        self.end()
        job = self.job()
        real = job.process

        def process(mid):
            if mid == first:
                raise RuntimeError("unexpected")
            return real(mid)
        job.process = process
        results = job.run_pending()
        self.assertEqual([r["status"] for r in results], ["generated", "error"])
        self.assertEqual(self.store.meeting(m["id"])["status"], "done")
        failed = self.store.entries(first, "transcript.post_failed")
        self.assertIn("RuntimeError: unexpected", failed[0]["detail"]["error"])

    def test_the_worker_says_so_when_it_cannot_even_start(self):
        log = io.StringIO()

        def broken():
            raise OSError("unable to open database file")
        w = post_meeting.Worker(broken, sweep_s=0.01, log=log).start()
        deadline = time.time() + 5
        while time.time() < deadline and w.error is None:
            time.sleep(0.01)
        w.stop()
        self.assertIn("unable to open database file", log.getvalue())
        self.assertEqual(log.getvalue().count("cannot start"), 1)     # said once, not every try
        self.assertIn("unable to open database file", w.error)

    def test_worker_finishes_an_ended_meeting_by_itself(self):
        """Criterion 1 end to end: the call ends, and the background job makes the transcript."""
        self.record("microphone", 1, tone(4))
        self.record("system_audio", 1, tone(4))
        db = os.path.join(self.data_dir, "w.db")
        store = Store(db, FakeClock())
        m, _ = store.detect_meeting("zoom", "w1")
        for src in ("microphone", "system_audio"):
            path = segment_path(os.path.join(self.data_dir, "audio"), m["id"], src, 1)
            wr = EncryptedAudioWriter(path, self.keystore.get_or_create(), m["id"], src, 1)
            wr.write(tone(4))
            wr.close()
        store.end_meeting(m["id"], "call ended")
        store.close()

        def make_job():
            s = Store(db, FakeClock())
            job = post_meeting.PostMeeting(s, self.data_dir, self.keystore,
                                           notifier=Notifier(s, outbox_dir(self.data_dir), log=self.log),
                                           make_transcribe=lambda: fake_transcribe(self.calls),
                                           log=self.log, window_s=3.0, one_pass=False)
            return job, s.close
        w = post_meeting.Worker(make_job, sweep_s=0.01, log=self.log).start()
        deadline = time.time() + 10
        check = Store(db, FakeClock())
        while time.time() < deadline and check.meeting(m["id"])["status"] != "done":
            time.sleep(0.05)
        w.stop()
        self.assertEqual(check.meeting(m["id"])["status"], "done")
        self.assertEqual(len(check.entries(m["id"], "transcript.generated")), 1)
        check.close()
