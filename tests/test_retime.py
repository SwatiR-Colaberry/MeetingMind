"""Repairing a transcript that started after untranscribed audio (meetingmind.retime).

What it must guarantee: each line moves later by the recorded length of the earlier parts of
its own source; corrections survive; the old file is kept; it is audited; running it twice
never moves the lines twice; and a move that would leave the recorded audio is refused."""
import hashlib
import io
import json
import os
import struct
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from meetingmind import audio_store as A  # noqa: E402
from meetingmind import live_transcriber, retime  # noqa: E402
from meetingmind import transcript as T  # noqa: E402
from meetingmind.clock import FakeClock  # noqa: E402
from meetingmind.store import Store  # noqa: E402
from meetingmind import transcript as _transcript_for_keys  # noqa: E402
from meetingmind.audio_store import MemoryKeyStore as _MemoryKeys  # noqa: E402
_transcript_for_keys.set_key_store(_MemoryKeys())   # STORY-009: transcripts are saved encrypted

# Recorded part lengths in ms: like 2026-12-08, the transcript covers only the last part.
PARTS = {"microphone": [1000, 2000, 3000], "system_audio": [1500, 2000, 3000]}


class RetimeTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.audio = os.path.join(self.dir, "audio")
        self.store = Store(os.path.join(self.dir, "meetingmind.db"), FakeClock())
        self.addCleanup(self.store.close)
        self.mid = self.store.detect_meeting("zoom", "c1")[0]["id"]
        self.store.end_meeting(self.mid, "call ended")
        self.keys = A.MemoryKeyStore()
        for src, lengths in PARTS.items():
            for n, ms in enumerate(lengths, 1):
                w = A.EncryptedAudioWriter(A.segment_path(self.audio, self.mid, src, n),
                                           self.keys.get_or_create(), self.mid, src, n)
                w.write(struct.pack("<h", 5) * (A.SAMPLE_RATE * ms // 1000))
                w.close()
        self.path = T.transcript_path(self.dir, self.mid)
        T.save(self.path, self.mid,
               [T.make_segment("microphone", 0, 900, "so the plan is"),
                T.make_segment("system_audio", 500, 2900, "can you here me"),
                T.make_segment("microphone", 2000, 2950, "yes")], self.store)
        sha = hashlib.sha256(T.read_bytes(self.path)).hexdigest()
        T.correct(self.path, {1: "can you hear me"}, self.store, sha, "edit-1")
        self.before = open(self.path, "rb").read()

    def run_retime(self, after_part=2, dry_run=False):
        return retime.retime(self.dir, self.audio, self.keys, self.store, self.mid,
                             after_part, dry_run)

    def lines(self):
        return T.load(self.path)[1]

    def test_moves_each_source_by_its_own_earlier_parts(self):
        out = self.run_retime()
        self.assertEqual(out["result"], "retimed")
        self.assertEqual(out["shift_ms"], {"microphone": 3000, "system_audio": 3500})
        got = {(s.source, s.start_ms, s.end_ms) for s in self.lines()}
        self.assertEqual(got, {("microphone", 3000, 3900), ("system_audio", 4000, 6400),
                               ("microphone", 5000, 5950)})
        remote = [s for s in self.lines() if s.source == "system_audio"][0]
        self.assertEqual((remote.text, remote.original_text),
                         ("can you hear me", "can you here me"), "corrections survive")

    def test_keeps_the_old_file_and_audits_the_move(self):
        out = self.run_retime()
        with open(self.path + ".before-retime", "rb") as f:
            self.assertEqual(f.read(), self.before)
        self.assertEqual(os.stat(self.path + ".before-retime").st_mode & 0o777, 0o600)
        entry = self.store.entries(self.mid, "transcript.retimed")[0]["detail"]
        self.assertEqual(entry["shift_ms"], out["shift_ms"])
        self.assertEqual(entry["sha256_after"],
                         hashlib.sha256(T.read_bytes(self.path)).hexdigest())
        saved = self.store.entries(self.mid, "transcript.saved")[-1]["detail"]
        self.assertEqual(saved["sha256"], entry["sha256_after"])

    def test_running_it_twice_does_not_move_the_lines_twice(self):
        self.run_retime()
        after = open(self.path, "rb").read()
        out = self.run_retime()
        self.assertIn("already", out["result"])
        self.assertEqual(open(self.path, "rb").read(), after)
        self.assertEqual(len(self.store.entries(self.mid, "transcript.retimed")), 1)

    def test_a_run_stopped_before_the_save_is_finished_by_the_next(self):
        with mock.patch.object(retime.transcript, "save", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                self.run_retime()
        self.assertEqual(open(self.path, "rb").read(), self.before, "file untouched")
        out = self.run_retime(after_part=1)       # the audited move wins over a new argument
        self.assertEqual(out["result"], "retimed")
        self.assertEqual(out["shift_ms"], {"microphone": 3000, "system_audio": 3500})
        self.assertEqual(min(s.start_ms for s in self.lines()), 3000)

    def test_a_transcript_the_key_cannot_open_is_refused_and_left_alone(self):
        """STORY-009: no half-done move when the transcript cannot be decrypted."""
        self.addCleanup(T.set_key_store, T._KEY_STORE)
        T.set_key_store(A.MemoryKeyStore())                 # not the key it was saved with
        with self.assertRaisesRegex(retime.RetimeError, "decrypt"):
            self.run_retime()
        self.assertEqual(open(self.path, "rb").read(), self.before)

    def test_a_move_past_the_recorded_audio_is_refused(self):
        for bad, why in ((3, "recording part"), (0, "1 or more")):
            with self.subTest(after_part=bad):
                with self.assertRaisesRegex(retime.RetimeError, why):
                    self.run_retime(after_part=bad)
        T.save(self.path, self.mid, [T.make_segment("microphone", 0, 5000, "too long")],
               self.store)
        with self.assertRaisesRegex(retime.RetimeError, "after the recorded audio"):
            self.run_retime()
        self.assertEqual(self.store.entries(self.mid, "transcript.retimed"), [])

    def test_refused_while_the_meeting_is_open_or_still_transcribing(self):
        open(live_transcriber.live_path(self.dir, self.mid), "w").close()
        with self.assertRaisesRegex(retime.RetimeError, "still being"):
            self.run_retime()
        self.assertEqual(open(self.path, "rb").read(), self.before)

    def test_refused_when_the_transcript_changed_after_a_half_finished_move(self):
        with mock.patch.object(retime.transcript, "save", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                self.run_retime()
        T.save(self.path, self.mid, [T.make_segment("microphone", 0, 500, "other")],
               self.store)
        with self.assertRaisesRegex(retime.RetimeError, "changed since"):
            self.run_retime()

    def test_dry_run_changes_nothing(self):
        out = self.run_retime(dry_run=True)
        self.assertEqual(out["shift_ms"], {"microphone": 3000, "system_audio": 3500})
        self.assertEqual(open(self.path, "rb").read(), self.before)
        self.assertFalse(os.path.exists(self.path + ".before-retime"))
        self.assertEqual(self.store.entries(self.mid, "transcript.retimed"), [])

    def test_command_reports_a_refusal_as_an_error(self):
        err = io.StringIO()
        with mock.patch.object(retime, "retime", side_effect=retime.RetimeError("nope")), \
                mock.patch("sys.stderr", err):
            self.assertEqual(retime.main([self.mid, "--after-part", "2",
                                          "--data-dir", self.dir]), 1)
        self.assertIn("NOT RETIMED: nope", err.getvalue())


if __name__ == "__main__":
    unittest.main()
