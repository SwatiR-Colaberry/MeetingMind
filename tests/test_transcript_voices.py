"""STORY-L02: a transcript may carry Voice 1, Voice 2 ... on the Remote lines."""
import sys
import unittest
from dataclasses import replace
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from meetingmind import post_meeting, transcript as T  # noqa: E402
from meetingmind.transcript import make_segment  # noqa: E402


def remote(a, b, text, voice=None):
    s = make_segment("system_audio", a, b, text)
    return replace(s, speaker=voice) if voice else s


class SpeakerOk(unittest.TestCase):
    def test_what_each_source_may_be_called(self):
        ok = T.speaker_ok
        self.assertTrue(ok("microphone", "You"))
        self.assertTrue(ok("system_audio", "Remote"))
        for n in ("Voice 1", "Voice 9", "Voice 12", "Voice 999"):
            self.assertTrue(ok("system_audio", n), n)

    def test_everything_else_is_refused(self):
        ok = T.speaker_ok
        for source, speaker in (("microphone", "Voice 1"), ("microphone", "Remote"),
                                ("system_audio", "You"), ("system_audio", ""),
                                ("system_audio", "Voice 0"),
                                ("system_audio", "Voice 01"), ("system_audio", "voice 1"),
                                ("system_audio", "Voice 1000"), ("system_audio", "Voice 1 "),
                                ("system_audio", "Voice 1\n"), ("system_audio", None),
                                ("system_audio", "remote"), ("system_audio", " Priya"),
                                ("system_audio", "A" * 41), ("system_audio", "Pri\x00ya"),
                                ("microphone", "Priya"),
                                ("system_audio", 1), ("other", "Remote")):
            self.assertFalse(ok(source, speaker), (source, speaker))


class GivenNames(unittest.TestCase):
    def test_a_person_may_be_given_a_name_on_the_call_audio_only(self):
        for n in ("Priya", "Priya R.", "Ana María", "田中", "A" * 40):
            self.assertTrue(T.speaker_ok("system_audio", n), n)
            self.assertFalse(T.speaker_ok("microphone", n), n)


class FileFormat(unittest.TestCase):
    def test_voices_survive_writing_and_reading_and_the_format_version_is_unchanged(self):
        segs = [remote(0, 5000, "one", "Voice 1"), remote(6000, 9000, "two", "Voice 2"),
                make_segment("microphone", 9500, 11000, "me")]
        data = T.to_dict("m1", segs)
        self.assertEqual(data["version"], 1)
        self.assertEqual(data["speakers"], ["Voice 1", "Voice 2", "You"])
        self.assertEqual([s.speaker for s in T.from_dict(data)], ["Voice 1", "Voice 2", "You"])

    def test_an_old_transcript_with_remote_still_reads(self):
        data = T.to_dict("m1", [remote(0, 5000, "one")])
        self.assertEqual(T.from_dict(data)[0].speaker, "Remote")

    def test_a_voice_on_the_microphone_is_refused_when_reading(self):
        data = T.to_dict("m1", [make_segment("microphone", 0, 1000, "me")])
        data["segments"][0]["speaker"] = "Voice 1"
        with self.assertRaises(T.TranscriptError):
            T.from_dict(data)

    def test_the_microphone_name_on_the_call_audio_is_refused_when_reading(self):
        data = T.to_dict("m1", [remote(0, 1000, "x")])
        data["segments"][0]["speaker"] = "You"
        with self.assertRaises(T.TranscriptError):
            T.from_dict(data)

    def test_the_text_line_shows_the_voice(self):
        self.assertIn("Voice 2:", T.render_line(remote(0, 1000, "hi", "Voice 2")))


class EchoStillWorks(unittest.TestCase):
    """Echo is the microphone repeating the call audio; it must follow the audio source, not
    the word Remote, or the first Voice label would switch it off."""
    def segs(self, voice):
        return T.merge([remote(118900, 121000, "Yes, I can hear you clearly.", voice),
                        make_segment("microphone", 118950, 121050, "Yes, I can hear you clearly."),
                        make_segment("microphone", 125000, 128000, "Great, let us start with the budget.")])

    def test_the_lag_and_the_marks_are_the_same_with_or_without_voices(self):
        plain, labelled = self.segs(None), self.segs("Voice 3")
        self.assertEqual(T.echo_lag(labelled), T.echo_lag(plain))
        self.assertEqual(T.echo_lag(labelled), 50)
        self.assertEqual(T.likely_echo(labelled), T.likely_echo(plain))
        self.assertEqual(T.likely_echo(labelled), [False, True, False])


class CheckSpeakers(unittest.TestCase):
    def test_the_after_meeting_check_accepts_voices(self):
        post_meeting.check_speakers([remote(0, 1000, "x", "Voice 1"), remote(0, 1000, "y")])

    def test_it_still_refuses_a_wrong_speaker(self):
        bad = replace(make_segment("microphone", 0, 1000, "x"), speaker="Voice 1")
        with self.assertRaises(T.TranscriptError):
            post_meeting.check_speakers([bad])
        with self.assertRaises(T.TranscriptError):
            post_meeting.check_speakers([replace(remote(0, 1000, "x"), speaker="")])


if __name__ == "__main__":
    unittest.main()


class CallAudioCarriesYourVoice(unittest.TestCase):
    """A call-audio line that repeats a You line is marked as echo; You always stays visible."""
    def lines(self):
        return [make_segment("microphone", 0, 2000, "initial three tasks"),
                remote(100, 2100, "the initial three tasks", "Voice 1"),
                remote(9000, 12000, "have you got any further details on the research", "Voice 2"),
                make_segment("microphone", 13000, 15000, "the research is continuing for now")]

    def test_a_copy_of_you_is_marked_and_you_and_other_people_are_not(self):
        self.assertEqual(T.likely_echo(self.lines()), [False, True, False, False])

    def test_order_does_not_matter_and_nothing_is_removed(self):
        a = self.lines()
        b = list(reversed(a))
        self.assertEqual(T.likely_echo(b), list(reversed(T.likely_echo(a))))
        self.assertEqual(len(a), 4)

    def test_short_lines_and_far_apart_lines_are_not_called_echo(self):
        segs = [make_segment("microphone", 0, 500, "Yes."), remote(100, 600, "Yes.", "Voice 1"),
                make_segment("microphone", 0, 2000, "initial three tasks that you mentioned"),
                remote(60000, 62000, "the initial three tasks that you mentioned", "Voice 2")]
        self.assertEqual(T.likely_echo(segs), [False] * 4)

    def test_a_pair_is_never_hidden_on_both_sides(self):
        # You repeats Remote after a lag (the microphone heard the speakers): You is the echo,
        # and the Remote original stays visible.
        segs = [remote(1000, 4000, "can everyone see my shared screen right now", "Voice 1"),
                make_segment("microphone", 1200, 4200, "can everyone see my shared screen right now"),
                remote(20000, 23000, "we should ship it on monday after the review", "Voice 1"),
                make_segment("microphone", 20200, 23200, "we should ship it on monday after the review")]
        marked = T.likely_echo(segs)
        for i in (0, 2):
            self.assertFalse(marked[i] and marked[i + 1], "both sides of a pair hidden")
