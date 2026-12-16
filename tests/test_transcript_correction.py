"""STORY-007: correcting a saved transcript (REQ-021).

The transcript on disk is what a later read, export or summary uses, so a correction must land
there, keep what speech-to-text heard, and leave an audit line per changed line. A failed save
must leave the old file untouched and say so in the audit trail."""
import hashlib
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from meetingmind.clock import FakeClock  # noqa: E402
from meetingmind.store import Store  # noqa: E402
from meetingmind import transcript as T  # noqa: E402
from meetingmind import transcript as _transcript_for_keys  # noqa: E402
from meetingmind.audio_store import MemoryKeyStore as _MemoryKeys  # noqa: E402
_transcript_for_keys.set_key_store(_MemoryKeys())   # STORY-009: transcripts are saved encrypted


def read_json(path):
    return json.loads(T.read_bytes(path).decode("utf-8"))   # decrypted (STORY-009)


def file_sha(path):
    return hashlib.sha256(T.read_bytes(path)).hexdigest()    # of the text, not the encrypted file


class CorrectionTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.store = Store(os.path.join(self.dir, "m.db"), FakeClock())
        self.mid = self.store.detect_meeting("zoom", "call-1")[0]["id"]
        self.path = T.transcript_path(self.dir, self.mid)
        # line 0: You 500-2000, line 1: Remote 1200-3000 (file order)
        T.save(self.path, self.mid, [T.make_segment("system_audio", 1200, 3000, "can you here me"),
                                     T.make_segment("microphone", 500, 2000, "so the plan is")],
               self.store)
        self.base = file_sha(self.path)

    def tearDown(self):
        self.store.close()

    def corrected(self):
        return self.store.entries(self.mid, "transcript.corrected")

    def test_correction_is_stored_and_keeps_what_was_heard(self):
        result = T.correct(self.path, {1: "can you hear me"}, self.store, self.base, "save-1")
        self.assertEqual(result["changed"], 1)
        self.assertEqual(result["sha256"], file_sha(self.path))
        _, segs = T.load(self.path)
        self.assertEqual(segs[1].text, "can you hear me")
        self.assertEqual(segs[1].original_text, "can you here me")
        self.assertEqual((segs[1].speaker, segs[1].start_ms, segs[1].end_ms), ("Remote", 1200, 3000))
        self.assertIsNone(segs[0].original_text)            # untouched line stays as heard
        self.assertNotIn("original_text", read_json(self.path)["segments"][0])

    def test_each_changed_line_is_audited_without_its_words(self):
        T.correct(self.path, {0: "so the plan was", 1: "can you hear me"},
                  self.store, self.base, "save-1")
        lines = self.corrected()
        self.assertEqual(sorted(e["detail"]["line"] for e in lines), [0, 1])
        one = [e for e in lines if e["detail"]["line"] == 1][0]["detail"]
        self.assertEqual((one["speaker"], one["start_ms"], one["end_ms"]), ("Remote", 1200, 3000))
        self.assertEqual(one["before_sha256"], hashlib.sha256(b"can you here me").hexdigest())
        self.assertEqual(one["after_sha256"], hashlib.sha256(b"can you hear me").hexdigest())
        self.assertNotIn("hear me", json.dumps(lines))        # hashes, not the words
        saved = self.store.entries(self.mid, "transcript.saved")
        self.assertEqual(saved[-1]["detail"]["sha256"], file_sha(self.path))

    def test_the_same_save_sent_twice_adds_nothing(self):
        T.correct(self.path, {1: "can you hear me"}, self.store, self.base, "save-1")
        before = len(self.store.entries(self.mid))
        again = T.correct(self.path, {1: "can you hear me"}, self.store, self.base, "save-1")
        self.assertEqual(again["changed"], 0)
        self.assertEqual(len(self.store.entries(self.mid)), before)

    def test_correcting_twice_keeps_the_first_heard_text(self):
        r = T.correct(self.path, {1: "can you hear me"}, self.store, self.base, "save-1")
        T.correct(self.path, {1: "can you hear me now"}, self.store, r["sha256"], "save-2")
        seg = T.load(self.path)[1][1]
        self.assertEqual(seg.original_text, "can you here me")
        self.assertEqual(len(self.corrected()), 2)

    def test_changing_back_to_what_was_heard_clears_the_mark(self):
        r = T.correct(self.path, {1: "can you hear me"}, self.store, self.base, "save-1")
        T.correct(self.path, {1: "can you here me"}, self.store, r["sha256"], "save-2")
        self.assertIsNone(T.load(self.path)[1][1].original_text)
        self.assertEqual(file_sha(self.path), self.base)

    def test_bad_edits_are_refused_and_nothing_is_written(self):
        for edits in ({1: "   "}, {1: None}, {5: "x"}, {-1: "x"}, {"1": "x"}):
            with self.assertRaises(T.TranscriptError, msg=edits):
                T.correct(self.path, edits, self.store, self.base, "save-1")
        with self.assertRaises(T.TranscriptError):
            T.correct(self.path, {1: "x"}, self.store, self.base, "")
        self.assertEqual(file_sha(self.path), self.base)
        self.assertEqual(self.corrected(), [])

    def test_edits_made_on_an_older_copy_are_refused(self):
        T.correct(self.path, {1: "can you hear me"}, self.store, self.base, "save-1")
        now = file_sha(self.path)
        with self.assertRaises(T.StaleTranscriptError):        # a second tab, opened earlier
            T.correct(self.path, {0: "so the plan was"}, self.store, self.base, "save-2")
        self.assertEqual(file_sha(self.path), now)

    def test_failed_save_leaves_the_file_and_is_audited(self):
        # failure path: transcript corrections are not saved
        with mock.patch.object(T.os, "replace", side_effect=OSError("disk full")):
            with self.assertRaises(T.CorrectionNotSaved) as caught:
                T.correct(self.path, {1: "can you hear me"}, self.store, self.base, "save-1")
        self.assertIn("disk full", str(caught.exception))
        self.assertEqual(file_sha(self.path), self.base)
        self.assertEqual(T.load(self.path)[1][1].text, "can you here me")
        failed = self.store.entries(self.mid, "transcript.save_failed")
        self.assertEqual(len(failed), 1)
        self.assertEqual(failed[0]["detail"]["during"], "correction")
        # the retry of the same Save succeeds and does not log its corrections twice
        T.correct(self.path, {1: "can you hear me"}, self.store, self.base, "save-1")
        self.assertEqual(T.load(self.path)[1][1].text, "can you hear me")
        self.assertEqual(len(self.corrected()), 1)

    def test_a_saved_transcript_is_readable_by_its_owner_only(self):
        # what was said in a meeting: no other account on this Mac may read the file
        T.correct(self.path, {1: "can you hear me"}, self.store, self.base, "save-1")
        self.assertEqual(os.stat(self.path).st_mode & 0o777, 0o600)
        self.assertFalse(os.path.exists(self.path + ".tmp"))

    def test_an_audit_that_cannot_be_written_means_not_saved(self):
        # failure path: transcript corrections are not saved (the database is busy)
        import sqlite3
        with mock.patch.object(self.store, "audit",
                               side_effect=sqlite3.OperationalError("database is locked")):
            with self.assertRaises(T.CorrectionNotSaved) as caught:
                T.correct(self.path, {1: "can you hear me"}, self.store, self.base, "save-1")
        self.assertIn("database is locked", str(caught.exception))
        self.assertEqual(file_sha(self.path), self.base)

    def test_old_transcripts_without_the_field_still_load(self):
        data = read_json(self.path)
        self.assertTrue(all("original_text" not in s for s in data["segments"]))
        self.assertEqual(len(T.load(self.path)[1]), 2)

    def test_an_empty_original_text_in_the_file_is_refused(self):
        data = read_json(self.path)
        data["segments"][0]["original_text"] = "  "
        with self.assertRaises(T.TranscriptError):
            T.from_dict(data)


if __name__ == "__main__":
    unittest.main()
