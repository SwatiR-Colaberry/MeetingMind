"""STORY-L04: re-make an old transcript from its audio, keeping the old one."""
import os
import sys
import unittest
from unittest import mock
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_post_meeting import Base, fake_transcribe, tone  # noqa: E402
from meetingmind import remake, transcript  # noqa: E402
from meetingmind.live_transcriber import TranscriptionFailed  # noqa: E402
from meetingmind.transcript import Segment, make_segment  # noqa: E402


class Remake(Base):
    def setUp(self):
        super().setUp()
        self.record("microphone", 1, tone(7))
        self.end()
        self.path = transcript.transcript_path(self.data_dir, self.mid)
        self.old = [make_segment("microphone", 0, 3000, "cut off sent"),
                    make_segment("microphone", 3000, 7000, "ence in the middle")]
        transcript.save(self.path, self.mid, self.old, self.store)
        self.before = open(self.path, "rb").read()

    def run_remake(self, transcribe=None, **kw):
        return remake.remake(self.data_dir, self.keystore, self.store, self.mid,
                             transcribe or fake_transcribe(self.calls), **kw)

    def backups(self):
        return sorted(n for n in os.listdir(os.path.dirname(self.path)) if ".before-remake" in n)

    def test_new_transcript_is_made_and_the_old_one_is_kept_byte_for_byte(self):
        out = self.run_remake()
        self.assertEqual((out["result"], out["old_lines"], out["new_lines"]),
                         ("made again", 2, 1))
        self.assertEqual(self.calls, [("microphone", 0, len(tone(7)))])      # one window: under 30 s
        self.assertEqual(len(self.saved()), 1)
        self.assertEqual(self.backups(), ["%s.json.before-remake" % self.mid])
        with open(self.path + ".before-remake", "rb") as f:
            self.assertEqual(f.read(), self.before)
        self.assertEqual(len(self.events(remake.EVENT)), 1)

    def test_a_long_recording_is_made_again_in_30_second_windows(self):
        with mock.patch.object(remake.post_meeting, "recorded_audio",
                               return_value=({"system_audio": tone(40)}, [])):
            self.run_remake()
        self.assertEqual(len(self.calls), 2)                 # 40 s is two windows, not one run

    def test_a_failed_run_leaves_the_old_transcript_untouched(self):
        def broken(pcm, source, start_ms):
            raise TranscriptionFailed("whisper-cli exited 1")
        with self.assertRaises(remake.RemakeError):
            self.run_remake(broken)
        self.assertEqual(open(self.path, "rb").read(), self.before)
        self.assertEqual(self.backups(), [])
        self.assertEqual(self.events(remake.EVENT), [])

    def test_running_it_twice_does_nothing_the_second_time(self):
        self.run_remake()
        after = open(self.path, "rb").read()
        out = self.run_remake()
        self.assertIn("nothing to do", out["result"])
        self.assertEqual(open(self.path, "rb").read(), after)
        self.assertEqual(len(self.backups()), 1)

    def test_dry_run_saves_nothing(self):
        out = self.run_remake(dry_run=True)
        self.assertEqual((out["old_lines"], out["new_lines"]), (2, 1))
        self.assertEqual(open(self.path, "rb").read(), self.before)
        self.assertEqual(self.backups(), [])

    def test_hand_corrected_lines_are_not_replaced_without_force(self):
        fixed = [Segment(0, 3000, "microphone", "You", "right words", original_text="wrong")]
        transcript.save(self.path, self.mid, fixed, self.store)
        before = open(self.path, "rb").read()
        with self.assertRaises(remake.RemakeError) as cm:
            self.run_remake()
        self.assertIn("corrected by hand", str(cm.exception))
        self.assertEqual(open(self.path, "rb").read(), before)
        self.assertEqual(self.run_remake(force=True)["corrected_lines_dropped"], 1)
        self.assertEqual(len(self.backups()), 1)

    def test_a_transcript_changed_while_whisper_ran_is_not_replaced(self):
        good = fake_transcribe(self.calls)

        def edited_meanwhile(pcm, source, start_ms):
            out = good(pcm, source, start_ms)
            transcript.save(self.path, self.mid,
                            [Segment(0, 3000, "microphone", "You", "typed meanwhile",
                                     original_text="x")], self.store)
            return out
        with self.assertRaises(remake.RemakeError) as cm:
            self.run_remake(edited_meanwhile)
        self.assertIn("changed", str(cm.exception))
        self.assertEqual(self.backups(), [])
        self.assertEqual(self.events(remake.EVENT), [])
        self.assertEqual(self.saved()[0].text, "typed meanwhile")

    def test_a_meeting_without_a_transcript_is_refused(self):
        os.remove(self.path)
        with self.assertRaises(remake.RemakeError):
            self.run_remake()


if __name__ == "__main__":
    unittest.main()
