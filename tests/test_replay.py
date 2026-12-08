"""STORY-007: replaying the audio of one transcript line (REQ-021).

The clip must be the audio the line's times point at, across capture runs, and every way it
cannot be played must say why instead of playing silence or the wrong moment."""
import io
import os
import struct
import sys
import tempfile
import unittest
import wave
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from meetingmind import audio_store as A  # noqa: E402
from meetingmind import replay as R  # noqa: E402

MID = "meeting-1"


def tone(value, seconds):
    """Audio whose every sample is `value`, so a clip shows which part it came from."""
    return struct.pack("<h", value) * int(A.SAMPLE_RATE * seconds)


def samples(wav_bytes):
    with wave.open(io.BytesIO(wav_bytes), "rb") as w:
        assert (w.getnchannels(), w.getsampwidth(), w.getframerate()) == (1, 2, A.SAMPLE_RATE)
        raw = w.readframes(w.getnframes())
    return list(struct.unpack("<%dh" % (len(raw) // 2), raw))


def all_files(folder):
    return sorted(os.path.join(d, f) for d, _, fs in os.walk(folder) for f in fs)


class ReplayTests(unittest.TestCase):
    def setUp(self):
        self.audio_dir = tempfile.mkdtemp()
        self.keys = A.MemoryKeyStore()
        self.key = self.keys.get_or_create()
        # two capture runs: microphone 1 s of 1s, then 1 s of 2s; call audio 1 s of 7s
        self.record("microphone", 1, tone(1, 1.0))
        self.record("microphone", 2, tone(2, 1.0))
        self.record("system_audio", 1, tone(7, 1.0))

    def record(self, source, part, pcm):
        w = A.EncryptedAudioWriter(A.segment_path(self.audio_dir, MID, source, part), self.key,
                                   MID, source, part)
        w.write(pcm)
        w.close()

    def test_clip_is_the_lines_audio_across_capture_runs(self):
        wav, info = R.clip(self.audio_dir, self.keys, MID, "microphone", 800, 1200, pad_ms=0)
        got = samples(wav)
        self.assertEqual(len(got), int(0.4 * A.SAMPLE_RATE))
        self.assertEqual(set(got[:3200]), {1})            # 800-1000 ms: the first run
        self.assertEqual(set(got[3200:]), {2})            # 1000-1200 ms: the second run
        self.assertEqual(info, {"start_ms": 800, "end_ms": 1200, "cut_short": False})

    def test_sources_are_kept_apart(self):
        wav, _ = R.clip(self.audio_dir, self.keys, MID, "system_audio", 100, 300, pad_ms=0)
        self.assertEqual(set(samples(wav)), {7})

    def test_padding_stays_inside_the_recording(self):
        wav, info = R.clip(self.audio_dir, self.keys, MID, "microphone", 100, 1900)
        self.assertEqual((info["start_ms"], info["end_ms"]), (0, 2000))
        self.assertFalse(info["cut_short"])
        self.assertEqual(len(samples(wav)), 2 * A.SAMPLE_RATE)

    def test_a_line_running_past_the_recording_is_played_as_far_as_it_goes(self):
        _, info = R.clip(self.audio_dir, self.keys, MID, "system_audio", 900, 1500, pad_ms=0)
        self.assertEqual((info["end_ms"], info["cut_short"]), (1000, True))

    def test_nothing_decrypted_is_written_to_disk(self):
        before = all_files(self.audio_dir)
        R.clip(self.audio_dir, self.keys, MID, "microphone", 0, 2000)
        self.assertEqual(all_files(self.audio_dir), before)

    # -- failure path: audio segment fails to replay --------------------------------------

    def assertReason(self, reason, *args, **kw):
        with self.assertRaises(R.ReplayError) as caught:
            R.clip(*args, **kw)
        self.assertEqual(caught.exception.reason, reason, str(caught.exception))
        self.assertTrue(str(caught.exception))

    def test_no_audio_kept(self):
        self.assertReason("no_audio", self.audio_dir, self.keys, "other-meeting",
                          "microphone", 0, 500)

    def test_time_not_recorded(self):
        self.assertReason("not_recorded", self.audio_dir, self.keys, MID, "microphone", 2500, 3000)

    def test_wrong_key(self):
        self.assertReason("unreadable", self.audio_dir, A.MemoryKeyStore(), MID,
                          "microphone", 0, 500)

    def test_damaged_file(self):
        path = A.segment_path(self.audio_dir, MID, "microphone", 1)
        with open(path, "r+b") as f:
            f.seek(-40, os.SEEK_END)
            f.write(b"\x00" * 8)
        self.assertReason("unreadable", self.audio_dir, self.keys, MID, "microphone", 0, 500)

    def test_bad_requests(self):
        for args in (("speaker", 0, 500), ("microphone", 500, 100), ("microphone", -1, 100),
                     ("microphone", "0", 100), ("microphone", 0, R.MAX_CLIP_MS + 1)):
            self.assertReason("bad_request", self.audio_dir, self.keys, MID, *args)
        self.assertReason("bad_request", self.audio_dir, self.keys, "../etc", "microphone", 0, 9)


if __name__ == "__main__":
    unittest.main()
