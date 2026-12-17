"""STORY-L02: put Voice 1, Voice 2 on a saved transcript, whichever way it was made."""
import os
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_post_meeting import Base, tone  # noqa: E402
from meetingmind import tell_voices, transcript  # noqa: E402
from meetingmind.diarizer import DiarizerFailed, DiarizerNotSetUp  # noqa: E402
from meetingmind.transcript import make_segment  # noqa: E402

TURNS = [(0, 6000, "a"), (6000, 12000, "b")]


class Fake:
    def __init__(self, turns=TURNS, error=None, during=None):
        self.turns, self.error, self.during, self.calls = turns, error, during, []

    def __call__(self, pcm):
        self.calls.append(len(pcm))
        if self.during:
            self.during()
        if self.error:
            raise self.error
        return self.turns


class Tell(Base):
    def setUp(self):
        super().setUp()
        self.record("microphone", 1, tone(12))
        self.record("system_audio", 1, tone(12))
        self.end()
        self.path = transcript.transcript_path(self.data_dir, self.mid)
        self.lines = [make_segment("system_audio", 0, 5000, "first remote"),
                      make_segment("microphone", 5000, 6000, "me"),
                      make_segment("system_audio", 6500, 11000, "second remote"),
                      make_segment("system_audio", 11000, 12000, "third remote")]
        transcript.save(self.path, self.mid, self.lines, self.store)
        self.before = open(self.path, "rb").read()

    def go(self, diarize=None, **kw):
        return tell_voices.tell_voices(self.data_dir, self.keystore, self.store, self.mid,
                                       diarize or Fake(), **kw)

    def backups(self):
        return sorted(n for n in os.listdir(os.path.dirname(self.path)) if ".before-voices" in n)

    def names(self):
        return [s.speaker for s in self.saved()]


class Happy(Tell):
    def test_remote_lines_get_voices_and_nothing_else_changes(self):
        out = self.go()
        self.assertEqual(out["result"], "voices added")
        self.assertEqual((out["voices"], out["lines_labelled"]), (2, 3))
        self.assertEqual(self.names(), ["Voice 1", "You", "Voice 2", "Voice 2"])
        self.assertEqual([(s.start_ms, s.end_ms, s.text, s.source) for s in self.saved()],
                         [(s.start_ms, s.end_ms, s.text, s.source) for s in self.lines])

    def test_only_the_call_audio_is_given_to_the_diarizer(self):
        f = Fake()
        self.go(f)
        self.assertEqual(f.calls, [len(tone(12))])

    def test_the_old_file_is_kept_byte_for_byte_and_the_change_is_logged(self):
        self.go()
        self.assertEqual(self.backups(), ["%s.json.before-voices" % self.mid])
        self.assertEqual(open(self.path + ".before-voices", "rb").read(), self.before)
        ev = self.events(tell_voices.EVENT)
        self.assertEqual(len(ev), 1)
        self.assertEqual((ev[0]["detail"]["voices"], ev[0]["detail"]["lines_labelled"]), (2, 3))
        self.assertNotIn("first remote", str(ev[0]["detail"]))      # counts only, never text

    def test_hand_corrected_lines_keep_their_text_and_original(self):
        from dataclasses import replace
        fixed = [replace(self.lines[0], text="first, corrected", original_text="first remote")] + self.lines[1:]
        transcript.save(self.path, self.mid, fixed, self.store)
        self.go()
        first = self.saved()[0]
        self.assertEqual((first.speaker, first.text, first.original_text),
                         ("Voice 1", "first, corrected", "first remote"))

    def test_running_it_twice_does_nothing_the_second_time(self):
        self.go()
        after = open(self.path, "rb").read()
        f = Fake()
        out = self.go(f)
        self.assertIn("nothing to do", out["result"])
        self.assertEqual(f.calls, [])
        self.assertEqual(open(self.path, "rb").read(), after)
        self.assertEqual(len(self.backups()), 1)

    def test_dry_run_counts_and_saves_nothing(self):
        out = self.go(dry_run=True)
        self.assertEqual((out["result"], out["voices"]), ("dry run; nothing saved", 2))
        self.assertEqual(open(self.path, "rb").read(), self.before)
        self.assertEqual((self.backups(), self.events(tell_voices.EVENT)), ([], []))


class Relabel(Tell):
    ONE = [(0, 12000, "a")]

    def test_without_the_flag_lines_already_marked_are_left_alone(self):
        self.go()
        out = self.go(Fake(self.ONE))
        self.assertIn("nothing to do", out["result"])
        self.assertEqual(self.names(), ["Voice 1", "You", "Voice 2", "Voice 2"])

    def test_relabel_decides_the_voice_lines_again_and_only_their_speaker_changes(self):
        self.go()
        out = self.go(Fake(self.ONE), relabel=True)
        self.assertEqual(out["result"], "voices added")
        self.assertEqual(self.names(), ["Voice 1", "You", "Voice 1", "Voice 1"])
        self.assertEqual([(s.start_ms, s.end_ms, s.text, s.original_text) for s in self.saved()],
                         [(s.start_ms, s.end_ms, s.text, s.original_text) for s in self.lines])
        self.assertEqual(len(self.backups()), 2)           # the first run's, and this one's

    def test_relabel_twice_does_nothing_the_second_time(self):
        self.go()
        self.go(Fake(self.ONE), relabel=True)
        after = open(self.path, "rb").read()
        out = self.go(Fake(self.ONE), relabel=True)
        self.assertIn("nothing to do", out["result"])
        self.assertEqual(open(self.path, "rb").read(), after)
        self.assertEqual(len(self.backups()), 2)

    def test_relabel_on_a_failed_diarizer_leaves_the_voices_as_they_were(self):
        self.go()
        after = open(self.path, "rb").read()
        out = self.go(Fake(error=DiarizerFailed("boom")), relabel=True)
        self.assertEqual(out["lines_labelled"], 0)
        self.assertEqual(open(self.path, "rb").read(), after)
        self.assertEqual(len(self.events(tell_voices.FAILED)), 1)


class Failures(Tell):
    def assert_untouched(self):
        self.assertEqual(open(self.path, "rb").read(), self.before)
        self.assertEqual(self.backups(), [])
        self.assertEqual(self.names(), ["Remote", "You", "Remote", "Remote"])

    def test_a_diarizer_that_fails_leaves_the_transcript_alone_and_logs_why(self):
        for err in (DiarizerFailed("it crashed"), DiarizerNotSetUp("not set up")):
            with self.subTest(err=str(err)):
                out = self.go(Fake(error=err))
                self.assertEqual(out["result"], "not labelled; every Remote line stays Remote")
                self.assertIn(str(err), out["reason"])
                self.assert_untouched()
        self.assertTrue(self.events(tell_voices.FAILED))

    def test_no_voices_found_leaves_the_lines_as_remote(self):
        out = self.go(Fake(turns=[]))
        self.assertIn("no voices", out["result"])
        self.assert_untouched()

    def test_a_transcript_edited_while_the_diarizer_ran_is_not_replaced(self):
        def edit():
            transcript.save(self.path, self.mid,
                            [make_segment("system_audio", 0, 5000, "edited meanwhile")] + self.lines[1:],
                            self.store)
        with self.assertRaises(tell_voices.VoicesError) as cm:
            self.go(Fake(during=edit))
        self.assertIn("changed while", str(cm.exception))
        self.assertEqual(self.saved()[0].text, "edited meanwhile")
        self.assertEqual(self.names()[0], "Remote")
        self.assertEqual(self.backups(), [])

    def test_a_meeting_with_no_remote_lines_is_not_sent_to_the_diarizer(self):
        transcript.save(self.path, self.mid, [self.lines[1]], self.store)
        f = Fake()
        out = self.go(f)
        self.assertIn("nothing to do", out["result"])
        self.assertEqual(f.calls, [])

    def test_no_saved_transcript_no_call_audio_and_unknown_meeting_are_refused(self):
        os.remove(self.path)
        with self.assertRaises(tell_voices.VoicesError):
            self.go()
        with self.assertRaises(tell_voices.VoicesError):
            tell_voices.tell_voices(self.data_dir, self.keystore, self.store, "nope", Fake())

    def test_a_meeting_without_call_audio_is_refused(self):
        import shutil
        shutil.rmtree(os.path.join(self.data_dir, "audio", self.mid, ""), ignore_errors=True)
        self.record("microphone", 1, tone(12))
        for n in os.listdir(os.path.join(self.data_dir, "audio", self.mid)):
            if n.startswith("system_audio"):
                os.remove(os.path.join(self.data_dir, "audio", self.mid, n))
        with self.assertRaises(tell_voices.VoicesError) as cm:
            self.go()
        self.assertIn("call audio", str(cm.exception))


class Command(unittest.TestCase):
    def test_an_unknown_meeting_is_refused_with_exit_1_and_no_traceback(self):
        import subprocess
        import tempfile
        root = Path(__file__).resolve().parent.parent
        with tempfile.TemporaryDirectory() as d:
            p = subprocess.run([sys.executable, "-m", "meetingmind.tell_voices", "nope",
                                "--data-dir", d, "--dry-run"], cwd=str(root),
                               stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=60)
        self.assertEqual(p.returncode, 1)
        self.assertIn("VOICES NOT ADDED", p.stderr.decode())
        self.assertNotIn("Traceback", p.stderr.decode())


if __name__ == "__main__":
    unittest.main()


class AfterTheCall(Tell):
    """STORY-L02 criteria 1 and 3: the voices are added when the transcript is made, not by hand."""

    def meeting_status(self):
        return self.store.meeting(self.mid)["status"]

    def test_a_saved_transcript_gets_its_voices_before_the_meeting_is_ready(self):
        f = Fake()
        result = self.job(diarize=f).process(self.mid)
        self.assertEqual(result["status"], "ready")
        self.assertEqual(self.names(), ["Voice 1", "You", "Voice 2", "Voice 2"])
        self.assertEqual(self.meeting_status(), "done")
        self.assertEqual(len(f.calls), 1)

    def test_a_transcript_made_after_the_call_gets_its_voices_too(self):
        os.remove(self.path)
        f = Fake([(0, 6000, "a"), (6000, 12000, "b")])
        result = self.job(diarize=f).process(self.mid)
        self.assertEqual(result["status"], "generated")
        self.assertEqual(len(f.calls), 1)
        self.assertNotIn("Remote", [s.speaker for s in self.saved() if s.source == "system_audio"])
        self.assertIn("Voice 1", self.names())

    def test_diarizer_failure_keeps_every_line_as_remote_and_is_logged(self):
        f = Fake(error=DiarizerFailed("the diarizer failed: boom"))
        result = self.job(diarize=f).process(self.mid)
        self.assertEqual(result["status"], "ready")
        self.assertEqual(self.names(), ["Remote", "You", "Remote", "Remote"])
        self.assertEqual(self.meeting_status(), "done")
        self.assertEqual(len(self.events(tell_voices.FAILED)), 1)
        self.assertEqual(open(self.path, "rb").read(), self.before)

    def test_a_crash_inside_the_step_never_blocks_the_transcript(self):
        f = Fake(error=OSError("disk gone"))
        result = self.job(diarize=f).process(self.mid)
        self.assertEqual(result["status"], "ready")
        self.assertEqual(self.names(), ["Remote", "You", "Remote", "Remote"])
        self.assertEqual(len(self.events(tell_voices.FAILED)), 1)
        self.assertIn("voices not added", self.log.getvalue())

    def test_diarizer_not_installed_is_said_and_nothing_fails(self):
        result = self.job().process(self.mid)          # no diarize given, empty data folder
        self.assertEqual(result["status"], "ready")
        self.assertEqual(self.names(), ["Remote", "You", "Remote", "Remote"])
        self.assertIn("diarizer is not installed", self.log.getvalue())
        self.assertEqual(self.events(tell_voices.FAILED), [])

    def test_running_the_job_again_does_not_run_the_diarizer_again(self):
        f = Fake()
        job = self.job(diarize=f)
        job.process(self.mid)
        self.assertEqual(job.process(self.mid)["status"], "skipped")
        self.assertEqual(len(f.calls), 1)
