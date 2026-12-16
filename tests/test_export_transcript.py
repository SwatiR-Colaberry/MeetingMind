"""STORY-009: export one encrypted transcript to a plain file, only when the user asks.
Run with: python3 -m unittest discover -s tests -p test_export_transcript.py"""
import json
import os
import stat
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from meetingmind import export_transcript as X  # noqa: E402
from meetingmind import transcript as T  # noqa: E402
from meetingmind.audio_store import MemoryKeyStore  # noqa: E402
from meetingmind.clock import FakeClock  # noqa: E402
from meetingmind.store import Store  # noqa: E402

SAID = "made-up: the budget is forty thousand"


class ExportTranscriptTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.out_dir = tempfile.mkdtemp()      # somewhere that is not the data folder
        self.store = Store(os.path.join(self.dir, "m.db"), FakeClock())
        self.addCleanup(self.store.close)
        self.mid = self.store.detect_meeting("zoom", "call-x")[0]["id"]
        previous = T._KEY_STORE
        self.addCleanup(T.set_key_store, previous)
        T.set_key_store(MemoryKeyStore())
        self.path = T.transcript_path(self.dir, self.mid)
        os.makedirs(os.path.dirname(self.path))
        T.save(self.path, self.mid, [T.make_segment("microphone", 0, 1000, SAID)], self.store)
        self.out = os.path.join(self.out_dir, "export.txt")

    def export(self, **kw):
        args = dict(out=self.out, fmt="text", force=False)
        args.update(kw)
        return X.run(self.dir, self.store, self.mid, **args)

    def test_text_export_is_readable_and_the_stored_file_stays_encrypted(self):
        self.export()
        self.assertIn(SAID, open(self.out, encoding="utf-8").read())
        self.assertTrue(open(self.path, "rb").read().startswith(b"MMT1"))

    def test_json_export_is_the_decrypted_transcript(self):
        self.export(fmt="json")
        self.assertEqual(open(self.out, "rb").read(), T.read_bytes(self.path))
        self.assertEqual(json.load(open(self.out))["segments"][0]["text"], SAID)

    def test_the_copy_is_private_to_the_owner(self):
        self.export()
        self.assertEqual(stat.S_IMODE(os.stat(self.out).st_mode), 0o600)

    def test_it_will_not_overwrite_a_file_unless_told_to(self):
        with open(self.out, "w") as f:
            f.write("keep me")
        with self.assertRaises(X.ExportError):
            self.export()
        self.assertEqual(open(self.out).read(), "keep me")
        self.export(force=True)
        self.assertIn(SAID, open(self.out, encoding="utf-8").read())

    def test_exporting_twice_writes_one_audit_line(self):
        self.export()
        self.export(force=True)
        lines = self.store.entries(self.mid, "transcript.exported")
        self.assertEqual(len(lines), 1)
        self.assertNotIn(self.out_dir, json.dumps(lines))       # the audit never holds the path

    def test_a_wrong_key_writes_nothing(self):
        T.set_key_store(MemoryKeyStore())                        # a different key
        with self.assertRaises(X.ExportError):
            self.export()
        self.assertFalse(os.path.exists(self.out))
        self.assertEqual(self.store.entries(self.mid, "transcript.exported"), [])

    def test_no_key_store_refuses(self):
        T.set_key_store(None)
        with self.assertRaises(Exception):
            self.export()
        self.assertFalse(os.path.exists(self.out))

    def test_an_unknown_meeting_is_refused(self):
        with self.assertRaises(X.ExportError):
            X.run(self.dir, self.store, "no-such-meeting", out=self.out, fmt="text", force=False)

    def test_a_meeting_id_cannot_climb_out_of_the_folder(self):
        with self.assertRaises(X.ExportError):
            X.run(self.dir, self.store, "../m", out=self.out, fmt="text", force=False)

    def test_it_will_not_write_inside_the_data_folder(self):
        with self.assertRaises(X.ExportError):
            self.export(out=os.path.join(self.dir, "transcripts", "copy.txt"))

    def test_a_file_the_user_already_has_beside_it_is_never_overwritten(self):
        beside = self.out + ".export.tmp"
        with open(beside, "w") as f:
            f.write("my own file")
        self.export()
        self.assertEqual(open(beside).read(), "my own file")

    def test_a_folder_that_does_not_exist_is_a_clear_error(self):
        with self.assertRaises(X.ExportError):
            self.export(out=os.path.join(self.out_dir, "nope", "export.txt"))
        self.assertEqual(self.store.entries(self.mid, "transcript.exported"), [])

    def test_an_unknown_format_is_refused(self):
        with self.assertRaises(X.ExportError):
            self.export(fmt="pdf")


if __name__ == "__main__":
    unittest.main()
