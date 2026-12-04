"""STORY-003: notifications. Run with: python3 -m unittest discover -s tests -q"""
import io
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from datetime import timedelta, timezone  # noqa: E402

from meetingmind.adapters import CallSignal, FakeCapture, FakeDetector  # noqa: E402
from meetingmind.clock import FakeClock  # noqa: E402
from meetingmind.engine import Engine, Settings  # noqa: E402
from meetingmind.notify import (Notifier, channel_for, clock_time, gap_reminder_text,  # noqa: E402
                                outbox_dir, transcript_ready)
from meetingmind.store import AuditError, Store  # noqa: E402


class NotifyCase(unittest.TestCase):
    def setUp(self):
        self.clock = FakeClock()
        self.store = Store(":memory:", self.clock)
        self.data_dir = tempfile.mkdtemp()
        self.outbox = outbox_dir(self.data_dir)
        self.log = io.StringIO()
        self.notifier = Notifier(self.store, self.outbox, log=self.log)
        self.meeting, _ = self.store.detect_meeting("zoom", "call-1")
        self.mid = self.meeting["id"]

    def tearDown(self):
        self.store.close()

    def files(self):
        if not os.path.isdir(self.outbox):
            return []
        return sorted(n for n in os.listdir(self.outbox))

    def sent_lines(self):
        return self.store.entries(event="notification.sent")


class SendTests(NotifyCase):
    def test_detection_is_queued_for_the_private_alert_and_logged(self):
        result = self.notifier.show(self.mid, "detected", "MeetingMind detected a zoom call.")
        self.assertEqual(result["status"], "sent")
        self.assertEqual(self.files(), ["detected-%s.json" % self.mid])
        with open(os.path.join(self.outbox, self.files()[0]), encoding="utf-8") as f:
            note = json.load(f)
        self.assertEqual(note["type"], "detected")
        self.assertEqual(note["channel"], "private")
        self.assertEqual(note["meeting_id"], self.mid)
        self.assertEqual(note["message"], "MeetingMind detected a zoom call.")
        # Criterion 3: one audit line with the notification type and a timestamp.
        lines = self.sent_lines()
        self.assertEqual(len(lines), 1)
        self.assertEqual(lines[0]["detail"]["type"], "detected")
        self.assertEqual(lines[0]["detail"]["channel"], "private")
        self.assertEqual(lines[0]["recorded_at"], "2026-11-30T14:00:00.000Z")
        self.assertEqual(lines[0]["meeting_id"], self.mid)
        self.assertNotIn("message", lines[0]["detail"])   # no message text in the audit trail
        self.assertEqual(self.store.verify(), [])

    def test_transcript_ready_goes_to_a_system_notification(self):
        result = self.notifier.show(self.mid, "transcript_ready", "Transcript ready.")
        self.assertEqual(result["status"], "sent")
        self.assertEqual(self.sent_lines()[0]["detail"]["channel"], "system")

    def test_channels(self):
        self.assertEqual(channel_for("detected"), "private")
        self.assertEqual(channel_for("late_joiner"), "private")
        self.assertEqual(channel_for("transcript_ready"), "system")
        self.assertEqual(channel_for("gap_reminder"), "system")

    def test_no_temporary_files_are_left(self):
        self.notifier.show(self.mid, "detected", "x")
        self.assertFalse([n for n in self.files() if n.endswith(".tmp")])


class DuplicateTests(NotifyCase):
    """Failure path: notifications are sent multiple times for the same event."""

    def test_the_same_event_twice_gives_one_file_and_one_audit_line(self):
        first = self.notifier.show(self.mid, "detected", "x")
        second = self.notifier.show(self.mid, "detected", "x")
        self.assertEqual((first["status"], second["status"]), ("sent", "duplicate"))
        self.assertEqual(len(self.files()), 1)
        self.assertEqual(len(self.sent_lines()), 1)

    def test_already_shown_and_deleted_by_the_app_is_not_sent_again(self):
        self.notifier.show(self.mid, "transcript_ready", "x")
        for n in self.files():
            os.remove(os.path.join(self.outbox, n))        # the app showed it
        again = self.notifier.show(self.mid, "transcript_ready", "x")
        self.assertEqual(again["status"], "duplicate")
        self.assertEqual(self.files(), [])

    def test_a_restart_does_not_send_it_again(self):
        path = str(Path(tempfile.mkdtemp()) / "mm.db")
        store = Store(path, self.clock)
        meeting, _ = store.detect_meeting("zoom", "call-2")
        Notifier(store, self.outbox, log=self.log).show(meeting["id"], "detected", "x")
        store.close()
        store = Store(path, self.clock)
        again = Notifier(store, self.outbox, log=self.log).show(meeting["id"], "detected", "x")
        self.assertEqual(again["status"], "duplicate")
        self.assertEqual(len(store.entries(event="notification.sent")), 1)
        store.close()

    def test_each_meeting_gets_its_own_notification(self):
        other, _ = self.store.detect_meeting("teams", "call-9")
        self.notifier.show(self.mid, "detected", "x")
        self.assertEqual(self.notifier.show(other["id"], "detected", "x")["status"], "sent")
        self.assertEqual(len(self.files()), 2)

    def test_repeatable_alerts_are_not_deduplicated(self):
        self.notifier.show(self.mid, "capture_lost", "Capture stopped.")
        self.notifier.show(self.mid, "capture_lost", "Capture stopped again.")
        self.assertEqual(len(self.files()), 2)
        self.assertEqual(len(self.sent_lines()), 2)


class FailureTests(NotifyCase):
    """Failure path: the notification cannot be handed to the app."""

    def block_outbox(self):
        os.makedirs(os.path.dirname(self.outbox), exist_ok=True)
        with open(self.outbox, "w") as f:      # a file where the folder should be
            f.write("not a folder")

    def test_an_unwritable_outbox_is_logged_as_failed_and_does_not_raise(self):
        self.block_outbox()
        result = self.notifier.show(self.mid, "detected", "MeetingMind detected a zoom call.")
        self.assertEqual(result["status"], "failed")
        failed = self.store.entries(event="notification.failed")
        self.assertEqual(len(failed), 1)
        self.assertEqual(failed[0]["status"], "error")
        self.assertEqual(failed[0]["detail"]["type"], "detected")
        self.assertIn("Error", failed[0]["detail"]["error"])
        self.assertEqual(self.sent_lines(), [])
        # The alert is not lost: its text is in the log.
        self.assertIn("MeetingMind detected a zoom call.", self.log.getvalue())

    def test_a_failed_notification_is_sent_once_the_outbox_works_again(self):
        self.block_outbox()
        self.notifier.show(self.mid, "detected", "x")
        os.remove(self.outbox)
        retry = self.notifier.show(self.mid, "detected", "x")
        self.assertEqual(retry["status"], "sent")
        self.assertEqual(len(self.files()), 1)


    def test_a_notification_that_cannot_be_logged_is_not_left_to_be_shown(self):
        # Criterion 3: never shown without its audit line. If the trail cannot be written,
        # the queued file is taken back and the error is raised, not swallowed.
        real_audit = self.store.audit

        def failing_audit(event, *args, **kwargs):
            if event == "notification.sent":
                raise AuditError("database is locked")
            return real_audit(event, *args, **kwargs)
        self.store.audit = failing_audit
        with self.assertRaises(AuditError):
            self.notifier.show(self.mid, "detected", "x")
        self.assertEqual(self.files(), [])
        self.store.audit = real_audit
        self.assertEqual(self.notifier.show(self.mid, "detected", "x")["status"], "sent")


class MessageTests(NotifyCase):
    def test_gap_reminder_lists_each_gap_in_local_time_without_names(self):
        gaps = [{"started_at": "2026-11-30T14:38:00.000Z", "ended_at": "2026-11-30T14:41:00.000Z",
                 "cause": "consent", "caused_by": "Sam"},
                {"started_at": "2026-11-30T15:02:00.000Z", "ended_at": None,
                 "cause": "user", "caused_by": "the user"}]
        text = gap_reminder_text(gaps, timezone(timedelta(hours=-6)))
        self.assertEqual(text, "Not recorded: 8:38 AM\u20138:41 AM (waiting for consent); "
                               "9:02 AM\u2013the end of the call (paused)")
        self.assertNotIn("Sam", text)

    def test_an_unknown_cause_is_shown_as_is(self):
        gaps = [{"started_at": "2026-11-30T14:38:00.000Z", "ended_at": "2026-11-30T14:39:00.000Z",
                 "cause": "mystery", "caused_by": "x"}]
        self.assertIn("(mystery)", gap_reminder_text(gaps, timezone.utc))


class TranscriptReadyTests(NotifyCase):
    """Criterion 2's hook: STORY-008 calls transcript_ready() when a transcript is written."""

    def test_transcript_ready_is_sent_once_as_a_system_notification(self):
        meeting = self.store.meeting(self.mid)
        first = transcript_ready(self.notifier, meeting, timezone.utc)
        second = transcript_ready(self.notifier, meeting, timezone.utc)
        self.assertEqual((first["status"], second["status"]), ("sent", "duplicate"))
        with open(os.path.join(self.outbox, self.files()[0]), encoding="utf-8") as f:
            note = json.load(f)
        self.assertEqual(note["channel"], "system")
        self.assertEqual(note["message"], "Your Zoom call transcript (2:00 PM) is ready.")
        self.assertEqual(len(self.sent_lines()), 1)


ZOOM = CallSignal("zoom", "z-1", "zoom.us", in_call=True)


class EngineNotifyTests(unittest.TestCase):
    """The engine with the real Notifier, as the watcher runs it."""

    def setUp(self):
        self.clock = FakeClock()
        self.store = Store(":memory:", self.clock)
        self.outbox = outbox_dir(tempfile.mkdtemp())
        self.detector = FakeDetector()
        self.engine = Engine(self.store, self.detector, FakeCapture(),
                             Notifier(self.store, self.outbox, log=io.StringIO()), Settings())

    def tearDown(self):
        self.assertEqual(self.store.verify(), [])
        self.store.close()

    def sent(self):
        return [e["detail"]["type"] for e in self.store.entries(event="notification.sent")]

    def run_for(self, seconds, step=5):
        for _ in range(int(seconds // step)):
            self.clock.advance(step)
            self.engine.tick()

    def test_a_detected_meeting_gives_one_notification_however_many_ticks(self):
        # Criterion 1: given a meeting is detected, when it starts, the user is notified.
        self.detector.signals = [ZOOM]
        self.engine.tick()
        self.run_for(30)
        self.assertEqual(self.sent(), ["detected"])
        self.assertEqual(len(os.listdir(self.outbox)), 1)

    def test_a_call_with_a_gap_ends_with_one_reminder_listing_it(self):
        self.detector.signals = [ZOOM]
        self.engine.tick()
        mid = self.store.open_meeting("zoom", "z-1")["id"]
        self.clock.advance(60)
        gap = self.engine.pause(mid, "user", "the user")
        self.clock.advance(120)
        self.engine.resume(gap["id"], "user resumed")
        self.detector.signals = []
        self.run_for(60)
        self.assertEqual(self.store.meeting(mid)["status"], "processing")   # the call ended
        self.assertEqual(self.sent(), ["detected", "gap_reminder"])
        with open(os.path.join(self.outbox, "gap_reminder-%s.json" % mid), encoding="utf-8") as f:
            note = json.load(f)
        self.assertEqual(note["channel"], "system")
        self.assertEqual(note["message"], "Not recorded: %s\u2013%s (paused)" % (
            clock_time("2026-11-30T14:01:00.000Z"), clock_time("2026-11-30T14:03:00.000Z")))

    def test_a_call_without_gaps_ends_with_no_reminder(self):
        self.detector.signals = [ZOOM]
        self.engine.tick()
        self.detector.signals = []
        self.run_for(60)
        self.assertEqual(self.sent(), ["detected"])


if __name__ == "__main__":
    unittest.main()
