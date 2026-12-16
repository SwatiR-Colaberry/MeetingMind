import math
import os
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from meetingmind import live_transcriber as L  # noqa: E402
from meetingmind import transcript as T  # noqa: E402
from meetingmind.transcript import TranscriptError  # noqa: E402
from meetingmind import transcript as _transcript_for_keys  # noqa: E402
from meetingmind.audio_store import MemoryKeyStore as _MemoryKeys  # noqa: E402
_transcript_for_keys.set_key_store(_MemoryKeys())   # STORY-009: transcripts are saved encrypted

RATE = 16000


def tone(seconds, amp=8000):
    n = int(RATE * seconds)
    return b"".join(struct.pack("<h", int(amp * math.sin(2 * math.pi * 440 * i / RATE)))
                    for i in range(n))


def whisper_json(*items):
    return {"transcription": [{"offsets": {"from": a, "to": b}, "text": t} for a, b, t in items]}


class FakeRunner:
    """Plays back a script: each entry is a dict to return or an exception to raise."""
    def __init__(self, *script):
        self.script, self.calls = list(script), []

    def __call__(self, argv, timeout_s):
        self.calls.append((list(argv), timeout_s))
        step = self.script.pop(0)
        if isinstance(step, BaseException):
            raise step
        return step


class TranscribeWindowTests(unittest.TestCase):
    def run_window(self, runner, pcm=None, start=8000, models=("m1.bin",)):
        return L.transcribe_window(pcm or tone(4), "system_audio", start, "whisper-cli", list(models),
                                   runner=runner)

    def test_offsets_become_meeting_time_with_speaker(self):
        r = FakeRunner(whisper_json((0, 1500, " Can you hear me?"), (1600, 3900, " Good.")))
        segs = self.run_window(r)
        self.assertEqual([(s.start_ms, s.end_ms, s.speaker, s.text) for s in segs],
                         [(8000, 9500, "Remote", "Can you hear me?"),
                          (9600, 11900, "Remote", "Good.")])
        argv, timeout = r.calls[0]
        self.assertEqual(timeout, L.TIMEOUT_S)
        self.assertIn("-oj", argv)

    def test_silence_is_a_pause_and_whisper_is_not_run(self):
        r = FakeRunner()
        self.assertEqual(self.run_window(r, pcm=b"\x00\x00" * RATE * 4), [])
        self.assertEqual(r.calls, [])

    def test_non_speech_markers_are_dropped(self):
        r = FakeRunner(whisper_json((0, 4000, "[BLANK_AUDIO]")))
        self.assertEqual(self.run_window(r), [])

    def test_small_overshoot_is_clamped_to_window_end(self):
        segs = self.run_window(FakeRunner(whisper_json((3000, 4300, "end"))))
        self.assertEqual(segs[0].end_ms, 8000 + 4000)

    def test_timestamp_far_past_window_is_refused(self):
        # failure path: timestamps not aligned with the audio segment
        with self.assertRaises(TranscriptError):
            self.run_window(FakeRunner(whisper_json((3000, 6000, "drifted"))))

    def test_retries_then_falls_back_to_next_model(self):
        boom = RuntimeError("whisper-cli exited 1: failed to load model")
        r = FakeRunner(boom, subprocess.TimeoutExpired("whisper-cli", 30), boom,
                       whisper_json((0, 1000, "hi")))
        segs = self.run_window(r, models=("big.bin", "small.bin"))
        self.assertEqual(segs[0].text, "hi")
        used = [argv[argv.index("-m") + 1] for argv, _ in r.calls]
        self.assertEqual(used, ["big.bin"] * 3 + ["small.bin"])      # 1 try + 2 retries

    def test_every_try_failing_raises_not_empty(self):
        r = FakeRunner(*[RuntimeError("x")] * 3)
        with self.assertRaises(L.TranscriptionFailed):
            self.run_window(r)
        self.assertEqual(len(r.calls), 3)

    def test_no_model_downloaded_raises(self):
        with self.assertRaises(L.TranscriptionFailed):
            self.run_window(FakeRunner(), models=())


class LiveModelsTests(unittest.TestCase):
    def models_present(self, *files):
        d = tempfile.mkdtemp()
        os.makedirs(os.path.join(d, "models"))
        for f in files:
            Path(d, "models", f).write_bytes(b"x")
        return d, [os.path.basename(p) for p in L.live_models(d)]

    def test_fast_models_come_first(self):
        _, order = self.models_present("ggml-large-v3-turbo.bin", "ggml-base.bin",
                                       "ggml-small.bin")
        self.assertEqual(order, ["ggml-small.bin", "ggml-base.bin", "ggml-large-v3-turbo.bin"])

    def test_large_only_is_still_used_as_last_resort(self):
        _, order = self.models_present("ggml-large-v3-turbo.bin")
        self.assertEqual(order, ["ggml-large-v3-turbo.bin"])

    def test_nothing_downloaded_gives_empty_list(self):
        _, order = self.models_present()
        self.assertEqual(order, [])


MODEL = os.path.expanduser(
    "~/Library/Application Support/MeetingMind/models/ggml-large-v3-turbo.bin")


@unittest.skipUnless(os.environ.get("MM_REAL_WHISPER") and shutil.which("whisper-cli")
                     and shutil.which("say") and os.path.isfile(MODEL),
                     "set MM_REAL_WHISPER=1 with whisper-cli, say and the model present")
class RealWhisperTests(unittest.TestCase):
    def test_real_whisper_on_spoken_clip(self):
        tmp = tempfile.mkdtemp()
        aiff, wav = os.path.join(tmp, "s.aiff"), os.path.join(tmp, "s.wav")
        subprocess.run(["say", "-o", aiff, "Let us start the planning meeting."], check=True,
                       timeout=30)
        subprocess.run(["afconvert", "-f", "WAVE", "-d", "LEI16@16000", "-c", "1", aiff, wav],
                       check=True, timeout=30)
        import wave
        with wave.open(wav) as w:
            pcm = w.readframes(w.getnframes())
        segs = L.transcribe_window(pcm, "microphone", 60000, shutil.which("whisper-cli"), [MODEL])
        self.assertTrue(segs)
        self.assertIn("planning", " ".join(s.text for s in segs).lower())
        self.assertTrue(all(s.speaker == "You" and s.start_ms >= 60000 for s in segs))

    def test_small_model_keeps_up_with_a_live_window(self):
        # REQ-003: each 3 s window must be transcribed well inside its own length, or two
        # sources fall behind. Warm-up run first: the first call after boot is slower.
        small = os.path.join(os.path.dirname(MODEL), "ggml-small.bin")
        if not os.path.isfile(small):
            self.skipTest("small model not downloaded")
        import time
        pcm = tone(3)
        engine = shutil.which("whisper-cli")
        L.transcribe_window(pcm, "microphone", 0, engine, [small])
        t = time.monotonic()
        L.transcribe_window(pcm, "microphone", 0, engine, [small])
        self.assertLess(time.monotonic() - t, 2.0)


if __name__ == "__main__":
    unittest.main()


class LiveLoopTests(unittest.TestCase):
    """The live loop with a fake whisper: each window comes back as one segment naming the
    window, so tests can see exactly which audio produced which line."""

    def setUp(self):
        from meetingmind.clock import FakeClock
        from meetingmind.store import Store
        self.dir = tempfile.mkdtemp()
        db = os.path.join(self.dir, "m.db")
        boot = Store(db, FakeClock())
        self.mid = boot.detect_meeting("zoom", "call-live")[0]["id"]
        boot.close()
        self.store_factory = lambda: Store(db, FakeClock())
        self.heard, self.gaps_seen, self.windows = [], [], []

    def fake_transcribe(self, fail_at=()):
        def transcribe(pcm, source, start_ms):
            end = start_ms + L.window_ms(pcm)
            self.windows.append((source, start_ms, end))
            if (source, start_ms) in fail_at:
                raise L.TranscriptionFailed("model crashed")
            from meetingmind.transcript import make_segment
            return [make_segment(source, start_ms, end, "%s@%d" % (source, start_ms),
                                 window=(start_ms, end))]
        return transcribe

    def make(self, **kw):
        return L.LiveTranscriber(self.mid, self.dir, kw.pop("transcribe", self.fake_transcribe()),
                                 self.store_factory, on_segment=self.heard.append,
                                 on_gap=self.gaps_seen.append, show_indicator=False, **kw)

    def feed_in_chunks(self, lt, source, pcm, chunk=3200):
        for i in range(0, len(pcm), chunk):
            lt.feed(source, pcm[i:i + chunk])

    def test_overlapping_sources_saved_in_order_with_speakers_and_audit(self):
        lt = self.make()
        self.feed_in_chunks(lt, "microphone", tone(9))         # both talk over the same 9 seconds
        self.feed_in_chunks(lt, "system_audio", tone(6))
        entry, created = lt.finish(timeout_s=10)
        self.assertTrue(created)
        _, segs = T.load(T.transcript_path(self.dir, self.mid))
        starts = [s.start_ms for s in segs]
        self.assertEqual(starts, sorted(starts))
        self.assertEqual({s.speaker for s in segs}, {"You", "Remote"})
        self.assertTrue(T.overlaps(segs))               # overlapping speech kept, not dropped
        self.assertEqual(entry["detail"]["segments"], len(segs))
        self.assertFalse(os.path.exists(L.live_path(self.dir, self.mid)))
        # windows of one source are back to back: no audio lost, none counted twice
        for src, total in (("microphone", 9000), ("system_audio", 6000)):
            w = [x for x in self.windows if x[0] == src]
            self.assertEqual(w[0][1], 0)
            self.assertEqual(w[-1][2], total)
            for a, b in zip(w, w[1:]):
                self.assertEqual(a[2], b[1])

    def test_cut_lands_in_the_pause_not_mid_word(self):
        quiet = b"\x00\x00" * (RATE // 5)               # 200 ms pause at 3.4 s
        speech = tone(3.4) + quiet + tone(2)
        self.assertEqual(L.choose_cut(speech, int(4 * RATE * 2)) % 2, 0)
        cut_ms = L.choose_cut(speech, int(4 * RATE * 2)) * 1000 // (RATE * 2)
        self.assertTrue(3400 <= cut_ms <= 3600, cut_ms)

    def test_failed_window_leaves_an_audited_gap_and_later_windows_still_work(self):
        # failure path: one window cannot be transcribed (device glitch, model crash)
        lt = self.make(transcribe=self.fake_transcribe(fail_at={("microphone", 0)}))
        self.feed_in_chunks(lt, "microphone", tone(9))
        lt.finish(timeout_s=10)
        self.assertEqual(len(self.gaps_seen), 1)
        self.assertEqual(self.gaps_seen[0]["start_ms"], 0)
        from meetingmind.store import Store
        from meetingmind.clock import FakeClock
        st = Store(os.path.join(self.dir, "m.db"), FakeClock())
        gap_lines = st.entries(self.mid, "transcript.gap")
        st.close()
        self.assertEqual([g["status"] for g in gap_lines], ["error"])
        self.assertTrue(self.heard)                     # later windows were still transcribed
        self.assertTrue(all(s.start_ms > 0 for s in self.heard))

    def test_finish_twice_is_idempotent(self):
        lt = self.make()
        self.feed_in_chunks(lt, "system_audio", tone(5))
        first = lt.finish(timeout_s=10)
        self.assertEqual(lt.finish(timeout_s=10), first)
        with self.assertRaises(RuntimeError):
            lt.feed("system_audio", tone(1))

    def test_unknown_source_is_refused(self):
        lt = self.make()
        with self.assertRaises(TranscriptError):
            lt.feed("camera", tone(1))
        lt.finish(timeout_s=10)
