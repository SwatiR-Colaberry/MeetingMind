"""STORY-009: the one-time command that encrypts transcripts saved before encryption existed.
Run with: python3 -m unittest discover -s tests -p test_encrypt_existing.py"""
import hashlib
import json
import os
import sys
import tempfile
import time
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from meetingmind import encrypt_existing as E  # noqa: E402
from meetingmind import transcript as T  # noqa: E402
from meetingmind import transcript_crypto as C  # noqa: E402
from meetingmind.audio_store import MemoryKeyStore  # noqa: E402
from meetingmind.clock import FakeClock  # noqa: E402
from meetingmind.store import Store  # noqa: E402


class EncryptExistingTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.store = Store(os.path.join(self.dir, "m.db"), FakeClock())
        self.addCleanup(self.store.close)
        self.mid = self.store.detect_meeting("zoom", "old-call")[0]["id"]
        self.keys = MemoryKeyStore()
        previous = T._KEY_STORE
        self.addCleanup(T.set_key_store, previous)
        T.set_key_store(self.keys)
        self.path = T.transcript_path(self.dir, self.mid)
        os.makedirs(os.path.dirname(self.path))
        self.body = json.dumps(T.to_dict(self.mid, [T.make_segment(
            "microphone", 0, 1000, "made-up: the budget is forty thousand")]),
            indent=1, sort_keys=True).encode()
        with open(self.path, "wb") as f:
            f.write(self.body)
        old = time.time() - 3600
        os.utime(self.path, (old, old))               # saved an hour ago, not being written now

    def run_it(self, apply):
        return E.run(self.dir, self.store, apply=apply, now=time.time())

    def test_a_dry_run_reports_and_changes_nothing(self):
        r = self.run_it(False)
        self.assertEqual((r["would_convert"], r["converted"]), (1, 0))
        self.assertEqual(open(self.path, "rb").read(), self.body)
        self.assertEqual(self.store.entries(self.mid, "transcript.encrypted"), [])

    def test_apply_encrypts_and_the_text_and_its_sha_are_unchanged(self):
        r = self.run_it(True)
        self.assertEqual((r["converted"], r["failed"]), (1, []))
        raw = open(self.path, "rb").read()
        self.assertTrue(C.is_encrypted(raw))
        self.assertNotIn(b"budget", raw)
        self.assertEqual(T.read_bytes(self.path), self.body)
        [line] = self.store.entries(self.mid, "transcript.encrypted")
        self.assertEqual(line["detail"]["sha256"], hashlib.sha256(self.body).hexdigest())
        self.assertFalse([n for n in os.listdir(os.path.dirname(self.path)) if n.endswith(".tmp")])

    def test_running_it_twice_converts_nothing_the_second_time(self):
        self.run_it(True)
        again = self.run_it(True)
        self.assertEqual((again["converted"], again["already_encrypted"]), (0, 1))
        self.assertEqual(len(self.store.entries(self.mid, "transcript.encrypted")), 1)

    def test_a_file_written_in_the_last_two_minutes_is_left_alone(self):
        os.utime(self.path, None)
        r = self.run_it(True)
        self.assertEqual((r["converted"], len(r["skipped"])), (0, 1))
        self.assertEqual(open(self.path, "rb").read(), self.body)

    def test_a_file_that_is_not_a_transcript_is_reported_and_not_touched(self):
        junk = os.path.join(os.path.dirname(self.path), "not-a-transcript.json")
        open(junk, "wb").write(b"{broken")
        os.utime(junk, (time.time() - 3600,) * 2)
        r = self.run_it(True)
        self.assertEqual(r["converted"], 1)
        self.assertEqual([s["file"] for s in r["skipped"]], ["not-a-transcript.json"])
        self.assertEqual(open(junk, "rb").read(), b"{broken")

    def test_a_failed_check_leaves_the_plain_file_and_says_so(self):
        original = C.decrypt

        def broken(*a, **k):
            raise C.TranscriptCryptoError("simulated")
        E.transcript_crypto.decrypt = broken
        self.addCleanup(setattr, E.transcript_crypto, "decrypt", original)
        r = self.run_it(True)
        self.assertEqual((r["converted"], len(r["failed"])), (0, 1))
        self.assertEqual(open(self.path, "rb").read(), self.body)

    def test_with_no_key_store_it_refuses_before_touching_anything(self):
        T.set_key_store(None)
        with self.assertRaises(C.TranscriptCryptoError):
            self.run_it(True)
        self.assertEqual(open(self.path, "rb").read(), self.body)


if __name__ == "__main__":
    unittest.main()
