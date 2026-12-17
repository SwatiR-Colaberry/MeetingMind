"""STORY-L02: give a voice a name, for this meeting only (acceptance 4)."""
import hashlib
import os
import sys
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from meetingmind.clock import FakeClock  # noqa: E402
from meetingmind.store import Store  # noqa: E402
from meetingmind import transcript as T  # noqa: E402
from meetingmind.audio_store import MemoryKeyStore  # noqa: E402
T.set_key_store(MemoryKeyStore())


def line(source, a, b, text, speaker=None):
    s = T.make_segment(source, a, b, text)
    return replace(s, speaker=speaker) if speaker else s


class Rename(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.store = Store(os.path.join(self.dir, "m.db"), FakeClock())
        self.mid = self.store.detect_meeting("zoom", "call-1")[0]["id"]
        self.path = T.transcript_path(self.dir, self.mid)
        T.save(self.path, self.mid, [
            line("system_audio", 0, 2000, "one", "Voice 1"), line("microphone", 2000, 3000, "me"),
            line("system_audio", 3000, 5000, "two", "Voice 2"),
            line("system_audio", 5000, 6000, "three", "Voice 2"),
            line("system_audio", 6000, 7000, "four")], self.store)
        self.base = self.sha()

    def tearDown(self):
        self.store.close()

    def sha(self):
        return hashlib.sha256(T.read_bytes(self.path)).hexdigest()

    def names(self):
        return [s.speaker for s in T.load(self.path)[1]]

    def go(self, old="Voice 2", new="Priya", base=None, edit="e1"):
        return T.rename_speaker(self.path, old, new, self.store, base or self.base, edit)

    def test_every_line_of_the_voice_gets_the_name_and_nothing_else_changes(self):
        before = [(s.start_ms, s.end_ms, s.text, s.source) for s in T.load(self.path)[1]]
        out = self.go()
        self.assertEqual(out["changed"], 2)
        self.assertEqual(self.names(), ["Voice 1", "You", "Priya", "Priya", "Remote"])
        self.assertEqual([(s.start_ms, s.end_ms, s.text, s.source) for s in T.load(self.path)[1]],
                         before)

    def test_saving_twice_changes_nothing(self):
        self.go()
        after = T.read_bytes(self.path)
        out = self.go(base=self.sha())                        # same edit again
        self.assertEqual(out["changed"], 0)
        self.assertEqual(self.go(base=self.base)["changed"], 0)   # a retry with the old base
        self.assertEqual(T.read_bytes(self.path), after)
        self.assertEqual(len(self.store.entries(self.mid, "transcript.speaker_renamed")), 1)

    def test_a_name_can_be_changed_again_or_set_back_to_voice_n(self):
        self.go()
        self.go("Priya", "Priya R.", base=self.sha(), edit="e2")
        self.assertEqual(self.names()[2], "Priya R.")
        self.go("Priya R.", "Voice 2", base=self.sha(), edit="e3")
        self.assertEqual(self.names()[2:4], ["Voice 2", "Voice 2"])

    def test_the_audit_line_has_counts_and_hashes_not_the_name(self):
        self.go()
        e = self.store.entries(self.mid, "transcript.speaker_renamed")[0]
        self.assertEqual(e["detail"]["lines"], 2)
        self.assertNotIn("Priya", str(e))

    def test_a_changed_transcript_is_refused_and_nothing_is_written(self):
        before = T.read_bytes(self.path)
        with self.assertRaises(T.StaleTranscriptError):
            self.go(base="0" * 64)
        self.assertEqual(T.read_bytes(self.path), before)

    def test_things_that_cannot_be_renamed_or_named(self):
        before = T.read_bytes(self.path)
        for old, new in (("You", "Priya"), ("Remote", "Priya"), ("Voice 2", "You"),
                         ("Voice 2", "remote"), ("Voice 2", ""), ("Voice 2", "  "),
                         ("Voice 2", "A" * 41), ("Voice 2", "Pri\x07ya"),
                         ("Voice 2", "voice 1"),
                         ("Voice 2", "Voice 1"), ("Voice 2", "VOICE 1")):
            with self.assertRaises(T.TranscriptError, msg=(old, new)):
                self.go(old, new)
        with self.assertRaises(T.TranscriptError):
            self.go(edit="")
        self.assertEqual(T.read_bytes(self.path), before)

    def test_another_voices_name_cannot_be_taken(self):
        self.go()
        with self.assertRaises(T.TranscriptError):
            self.go("Voice 1", "priya", base=self.sha(), edit="e2")

    def test_a_voice_that_is_not_there_changes_nothing(self):
        self.assertEqual(self.go("Voice 9", "Priya")["changed"], 0)

    def test_a_save_that_fails_leaves_the_file_and_says_so(self):
        before = T.read_bytes(self.path)
        with mock.patch.object(T, "save", side_effect=OSError("disk full")):
            with self.assertRaises(T.CorrectionNotSaved):
                self.go()
        self.assertEqual(T.read_bytes(self.path), before)
        self.assertEqual(len(self.store.entries(self.mid, "transcript.save_failed")), 1)


if __name__ == "__main__":
    unittest.main()
