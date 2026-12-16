import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from meetingmind.clock import FakeClock  # noqa: E402
from meetingmind.store import Store  # noqa: E402
from meetingmind import transcript as T  # noqa: E402
from meetingmind import transcript as _transcript_for_keys  # noqa: E402
from meetingmind.audio_store import MemoryKeyStore as _MemoryKeys  # noqa: E402
_transcript_for_keys.set_key_store(_MemoryKeys())   # STORY-009: transcripts are saved encrypted


def read_json(path):
    return json.loads(T.read_bytes(path).decode("utf-8"))   # decrypted (STORY-009)


def seg(source, start, end, text, window=None):
    return T.make_segment(source, start, end, text, window)


class SegmentTests(unittest.TestCase):
    def test_speaker_comes_from_source(self):
        self.assertEqual(seg("microphone", 0, 900, "hello").speaker, "You")
        self.assertEqual(seg("system_audio", 0, 900, "hi").speaker, "Remote")

    def test_refuses_what_would_mislead(self):
        bad = [("speaker", 0, 10, "x"),     # unknown source: no honest speaker label
               ("microphone", -1, 10, "x"),        # before the audio starts
               ("microphone", 500, 400, "x"),      # ends before it starts
               ("microphone", 0, 10, "   ")]       # nothing was said
        for args in bad:
            with self.assertRaises(T.TranscriptError, msg=args):
                seg(*args)

    def test_timestamp_outside_its_audio_window_is_refused(self):
        # failure path: timestamps not aligned with the audio segment they came from
        with self.assertRaises(T.TranscriptError):
            seg("microphone", 3900, 4200, "late", window=(0, 4000))
        self.assertEqual(seg("microphone", 3900, 4000, "ok", window=(0, 4000)).end_ms, 4000)


class SourceNameTests(unittest.TestCase):
    def test_every_source_capture_records_has_a_speaker(self):
        # Capture's names, not ours: a mismatch here means no live transcript at all.
        from meetingmind.mac_capture import FRAME_SOURCES
        from meetingmind.manual_record import sources_for
        self.assertEqual(set(T.SPEAKERS), set(FRAME_SOURCES.values()))
        for mic_only in (True, False):
            for source in sources_for(mic_only):
                self.assertIn(source, T.SPEAKERS)


class OrderTests(unittest.TestCase):
    def test_overlapping_speech_keeps_both_in_chronological_order(self):
        segs = [seg("system_audio", 1200, 3000, "can you hear me"),
                seg("microphone", 500, 2000, "so the plan is"),
                seg("microphone", 3100, 4000, "yes I can")]
        ordered = T.merge(segs)
        self.assertEqual([s.text for s in ordered],
                         ["so the plan is", "can you hear me", "yes I can"])
        pairs = T.overlaps(segs)
        self.assertEqual(len(pairs), 1)
        self.assertEqual({pairs[0][0].speaker, pairs[0][1].speaker}, {"You", "Remote"})

    def test_ties_are_deterministic(self):
        a, b = seg("system_audio", 1000, 1500, "b"), seg("microphone", 1000, 1500, "a")
        self.assertEqual(T.merge([a, b]), T.merge([b, a]))

    def test_render_line(self):
        self.assertEqual(T.render_line(seg("system_audio", 3_725_004, 3_726_000, "hi")),
                         "[01:02:05.004] Remote: hi")


class EchoTests(unittest.TestCase):
    """Decision Q48: a "You" line that repeats what "Remote" said is marked as likely echo,
    never removed. Cases are modelled on real meetings (lags of 0 and ~10.6 s were seen)."""

    def remote_then_echo(self, lag):
        said = [(1000, 4000, "process but what we're building for them"),
                (4000, 7000, "We're already identified."),
                (7000, 9500, "and the human processes"),
                (9500, 12000, "Who needs to do what? And then"),
                (12000, 15000, "With this inquiry form, right?")]
        out = [seg("system_audio", a, b, t) for a, b, t in said]
        # the microphone's copy: same words, cut at other places, `lag` later
        out += [seg("microphone", 1000 + lag, 5500 + lag,
                    "process but what we're building for them. We're already"),
                seg("microphone", 5500 + lag, 9500 + lag, "identified. And the human processes"),
                seg("microphone", 9500 + lag, 12000 + lag, "who needs to do what and then"),
                seg("microphone", 12000 + lag, 15000 + lag, "with this inquiry form right")]
        return out

    def test_echo_at_the_same_moment_is_marked(self):
        segs = T.merge([seg("system_audio", 118900, 121000, "Yes, I can hear you clearly."),
                        seg("microphone", 118950, 121050, "Yes, I can hear you clearly."),
                        seg("microphone", 125000, 128000, "Great, let us start with the budget.")])
        self.assertEqual(T.echo_lag(segs), 50)
        self.assertEqual([(s.speaker, e) for s, e in zip(segs, T.likely_echo(segs))],
                         [("Remote", False), ("You", True), ("You", False)])

    def test_echo_that_trails_by_seconds_is_found_through_the_meetings_lag(self):
        segs = T.merge(self.remote_then_echo(lag=10574) + [
            seg("microphone", 30000, 33000, "So I think we should ship it on Monday.")])
        self.assertEqual(T.echo_lag(segs), 10574)
        marked = [s.text for s, e in zip(segs, T.likely_echo(segs)) if e]
        self.assertEqual(len(marked), 4)
        self.assertNotIn("So I think we should ship it on Monday.", marked)
        self.assertTrue(all(s.speaker == "You" for s, e in zip(segs, T.likely_echo(segs)) if e))

    def test_short_lines_alone_are_never_called_echo(self):
        # no confident pair in the meeting: "Yes." on both sides is a coincidence, not echo
        segs = T.merge([seg("system_audio", 1000, 1500, "Yes."),
                        seg("microphone", 1100, 1600, "Yes."),
                        seg("system_audio", 2000, 4000, "Can everyone see my screen?"),
                        seg("microphone", 4200, 6000, "I can see your screen fine.")])
        self.assertIsNone(T.echo_lag(segs))
        self.assertEqual(T.likely_echo(segs), [False] * 4)

    def test_a_reply_right_after_the_remote_line_is_not_echo(self):
        segs = T.merge(self.remote_then_echo(lag=0) + [
            seg("microphone", 15200, 18000, "Right, the inquiry form goes to sales first.")])
        echo = dict(zip([s.text for s in segs], T.likely_echo(segs)))
        self.assertFalse(echo["Right, the inquiry form goes to sales first."])
        self.assertTrue(echo["with this inquiry form right"])

    def test_marks_follow_the_order_given_and_the_saved_file_does_not_change(self):
        segs = list(reversed(T.merge(self.remote_then_echo(lag=3300))))
        echo = T.likely_echo(segs)
        self.assertEqual(len(echo), len(segs))
        for s, e in zip(segs, echo):
            self.assertEqual(e, s.speaker == "You", s.text)
        d = T.to_dict("m", segs)                 # the file format is untouched (version 1)
        self.assertEqual(d["version"], 1)
        self.assertNotIn("likely_echo", json.dumps(d))
        self.assertEqual(T.from_dict(d), T.merge(segs))

    def test_an_empty_or_one_sided_transcript_has_no_echo(self):
        self.assertEqual(T.likely_echo([]), [])
        only_you = [seg("microphone", 0, 900, "Testing one two three four")]
        self.assertEqual(T.likely_echo(only_you), [False])


class SaveTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.store = Store(os.path.join(self.dir, "m.db"), FakeClock())
        self.mid = self.store.detect_meeting("zoom", "call-1")[0]["id"]
        self.path = T.transcript_path(self.dir, self.mid)
        self.segs = [seg("system_audio", 1200, 3000, "can you hear me"),
                     seg("microphone", 500, 2000, "so the plan is")]

    def tearDown(self):
        self.store.close()

    def test_saved_file_has_speakers_and_timestamps_and_an_audit_line(self):
        entry, created = T.save(self.path, self.mid, self.segs, self.store)
        self.assertTrue(created)
        data = read_json(self.path)
        for s in data["segments"]:
            self.assertIn(s["speaker"], ("You", "Remote"))
            self.assertIsInstance(s["start_ms"], int)
            self.assertIsInstance(s["end_ms"], int)
        self.assertEqual(entry["event"], "transcript.saved")
        self.assertEqual(entry["detail"]["segments"], 2)
        self.assertEqual(entry["detail"]["speakers"], ["Remote", "You"])
        import hashlib
        self.assertEqual(entry["detail"]["sha256"],
                         hashlib.sha256(T.read_bytes(self.path)).hexdigest())
        mid, loaded = T.load(self.path)
        self.assertEqual((mid, loaded), (self.mid, T.merge(self.segs)))

    def test_saving_same_content_twice_adds_no_audit_line(self):
        T.save(self.path, self.mid, self.segs, self.store)
        _, created = T.save(self.path, self.mid, list(reversed(self.segs)), self.store)
        self.assertFalse(created)
        self.assertEqual(len(self.store.entries(self.mid, "transcript.saved")), 1)

    def test_audit_failure_leaves_no_file(self):
        class Broken:
            def audit(self, *a, **k):
                raise RuntimeError("db locked")
        with self.assertRaises(RuntimeError):
            T.save(self.path, self.mid, self.segs, Broken())
        self.assertFalse(os.path.exists(self.path))
        self.assertFalse(os.path.exists(self.path + ".tmp"))

    def test_tampered_file_is_refused_on_load(self):
        T.save(self.path, self.mid, self.segs, self.store)
        data = read_json(self.path)
        data["segments"][0]["speaker"] = "Remote"   # was You
        Path(self.path).write_text(json.dumps(data), encoding="utf-8")
        with self.assertRaises(T.TranscriptError):
            T.load(self.path)


if __name__ == "__main__":
    unittest.main()
