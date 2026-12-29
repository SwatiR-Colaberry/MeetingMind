"""STORY-L08: showing and logging what capture does with the microphone."""
import contextlib
import io
import json
import os
import tempfile
import threading
import time
import unittest
from unittest import mock

from meetingmind import mic_status, runner
from meetingmind.clock import SystemClock
from meetingmind.discord_mute import MUTED
from meetingmind.notify import Notifier, outbox_dir
from meetingmind.store import Store


class MicStatusTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.data = folder.name
        self.store = self.new_store()
        self.addCleanup(self.store.close)
        self.meeting = self.store.detect_meeting("discord", "c1")[0]["id"]
        self.answer = (True, "not muted in Discord")
        self.now = 100.0
        self.out = io.StringIO()
        self.mic = self.make()

    def new_store(self):
        return Store(os.path.join(self.data, "meetingmind.db"), SystemClock())

    def make(self, **kw):
        kw.setdefault("monotonic", lambda: self.now)
        return mic_status.MicStatus(
            self.data, lambda: self.answer, self.new_store,
            lambda store: Notifier(store, outbox_dir(self.data), log=self.out),
            log=self.out, **kw)

    def chunk(self, answer=None):
        if answer is not None:
            self.answer = answer
        kept = self.mic.keep_mic(self.meeting)
        with contextlib.redirect_stderr(self.out):
            self.mic.publish(self.store)
        return kept

    def changes(self):
        return [(e["detail"]["kept"], e["detail"]["reason"], e["status"])
                for e in self.store.entries(self.meeting, mic_status.EVENT)]

    def warnings(self):
        folder = outbox_dir(self.data)
        if not os.path.isdir(folder):
            return []
        out = []
        for name in sorted(os.listdir(folder)):
            with open(os.path.join(folder, name)) as f:
                out.append(json.load(f)["message"])
        return out

    def shown(self):
        with open(mic_status.status_path(self.data)) as f:
            return json.load(f)["kept"]

    def test_one_audit_line_for_each_change_and_none_for_the_rest(self):
        for _ in range(3):
            self.assertTrue(self.chunk())
        for _ in range(3):
            self.assertFalse(self.chunk((False, MUTED)))
        self.assertTrue(self.chunk((True, "not muted in Discord")))
        self.assertEqual(self.changes(), [
            (True, "not muted in Discord", "ok"), (False, MUTED, "ok"),
            (True, "not muted in Discord", "ok")])

    def test_the_status_file_follows_the_answer(self):
        self.chunk()
        self.assertIs(self.shown(), True)
        self.chunk((False, MUTED))
        self.assertIs(self.shown(), False)

    def test_no_mic_audio_arriving_shows_neither(self):
        self.chunk()
        self.now += 4
        self.mic.publish(self.store)
        self.assertIsNone(self.shown())

    def test_a_short_change_between_rounds_is_still_logged(self):
        self.chunk()
        for answer in ((False, MUTED), (True, "not muted in Discord")):
            self.answer = answer
            self.mic.keep_mic(self.meeting)
        self.mic.publish(self.store)
        self.assertEqual([c[0] for c in self.changes()], [True, False, True])

    def other_writer(self, kept):
        with open(mic_status.status_path(self.data), "w") as f:
            json.dump({"kept": kept, "written_at": "x", "pid": os.getpid() + 1}, f)

    def test_an_ended_call_stops_writing_the_file(self):
        self.chunk((False, mic_status.UNSUPPORTED))
        self.store.end_meeting(self.meeting, "call ended")
        self.now += 4
        self.mic.publish(self.store)
        self.assertFalse(os.path.exists(mic_status.status_path(self.data)))
        self.now += 4
        self.mic.publish(self.store)
        self.assertFalse(os.path.exists(mic_status.status_path(self.data)))

    def test_a_kept_mic_elsewhere_is_not_hidden(self):
        self.other_writer(True)
        self.chunk((False, mic_status.UNSUPPORTED))
        self.assertIs(self.shown(), True)
        self.mic._remove()                      # not ours to take away
        self.assertIs(self.shown(), True)

    def test_a_kept_mic_here_replaces_the_other_answer(self):
        self.other_writer(False)
        self.chunk()
        self.assertIs(self.shown(), True)

    def test_an_answer_left_long_ago_is_replaced(self):
        self.other_writer(True)
        os.utime(mic_status.status_path(self.data), (1, 1))
        self.chunk((False, MUTED))
        self.assertIs(self.shown(), False)

    def test_two_calls_at_once_are_each_warned(self):
        other = self.store.detect_meeting("zoom", "c2")[0]["id"]
        self.answer = (False, mic_status.UNSUPPORTED)
        for _ in range(4):
            self.mic.keep_mic(self.meeting)
            self.mic.keep_mic(other)            # always the last one heard
            self.mic.publish(self.store)
            self.now += 2
        self.assertEqual(len(self.warnings()), 2)

    def test_the_first_line_gives_the_real_reason(self):
        self.chunk((False, "not read yet"))
        self.assertEqual(self.changes(), [])        # waiting to learn why
        self.now += 1
        self.chunk((False, MUTED))
        self.assertEqual(self.changes(), [(False, MUTED, "ok")])

    def test_a_reason_that_never_arrives_is_still_logged(self):
        self.chunk((False, "not read yet"))
        self.now += 4
        self.mic.publish(self.store)
        self.assertEqual(self.changes(), [(False, "not read yet", "blocked")])

    def test_stopping_logs_a_line_still_waiting(self):
        self.answer = (False, "not read yet")
        self.mic.keep_mic(self.meeting)
        self.mic.publish(self.store, final=True)
        self.assertEqual(len(self.changes()), 1)

    def test_being_muted_never_warns(self):
        for _ in range(5):
            self.chunk((False, MUTED))
            self.now += 2
        self.assertEqual(self.warnings(), [])

    def test_unreadable_warns_once_after_the_wait(self):
        self.chunk((False, "Discord is not running"))
        self.assertEqual(self.warnings(), [])
        for _ in range(4):
            self.now += 2
            self.chunk()
        self.chunk((True, "not muted in Discord"))
        self.chunk((False, "Discord has stopped answering"))
        self.now += 5
        self.chunk()
        self.assertEqual(self.warnings(), [mic_status.WARNING % "Discord is not running"])
        self.assertEqual(self.changes()[0], (False, "Discord is not running", "blocked"))

    def test_a_connection_made_in_time_does_not_warn(self):
        self.chunk((False, "not read yet"))
        self.now += 1
        self.chunk((True, "not muted in Discord"))
        self.now += 5
        self.chunk()
        self.assertEqual(self.warnings(), [])

    def test_a_check_that_fails_keeps_nothing(self):
        def broken():
            raise RuntimeError("private words")
        self.mic.state = broken
        self.assertFalse(self.mic.keep_mic(self.meeting))
        self.mic.publish(self.store)
        self.assertEqual(self.changes(),
                         [(False, "the mute check failed (RuntimeError)", "blocked")])

    def test_a_change_is_kept_until_the_audit_trail_takes_it(self):
        self.mic.keep_mic(self.meeting)

        class Broken:
            def audit(self, *a, **kw):
                raise OSError("disk full")
        with self.assertRaises(OSError):
            self.mic.publish(Broken())
        self.mic.publish(self.store)
        self.assertEqual(len(self.changes()), 1)

    def test_the_thread_writes_and_cleans_up(self):
        mic = self.make(every_s=0.01, monotonic=time.monotonic)
        mic.start()
        mic.keep_mic(self.meeting)
        path = mic_status.status_path(self.data)
        deadline = time.monotonic() + 5
        while not os.path.exists(path) and time.monotonic() < deadline:
            time.sleep(0.01)
        self.assertTrue(os.path.exists(path))
        self.answer = (False, MUTED)
        mic.keep_mic(self.meeting)
        mic.stop()
        self.assertFalse(os.path.exists(path))
        self.assertEqual(len(self.changes()), 2)
        self.assertEqual([t for t in threading.enumerate() if t.name == "mm-mic-status"], [])


class RecordCommandTest(unittest.TestCase):
    def test_a_meeting_the_app_is_already_finishing_is_not_a_failure(self):
        for status, code in (("busy", 0), ("failed", 1)):
            with tempfile.TemporaryDirectory() as data:
                a = mock.Mock(data_dir=data, platform="zoom", mic_only=True, parent_pid=None)
                job = mock.Mock()
                job.process.return_value = {"status": status}
                out = io.StringIO()
                with mock.patch.object(runner, "_capture"), \
                        mock.patch.object(runner, "_mute_rule", return_value=(None, None)), \
                        mock.patch.object(runner, "_with_transcription"), \
                        mock.patch.object(runner, "_post_meeting", return_value=job), \
                        mock.patch.object(runner.manual_record, "record",
                                          return_value={"id": "m1"}), \
                        mock.patch.object(runner, "pause_resume_signals"), \
                        mock.patch.object(runner.signal, "signal"), \
                        contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
                    self.assertEqual(runner.cmd_record(a), code, status)

    def test_an_app_that_cannot_be_read_is_logged_and_warned(self):
        with tempfile.TemporaryDirectory() as data:
            mac, answers = mock.Mock(), []

            def record(store, capture, stop, **kw):
                meeting = store.detect_meeting("zoom", "c1")[0]["id"]
                answers.append(mac.keep_mic(meeting))
                time.sleep(0.5)
                return {"id": meeting}

            a = mock.Mock(data_dir=data, platform="zoom", mic_only=False, parent_pid=None)
            job = mock.Mock()
            job.process.return_value = {"status": "ready"}
            out = io.StringIO()
            with mock.patch.object(runner, "_capture", return_value=mac), \
                    mock.patch.object(runner, "_with_transcription"), \
                    mock.patch.object(runner, "_post_meeting", return_value=job), \
                    mock.patch.object(runner.manual_record, "record", record), \
                    mock.patch.object(runner, "pause_resume_signals"), \
                    mock.patch.object(runner.signal, "signal"), \
                    contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
                self.assertEqual(runner.cmd_record(a), 0)
            self.assertEqual(answers, [False])
            store = Store(os.path.join(data, "meetingmind.db"), SystemClock())
            self.addCleanup(store.close)
            detail = store.entries(event=mic_status.EVENT)[0]["detail"]
            self.assertEqual((detail["kept"], detail["reason"]), (False, mic_status.UNSUPPORTED))
            self.assertFalse(os.path.exists(mic_status.status_path(data)))


class WatcherTest(unittest.TestCase):
    def test_a_detected_call_is_not_kept_logged_and_warned(self):
        with tempfile.TemporaryDirectory() as data:
            mac, answers = mock.Mock(), []

            def run_loop(engine, capture, store, *args, **kw):
                meeting = store.detect_meeting("zoom", "c1")[0]["id"]
                answers.append(mac.keep_mic(meeting))
                time.sleep(3.6)                 # past the wait before a warning
                answers.append(mac.keep_mic(meeting))
                time.sleep(0.5)

            a = mock.Mock(data_dir=data, helper=None, startup="manual", parent_pid=None,
                          interval=1)
            out = io.StringIO()
            with mock.patch.object(runner, "_capture", return_value=mac), \
                    mock.patch.object(runner, "_with_transcription") as wrap, \
                    mock.patch.object(runner, "key_reminder"), \
                    mock.patch.object(runner, "choose_detector"), \
                    mock.patch.object(runner, "post_meeting_worker"), \
                    mock.patch.object(runner, "run_loop", run_loop), \
                    mock.patch.object(runner.signal, "signal"), \
                    contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
                wrap.return_value.permissions.return_value = {}
                self.assertEqual(runner.cmd_run(a), 0)
            self.assertEqual(answers, [False, False])
            store = Store(os.path.join(data, "meetingmind.db"), SystemClock())
            self.addCleanup(store.close)
            lines = store.entries(event=mic_status.EVENT)
            self.assertEqual([e["detail"]["reason"] for e in lines], [mic_status.UNSUPPORTED])
            self.assertEqual(len(os.listdir(outbox_dir(data))), 1)


if __name__ == "__main__":
    unittest.main()
