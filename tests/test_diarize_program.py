"""STORY-L02: the diarizer program (tools/diarizer/diarize.py), run as the app runs it."""
import json
import os
import subprocess
import sys
import tempfile
import unittest
import wave
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
PROGRAM = str(ROOT / "tools" / "diarizer" / "diarize.py")

from meetingmind import diarizer  # noqa: E402

REAL_PY = os.environ.get("MM_DIARIZER_PYTHON")      # the diarizer's own environment, if set up
REAL_MODELS = os.environ.get("MM_DIARIZER_MODELS")
REAL_WAV = os.environ.get("MM_DIARIZER_WAV")        # a made-up recording, never a real call


def run(*args, python=sys.executable):
    p = subprocess.run([python, PROGRAM] + list(args), stdout=subprocess.PIPE,
                       stderr=subprocess.PIPE, timeout=120)
    return p.returncode, p.stdout.decode(), p.stderr.decode()


def wav(path, seconds=1.0, rate=16000, channels=1, width=2):
    with wave.open(path, "wb") as w:
        w.setnchannels(channels)
        w.setsampwidth(width)
        w.setframerate(rate)
        w.writeframes(b"\0" * int(seconds * rate) * channels * width)


class Program(unittest.TestCase):
    def setUp(self):
        self._t = tempfile.TemporaryDirectory()
        self.addCleanup(self._t.cleanup)
        self.d = self._t.name
        self.models = os.path.join(self.d, "models")
        os.mkdir(self.models)
        for name in ("segmentation.onnx", "embedding.onnx"):
            Path(self.models, name).write_bytes(b"not a model")
        self.wav = os.path.join(self.d, "a.wav")

    def test_a_missing_model_is_named_and_points_to_setup(self):
        wav(self.wav)
        os.remove(os.path.join(self.models, "embedding.onnx"))
        code, out, err = run("--wav", self.wav, "--models", self.models)
        self.assertEqual((code, out), (2, ""))
        self.assertIn("embedding.onnx", err)
        self.assertIn("diarizer-setup", err)

    def test_audio_that_is_not_16k_mono_is_refused(self):
        for kw in ({"rate": 44100}, {"channels": 2}, {"width": 1}):
            with self.subTest(kw=kw):
                wav(self.wav, **kw)
                code, out, err = run("--wav", self.wav, "--models", self.models)
                self.assertEqual((code, out), (3, ""))
                self.assertIn("16 kHz mono", err)

    def test_a_file_that_is_not_audio_or_is_missing_is_refused(self):
        Path(self.wav).write_bytes(b"hello")
        self.assertEqual(run("--wav", self.wav, "--models", self.models)[0], 3)
        self.assertEqual(run("--wav", os.path.join(self.d, "nope.wav"), "--models", self.models)[0], 3)

    def test_empty_audio_is_no_turns(self):
        wav(self.wav, seconds=0)
        code, out, _ = run("--wav", self.wav, "--models", self.models)
        self.assertEqual((code, json.loads(out)), (0, {"version": 1, "turns": []}))

    def test_bad_arguments_exit_2(self):
        self.assertEqual(run("--models", self.models)[0], 2)
        wav(self.wav)
        self.assertEqual(run("--wav", self.wav, "--models", self.models, "--threshold", "9")[0], 2)

    def test_damaged_model_files_fail_with_a_reason_not_a_crash_dump(self):
        if not REAL_PY:
            self.skipTest("needs the diarizer environment (MM_DIARIZER_PYTHON)")
        wav(self.wav, seconds=2)
        code, out, err = run("--wav", self.wav, "--models", self.models, python=REAL_PY)
        self.assertIn(code, (2, 4))
        self.assertEqual(out, "")
        self.assertTrue(err.strip())
        self.assertNotIn("Traceback", err)


@unittest.skipUnless(REAL_PY and REAL_MODELS and REAL_WAV,
                     "needs MM_DIARIZER_PYTHON, MM_DIARIZER_MODELS and MM_DIARIZER_WAV")
class RealDiarizer(unittest.TestCase):
    def test_two_voices_taking_turns_come_back_as_two_voices_and_the_app_accepts_them(self):
        code, out, err = run("--wav", REAL_WAV, "--models", REAL_MODELS, python=REAL_PY)
        self.assertEqual(code, 0, err)
        with wave.open(REAL_WAV) as w:
            length_ms = w.getnframes() * 1000 // w.getframerate()
        turns = diarizer.parse(json.loads(out), length_ms)       # the app's own check
        self.assertEqual(len({v for _, _, v in turns}), 2)
        self.assertGreaterEqual(len(turns), 4)


if __name__ == "__main__":
    unittest.main()
