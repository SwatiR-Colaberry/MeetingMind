"""Deleting a meeting's recordings (REQ-049, STORY-020).

Run with: python3 -m unittest discover -s tests -q"""
import argparse
import io
import os
import shutil
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from meetingmind import delete_meeting, runner  # noqa: E402
from meetingmind.clock import SystemClock  # noqa: E402
from meetingmind.store import Store  # noqa: E402


class DeleteCase(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="mm-del-")
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.audio = os.path.join(self.dir, "audio")
        self.db = os.path.join(self.dir, "meetingmind.db")
        self.store = Store(self.db, SystemClock())
        self.addCleanup(self.store.close)

    def make_meeting(self, end=True, title="standup"):
        m, _ = self.store.detect_meeting("discord", "manual-1", title=title)
        folder = os.path.join(self.audio, m["id"])
        os.makedirs(folder)
        for name in ("microphone-001.mma", "system_audio-001.mma", "microphone-002.mma"):
            with open(os.path.join(folder, name), "wb") as f:
                f.write(b"x" * 10)
        if end:
            self.store.end_meeting(m["id"], "stopped by user")
        return m["id"], folder


class DeleteMeetingTest(DeleteCase):
    def test_removes_audio_and_marks_deleted_with_one_audit_line(self):
        mid, folder = self.make_meeting()
        meeting, created, files = delete_meeting.delete_meeting(
            self.store, self.audio, mid, "tester")
        self.assertTrue(created)
        self.assertEqual(files, 3)
        self.assertFalse(os.path.exists(folder))
        self.assertEqual(meeting["status"], "deleted")
        self.assertIsNone(meeting["title"])
        lines = self.store.entries(mid, "meeting.deleted")
        self.assertEqual(len(lines), 1)
        self.assertEqual(lines[0]["detail"], {"deleted_by": "tester", "files_removed": 3})
        self.assertEqual(self.store.verify(), [])

    def write_transcripts(self, mid):
        folder = os.path.join(self.dir, "transcripts")
        os.makedirs(folder, exist_ok=True)
        paths = [os.path.join(folder, "%s.json" % mid), os.path.join(folder, "%s.live.json" % mid)]
        for p in paths:
            with open(p, "w") as f:
                f.write("{}")
        return paths

    def test_transcripts_are_deleted_with_the_audio(self):
        # guardrail: "delete permanently" must take the transcript too (STORY-006 files)
        mid, folder = self.make_meeting()
        paths = self.write_transcripts(mid)
        self.assertEqual(delete_meeting.describe(self.store, self.audio, mid)["transcripts"], 2)
        delete_meeting.delete_meeting(self.store, self.audio, mid, "tester")
        for p in paths:
            self.assertFalse(os.path.exists(p), p)
        line = self.store.entries(mid, "meeting.deleted")[0]
        self.assertEqual(line["detail"]["transcripts_removed"],
                         sorted(os.path.basename(p) for p in paths))

    def write_copies(self, mid):
        """The copies remake, voices and retiming leave beside a transcript."""
        folder = os.path.join(self.dir, "transcripts")
        os.makedirs(folder, exist_ok=True)
        paths = [os.path.join(folder, mid + suffix) for suffix in (
            ".json.before-remake", ".json.before-remake-2", ".json.before-retime",
            ".json.before-voices", ".json.one-pass")]
        for p in paths:
            with open(p, "w") as f:
                f.write("{}")
        return paths

    def test_transcript_copies_are_deleted_too(self):
        mid, _ = self.make_meeting()
        other, _ = self.make_meeting(title="other")
        paths = self.write_transcripts(mid) + self.write_copies(mid)
        kept = self.write_transcripts(other) + self.write_copies(other)
        delete_meeting.delete_meeting(self.store, self.audio, mid, "tester")
        self.assertEqual([p for p in paths if os.path.exists(p)], [])
        self.assertEqual([p for p in kept if not os.path.exists(p)], [])

    def test_delete_again_removes_copies_left_behind(self):
        mid, _ = self.make_meeting()
        delete_meeting.delete_meeting(self.store, self.audio, mid, "tester")
        paths = self.write_copies(mid)
        delete_meeting.delete_meeting(self.store, self.audio, mid, "tester")
        self.assertEqual([p for p in paths if os.path.exists(p)], [])

    def test_transcript_that_will_not_go_is_audited_and_meeting_kept(self):
        mid, folder = self.make_meeting()
        self.write_transcripts(mid)
        with mock.patch("os.remove", side_effect=PermissionError("locked")):
            with self.assertRaises(delete_meeting.DeleteError):
                delete_meeting.delete_meeting(self.store, self.audio, mid, "tester")
        self.assertNotEqual(self.store.meeting(mid)["status"], "deleted")
        self.assertEqual(len(self.store.entries(mid, "meeting.delete_failed")), 1)
        delete_meeting.delete_meeting(self.store, self.audio, mid, "tester")   # retry works
        self.assertEqual(delete_meeting.transcript_files(self.audio, mid), [])

    def test_second_delete_is_a_no_op(self):
        mid, _ = self.make_meeting()
        delete_meeting.delete_meeting(self.store, self.audio, mid, "tester")
        meeting, created, files = delete_meeting.delete_meeting(
            self.store, self.audio, mid, "tester")
        self.assertFalse(created)
        self.assertEqual(files, 0)
        self.assertEqual(len(self.store.entries(mid, "meeting.deleted")), 1)

    def test_unknown_id_is_refused(self):
        with self.assertRaises(KeyError):
            delete_meeting.delete_meeting(self.store, self.audio, "no-such-id", "tester")

    def test_unsafe_id_never_touches_the_disk(self):
        for bad in ("../audio", "..", "a/b", ""):
            with self.assertRaises(ValueError):
                delete_meeting.delete_meeting(self.store, self.audio, bad, "tester")
        self.assertTrue(os.path.isdir(self.dir))

    def test_open_meeting_is_refused_and_keeps_its_audio(self):
        mid, folder = self.make_meeting(end=False)
        with self.assertRaises(ValueError):
            delete_meeting.delete_meeting(self.store, self.audio, mid, "tester")
        self.assertEqual(len(os.listdir(folder)), 3)
        self.assertEqual(self.store.meeting(mid)["status"], "detected")

    def test_failed_removal_is_audited_and_meeting_not_marked_deleted(self):
        mid, folder = self.make_meeting()
        with mock.patch("shutil.rmtree", side_effect=PermissionError("read-only disk")):
            with self.assertRaises(delete_meeting.DeleteError):
                delete_meeting.delete_meeting(self.store, self.audio, mid, "tester")
        self.assertTrue(os.path.isdir(folder))
        self.assertNotEqual(self.store.meeting(mid)["status"], "deleted")
        failed = self.store.entries(mid, "meeting.delete_failed")
        self.assertEqual(len(failed), 1)
        self.assertEqual(failed[0]["status"], "error")
        # Running it again once the disk is fine finishes the job.
        _, created, _ = delete_meeting.delete_meeting(self.store, self.audio, mid, "tester")
        self.assertTrue(created)
        self.assertFalse(os.path.exists(folder))

    def test_verify_flags_a_deleted_meeting_without_its_audit_line(self):
        mid, _ = self.make_meeting()
        self.store.set_status(mid, "deleted", "test.forced")
        self.assertTrue(any("no meeting.deleted entry" in p for p in self.store.verify()))


class DeleteCommandTest(DeleteCase):
    def run_cmd(self, mid, yes=False, answer="delete"):
        args = argparse.Namespace(
            data_dir=self.dir, meeting_id=mid, yes=yes)
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = runner.cmd_delete(args, ask=lambda _prompt: answer)
        return code, out.getvalue() + err.getvalue()

    def test_declined_confirmation_keeps_everything(self):
        mid, folder = self.make_meeting()
        code, text = self.run_cmd(mid, answer="no")
        self.assertEqual(code, 1)
        self.assertIn("not deleted", text)
        self.assertEqual(len(os.listdir(folder)), 3)

    def test_confirmed_delete_then_rerun(self):
        mid, folder = self.make_meeting()
        code, text = self.run_cmd(mid)
        self.assertEqual(code, 0)
        self.assertIn("3 recording file(s) removed", text)
        self.assertFalse(os.path.exists(folder))
        code, text = self.run_cmd(mid, yes=True)
        self.assertEqual(code, 0)
        self.assertIn("already deleted", text)

    def test_unknown_and_open_meetings_fail_cleanly(self):
        code, text = self.run_cmd("no-such-id", yes=True)
        self.assertEqual(code, 1)
        self.assertIn("no meeting", text)
        mid, folder = self.make_meeting(end=False)
        code, text = self.run_cmd(mid, yes=True)
        self.assertEqual(code, 1)
        self.assertIn("still open", text)
        self.assertTrue(os.path.isdir(folder))


if __name__ == "__main__":
    unittest.main()
