"""STORY-L02: run the diarizer program on one source's audio and get turns back, or a clear failure."""
import json
import os
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from meetingmind import audio_store, diarizer, voices  # noqa: E402
from meetingmind.transcript import make_segment  # noqa: E402

PCM = b"\x10\x00" * audio_store.SAMPLE_RATE * 20          # 20 s
GOOD = {"version": 1, "turns": [[0, 8000, "s0"], [8000, 19000, "s1"]]}


class Fake:
    """A runner that records what it was given and answers from a list."""
    def __init__(self, *answers):
        self.answers, self.calls, self.wavs = list(answers), [], []

    def __call__(self, argv, timeout_s):
        self.calls.append((list(argv), timeout_s))
        wav = argv[argv.index("--wav") + 1]
        self.wavs.append((wav, os.path.exists(wav), stat.S_IMODE(os.stat(os.path.dirname(wav)).st_mode)))
        a = self.answers.pop(0)
        if isinstance(a, Exception):
            raise a
        return a


class Base(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.data = self._tmp.name
        self.py = os.path.join(self.data, "py")
        self.script = os.path.join(self.data, "diarize.py")
        for p in (self.py, self.script):
            Path(p).write_text("x")

    def run_it(self, runner, **kw):
        return diarizer.diarize(PCM, self.data, runner=runner, python=self.py,
                                script=self.script, **kw)


class Run(Base):
    def test_turns_come_back_as_tuples(self):
        self.assertEqual(self.run_it(Fake(GOOD)), [(0, 8000, "s0"), (8000, 19000, "s1")])

    def test_it_asks_the_program_for_the_agreed_threshold_and_never_the_network(self):
        r = Fake(GOOD)
        self.run_it(r)
        argv = r.calls[0][0]
        self.assertEqual(argv[:2], [self.py, self.script])
        self.assertEqual(argv[argv.index("--threshold") + 1], "0.8")
        self.assertEqual(argv[argv.index("--models") + 1], os.path.join(self.data, "diarizer", "models"))

    def test_the_time_limit_grows_with_the_audio(self):
        r = Fake(GOOD)
        self.run_it(r)
        self.assertEqual(r.calls[0][1], 20 * 0.5 + 60)
        r2 = Fake(GOOD)
        diarizer.diarize(PCM * 30, self.data, runner=r2, python=self.py, script=self.script)
        self.assertEqual(r2.calls[0][1], 600 * 0.5 + 60)

    def test_one_retry_then_success(self):
        r = Fake(subprocess.TimeoutExpired("x", 1), GOOD)
        logs = []
        self.assertEqual(len(self.run_it(r, log=logs.append)), 2)
        self.assertEqual(len(r.calls), 2)
        self.assertEqual(len(logs), 1)

    def test_it_gives_up_after_two_tries_and_says_why(self):
        r = Fake(RuntimeError("boom one"), RuntimeError("boom two"))
        with self.assertRaises(diarizer.DiarizerFailed) as cm:
            self.run_it(r)
        self.assertEqual(len(r.calls), 2)
        self.assertIn("boom one", str(cm.exception))
        self.assertIn("boom two", str(cm.exception))

    def test_no_turns_for_real_audio_is_a_valid_answer(self):
        self.assertEqual(self.run_it(Fake({"version": 1, "turns": []})), [])

    def test_empty_audio_is_not_sent_to_the_program(self):
        r = Fake()
        self.assertEqual(diarizer.diarize(b"", self.data, runner=r, python=self.py,
                                          script=self.script), [])
        self.assertEqual(r.calls, [])


class NotSetUp(Base):
    def test_missing_program_is_said_plainly_and_not_retried(self):
        r = Fake(GOOD)
        with self.assertRaises(diarizer.DiarizerNotSetUp) as cm:
            diarizer.diarize(PCM, self.data, runner=r, python=os.path.join(self.data, "nope"),
                             script=self.script)
        self.assertIn("diarizer-setup", str(cm.exception))
        self.assertEqual(r.calls, [])

    def test_it_is_a_kind_of_failure_so_one_except_covers_both(self):
        self.assertTrue(issubclass(diarizer.DiarizerNotSetUp, diarizer.DiarizerFailed))


class BadAnswers(Base):
    def check(self, answer):
        with self.assertRaises(diarizer.DiarizerFailed):
            self.run_it(Fake(answer, answer))

    def test_wrong_shapes_are_refused(self):
        for bad in (None, [], "x", {"turns": []}, {"version": 2, "turns": []},
                    {"version": 1}, {"version": 1, "turns": "x"},
                    {"version": 1, "turns": [[0, 1000]]},
                    {"version": 1, "turns": [[0, "a", "s"]]},
                    {"version": 1, "turns": [[True, 1000, "s"]]},
                    {"version": 1, "turns": [[-5, 1000, "s"]]},
                    {"version": 1, "turns": [[1000, 1000, "s"]]},
                    {"version": 1, "turns": [[2000, 1000, "s"]]},
                    {"version": 1, "turns": [[0, 10 ** 9, "s"]]},       # past the end of the audio
                    {"version": 1, "turns": [[0, 1000, ""]]},
                    {"version": 1, "turns": [[0, 1000, "s"]] * 100001}):
            with self.subTest(bad=str(bad)[:40]):
                self.check(bad)


class Cleanup(Base):
    def test_the_audio_is_in_a_private_folder_and_gone_after_success(self):
        r = Fake(GOOD)
        self.run_it(r)
        wav, existed, mode = r.wavs[0]
        self.assertTrue(existed)
        self.assertEqual(mode, 0o700)
        self.assertFalse(os.path.exists(wav))
        self.assertFalse(os.path.exists(os.path.dirname(wav)))

    def test_the_audio_is_gone_after_a_failure_too(self):
        r = Fake(RuntimeError("a"), RuntimeError("b"))
        with self.assertRaises(diarizer.DiarizerFailed):
            self.run_it(r)
        for wav, _, _ in r.wavs:
            self.assertFalse(os.path.exists(os.path.dirname(wav)))


class RealProcess(Base):
    """The default runner, against small stand-in programs."""
    def program(self, body):
        Path(self.script).write_text(body)
        return diarizer.diarize(PCM, self.data, python=sys.executable, script=self.script,
                                timeout_s=3, retries=0)

    def test_it_reads_json_from_standard_output(self):
        out = self.program("import json;print(json.dumps(%r))" % GOOD)
        self.assertEqual(out[0], (0, 8000, "s0"))

    def test_a_program_that_exits_badly_is_a_failure_with_its_last_line(self):
        with self.assertRaises(diarizer.DiarizerFailed) as cm:
            self.program("import sys;sys.stderr.write('no model\\nmodel file missing');sys.exit(3)")
        self.assertIn("model file missing", str(cm.exception))
        self.assertIn("3", str(cm.exception))

    def test_a_program_that_prints_nonsense_is_a_failure(self):
        with self.assertRaises(diarizer.DiarizerFailed):
            self.program("print('not json')")

    def test_a_program_that_hangs_is_stopped(self):
        Path(self.script).write_text("import time;time.sleep(30)")
        with self.assertRaises(diarizer.DiarizerFailed) as cm:
            diarizer.diarize(PCM, self.data, python=sys.executable, script=self.script,
                             timeout_s=0.5, retries=0)
        self.assertIn("timed out", str(cm.exception))


class WithVoices(Base):
    def test_turns_label_the_remote_lines(self):
        turns = self.run_it(Fake(GOOD))
        segs = [make_segment("system_audio", 1000, 7000, "a"),
                make_segment("system_audio", 9000, 18000, "b")]
        self.assertEqual([s.speaker for s in voices.label_voices(segs, turns)],
                         ["Voice 1", "Voice 2"])

    def test_a_failure_leaves_every_line_as_remote(self):
        segs = [make_segment("system_audio", 1000, 7000, "a")]
        try:
            turns = self.run_it(Fake(RuntimeError("x"), RuntimeError("y")))
        except diarizer.DiarizerFailed:
            turns = None
        self.assertEqual([s.speaker for s in voices.label_voices(segs, turns)], ["Remote"])


if __name__ == "__main__":
    unittest.main()
