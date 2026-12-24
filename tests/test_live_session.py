import io
import math
import os
import struct
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from meetingmind import audio_enhance  # noqa: E402
from meetingmind import live_session, live_transcriber, transcript  # noqa: E402
from meetingmind.clock import FakeClock  # noqa: E402
from meetingmind.runner import follow_live, latest_live_meeting  # noqa: E402
from meetingmind.store import Store  # noqa: E402
from meetingmind import transcript as _transcript_for_keys  # noqa: E402
from meetingmind.audio_store import MemoryKeyStore as _MemoryKeys  # noqa: E402
_transcript_for_keys.set_key_store(_MemoryKeys())   # STORY-009: transcripts are saved encrypted

RATE = 16000


def tone(seconds):
    return b"".join(struct.pack("<h", int(8000 * math.sin(2 * math.pi * 440 * i / RATE)))
                    for i in range(int(RATE * seconds)))


class InnerCapture:
    """Stands in for MacCapture: records calls, and emit() plays the helper delivering audio."""
    def __init__(self):
        self.on_audio, self.calls, self._active = None, [], set()
        self.helper = "fake-helper"

    def start(self, m, sources):
        self.calls.append(("start", m))
        self._active.add(m)

    def stop(self, m):
        self.calls.append(("stop", m))
        self._active.discard(m)

    def discard(self, m):
        self.calls.append(("discard", m))

    def active(self):
        return sorted(self._active)

    def state(self, m):
        return "recording" if m in self._active else "stopped"

    def crash(self, m):
        self._active.discard(m)                  # the helper died; nobody called stop()

    def emit(self, m, source, pcm, chunk=3200):
        for i in range(0, len(pcm), chunk):
            self.on_audio(m, source, pcm[i:i + chunk])


def fake_transcribe(pcm, source, start_ms):
    end = start_ms + live_transcriber.window_ms(pcm)
    return [transcript.make_segment(source, start_ms, end, "%s said something at %d"
                                    % (source, start_ms), window=(start_ms, end))]


class Case(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.db = os.path.join(self.dir, "meetingmind.db")
        boot = Store(self.db, FakeClock())
        self.mid = boot.detect_meeting("zoom", "c1")[0]["id"]
        boot.close()
        self.log = io.StringIO()
        self.inner = InnerCapture()

    def store(self):
        return Store(self.db, FakeClock())

    def entries(self, event):
        st = self.store()
        try:
            return st.entries(self.mid, event)
        finally:
            st.close()

    def wrap(self, make=None):
        make = make or (lambda m: live_transcriber.LiveTranscriber(
            m, self.dir, fake_transcribe, self.store, show_indicator=False, log=self.log))
        return live_session.TranscribingCapture(self.inner, self.dir, self.store, make,
                                                log=self.log)


class TranscribingCaptureTests(Case):
    def test_each_capture_session_logs_the_audio_settings_once(self):
        capture = self.wrap()
        capture.start(self.mid, ["microphone"])
        capture.start(self.mid, ["microphone"])         # a restart: nothing new to say
        capture.stop(self.mid)
        (line,) = self.entries("audio.settings")
        self.assertEqual(line["detail"]["settings"],
                         {"noise_reduction": True, "enhancement": False})
        self.assertEqual(line["detail"]["applied_on"], "playback")
        audio_enhance.save_settings(self.dir, {"enhancement": True})
        capture.start(self.mid, ["microphone"])         # changed settings: said again
        capture.close()
        self.assertEqual(len(self.entries("audio.settings")), 2)

    def test_a_setting_changed_and_changed_back_is_logged_as_it_is_now(self):
        capture = self.wrap()
        for on in (False, True, False):
            audio_enhance.save_settings(self.dir, {"enhancement": on})
            capture.start(self.mid, ["microphone"])
        capture.close()
        self.assertEqual([line["detail"]["settings"]["enhancement"]
                          for line in self.entries("audio.settings")], [False, True, False])

    def test_unreadable_audio_settings_are_logged_and_recording_still_starts(self):
        with open(os.path.join(self.dir, "settings.json"), "w") as f:
            f.write('{"audio": []}')
        capture = self.wrap()
        capture.start(self.mid, ["microphone"])
        capture.stop(self.mid)
        capture.close()
        (line,) = self.entries("audio.settings")
        self.assertEqual((line["status"], line["detail"]["settings"]), ("error", None))
        self.assertIn("cannot be read", line["detail"]["reason"])

    def test_meeting_start_to_saved_audited_transcript(self):
        cap = self.wrap()
        cap.start(self.mid, ["microphone", "system_audio"])
        self.inner.emit(self.mid, "microphone", tone(7))
        self.inner.emit(self.mid, "system_audio", tone(5))
        self.assertEqual(cap.active(), [self.mid])            # passes through to capture
        cap.stop(self.mid)
        cap.close(timeout_s=10)
        _, segs = transcript.load(transcript.transcript_path(self.dir, self.mid))
        self.assertEqual({s.speaker for s in segs}, {"You", "Remote"})
        self.assertEqual([s.start_ms for s in segs], sorted(s.start_ms for s in segs))
        saved = self.entries("transcript.saved")
        self.assertEqual(len(saved), 1)
        self.assertEqual(saved[0]["detail"]["segments"], len(segs))
        self.assertIn("transcript saved", self.log.getvalue())

    def test_busy_until_the_final_save_is_done(self):
        """STORY-008 waits on this, so a meeting is never transcribed by both passes."""
        release = threading.Event()

        def slow(pcm, source, start_ms):
            release.wait(10)
            return fake_transcribe(pcm, source, start_ms)
        cap = self.wrap(lambda m: live_transcriber.LiveTranscriber(
            m, self.dir, slow, self.store, show_indicator=False, log=self.log))
        self.assertFalse(cap.busy(self.mid))
        cap.start(self.mid, ["microphone"])
        self.assertTrue(cap.busy(self.mid))                 # recording
        self.inner.emit(self.mid, "microphone", tone(2))
        cap.stop(self.mid)
        self.assertTrue(cap.busy(self.mid))                 # stopped, still saving
        release.set()
        cap.close(timeout_s=10)
        self.assertFalse(cap.busy(self.mid))
        self.assertTrue(os.path.exists(transcript.transcript_path(self.dir, self.mid)))

    def test_restart_in_same_meeting_keeps_counting_time(self):
        cap = self.wrap()
        cap.start(self.mid, ["microphone"])
        self.inner.emit(self.mid, "microphone", tone(3))
        cap.start(self.mid, ["microphone"])                          # capture restarted after a crash
        self.inner.emit(self.mid, "microphone", tone(3))
        cap.stop(self.mid)
        cap.close(timeout_s=10)
        _, segs = transcript.load(transcript.transcript_path(self.dir, self.mid))
        self.assertEqual(segs[-1].end_ms, 6000)               # not back to 0 at the restart

    def test_capture_failure_mid_meeting_leaves_a_gap_and_carries_on(self):
        # failure path: audio capture fails (device unplugged) and the engine restarts it
        cap = self.wrap()
        cap.start(self.mid, ["microphone"])
        self.inner.emit(self.mid, "microphone", tone(4))      # one full window + 1 s buffered
        self.inner.crash(self.mid)
        cap.start(self.mid, ["microphone"])                   # the engine's restart
        self.inner.emit(self.mid, "microphone", tone(2))
        cap.start(self.mid, ["microphone"])                   # still recording: no new gap
        cap.stop(self.mid)
        cap.close(timeout_s=10)
        gaps = self.entries("transcript.gap")
        self.assertEqual(len(gaps), 1)
        self.assertEqual(gaps[0]["detail"]["after_ms"], {"microphone": 4000})
        _, segs = transcript.load(transcript.transcript_path(self.dir, self.mid))
        before = [x for x in segs if x.end_ms <= 4000]
        after = [x for x in segs if x.start_ms >= 4000]
        self.assertTrue(before and after)
        self.assertEqual(len(before) + len(after), len(segs))  # no window spans the break

    def test_stop_then_start_again_in_the_same_meeting_keeps_the_first_part(self):
        # The engine turns a pause that will not take into a stop, and resuming calls start():
        # the second part must add to the transcript, not replace it or restart the clock.
        cap = self.wrap()
        cap.start(self.mid, ["microphone"])
        self.inner.emit(self.mid, "microphone", tone(3))
        cap.stop(self.mid)
        cap.start(self.mid, ["microphone"])
        self.inner.emit(self.mid, "microphone", tone(3))
        cap.stop(self.mid)
        cap.close(timeout_s=10)
        _, segs = transcript.load(transcript.transcript_path(self.dir, self.mid))
        spans = [(x.start_ms, x.end_ms) for x in segs]
        self.assertEqual(spans[0][0], 0)                      # the first part is still there
        self.assertEqual(spans[-1][1], 6000)                  # time went on, not back to 0
        for a, b in zip(spans, spans[1:]):
            self.assertEqual(a[1], b[0])                      # nothing lost, nothing twice
        self.assertEqual(len(self.entries("transcript.saved")), 2)   # one per part, each whole

    def test_meetingmind_restarting_mid_meeting_keeps_the_earlier_part(self):
        # The process ends without a clean stop (crash, quit); a new one picks the meeting up.
        first = self.wrap()
        first.start(self.mid, ["microphone"])
        self.inner.emit(self.mid, "microphone", tone(6))      # two windows -> live copy on disk
        # Wait for the live copy ON DISK: that is what the new process reads. Waiting on the
        # segments in memory raced (seen under full-suite load, 2026-12-10): a segment is in
        # memory before the copy is written, so the restart read one segment, not two.
        live = live_transcriber.live_path(self.dir, self.mid)
        deadline, earlier = time.monotonic() + 10, []
        while len(earlier) < 2 and time.monotonic() < deadline:
            if os.path.exists(live):
                earlier = transcript.load(live)[1]
            time.sleep(0.02)
        self.assertEqual([(s.start_ms, s.end_ms) for s in earlier], [(0, 2050), (2050, 4100)])
        self.inner = InnerCapture()                           # the new process
        second = self.wrap()
        second.start(self.mid, ["microphone"])
        self.inner.emit(self.mid, "microphone", tone(3))
        second.stop(self.mid)
        second.close(timeout_s=10)
        _, segs = transcript.load(transcript.transcript_path(self.dir, self.mid))
        spans = [(x.start_ms, x.end_ms) for x in segs]
        self.assertEqual(spans[:2], [(0, 2050), (2050, 4100)])   # the earlier part is still there
        # The new part comes after it, nothing twice. This stand-in keeps no audio files, so
        # the time goes on from the earlier transcript (4.1 s); the untranscribed 4.1-6 s of the
        # first process is lost with it. With real capture, time comes from the recorded audio
        # (RealCaptureCrashTests).
        self.assertEqual(spans[2][0], 4100)
        for a, b in zip(spans, spans[1:]):
            self.assertEqual(a[1], b[0])
        [gap] = self.entries("transcript.gap")                # and the restart is noted
        self.assertEqual(self.entries("recovery.resumed")[0]["detail"]["step"],
                         "live_transcription")
        self.assertIn("estimated from the earlier transcript", gap["detail"]["times"])

    def test_missing_whisper_still_records_and_says_why_once(self):
        # failure path: the transcriber cannot be made; recording must go ahead
        def make(m):
            raise live_transcriber.TranscriptionFailed("whisper-cli not found")
        cap = self.wrap(make)
        cap.start(self.mid, ["microphone"])
        self.inner.emit(self.mid, "microphone", tone(4))
        cap.start(self.mid, ["microphone"])                          # a second start: still one line
        cap.stop(self.mid)
        cap.close(timeout_s=10)
        self.assertEqual(self.inner.calls[0], ("start", self.mid))
        lines = self.entries("transcript.unavailable")
        self.assertEqual(len(lines), 1)
        self.assertEqual(lines[0]["detail"]["reason"], "whisper-cli not found")
        self.assertFalse(os.path.exists(transcript.transcript_path(self.dir, self.mid)))

    def test_not_a_meeting_deletes_the_transcript_too(self):
        cap = self.wrap()
        cap.start(self.mid, ["microphone"])
        self.inner.emit(self.mid, "microphone", tone(4))
        cap.stop(self.mid)                                    # the engine stops, then discards
        cap.discard(self.mid)
        cap.close(timeout_s=10)
        self.assertFalse(os.path.exists(transcript.transcript_path(self.dir, self.mid)))
        self.assertFalse(os.path.exists(live_transcriber.live_path(self.dir, self.mid)))
        gone = self.entries("transcript.discarded")
        self.assertEqual(len(gone), 1)
        self.assertIn("%s.json" % self.mid, gone[0]["detail"]["removed"])

    def test_close_finishes_meetings_still_open(self):
        cap = self.wrap()
        cap.start(self.mid, ["system_audio"])
        self.inner.emit(self.mid, "system_audio", tone(2))
        cap.close(timeout_s=10)                               # app quits mid-meeting
        self.assertTrue(os.path.exists(transcript.transcript_path(self.dir, self.mid)))


class RealCaptureCrashTests(Case):
    """MacCapture itself, driving the test helper in its crash mode."""

    def test_helper_crash_then_restart(self):
        from unittest import mock
        from meetingmind.adapters import STOPPED
        from meetingmind.audio_store import MemoryKeyStore
        from meetingmind.mac_capture import MacCapture
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        from test_mac_capture import FAKE, _spawn_fake
        with mock.patch.dict(os.environ, {"FAKE_MMCAPTURE_MODE": "crash"}):
            inner = MacCapture(os.path.join(self.dir, "audio"), MemoryKeyStore(os.urandom(32)),
                               helper=FAKE, spawn=_spawn_fake, start_timeout_s=2.0)
            self.inner = inner
            cap = self.wrap()
            cap.start(self.mid, ["microphone", "system_audio"])
            deadline = time.monotonic() + 5
            while inner.state(self.mid) != STOPPED and time.monotonic() < deadline:
                time.sleep(0.05)
            self.assertEqual(inner.state(self.mid), STOPPED)    # the helper died by itself
            cap.start(self.mid, ["microphone", "system_audio"])
            cap.stop(self.mid)
            cap.close(timeout_s=10)
        self.assertEqual(len(self.entries("transcript.gap")), 1)
        _, segs = transcript.load(transcript.transcript_path(self.dir, self.mid))
        self.assertEqual({x.speaker for x in segs}, {"You", "Remote"})


    def test_restart_of_meetingmind_continues_from_the_recorded_audio(self):
        from unittest import mock
        from meetingmind.audio_store import MemoryKeyStore, read_audio
        from meetingmind.mac_capture import MacCapture
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        from test_mac_capture import FAKE, _spawn_fake
        keys, audio = MemoryKeyStore(os.urandom(32)), os.path.join(self.dir, "audio")

        def new_process():
            self.inner = MacCapture(audio, keys, helper=FAKE, spawn=_spawn_fake,
                                    start_timeout_s=2.0)
            return self.wrap()
        with mock.patch.dict(os.environ, {"FAKE_MMCAPTURE_MODE": "normal"}):
            first = new_process()
            first.start(self.mid, ["microphone", "system_audio"])
            time.sleep(0.4)
            first.stop(self.mid)
            first.close(timeout_s=10)
            heard = read_audio(os.path.join(audio, self.mid, "microphone-001.mma"),
                               keys.key)[1]
            second = new_process()                                # MeetingMind restarted
            second.start(self.mid, ["microphone", "system_audio"])
            time.sleep(0.4)
            second.stop(self.mid)
            second.close(timeout_s=10)
        _, segs = transcript.load(transcript.transcript_path(self.dir, self.mid))
        mic = [x for x in segs if x.source == "microphone"]
        self.assertEqual(mic[0].start_ms, 0)
        self.assertEqual(mic[-1].start_ms, len(heard) * 1000 // 32000)   # right after part 1
        gap = self.entries("transcript.gap")[0]["detail"]
        self.assertEqual(gap["times"], "from the recorded audio")

    def test_restart_after_untranscribed_audio_starts_the_clock_after_it(self):
        """2026-12-08: whisper-cli was not found, so the first 52.8 minutes were recorded with
        no transcript; after a restart the transcript began at 0 and replay played audio from
        52.8 minutes earlier than every line. Times must count from the recorded audio."""
        from unittest import mock
        from meetingmind.audio_store import MemoryKeyStore, read_audio
        from meetingmind.mac_capture import MacCapture
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        from test_mac_capture import FAKE, _spawn_fake
        keys, audio = MemoryKeyStore(os.urandom(32)), os.path.join(self.dir, "audio")

        def no_whisper(m):
            raise live_transcriber.TranscriptionFailed("whisper-cli not found")

        def new_process(make=None):
            self.inner = MacCapture(audio, keys, helper=FAKE, spawn=_spawn_fake,
                                    start_timeout_s=2.0)
            return self.wrap(make)
        with mock.patch.dict(os.environ, {"FAKE_MMCAPTURE_MODE": "normal"}):
            first = new_process(no_whisper)                     # records, cannot transcribe
            first.start(self.mid, ["microphone", "system_audio"])
            time.sleep(0.4)
            first.stop(self.mid)
            first.close(timeout_s=10)
            self.assertFalse(os.path.exists(transcript.transcript_path(self.dir, self.mid)))
            heard = {src: len(read_audio(os.path.join(audio, self.mid, src + "-001.mma"),
                                         keys.key)[1]) * 1000 // 32000
                     for src in ("microphone", "system_audio")}
            self.assertTrue(all(heard.values()), "the first run recorded audio")
            second = new_process()                              # restarted, whisper found
            second.start(self.mid, ["microphone", "system_audio"])
            time.sleep(0.4)
            second.stop(self.mid)
            second.close(timeout_s=10)
        _, segs = transcript.load(transcript.transcript_path(self.dir, self.mid))
        for src, after_ms in heard.items():
            lines = [x for x in segs if x.source == src]
            self.assertTrue(lines, src)
            self.assertEqual(lines[0].start_ms, after_ms,
                             "%s: first line starts after the untranscribed audio" % src)
        gap = self.entries("transcript.gap")[0]["detail"]
        self.assertEqual(gap["earlier_segments"], 0)
        self.assertEqual(gap["after_ms"], heard)
        self.assertIn("not transcribed", gap["reason"])

    def test_unreadable_earlier_audio_is_audited_not_silently_timed_from_zero(self):
        """Close-out review: audio recorded before a restart that cannot be measured (a
        damaged part, a key that will not open it) left the transcript counting from 0 with
        only a log line, the 2026-12-08 wrong-times bug again. It must be in the audit trail."""
        cap = self.wrap()
        self.inner.audio_dir, self.inner.keystore = os.path.join(self.dir, "audio"), object()
        os.makedirs(os.path.join(self.dir, "audio", self.mid))
        with open(os.path.join(self.dir, "audio", self.mid, "microphone-001.mma"), "wb") as f:
            f.write(b"not an audio part")
        cap.start(self.mid, ["microphone"])
        cap.stop(self.mid)
        cap.close(timeout_s=10)
        gaps = self.entries("transcript.gap")
        self.assertEqual(len(gaps), 1)
        self.assertEqual(gaps[0]["status"], "error")
        self.assertIn("could not be measured", gaps[0]["detail"]["reason"])
        self.assertIsNone(gaps[0]["detail"]["after_ms"])

    def test_a_fresh_meeting_still_starts_at_zero(self):
        cap = self.wrap()
        self.inner.audio_dir, self.inner.keystore = os.path.join(self.dir, "audio"), object()
        cap.start(self.mid, ["microphone"])          # no audio folder yet: nothing earlier
        self.assertEqual(self.entries("transcript.gap"), [])
        cap.stop(self.mid)
        cap.close(timeout_s=10)


class FollowLiveTests(Case):
    def test_prints_lines_while_live_then_stops_when_saved(self):
        cap = self.wrap()
        cap.start(self.mid, ["microphone", "system_audio"])
        self.inner.emit(self.mid, "microphone", tone(7))
        self.assertEqual(latest_live_meeting(self.dir) or self.mid, self.mid)
        out = io.StringIO()
        result = {}
        t = threading.Thread(target=lambda: result.setdefault(
            "rc", follow_live(self.dir, self.mid, out=out, poll_s=0.05, wait_s=5)))
        t.start()
        self.inner.emit(self.mid, "system_audio", tone(4))
        cap.stop(self.mid)
        cap.close(timeout_s=10)
        t.join(10)
        self.assertEqual(result.get("rc"), 0)
        text = out.getvalue()
        self.assertIn("] You: microphone said something at 0", text)
        self.assertIn("] Remote: system_audio said something at 0", text)
        self.assertIn("-- transcript saved", text)
        lines = [l for l in text.splitlines() if l.startswith("[")]
        self.assertEqual(len(lines), len(set(lines)))         # each line printed once

    def test_meeting_finishing_while_looking_for_it_is_not_a_crash(self):
        # the working copy is removed (meeting saved) between listdir() and getmtime()
        from unittest import mock
        folder = os.path.join(self.dir, "transcripts")
        os.makedirs(folder, exist_ok=True)
        Path(folder, "gone.live.json").write_text("{}")
        Path(folder, "kept.live.json").write_text("{}")
        real = os.path.getmtime

        def vanishing(path):
            if path.endswith("gone.live.json"):
                raise FileNotFoundError(path)
            return real(path)
        with mock.patch("os.path.getmtime", side_effect=vanishing):
            self.assertEqual(latest_live_meeting(self.dir), "kept")
        with mock.patch("os.path.getmtime", side_effect=FileNotFoundError("x")):
            self.assertIsNone(latest_live_meeting(self.dir))

    def test_no_transcript_gives_up_after_wait(self):
        rc = follow_live(self.dir, "nope", out=io.StringIO(), poll_s=0.01, wait_s=0.05)
        self.assertEqual(rc, 1)


if __name__ == "__main__":
    unittest.main()
