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


def read_json(path):
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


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
                         hashlib.sha256(Path(self.path).read_bytes()).hexdigest())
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
