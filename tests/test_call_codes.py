"""STORY-L01: tell calls apart by their meeting code. Rejoined calls stay one meeting,
back-to-back calls are separate. Run with: python3 -m unittest discover -s tests -p test_call_codes.py

The engine is driven by the real AudioActivityDetector over a scripted helper, on one fake
clock, so these follow a call as it really goes: microphone on, tab in front or not, left,
rejoined."""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from datetime import timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from meetingmind.adapters import (AudioActivityDetector, CaptureError, FakeAlerts,  # noqa: E402
                                  FakeCapture, PAUSED, RECORDING, STOPPED)
from meetingmind.call_codes import CallCodeError, CallCodeReader  # noqa: E402
from meetingmind.clock import FakeClock  # noqa: E402
from meetingmind.engine import Engine, Settings  # noqa: E402
from meetingmind.indicator import current_state  # noqa: E402
from meetingmind.store import Store, format_ts, parse_ts  # noqa: E402

FIREFOX = "org.mozilla.firefox"
X, Y = "xjb-sibj-rjd", "dcn-puue-fqj"       # the two Meet codes of the 2026-12-10 probe
# The hold-open design (60 s end delay, then 5 minutes paused for a rejoin) is no longer the
# default (2026-12-15) but stays a setting: these tests ask for it by name.
HOLD = Settings(mute_end_silence_s=60.0, rejoin_window_s=300.0)


def codes_answer(*codes, readable=True, bundle=FIREFOX):
    return json.dumps({"titles": "readable" if readable else "unreadable",
                       "codes": [{"bundle": bundle, "kind": "meet", "code": c} for c in codes]})


class ReaderTests(unittest.TestCase):
    def reader(self, *answers):
        replies = list(answers)

        def run(helper, timeout_s):
            reply = replies.pop(0)
            if isinstance(reply, Exception):
                raise reply
            return reply
        return CallCodeReader("mmcapture", runner=run, retries=1)

    def test_codes_are_mapped_to_the_app_that_shows_them(self):
        r = self.reader(codes_answer(X)).read()
        self.assertTrue(r.readable)
        self.assertEqual(r.codes, {"other": {X}})        # Meet in a browser

    def test_codes_in_apps_that_are_not_call_apps_or_browsers_are_ignored(self):
        self.assertEqual(self.reader(codes_answer(X, bundle="com.apple.Notes")).read().codes, {})

    def test_unreadable_titles_are_reported_not_guessed(self):
        r = self.reader(codes_answer(readable=False)).read()
        self.assertEqual((r.readable, r.codes), (False, {}))

    def test_anything_but_a_call_code_is_refused_and_never_repeated(self):
        title = "Quarterly salaries - Google Sheets"
        bad = json.dumps({"titles": "readable",
                          "codes": [{"bundle": FIREFOX, "kind": "meet", "code": title}]})
        with self.assertRaises(CallCodeError) as ctx:
            self.reader(bad, bad).read()
        self.assertNotIn("salaries", str(ctx.exception))

    def test_a_failing_helper_is_retried_then_reported(self):
        timeout = subprocess.TimeoutExpired("mmcapture", 2)
        self.assertEqual(self.reader(timeout, codes_answer(Y)).read().codes, {"other": {Y}})
        with self.assertRaises(CallCodeError):
            self.reader(timeout, "not json").read()


class Call:
    """One Mac: a browser whose microphone and front tab the test sets, one clock for all."""

    def __init__(self, test, settings=None):
        self.clock = FakeClock()
        self.store = Store(":memory:", self.clock)
        self.mic = False
        self.codes = []                  # codes visible in window titles now
        self.readable = True
        self.code_fail = False
        self.settings = settings or Settings()
        t0 = self.clock.now()
        secs = lambda: (self.clock.now() - t0).total_seconds()
        self.detector = AudioActivityDetector(
            "mmcapture", runner=self._activity, monotonic=secs, wall=lambda: 1e9 + secs(),
            grace_for=self.settings.end_delay_s,
            codes=CallCodeReader("mmcapture", runner=self._codes, retries=0))
        self.capture, self.alerts = FakeCapture(), FakeAlerts()
        self.engine = Engine(self.store, self.detector, self.capture, self.alerts, self.settings)
        test.addCleanup(self.close)

    def close(self):
        assert self.store.verify() == [], self.store.verify()
        self.store.close()

    def _activity(self, helper, timeout_s):
        return json.dumps([{"pid": 1, "bundle": FIREFOX, "input": self.mic, "output": self.mic}])

    def _codes(self, helper, timeout_s):
        if self.code_fail:
            raise OSError("helper missing")
        return codes_answer(*self.codes, readable=self.readable)

    def run(self, seconds, step=5):
        for _ in range(int(seconds // step)):
            self.clock.advance(step)
            self.engine.tick()

    def join(self, code, seconds=60):
        self.mic, self.codes = True, [code] if code else []
        self.engine.tick()
        self.run(seconds)

    def leave(self, seconds):
        self.mic = False
        self.run(seconds)

    def meetings(self):
        return self.store.meetings()

    def entries(self, event):
        return self.store.entries(event=event)


class CloseFastAndMergeTests(unittest.TestCase):
    """The user's decision of 2026-12-15: a left call closes within 20 s; the same code coming
    back within 5 minutes is merged into the earlier meeting by itself."""

    def test_a_left_call_is_closed_within_20_seconds_not_held_paused(self):
        c = Call(self)
        c.join(X)
        c.leave(25)
        [m] = c.meetings()
        self.assertIsNotNone(m["ended_at"], "closed, not paused for a rejoin")
        self.assertEqual(c.capture.state(m["id"]), STOPPED)

    def test_the_same_code_back_within_5_minutes_is_merged_into_the_first_meeting(self):
        c = Call(self)
        c.join(X)
        c.leave(60)
        c.join(X)
        c.leave(60)
        first, second = c.meetings()
        self.assertEqual(c.store.merged_into(second["id"]), first["id"])
        [merged] = c.entries("meeting.merged")
        self.assertEqual(merged["detail"]["merged_by"], "automatic")
        self.assertNotIn("the user", merged["detail"]["reason"],
                         "the trail must not say a person merged what the app merged")
        self.assertIn("same meeting code", merged["detail"]["reason"])
        self.assertEqual(merged["detail"]["codes"], [X, X])
        self.assertGreater(merged["detail"]["away_s"], 0)

    def test_a_chain_of_rejoins_merges_into_the_first_meeting(self):
        c = Call(self)
        for _ in range(3):
            c.join(X)
            c.leave(60)
        a, b, third = c.meetings()
        self.assertEqual(c.store.merged_into(b["id"]), a["id"])
        self.assertEqual(c.store.merged_into(third["id"]), a["id"])

    def test_a_rejoin_inside_the_20_seconds_is_still_one_recording(self):
        c = Call(self)
        c.join(X)
        c.leave(10)
        c.join(X)
        self.assertEqual(len(c.meetings()), 1)
        self.assertIsNone(c.meetings()[0]["ended_at"])

    def test_a_different_code_is_not_merged(self):
        c = Call(self)
        c.join(X)
        c.leave(60)
        c.join(Y)
        c.leave(60)
        first, second = c.meetings()
        self.assertIsNone(c.store.merged_into(second["id"]))
        self.assertEqual(c.entries("meeting.merged"), [])

    def test_the_same_code_after_more_than_5_minutes_is_a_new_meeting(self):
        c = Call(self)
        c.join(X)
        c.leave(400)
        c.join(X)
        c.leave(60)
        first, second = c.meetings()
        self.assertIsNone(c.store.merged_into(second["id"]))

    def test_a_meeting_without_a_code_is_never_merged(self):
        c = Call(self)
        c.join(None)
        c.leave(60)
        c.join(None)
        c.leave(60)
        self.assertEqual(c.entries("meeting.merged"), [])

    def test_a_call_the_user_said_is_not_a_meeting_is_never_a_merge_target(self):
        c = Call(self)
        c.join(X)
        [first] = c.meetings()
        c.engine.not_a_meeting(first["id"])
        c.leave(60)
        c.join(X)
        c.leave(60)
        second = c.meetings()[-1]
        self.assertNotEqual(second["id"], first["id"])
        self.assertIsNone(c.store.merged_into(second["id"]),
                          "a real call must not be attached to a dismissed one")

    def test_a_merge_that_is_refused_is_written_to_the_trail_not_dropped(self):
        c = Call(self)
        c.join(X)
        c.leave(60)

        def refuse(first_id, second_id, merged_by):
            raise ValueError("refused for the test")
        c.store.merge_meetings = refuse
        c.join(X)
        c.leave(60)
        first, second = c.meetings()
        self.assertIsNone(c.store.merged_into(second["id"]))
        [skipped] = c.entries("meeting.auto_merge_skipped")
        self.assertEqual(skipped["meeting_id"], second["id"])
        self.assertIn("refused for the test", skipped["detail"]["error"])


class RejoinTests(unittest.TestCase):
    def test_rejoining_the_same_code_within_5_minutes_is_one_meeting_with_a_gap(self):
        c = Call(self, HOLD)
        c.join(X)
        c.leave(120)                     # 60 s end delay, then held, paused
        [m] = c.store.open_meetings()
        self.assertEqual(m["status"], "paused")
        self.assertEqual(c.capture.state(m["id"]), PAUSED)
        self.assertEqual(current_state(c.store, c.capture, tempfile.mkdtemp()), "off",
                         "a call that was left is not shown as a paused recording")
        c.join(X)
        [m] = c.meetings()
        self.assertIsNone(m["ended_at"])
        self.assertEqual(m["status"], "capturing")
        self.assertEqual(c.capture.state(m["id"]), RECORDING)
        [gap] = c.store.gaps(m["id"])
        self.assertEqual(gap["cause"], "left")
        [closed] = [e for e in c.entries("capture.resumed") if e["detail"]["gap_id"] == gap["id"]]
        self.assertEqual(closed["detail"]["reason"], "left and rejoined")
        [rejoined] = c.entries("meeting.rejoined")
        self.assertEqual(rejoined["detail"]["code"], X)
        self.assertEqual(rejoined["detail"]["away_s"], 120, "counted from when the mic stopped")

    def test_a_rejoin_before_the_code_is_visible_again_is_still_the_same_meeting(self):
        c = Call(self, HOLD)
        c.join(X)
        c.leave(120)
        c.join(None)                     # mic back, Meet tab not in front yet
        self.assertEqual(len(c.meetings()), 1)
        self.assertEqual(c.meetings()[0]["status"], "capturing")

    def test_rejoining_after_more_than_5_minutes_is_a_new_meeting_ending_when_it_was_left(self):
        c = Call(self, HOLD)
        c.join(X)
        c.leave(60)
        left_at = c.store.gaps(c.meetings()[0]["id"])[0]["started_at"]
        c.leave(330)
        first = c.meetings()[0]
        self.assertEqual(first["ended_at"], left_at)
        self.assertEqual(c.capture.state(first["id"]), STOPPED)
        ended = c.store.entries(first["id"], "meeting.ended")[0]["detail"]
        self.assertIn("did not rejoin within 300s", ended["reason"])
        self.assertIn(X, ended["reason"])
        c.join(X)
        self.assertEqual(len(c.meetings()), 2)
        self.assertIsNone(c.meetings()[1]["ended_at"])

    def test_a_restart_while_waiting_for_a_rejoin_keeps_the_code_and_the_deadline(self):
        c = Call(self, HOLD)
        c.join(X)
        c.leave(90)
        mid = c.meetings()[0]["id"]
        engine = Engine(c.store, c.detector, c.capture, c.alerts, c.settings)   # restarted
        c.engine = engine
        c.leave(300)
        self.assertIsNotNone(c.store.meeting(mid)["ended_at"])
        self.assertEqual(engine._state(mid).code, X)

    def test_a_rejoin_whose_capture_will_not_restart_keeps_the_gap_open_and_says_so(self):
        c = Call(self, HOLD)
        c.join(X)
        c.leave(120)
        mid = c.meetings()[0]["id"]

        def broken(meeting_id):
            raise CaptureError("device gone")
        c.capture.resume = broken
        c.join(X, seconds=30)
        self.assertEqual([g["ended_at"] for g in c.store.gaps(mid)], [None])
        self.assertEqual(len(c.store.entries(mid, "capture.resume_failed")), 3, "capped")
        self.assertIn("capture_failed", c.alerts.kinds())
        self.assertEqual(c.entries("meeting.rejoined"), [])


class SplitTests(unittest.TestCase):
    def test_a_different_code_seconds_later_is_a_new_meeting(self):
        c = Call(self)
        c.join(X)
        c.leave(10)                      # within the 60 s end delay
        c.join(Y)
        first, second = c.meetings()
        self.assertIsNotNone(first["ended_at"])
        self.assertIsNone(second["ended_at"])
        [split] = c.entries("meeting.split")
        self.assertEqual((split["detail"]["code"], split["detail"]["new_code"]), (X, Y))
        self.assertEqual(split["detail"]["new_meeting_id"], second["id"])

    def test_a_different_code_while_the_microphone_stays_on_is_a_new_meeting(self):
        c = Call(self)
        c.join(X)
        c.codes = [Y]                    # straight from one Meet into another
        c.run(10)
        self.assertEqual([m["ended_at"] is None for m in c.meetings()], [False, True])

    def test_a_different_code_after_leaving_ends_the_first_when_it_was_left(self):
        c = Call(self, HOLD)
        c.join(X)
        c.leave(90)
        left_at = c.store.gaps(c.meetings()[0]["id"])[0]["started_at"]
        c.join(Y)
        self.assertEqual(c.meetings()[0]["ended_at"], left_at)
        self.assertEqual(len(c.entries("meeting.split")), 1)

    def test_a_hidden_code_changes_nothing(self):
        c = Call(self)
        c.join(X)
        c.codes = []                     # another tab in front
        c.run(120)
        c.codes = [X]
        c.run(10)
        [m] = c.meetings()
        self.assertEqual(m["status"], "capturing")
        self.assertEqual(c.store.gaps(m["id"]), [])
        self.assertEqual(len(c.entries("meeting.call_code")), 1)

    def test_two_codes_on_screen_is_unknown_not_a_change(self):
        c = Call(self)
        c.join(X)
        c.codes = [X, Y]
        c.run(10)
        c.codes = [Y, "abc-defg-hij"]    # two others, neither ours: unknown
        c.run(10)
        self.assertEqual(len(c.meetings()), 1)


class NoCodeTests(unittest.TestCase):
    """Zoom today, or titles that cannot be read: the time rule, as before."""

    def test_without_a_code_a_new_call_after_the_end_delay_is_a_new_meeting(self):
        c = Call(self)
        c.join(None)
        c.leave(65)
        self.assertIsNotNone(c.meetings()[0]["ended_at"])
        self.assertEqual(c.store.gaps(c.meetings()[0]["id"]), [], "no wait for a rejoin")
        c.join(None)
        self.assertEqual(len(c.meetings()), 2)

    def test_unreadable_titles_fall_back_to_time_and_are_logged_once(self):
        c = Call(self)
        c.readable = False
        c.codes = [X]                    # the helper would not report them; nor do we use them
        c.join(X)
        c.leave(65)
        self.assertIsNotNone(c.meetings()[0]["ended_at"])
        [down] = c.entries("call_codes.unavailable")
        self.assertEqual(down["detail"]["status"], "unreadable")
        c.readable = True
        c.join(X)
        self.assertEqual(len(c.entries("call_codes.recovered")), 1)

    def test_a_failing_code_reader_falls_back_to_time_and_is_logged(self):
        c = Call(self)
        c.code_fail = True
        c.join(X)
        self.assertEqual(len(c.meetings()), 1)
        [down] = c.entries("call_codes.unavailable")
        self.assertTrue(down["detail"]["status"].startswith("error:"))


class MergeTests(unittest.TestCase):
    """Criterion 5: no code (Zoom), a new call after the end is a new meeting, and the user can
    merge it with the previous one afterwards. A merge is a link, all or nothing."""

    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.clock = FakeClock()
        self.store = Store(os.path.join(self.dir, "meetingmind.db"), self.clock)
        self.addCleanup(self.store.close)

    def meeting(self, call_id, minutes, platform="zoom"):
        m, _ = self.store.detect_meeting(platform, call_id)
        self.clock.advance(minutes * 60)
        self.store.end_meeting(m["id"], "call ended")
        self.clock.advance(30)
        return m["id"]

    def test_merging_links_the_later_meeting_and_logs_it(self):
        a, b = self.meeting("z1", 10), self.meeting("z2", 5)
        entry, created = self.store.merge_meetings(a, b, "tester")
        self.assertTrue(created)
        self.assertEqual(self.store.merged_into(b), a)
        self.assertEqual([p["id"] for p in self.store.parts(a)], [b])
        d = entry["detail"]
        self.assertEqual((d["into_id"], d["part_id"], d["codes"], d["away_s"]),
                         (a, b, ["unknown", "unknown"], 30))
        self.assertTrue(d["reason"])
        self.assertTrue(entry["recorded_at"])
        again, created = self.store.merge_meetings(a, b, "tester")
        self.assertFalse(created)
        self.assertEqual(again["seq"], entry["seq"])
        self.assertEqual(self.store.verify(), [])

    def test_merges_that_would_mislead_are_refused(self):
        a, b, c = self.meeting("z1", 10), self.meeting("z2", 5), self.meeting("z3", 5)
        meet = self.meeting("m1", 5, platform="other")
        open_one, _ = self.store.detect_meeting("zoom", "z4")
        for first, second in ((b, a), (a, a), (a, meet), (a, open_one["id"]), ("nope", a)):
            with self.assertRaises((ValueError, KeyError), msg=(first, second)):
                self.store.merge_meetings(first, second, "tester")
        self.store.merge_meetings(a, b, "tester")
        with self.assertRaises(ValueError):
            self.store.merge_meetings(b, c, "tester")      # b is a part: merge into a
        self.store.merge_meetings(a, c, "tester")          # a third part, in order
        self.assertEqual([p["id"] for p in self.store.parts(a)], [b, c])

    def test_a_merge_that_fails_half_way_changes_neither_meeting(self):
        a, b = self.meeting("z1", 10), self.meeting("z2", 5)
        before = (self.store.meeting(a), self.store.meeting(b), len(self.store.entries()))
        real = self.store._write_audit

        def failing(cur, event, *args):
            if event == "meeting.merged":
                raise RuntimeError("disk full")
            return real(cur, event, *args)
        self.store._write_audit = failing
        with self.assertRaises(RuntimeError):
            self.store.merge_meetings(a, b, "tester")
        self.store._write_audit = real
        self.assertIsNone(self.store.merged_into(b))
        self.assertEqual((self.store.meeting(a), self.store.meeting(b),
                          len(self.store.entries())), before)

    def test_undo_and_delete_remove_the_link_and_say_so(self):
        a, b = self.meeting("z1", 10), self.meeting("z2", 5)
        self.store.merge_meetings(a, b, "tester")
        self.assertTrue(self.store.unmerge(b, "tester"))
        self.assertFalse(self.store.unmerge(b, "tester"))
        self.assertIsNone(self.store.merged_into(b))
        self.store.merge_meetings(a, b, "tester")          # merged again: a new audit line
        self.assertEqual(len(self.store.entries(b, "meeting.merged")), 2)
        self.store.delete_meeting(a, "tester")
        self.assertIsNone(self.store.merged_into(b))
        self.assertEqual(self.store.entries(b, "meeting.unmerged")[-1]["detail"]["reason"],
                         "deleted")
        self.assertEqual(self.store.verify(), [])

    def test_history_shows_a_merged_meeting_once_with_its_rejoined_part(self):
        from meetingmind import post_meeting
        a, b = self.meeting("z1", 10), self.meeting("z2", 5)
        other = self.meeting("z3", 5)
        self.store.merge_meetings(a, b, "tester")
        rows = post_meeting.history(self.store, self.dir)
        self.assertEqual([r["id"] for r in rows], [other, a, b])
        self.assertEqual(rows[1]["parts"], [b])
        self.assertEqual((rows[2]["merged_into"], rows[2]["away_s"]), (a, 30))
        text = post_meeting.render_history(rows)
        self.assertIn("+ rejoined 0 min later", text.splitlines()[2])

    def test_a_browser_call_with_a_meet_code_is_shown_as_google_meet(self):
        from meetingmind import post_meeting
        a = self.meeting("z1", 10, platform="other")
        self.assertEqual(post_meeting.history(self.store, self.dir)[0]["app"], "other")
        self.store.audit("meeting.call_code", "ok", a, {"code": "abc-defg-hij"},
                         event_key="%s:call_code:abc-defg-hij" % a)
        rows = post_meeting.history(self.store, self.dir)
        self.assertEqual((rows[0]["app"], rows[0]["platform"]), ("meet", "other"))
        self.assertIn("Google Meet abc-defg-hij", post_meeting.render_history(rows))

    def test_the_merge_command_merges_refuses_and_undoes(self):
        import io
        from contextlib import redirect_stderr, redirect_stdout
        from meetingmind import runner
        a, b = self.meeting("z1", 10), self.meeting("z2", 5)
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            self.assertEqual(runner.main(["--data-dir", self.dir, "merge", b, a]), 1)
            self.assertEqual(runner.main(["--data-dir", self.dir, "merge", a, b]), 0)
            self.assertEqual(runner.main(["--data-dir", self.dir, "merge", "--undo", b]), 0)
        self.assertIn("not merged", err.getvalue())
        self.assertIn("merged: %s is now part of %s" % (b, a), out.getvalue())
        self.assertIsNone(self.store.merged_into(b))


class WhenLeftTests(unittest.TestCase):
    """The end delay is how long it takes to notice a call was left, not part of the call."""

    def mic_stopped(self, c):
        stopped = c.clock.now()
        c.mic = False
        return format_ts(stopped)

    def near(self, test, ts, expected, step=5):
        gap = abs((parse_ts(ts) - parse_ts(expected)).total_seconds())
        test.assertLessEqual(gap, step, "%s is not within %ds of %s" % (ts, step, expected))

    def test_a_left_call_is_paused_from_when_the_microphone_stopped(self):
        c = Call(self, HOLD)
        c.join(X)
        stopped = self.mic_stopped(c)
        c.run(120)
        [gap] = c.store.gaps(c.meetings()[0]["id"])
        self.near(self, gap["started_at"], stopped)
        paused = c.entries("capture.paused")[0]
        self.assertIn("began_at", paused["detail"], "the audit line says it was noticed later")

    def test_a_call_not_rejoined_ends_when_the_microphone_stopped(self):
        c = Call(self, HOLD)
        c.join(X)
        stopped = self.mic_stopped(c)
        c.run(400)
        self.near(self, c.meetings()[0]["ended_at"], stopped)

    def test_a_different_call_right_after_ends_the_first_when_its_microphone_stopped(self):
        c = Call(self, HOLD)
        c.join(X)
        stopped = self.mic_stopped(c)
        c.run(10)                        # under the end delay: no pause yet
        c.join(Y, seconds=10)
        first, second = c.meetings()
        self.assertEqual(first["status"], "processing")
        self.near(self, first["ended_at"], stopped)
        self.assertIsNone(second["ended_at"])

    def test_a_gap_cannot_begin_outside_the_meeting(self):
        clock = FakeClock()
        store = Store(":memory:", clock)
        self.addCleanup(store.close)
        m, _ = store.detect_meeting("other", "c")
        clock.advance(100)
        with self.assertRaises(ValueError):
            store.open_gap(m["id"], "left", "x", at="2026-11-30T13:00:00.000Z")   # before it began
        with self.assertRaises(ValueError):
            store.open_gap(m["id"], "left", "x", at="2026-11-30T15:00:00.000Z")   # in the future
        self.assertEqual(store.gaps(m["id"]), [], "a refused gap changes nothing")
        self.assertEqual(store.meeting(m["id"])["status"], "detected")
        gap = store.open_gap(m["id"], "left", "x", at=format_ts(clock.now() - timedelta(seconds=40)))
        self.assertEqual(gap["started_at"], format_ts(clock.now() - timedelta(seconds=40)))


class StoreEndAtTests(unittest.TestCase):
    def test_a_meeting_can_end_earlier_than_now_but_not_outside_its_time(self):
        clock = FakeClock()
        store = Store(":memory:", clock)
        self.addCleanup(store.close)
        m, _ = store.detect_meeting("other", "c")
        clock.advance(100)
        gap = store.open_gap(m["id"], "left", "left")
        clock.advance(400)
        with self.assertRaises(ValueError):
            store.end_meeting(m["id"], "x", at="2026-11-30T13:00:00.000Z")   # before it began
        with self.assertRaises(ValueError):
            store.end_meeting(m["id"], "x", at="2026-11-30T15:00:00.000Z")   # in the future
        self.assertIsNone(store.meeting(m["id"])["ended_at"], "a refused end changes nothing")
        ended, _ = store.end_meeting(m["id"], "left", at=gap["started_at"])
        self.assertEqual(ended["ended_at"], gap["started_at"])
        self.assertEqual(ended["duration_s"], 100)
        self.assertEqual(store.gap(gap["id"])["ended_at"], gap["started_at"])
        self.assertEqual(store.verify(), [])


if __name__ == "__main__":
    unittest.main()
