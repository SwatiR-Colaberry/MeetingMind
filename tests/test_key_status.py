"""STORY-L03 step 1: say whether the encryption key is there and opens saved files, read-only.
Run with: python3 -m unittest discover -s tests -p test_key_status.py"""
import base64
import io
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stdout

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from meetingmind import audio_store as A  # noqa: E402
from meetingmind import key_status as K  # noqa: E402
from meetingmind import runner  # noqa: E402
from meetingmind import transcript as T  # noqa: E402
from meetingmind.audio_store import MemoryKeyStore  # noqa: E402
from meetingmind.clock import FakeClock  # noqa: E402
from meetingmind.store import Store  # noqa: E402


class FakeKeyring:
    """A stand-in for the macOS Keychain that records what was written."""
    def __init__(self, value=None):
        self.value, self.writes = value, 0

    def get_password(self, service, account):
        return self.value

    def set_password(self, service, account, value):
        self.value, self.writes = value, self.writes + 1


class KeyStatusTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.audio = os.path.join(self.dir, "audio")
        self.store = Store(os.path.join(self.dir, "m.db"), FakeClock())
        self.addCleanup(self.store.close)
        self.mid = self.store.detect_meeting("zoom", "call-k")[0]["id"]
        self.keys = MemoryKeyStore()
        self.keys.get_or_create()               # a key exists, as it does once MeetingMind ran
        self.addCleanup(T.set_key_store, T._KEY_STORE)
        T.set_key_store(self.keys)

    def save_files(self):
        T.save(T.transcript_path(self.dir, self.mid), self.mid,
               [T.make_segment("microphone", 0, 1000, "made-up: the budget is forty thousand")],
               self.store)
        w = A.EncryptedAudioWriter(A.segment_path(self.audio, self.mid, "microphone", 1),
                                   self.keys.get_or_create(), self.mid, "microphone", 1)
        w.write(bytes(range(256)) * 10)
        w.close()

    def test_a_key_that_opens_the_saved_files_is_reported_ok(self):
        self.save_files()
        r = K.check(self.dir, self.audio, self.keys)
        self.assertEqual((r["key"], r["transcripts"], r["recordings"], r["ok"]),
                         ("present", "opens", "opens", True))

    def test_a_missing_key_is_reported_and_never_created(self):
        self.save_files()
        empty = MemoryKeyStore()
        empty.key = None
        r = K.check(self.dir, self.audio, empty)
        self.assertEqual((r["key"], r["ok"]), ("missing", False))
        self.assertEqual(empty.creations, 0)

    def test_a_different_key_is_reported_as_not_opening_the_files(self):
        self.save_files()
        other = MemoryKeyStore()
        other.get_or_create()                                   # e.g. a key made after a loss
        r = K.check(self.dir, self.audio, other)
        self.assertEqual((r["key"], r["transcripts"], r["recordings"], r["ok"]),
                         ("present", "does_not_open", "does_not_open", False))

    def test_nothing_saved_yet_is_ok_and_says_so(self):
        r = K.check(self.dir, self.audio, self.keys)
        self.assertEqual((r["transcripts"], r["recordings"], r["ok"]),
                         ("none_to_check", "none_to_check", True))

    def test_a_plain_transcript_proves_nothing_about_the_key(self):
        path = T.transcript_path(self.dir, self.mid)
        os.makedirs(os.path.dirname(path))
        with open(path, "wb") as f:
            f.write(b'{"meeting_id": "x", "segments": []}')
        self.assertEqual(K.check(self.dir, self.audio, self.keys)["transcripts"], "none_to_check")

    def test_the_oldest_and_newest_files_are_both_tried(self):
        self.save_files()
        other = self.store.detect_meeting("zoom", "call-k2")[0]["id"]
        T.save(T.transcript_path(self.dir, other), other, [], self.store)
        os.utime(T.transcript_path(self.dir, self.mid), (1000, 1000))     # the old one
        T.set_key_store(MemoryKeyStore())                                 # the new one: another key
        T.save(T.transcript_path(self.dir, other), other, [T.make_segment("microphone", 0, 9, "x")],
               self.store)
        T.set_key_store(self.keys)
        r = K.check(self.dir, self.audio, self.keys)
        self.assertEqual(r["transcripts"], "does_not_open")               # the newest fails

    def test_the_report_never_contains_the_key(self):
        self.save_files()
        key = self.keys.get_or_create()
        r = K.check(self.dir, self.audio, self.keys)
        text = repr(r) + "\n".join(K.lines(r))
        for form in (key.hex(), base64.b64encode(key).decode(), repr(key)):
            self.assertNotIn(form, text)

    def test_the_keychain_peek_never_writes_a_key(self):
        ring = FakeKeyring()
        keys = A.KeyringKeyStore(backend=ring)
        self.assertIsNone(keys.peek())
        self.assertEqual(ring.writes, 0)
        self.assertIsNotNone(A.KeyringKeyStore(backend=FakeKeyring(
            base64.b64encode(b"k" * 32).decode())).peek())

    def test_the_command_prints_and_returns_the_result(self):
        self.save_files()

        class Args:
            data_dir = self.dir
        out = io.StringIO()
        with redirect_stdout(out):
            code = runner.cmd_key_status(Args, keystore=self.keys)
        self.assertEqual(code, 0)
        self.assertIn("present", out.getvalue())
        out = io.StringIO()
        with redirect_stdout(out):
            other = MemoryKeyStore()
            other.get_or_create()
            code = runner.cmd_key_status(Args, keystore=other)
        self.assertEqual(code, 1)
        self.assertIn("does not open", out.getvalue())


if __name__ == "__main__":
    unittest.main()
