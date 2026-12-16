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
