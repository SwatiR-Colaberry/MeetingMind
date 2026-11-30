"""STORY-059: the trust spine. Run with: python3 -m unittest discover -s tests -q"""
import sqlite3
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from meetingmind.adapters import FakeAlerts, FakeCapture, FakeDetector, CallSignal  # noqa: E402
from meetingmind.clock import FakeClock  # noqa: E402
from meetingmind.engine import Engine  # noqa: E402
from meetingmind.store import AuditError, Store, TimestampError, parse_ts  # noqa: E402


class StoreCase(unittest.TestCase):
    def setUp(self):
        self.clock = FakeClock()
        self.store = Store(":memory:", self.clock)

    def tearDown(self):
        self.store.close()


class FirstDetectionTests(StoreCase):
    """Given first setup, when a meeting is detected, it is idempotent and logged."""

    def test_detection_creates_one_meeting_and_one_logged_entry(self):
        meeting, created = self.store.detect_meeting("zoom", "call-1")
        self.assertTrue(created)
        self.assertEqual(meeting["status"], "detected")
        lines = self.store.entries(meeting["id"])
        self.assertEqual([e["event"] for e in lines], ["meeting.detected"])
        self.assertEqual(lines[0]["status"], "ok")
        self.assertEqual(lines[0]["recorded_at"], "2026-11-30T14:00:00.000Z")
        self.assertEqual(self.store.verify(), [])

    def test_the_trail_survives_a_restart(self):
        path = str(Path(tempfile.mkdtemp()) / "mm.db")
        first = Store(path, self.clock)
        meeting, _ = first.detect_meeting("teams", "call-9")
        first.close()
        second = Store(path, self.clock)
        again, created = second.detect_meeting("teams", "call-9")
        self.assertFalse(created)
        self.assertEqual(again["id"], meeting["id"])
        self.assertEqual(len(second.entries(event="meeting.detected")), 1)
        second.close()


class DuplicateDetectionTests(StoreCase):
    """Given a meeting is already detected, triggering detection again creates no duplicates."""

    def test_repeated_detection_returns_the_same_meeting_and_no_new_entry(self):
        first, _ = self.store.detect_meeting("zoom", "call-1")
        for _ in range(5):
            self.clock.advance(1)
            again, created = self.store.detect_meeting("zoom", "call-1")
            self.assertFalse(created)
            self.assertEqual(again["id"], first["id"])
        self.assertEqual(len(self.store.meetings()), 1)
        self.assertEqual(len(self.store.entries()), 1)

    def test_the_database_refuses_a_duplicate_even_if_the_check_is_raced(self):
        first, _ = self.store.detect_meeting("zoom", "call-1")
        real = self.store.open_meeting
        calls = []

        def racing(platform, call_id):
            calls.append(1)
            return None if len(calls) == 1 else real(platform, call_id)

        self.store.open_meeting = racing   # the check misses the meeting another writer made
        again, created = self.store.detect_meeting("zoom", "call-1")
        self.assertFalse(created)
        self.assertEqual(again["id"], first["id"])
        self.assertEqual(len(self.store.entries(event="meeting.detected")), 1)

    def test_the_same_call_id_after_the_call_ended_is_a_new_meeting(self):
        first, _ = self.store.detect_meeting("zoom", "personal-room")
        self.store.end_meeting(first["id"], "call ended")
        second, created = self.store.detect_meeting("zoom", "personal-room")
        self.assertTrue(created)
        self.assertNotEqual(second["id"], first["id"])

    def test_engine_ticks_do_not_duplicate_detection(self):
        detector, capture = FakeDetector(), FakeCapture()
        engine = Engine(self.store, detector, capture, FakeAlerts())
        detector.signals = [CallSignal("zoom", "call-1", "zoom.us", in_call=True, call_audio=True)]
        for _ in range(10):
            engine.tick()
            self.clock.advance(5)
        self.assertEqual(len(self.store.meetings()), 1)
        for event in ("meeting.detected", "consent.verified", "capture.started"):
            self.assertEqual(len(self.store.entries(event=event)), 1, event)
        self.assertEqual(capture.calls.count("start"), 1)

    def test_an_event_key_makes_any_audit_line_idempotent(self):
        line, created = self.store.audit("detection.failed", "error", event_key="k1")
        again, created_again = self.store.audit("detection.failed", "error", event_key="k1")
        self.assertTrue(created)
        self.assertFalse(created_again)
        self.assertEqual(line["seq"], again["seq"])


class EveryDetectionIsLoggedTests(StoreCase):
    """Trust: any detection process, when it completes, leaves an entry with a timestamp and status."""

    def test_a_failed_and_a_recovered_detection_are_both_logged(self):
        detector = FakeDetector()
        engine = Engine(self.store, detector, FakeCapture(), FakeAlerts())
        detector.fail_next = 1
        engine.tick()
        self.clock.advance(5)
        engine.tick()
        events = [(e["event"], e["status"]) for e in self.store.entries()]
        self.assertEqual(events, [("detection.failed", "error"), ("detection.recovered", "ok")])
        for e in self.store.entries():
            parse_ts(e["recorded_at"])

    def test_every_line_of_a_full_call_has_a_timestamp_and_status(self):
        detector, capture = FakeDetector(), FakeCapture()
        engine = Engine(self.store, detector, capture, FakeAlerts())
        detector.signals = [CallSignal("meet", "abc", "chrome", in_call=True)]
        engine.tick()
        detector.signals = []
        self.clock.advance(61)
        engine.tick()
        lines = self.store.entries()
        self.assertGreaterEqual(len(lines), 5)
        for e in lines:
            self.assertIn(e["status"], ("ok", "error", "blocked"))
            self.assertTrue(e["recorded_at"].endswith("Z"))
        self.assertEqual(self.store.verify(), [])


class MissingEntryTests(StoreCase):
    def test_a_state_change_is_never_written_without_its_audit_line(self):
        original = self.store._write_audit

        def broken(*args, **kwargs):
            raise sqlite3.OperationalError("disk I/O error")

        self.store._write_audit = broken
        with self.assertRaises(sqlite3.OperationalError):
            self.store.detect_meeting("zoom", "call-1")
        self.store._write_audit = original
        self.assertEqual(self.store.meetings(), [])

    def test_verify_reports_a_deleted_detection_entry(self):
        meeting, _ = self.store.detect_meeting("zoom", "call-1")
        self.store._conn.execute("DELETE FROM audit_entries WHERE event = 'meeting.detected'")
        self.assertEqual(self.store.verify(),
                         ["meeting %s has no meeting.detected entry" % meeting["id"]])

    def test_verify_reports_capture_with_no_consent_line_and_a_gap_with_no_pause_line(self):
        meeting, _ = self.store.detect_meeting("zoom", "call-1")
        consent = self.store.record_consent(meeting["id"], "granted", "notice")
        self.store.capture_started(meeting["id"], consent["id"], ["microphone"])
        gap = self.store.open_gap(meeting["id"], "user", "you")
        self.store._conn.execute(
            "DELETE FROM audit_entries WHERE event IN ('consent.verified', 'capture.paused')")
        problems = self.store.verify()
        self.assertIn("meeting %s started capture with no consent.verified entry" % meeting["id"],
                      problems)
        self.assertIn("gap %s has no capture.paused entry" % gap["id"], problems)

    def test_capture_cannot_be_marked_started_without_granted_consent(self):
        meeting, _ = self.store.detect_meeting("zoom", "call-1")
        refused = self.store.record_consent(meeting["id"], "denied", "not asked")
        with self.assertRaises(AuditError):
            self.store.capture_started(meeting["id"], refused["id"], ["microphone"])
        with self.assertRaises(AuditError):
            self.store.capture_started(meeting["id"], "no-such-record", ["microphone"])
        self.assertEqual(self.store.meeting(meeting["id"])["status"], "detected")


class TimestampTests(StoreCase):
    def test_a_clock_without_a_time_zone_is_refused_and_nothing_is_written(self):
        self.clock.set(datetime(2026, 11, 30, 14, 0, 0))
        with self.assertRaises(TimestampError):
            self.store.detect_meeting("zoom", "call-1")
        self.assertEqual(self.store.meetings(), [])
        self.assertEqual(self.store.entries(), [])

    def test_an_unset_clock_is_refused(self):
        self.clock.set(datetime(1970, 1, 1, tzinfo=timezone.utc))
        with self.assertRaises(TimestampError):
            self.store.audit("detection.failed", "error")
        self.assertEqual(self.store.entries(), [])

    def test_a_local_time_zone_is_stored_as_utc(self):
        self.clock.set(datetime(2026, 11, 30, 9, 30, 0, tzinfo=timezone(timedelta(hours=-6))))
        line, _ = self.store.audit("detection.recovered")
        self.assertEqual(line["recorded_at"], "2026-11-30T15:30:00.000Z")

    def test_verify_reports_a_malformed_timestamp_and_a_clock_jump_backwards(self):
        self.store.audit("a")
        self.clock.advance(3600)
        self.store.audit("b")
        self.clock.advance(-7200)
        self.store.audit("c")
        self.store._conn.execute(
            "UPDATE audit_entries SET recorded_at = '30/11/2026 14:00' WHERE event = 'a'")
        problems = self.store.verify()
        self.assertEqual(len(problems), 2)
        self.assertIn("bad timestamp", problems[0])
        self.assertIn("earlier than the entry before it", problems[1])

    def test_an_unknown_status_is_refused(self):
        with self.assertRaises(AuditError):
            self.store.audit("x", status="fine")


class CaptureGapTests(StoreCase):
    """Rule 1: every pause and resume is a pair of audit lines and a capture gap."""

    def test_pause_and_resume_write_a_gap_and_two_lines(self):
        meeting, _ = self.store.detect_meeting("zoom", "call-1")
        gap = self.store.open_gap(meeting["id"], "user", "you")
        self.assertEqual(self.store.meeting(meeting["id"])["status"], "paused")
        self.clock.advance(240)
        closed, changed = self.store.close_gap(gap["id"], resumed=True, reason="resumed by you")
        self.assertTrue(changed)
        self.assertEqual(closed["ended_at"], "2026-11-30T14:04:00.000Z")
        self.assertEqual(self.store.meeting(meeting["id"])["status"], "capturing")
        self.assertEqual([e["event"] for e in self.store.entries(meeting["id"])],
                         ["meeting.detected", "capture.paused", "capture.resumed"])
        _, again = self.store.close_gap(gap["id"], resumed=True, reason="twice")
        self.assertFalse(again)
        self.assertEqual(len(self.store.entries(event="capture.resumed")), 1)

    def test_the_call_ending_closes_every_open_gap(self):
        meeting, _ = self.store.detect_meeting("zoom", "call-1")
        gap = self.store.open_gap(meeting["id"], "consent", "Sam")
        self.clock.advance(300)
        ended, _ = self.store.end_meeting(meeting["id"], "call ended")
        self.assertEqual(self.store.gap(gap["id"])["ended_at"], ended["ended_at"])
        self.assertEqual(ended["duration_s"], 300)
        self.assertEqual(self.store.verify(), [])
        _, again = self.store.end_meeting(meeting["id"], "call ended")
        self.assertFalse(again)

    def test_closing_a_gap_another_writer_just_closed_is_a_no_op(self):
        meeting, _ = self.store.detect_meeting("zoom", "call-1")
        gap = self.store.open_gap(meeting["id"], "user", "you")
        stale = self.store.gap(gap["id"])            # read before the other writer closes it
        self.store.close_gap(gap["id"], resumed=True, reason="other writer")
        real = self.store.gap
        reads = [stale]
        self.store.gap = lambda gid: reads.pop() if reads else real(gid)
        closed, changed = self.store.close_gap(gap["id"], resumed=True, reason="racing")
        self.assertFalse(changed)
        self.assertEqual(len(self.store.entries(event="capture.resumed")), 1)

    def test_a_call_that_never_captured_ends_without_a_capture_stopped_line(self):
        detector, capture = FakeDetector(), FakeCapture()
        capture.perms["microphone"] = "denied"
        engine = Engine(self.store, detector, capture, FakeAlerts())
        detector.signals = [CallSignal("zoom", "call-1", "zoom.us", in_call=True)]
        engine.tick()
        detector.signals = []
        self.clock.advance(61)
        engine.tick()
        self.assertEqual(self.store.entries(event="capture.stopped"), [])
        self.assertEqual(len(self.store.entries(event="meeting.ended")), 1)

    def test_an_unknown_cause_is_refused(self):
        meeting, _ = self.store.detect_meeting("zoom", "call-1")
        with self.assertRaises(ValueError):
            self.store.open_gap(meeting["id"], "boredom", "you")
        self.assertEqual(self.store.gaps(meeting["id"]), [])


if __name__ == "__main__":
    unittest.main()
