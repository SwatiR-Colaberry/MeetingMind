"""STORY-009 step 1: encrypt and decrypt transcript bytes (REQ-016).
Run with: python3 -m unittest discover -s tests -p test_transcript_crypto.py"""
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from meetingmind import transcript_crypto as tc  # noqa: E402
from meetingmind.audio_store import MemoryKeyStore  # noqa: E402

PLAIN = b'{"segments": [{"text": "the budget is forty thousand"}]}'


class TranscriptCryptoTests(unittest.TestCase):
    def setUp(self):
        self.keys = MemoryKeyStore()

    def test_encrypted_bytes_hide_the_text_and_round_trip(self):
        blob = tc.encrypt(self.keys, "m1", PLAIN)
        self.assertNotIn(b"budget", blob)
        self.assertTrue(tc.is_encrypted(blob))
        self.assertEqual(tc.decrypt(self.keys, "m1", blob), PLAIN)

    def test_the_same_text_encrypts_differently_each_time(self):
        self.assertNotEqual(tc.encrypt(self.keys, "m1", PLAIN), tc.encrypt(self.keys, "m1", PLAIN))

    def test_plain_json_is_not_reported_as_encrypted(self):
        self.assertFalse(tc.is_encrypted(PLAIN))
        self.assertFalse(tc.is_encrypted(b""))

    def test_the_wrong_key_fails_loudly(self):
        blob = tc.encrypt(self.keys, "m1", PLAIN)
        with self.assertRaises(tc.TranscriptCryptoError):
            tc.decrypt(MemoryKeyStore(), "m1", blob)

    def test_a_damaged_file_is_corrupt_not_empty(self):
        blob = bytearray(tc.encrypt(self.keys, "m1", PLAIN))
        blob[-3] ^= 0x01
        with self.assertRaises(tc.TranscriptCryptoError):
            tc.decrypt(self.keys, "m1", bytes(blob))
        with self.assertRaises(tc.TranscriptCryptoError):
            tc.decrypt(self.keys, "m1", blob[:10])

    def test_a_transcript_copied_to_another_meeting_is_refused(self):
        blob = tc.encrypt(self.keys, "m1", PLAIN)
        with self.assertRaises(tc.TranscriptCryptoError):
            tc.decrypt(self.keys, "m2", blob)

    def test_decrypting_plain_json_is_refused_not_passed_through(self):
        with self.assertRaises(tc.TranscriptCryptoError):
            tc.decrypt(self.keys, "m1", PLAIN)


if __name__ == "__main__":
    unittest.main()


# ---- step 2: transcript.save() and load() use it (option A: the key store is set once) ------
import json  # noqa: E402
import tempfile  # noqa: E402
from meetingmind import transcript as T  # noqa: E402
from meetingmind.clock import FakeClock  # noqa: E402
from meetingmind.store import Store  # noqa: E402


class SavedTranscriptTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.store = Store(os.path.join(self.dir, "m.db"), FakeClock())
        self.mid = self.store.detect_meeting("zoom", "call-1")[0]["id"]
        self.path = T.transcript_path(self.dir, self.mid)
        self.segs = [T.make_segment("system_audio", 0, 1000, "the budget is forty thousand")]
        self.keys = MemoryKeyStore()
        self.addCleanup(T.set_key_store, T._KEY_STORE)     # put back what other tests set
        T.set_key_store(self.keys)
        self.addCleanup(self.store.close)

    def test_a_seal_that_does_not_decrypt_back_is_never_stored(self):
        """STORY-009 failure path: encryption must not corrupt. Bytes that do not read back
        as the original are refused, and the earlier file is untouched."""
        T.save(self.path, self.mid, self.segs, self.store)
        good = open(self.path, "rb").read()
        real = T.transcript_crypto.encrypt
        T.transcript_crypto.encrypt = lambda keys, mid, body: real(keys, mid, body[:-3])
        self.addCleanup(setattr, T.transcript_crypto, "encrypt", real)
        more = self.segs + [T.make_segment("microphone", 2000, 3000, "and one more thing")]
        with self.assertRaises(T.transcript_crypto.TranscriptCryptoError):
            T.save(self.path, self.mid, more, self.store)
        self.assertEqual(open(self.path, "rb").read(), good)
        self.assertFalse(os.path.exists(self.path + ".tmp"))

    def test_a_saved_transcript_is_encrypted_on_disk_and_loads_back(self):
        T.save(self.path, self.mid, self.segs, self.store)
        raw = open(self.path, "rb").read()
        self.assertTrue(tc.is_encrypted(raw))
        self.assertNotIn(b"budget", raw)
        self.assertEqual(T.load(self.path), (self.mid, T.merge(self.segs)))

    def test_with_no_key_store_save_refuses_and_writes_nothing(self):
        T.set_key_store(None)
        with self.assertRaises(tc.TranscriptCryptoError):
            T.save(self.path, self.mid, self.segs, self.store)
        self.assertFalse(os.path.exists(self.path))
        self.assertFalse(os.path.exists(self.path + ".tmp"))
        self.assertEqual(self.store.entries(self.mid, "transcript.saved"), [])

    def test_an_old_plain_transcript_still_loads(self):
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        with open(self.path, "w") as f:
            json.dump(T.to_dict(self.mid, self.segs), f)
        self.assertEqual(T.load(self.path)[0], self.mid)

    def test_loading_with_the_wrong_key_fails_loudly(self):
        T.save(self.path, self.mid, self.segs, self.store)
        T.set_key_store(MemoryKeyStore())
        with self.assertRaises(tc.TranscriptCryptoError):
            T.load(self.path)

    def test_the_audit_sha_is_of_the_text_and_saving_twice_adds_nothing(self):
        import hashlib
        entry, created = T.save(self.path, self.mid, self.segs, self.store)
        self.assertTrue(created)
        self.assertEqual(entry["detail"]["sha256"],
                         hashlib.sha256(T.read_bytes(self.path)).hexdigest())
        _, created_again = T.save(self.path, self.mid, self.segs, self.store)
        self.assertFalse(created_again)

    def test_a_correction_works_on_an_encrypted_transcript(self):
        import hashlib
        T.save(self.path, self.mid, self.segs, self.store)
        sha = hashlib.sha256(T.read_bytes(self.path)).hexdigest()
        out = T.correct(self.path, {0: "the budget is fourteen thousand"}, self.store, sha, "e1")
        self.assertEqual(out["changed"], 1)
        self.assertTrue(tc.is_encrypted(open(self.path, "rb").read()))
        self.assertEqual(T.load(self.path)[1][0].text, "the budget is fourteen thousand")


class LiveCopyTests(unittest.TestCase):
    """The .live.json copy written during a call is encrypted too (it is the same words)."""

    def test_the_live_copy_is_encrypted_and_reads_back(self):
        from meetingmind import live_transcriber as L
        d = tempfile.mkdtemp()
        store = Store(os.path.join(d, "m.db"), FakeClock())
        self.addCleanup(store.close)
        mid = store.detect_meeting("zoom", "call-live")[0]["id"]
        previous = T._KEY_STORE
        self.addCleanup(T.set_key_store, previous)
        T.set_key_store(MemoryKeyStore())
        lt = L.LiveTranscriber(mid, d, lambda pcm, source, start_ms: [], lambda: store)
        lt._write_live([T.make_segment("microphone", 0, 1000, "the budget is forty thousand")])
        raw = open(L.live_path(d, mid), "rb").read()
        self.assertTrue(tc.is_encrypted(raw))
        self.assertNotIn(b"budget", raw)
        self.assertEqual(T.load(L.live_path(d, mid))[1][0].text, "the budget is forty thousand")
