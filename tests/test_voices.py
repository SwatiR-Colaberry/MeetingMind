"""STORY-L02: mark the Remote lines as Voice 1, Voice 2 ... from a diarizer's turns."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from meetingmind import voices  # noqa: E402
from meetingmind.transcript import make_segment  # noqa: E402


def remote(a, b, text="x"):
    return make_segment("system_audio", a, b, text)


def you(a, b, text="y"):
    return make_segment("microphone", a, b, text)


def names(segs):
    return [s.speaker for s in segs]


class LabelVoices(unittest.TestCase):
    def test_three_voices_keep_one_label_each_throughout(self):
        turns = [(0, 10000, "a"), (10000, 20000, "b"), (20000, 30000, "c"),
                 (30000, 40000, "a"), (40000, 50000, "b")]
        segs = [remote(0, 9000), remote(11000, 19000), remote(21000, 29000),
                remote(31000, 39000), remote(41000, 49000)]
        self.assertEqual(names(voices.label_voices(segs, turns)),
                         ["Voice 1", "Voice 2", "Voice 3", "Voice 1", "Voice 2"])

    def test_voices_are_numbered_in_the_order_they_first_speak(self):
        turns = [(5000, 15000, "zzz"), (15000, 25000, "aaa")]
        out = voices.label_voices([remote(5000, 14000), remote(16000, 24000)], turns)
        self.assertEqual(names(out), ["Voice 1", "Voice 2"])

    def test_you_is_never_touched(self):
        turns = [(0, 20000, "a")]
        out = voices.label_voices([you(0, 5000), remote(5000, 15000)], turns)
        self.assertEqual(names(out), ["You", "Voice 1"])

    def test_two_lines_that_overlap_are_both_kept_in_the_same_order(self):
        turns = [(0, 12000, "a"), (8000, 20000, "b")]
        segs = [remote(0, 10000, "first"), remote(9000, 19000, "second")]
        out = voices.label_voices(segs, turns)
        self.assertEqual([s.text for s in out], ["first", "second"])
        self.assertEqual(names(out), ["Voice 1", "Voice 2"])

    def test_nothing_is_dropped_or_reordered_and_only_the_speaker_changes(self):
        turns = [(0, 10000, "a"), (10000, 20000, "b")]
        segs = [remote(0, 5000, "1"), you(2000, 4000, "2"), remote(10000, 15000, "3")]
        out = voices.label_voices(segs, turns)
        self.assertEqual([(s.start_ms, s.end_ms, s.source, s.text) for s in out],
                         [(s.start_ms, s.end_ms, s.source, s.text) for s in segs])

    def test_a_voice_with_under_five_seconds_joins_the_nearest_voice(self):
        turns = [(0, 20000, "a"), (20000, 22000, "tiny"), (22000, 40000, "b")]
        segs = [remote(0, 19000), remote(20500, 21500), remote(23000, 39000)]
        out = voices.label_voices(segs, turns)
        self.assertEqual(len(set(names(out))), 2)
        self.assertIn(out[1].speaker, ("Voice 1", "Voice 2"))

    def test_a_line_is_given_the_voice_it_overlaps_most(self):
        turns = [(0, 10000, "a"), (10000, 20000, "b")]
        out = voices.label_voices([remote(8000, 19000)], turns)
        self.assertEqual(names(out), ["Voice 2"])

    def test_a_line_in_a_gap_takes_the_nearest_voice(self):
        turns = [(0, 10000, "a"), (30000, 40000, "b")]
        out = voices.label_voices([remote(11000, 12000), remote(28000, 29000)], turns)
        self.assertEqual(names(out), ["Voice 1", "Voice 2"])

    def test_if_every_voice_is_short_the_longest_is_kept_so_there_is_one_label(self):
        turns = [(0, 2000, "a"), (3000, 4000, "b")]
        out = voices.label_voices([remote(0, 1500), remote(3000, 3800)], turns)
        self.assertEqual(names(out), ["Voice 1", "Voice 1"])

    def test_a_line_is_judged_where_one_voice_talks_alone_not_where_two_overlap(self):
        # Voice a talks 0-15.5 s; voice c joins at 9.5 s and talks on to 18.5 s. The line at
        # 8.5-15 s has a alone for one second and only the two together after that.
        turns = [(0, 8000, "a"), (8000, 15500, "a"), (9500, 17000, "c"), (12000, 18500, "c"),
                 (30000, 38000, "b"), (50000, 58000, "c")]
        out = voices.label_voices([remote(8500, 15000)], turns)
        self.assertEqual(names(out), ["Voice 1"])

    def test_a_line_with_no_voice_alone_still_gets_the_one_it_overlaps_most(self):
        turns = [(0, 20000, "a"), (0, 12000, "b")]
        out = voices.label_voices([remote(1000, 9000)], turns)
        self.assertEqual(len(out), 1)
        self.assertIn(out[0].speaker, ("Voice 1", "Voice 2"))

    # failure paths: never drop a line, keep "Remote"
    def test_no_turns_keeps_remote(self):
        segs = [remote(0, 1000), you(0, 500)]
        for turns in (None, []):
            self.assertEqual(names(voices.label_voices(segs, turns)), ["Remote", "You"])

    def test_bad_turns_are_ignored_and_remote_stays(self):
        segs = [remote(0, 1000)]
        out = voices.label_voices(segs, [(5000, 1000, "a"), ("x", 2, "b")])
        self.assertEqual(names(out), ["Remote"])

    def test_running_it_twice_changes_nothing(self):
        turns = [(0, 10000, "a"), (10000, 20000, "b")]
        once = voices.label_voices([remote(0, 5000), remote(10000, 15000)], turns)
        self.assertEqual(voices.label_voices(once, turns), once)

    def test_the_input_list_is_not_changed(self):
        segs = [remote(0, 5000)]
        voices.label_voices(segs, [(0, 10000, "a")])
        self.assertEqual(names(segs), ["Remote"])


if __name__ == "__main__":
    unittest.main()
