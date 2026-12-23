"""The trust spine: meetings, consent records, capture gaps and the audit trail, in SQLite.

Guarantees (STORY-059):
- Every state change is written in the same transaction as its audit line, so one can
  never exist without the other.
- Detection is idempotent: a call that already has an open meeting gets no second meeting and
  no second "meeting.detected" line. The database enforces this (a partial unique index on
  open meetings, a unique event key on audit lines), not just the check before the insert.
- Timestamps come from an injected clock, must be timezone-aware and plausible, and are
  stored as UTC ISO 8601 with a trailing Z. verify() reports anything that breaks this.
"""
import json
import sqlite3
import uuid
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from typing import Dict, List, Optional, Tuple

MEETING_STATUSES = ("detected", "capturing", "paused", "processing", "done", "deleted")
GAP_CAUSES = ("consent", "user", "device", "permission", "crash", "sleep", "disk", "quit",
              "left")     # left: the user left a call that may be rejoined (STORY-L01)
AUDIT_STATUSES = ("ok", "error", "blocked")
PLATFORMS = ("zoom", "meet", "teams", "webex", "skype", "whatsapp", "discord", "other")

# A clock earlier than this has not been set (a dead RTC battery, a fresh VM).
EARLIEST_PLAUSIBLE = datetime(2020, 1, 1, tzinfo=timezone.utc)
# verify() flags an entry that is this much earlier than the entry before it.
MAX_BACKWARD_STEP = timedelta(minutes=5)
DB_TIMEOUT_S = 5.0

SCHEMA = """
CREATE TABLE IF NOT EXISTS meetings (
    id TEXT PRIMARY KEY,
    platform TEXT NOT NULL,
    call_id TEXT NOT NULL,
    title TEXT,
    started_at TEXT NOT NULL,
    ended_at TEXT,
    duration_s INTEGER,
    status TEXT NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS one_open_meeting_per_call
    ON meetings (platform, call_id) WHERE ended_at IS NULL;

CREATE TABLE IF NOT EXISTS consent_records (
    id TEXT PRIMARY KEY,
    meeting_id TEXT NOT NULL REFERENCES meetings (id),
    os_permission TEXT NOT NULL,
    participant_consent TEXT NOT NULL,
    recorded_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS capture_gaps (
    id TEXT PRIMARY KEY,
    meeting_id TEXT NOT NULL REFERENCES meetings (id),
    started_at TEXT NOT NULL,
    ended_at TEXT,
    cause TEXT NOT NULL,
    caused_by TEXT NOT NULL,
    notice_relied_on TEXT
);

-- STORY-L01: a meeting merged into an earlier one (the same call, left and rejoined, where no
-- meeting code could tell). A link only: each part keeps its own audio and transcript.
CREATE TABLE IF NOT EXISTS meeting_parts (
    part_id TEXT PRIMARY KEY REFERENCES meetings (id),
    into_id TEXT NOT NULL REFERENCES meetings (id),
    merged_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS audit_entries (
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    event_key TEXT NOT NULL UNIQUE,
    recorded_at TEXT NOT NULL,
    meeting_id TEXT,
    event TEXT NOT NULL,
    status TEXT NOT NULL,
    detail TEXT NOT NULL
);
"""


class AuditError(Exception):
    """The audit trail refused a write or found itself inconsistent."""


class TimestampError(AuditError):
    """The clock gave a timestamp the audit trail cannot trust."""


def format_ts(value: datetime) -> str:
    if value.tzinfo is None or value.utcoffset() is None:
        raise TimestampError("timestamp has no time zone: %r" % (value,))
    value = value.astimezone(timezone.utc)
    if value < EARLIEST_PLAUSIBLE:
        raise TimestampError("clock is not set: %s is before 2020" % value.isoformat())
    return value.strftime("%Y-%m-%dT%H:%M:%S.") + "%03dZ" % (value.microsecond // 1000)


def parse_ts(text: str) -> datetime:
    if not isinstance(text, str) or not text.endswith("Z"):
        raise TimestampError("not a UTC timestamp: %r" % (text,))
    return datetime.strptime(text, "%Y-%m-%dT%H:%M:%S.%fZ").replace(tzinfo=timezone.utc)


class Store:
    def __init__(self, path: str, clock):
        self.clock = clock
        self._conn = sqlite3.connect(path, timeout=DB_TIMEOUT_S)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA foreign_keys = ON")
        self._conn.executescript(SCHEMA)

    def close(self) -> None:
        self._conn.close()

    # ---- internals -------------------------------------------------------------------

    def _now(self) -> str:
        return format_ts(self.clock.now())

    @contextmanager
    def _tx(self):
        """One transaction: commits on success, rolls back on any error and re-raises."""
        with self._conn:
            yield self._conn.cursor()

    def _write_audit(self, cur, event: str, status: str, meeting_id: Optional[str],
                     detail: Optional[Dict], event_key: Optional[str], ts: str) -> Dict:
        if status not in AUDIT_STATUSES:
            raise AuditError("unknown audit status %r" % status)
        key = event_key or "%s:%s" % (event, uuid.uuid4())
        cur.execute(
            "INSERT INTO audit_entries (event_key, recorded_at, meeting_id, event, status, detail)"
            " VALUES (?, ?, ?, ?, ?, ?)",
            (key, ts, meeting_id, event, status, json.dumps(detail or {}, sort_keys=True)),
        )
        return {"seq": cur.lastrowid, "event_key": key, "recorded_at": ts,
                "meeting_id": meeting_id, "event": event, "status": status,
                "detail": detail or {}}

    def _set_status(self, cur, meeting_id: str, status: str) -> None:
        if status not in MEETING_STATUSES:
            raise ValueError("unknown meeting status %r" % status)
        cur.execute("UPDATE meetings SET status = ? WHERE id = ?", (status, meeting_id))
        if cur.rowcount != 1:
            raise KeyError("no meeting %s" % meeting_id)

    # ---- audit trail -----------------------------------------------------------------

    def audit(self, event: str, status: str = "ok", meeting_id: Optional[str] = None,
              detail: Optional[Dict] = None, event_key: Optional[str] = None) -> Tuple[Dict, bool]:
        """Write one audit line. With an event_key it is idempotent: a second call with the
        same key returns the existing line and created=False."""
        if event_key is not None:
            existing = self.entry_by_key(event_key)
            if existing is not None:
                return existing, False
        ts = self._now()
        try:
            with self._tx() as cur:
                return self._write_audit(cur, event, status, meeting_id, detail, event_key, ts), True
        except sqlite3.IntegrityError:
            existing = self.entry_by_key(event_key) if event_key else None
            if existing is None:
                raise
            return existing, False

    def entry_by_key(self, event_key: str) -> Optional[Dict]:
        row = self._conn.execute(
            "SELECT * FROM audit_entries WHERE event_key = ?", (event_key,)).fetchone()
        return self._entry(row) if row else None

    def entries(self, meeting_id: Optional[str] = None, event: Optional[str] = None) -> List[Dict]:
        sql, args = "SELECT * FROM audit_entries WHERE 1 = 1", []
        if meeting_id is not None:
            sql += " AND meeting_id = ?"
            args.append(meeting_id)
        if event is not None:
            sql += " AND event = ?"
            args.append(event)
        return [self._entry(r) for r in self._conn.execute(sql + " ORDER BY seq", args)]

    @staticmethod
    def _entry(row) -> Dict:
        d = dict(row)
        d["detail"] = json.loads(d["detail"])
        return d

    # ---- meetings --------------------------------------------------------------------

    def detect_meeting(self, platform: str, call_id: str,
                       title: Optional[str] = None) -> Tuple[Dict, bool]:
        """Return the open meeting for this call, creating it (and its one "meeting.detected"
        audit line) only if there is none. Safe to call any number of times."""
        if platform not in PLATFORMS:
            raise ValueError("unknown platform %r" % platform)
        existing = self.open_meeting(platform, call_id)
        if existing is not None:
            return existing, False
        meeting_id = str(uuid.uuid4())
        ts = self._now()
        try:
            with self._tx() as cur:
                cur.execute(
                    "INSERT INTO meetings (id, platform, call_id, title, started_at, status)"
                    " VALUES (?, ?, ?, ?, ?, 'detected')",
                    (meeting_id, platform, call_id, title, ts))
                self._write_audit(cur, "meeting.detected", "ok", meeting_id,
                                  {"platform": platform, "call_id": call_id},
                                  "%s:detected" % meeting_id, ts)
        except sqlite3.IntegrityError:
            # Another writer opened this call between our check and our insert.
            existing = self.open_meeting(platform, call_id)
            if existing is None:
                raise
            return existing, False
        return self.meeting(meeting_id), True

    def meeting(self, meeting_id: str) -> Optional[Dict]:
        row = self._conn.execute("SELECT * FROM meetings WHERE id = ?", (meeting_id,)).fetchone()
        return dict(row) if row else None

    def open_meeting(self, platform: str, call_id: str) -> Optional[Dict]:
        row = self._conn.execute(
            "SELECT * FROM meetings WHERE platform = ? AND call_id = ? AND ended_at IS NULL",
            (platform, call_id)).fetchone()
        return dict(row) if row else None

    def open_meetings(self) -> List[Dict]:
        return [dict(r) for r in self._conn.execute(
            "SELECT * FROM meetings WHERE ended_at IS NULL ORDER BY started_at")]

    def meetings(self) -> List[Dict]:
        return [dict(r) for r in self._conn.execute("SELECT * FROM meetings ORDER BY started_at")]

    def set_status(self, meeting_id: str, status: str, event: str,
                   detail: Optional[Dict] = None, audit_status: str = "ok",
                   event_key: Optional[str] = None) -> Dict:
        """Status and its audit line in one transaction. With an event_key a second call finds
        the existing line, returns it and changes nothing."""
        if event_key is not None:
            existing = self.entry_by_key(event_key)
            if existing is not None:
                return existing
        ts = self._now()
        try:
            with self._tx() as cur:
                self._set_status(cur, meeting_id, status)
                return self._write_audit(cur, event, audit_status, meeting_id, detail,
                                         event_key, ts)
        except sqlite3.IntegrityError:
            existing = self.entry_by_key(event_key) if event_key else None
            if existing is None:
                raise
            return existing

    # ---- consent and capture ---------------------------------------------------------

    def record_consent(self, meeting_id: str, os_permission: str, participant_consent: str,
                       detail: Optional[Dict] = None) -> Dict:
        if os_permission not in ("granted", "denied"):
            raise ValueError("os_permission must be granted or denied")
        record_id = str(uuid.uuid4())
        ts = self._now()
        line = {"consent_record_id": record_id, "os_permission": os_permission,
                "participant_consent": participant_consent}
        line.update(detail or {})
        with self._tx() as cur:
            cur.execute(
                "INSERT INTO consent_records (id, meeting_id, os_permission,"
                " participant_consent, recorded_at) VALUES (?, ?, ?, ?, ?)",
                (record_id, meeting_id, os_permission, participant_consent, ts))
            self._write_audit(cur, "consent.verified" if os_permission == "granted"
                              else "consent.refused",
                              "ok" if os_permission == "granted" else "blocked", meeting_id,
                              line, None, ts)
        return {"id": record_id, "meeting_id": meeting_id, "os_permission": os_permission,
                "participant_consent": participant_consent, "recorded_at": ts}

    def consents(self, meeting_id: str) -> List[Dict]:
        return [dict(r) for r in self._conn.execute(
            "SELECT * FROM consent_records WHERE meeting_id = ? ORDER BY recorded_at",
            (meeting_id,))]

    def capture_started(self, meeting_id: str, consent_record_id: str,
                        sources: List[str]) -> Dict:
        """Mark capture as running. The audit line names the meeting's start and the consent
        record that allowed it; capture without a granted consent record is refused."""
        consent = self._conn.execute(
            "SELECT * FROM consent_records WHERE id = ? AND meeting_id = ?",
            (consent_record_id, meeting_id)).fetchone()
        if consent is None or consent["os_permission"] != "granted":
            raise AuditError("capture needs a granted consent record for meeting %s" % meeting_id)
        meeting = self.meeting(meeting_id)
        return self.set_status(meeting_id, "capturing", "capture.started", {
            "meeting_started_at": meeting["started_at"],
            "platform": meeting["platform"],
            "consent_record_id": consent_record_id,
            "participant_consent": consent["participant_consent"],
            "sources": list(sources),
        })

    # ---- capture gaps (rule 1: every pause is a gap plus a pair of audit lines) ---------

    def open_gap(self, meeting_id: str, cause: str, caused_by: str,
                 notice_relied_on: Optional[str] = None, at: Optional[str] = None) -> Dict:
        """Open a gap. at: when the pause really began, if earlier than now (STORY-L01: a call
        is noticed as left only after the end delay, but it was left when its microphone
        stopped). It must lie between the meeting's start and now; the audit line is still
        written now, and names it."""
        if cause not in GAP_CAUSES:
            raise ValueError("unknown gap cause %r" % cause)
        gap_id = str(uuid.uuid4())
        ts = self._now()
        began = ts if at is None else format_ts(parse_ts(at))
        meeting = self.meeting(meeting_id)
        if meeting is None:
            raise KeyError("no meeting %s" % meeting_id)
        if not meeting["started_at"] <= began <= ts:
            raise ValueError("a gap cannot begin at %s: the meeting ran from %s to now (%s)"
                             % (began, meeting["started_at"], ts))
        with self._tx() as cur:
            cur.execute(
                "INSERT INTO capture_gaps (id, meeting_id, started_at, cause, caused_by,"
                " notice_relied_on) VALUES (?, ?, ?, ?, ?, ?)",
                (gap_id, meeting_id, began, cause, caused_by, notice_relied_on))
            self._set_status(cur, meeting_id, "paused")
            detail = {"gap_id": gap_id, "cause": cause, "caused_by": caused_by}
            if began != ts:
                detail["began_at"] = began
            self._write_audit(cur, "capture.paused", "ok", meeting_id, detail,
                              "%s:paused" % gap_id, ts)
        return self.gap(gap_id)

    def add_closed_gap(self, meeting_id: str, cause: str, caused_by: str, lasted_s: float,
                       key: str) -> Tuple[Optional[Dict], bool]:
        """Record a gap that is already over, without touching the meeting's status: capture
        never stopped being the meeting's state (STORY-011, a device switch). It ends now and
        began lasted_s earlier, not before the meeting did. The same key records it once."""
        if cause not in GAP_CAUSES:
            raise ValueError("unknown gap cause %r" % cause)
        gap_id = "%s:%s:%s" % (meeting_id, cause, key)
        if self.gap(gap_id) is not None:
            return self.gap(gap_id), False
        meeting = self.meeting(meeting_id)
        if meeting is None:
            raise KeyError("no meeting %s" % meeting_id)
        ts = self._now()
        began = max(meeting["started_at"],
                    format_ts(parse_ts(ts) - timedelta(seconds=lasted_s)))
        with self._tx() as cur:
            cur.execute(
                "INSERT INTO capture_gaps (id, meeting_id, started_at, ended_at, cause,"
                " caused_by) VALUES (?, ?, ?, ?, ?, ?)",
                (gap_id, meeting_id, began, ts, cause, caused_by))
            self._write_audit(cur, "capture.paused", "ok", meeting_id,
                              {"gap_id": gap_id, "cause": cause, "caused_by": caused_by,
                               "began_at": began}, "%s:paused" % gap_id, ts)
            self._write_audit(cur, "capture.resumed", "ok", meeting_id,
                              {"gap_id": gap_id, "reason": "device switched"},
                              "%s:closed" % gap_id, ts)
        return self.gap(gap_id), True

    def close_gap(self, gap_id: str, resumed: bool, reason: str) -> Tuple[Dict, bool]:
        """Close a gap. resumed=True puts the meeting back to capturing; False leaves its
        status to the caller (the call ended). Closing an already-closed gap is a no-op."""
        gap = self.gap(gap_id)
        if gap is None:
            raise KeyError("no gap %s" % gap_id)
        if gap["ended_at"] is not None:
            return gap, False
        ts = self._now()
        with self._tx() as cur:
            cur.execute("UPDATE capture_gaps SET ended_at = ? WHERE id = ? AND ended_at IS NULL",
                        (ts, gap_id))
            if cur.rowcount == 0:
                # Another writer closed it between our read and this update.
                return self.gap(gap_id), False
            if resumed:
                self._set_status(cur, gap["meeting_id"], "capturing")
            self._write_audit(cur, "capture.resumed" if resumed else "gap.closed", "ok",
                              gap["meeting_id"], {"gap_id": gap_id, "reason": reason},
                              "%s:closed" % gap_id, ts)
        return self.gap(gap_id), True

    def gap(self, gap_id: str) -> Optional[Dict]:
        row = self._conn.execute("SELECT * FROM capture_gaps WHERE id = ?", (gap_id,)).fetchone()
        return dict(row) if row else None

    def gaps(self, meeting_id: str, open_only: bool = False) -> List[Dict]:
        sql = "SELECT * FROM capture_gaps WHERE meeting_id = ?"
        if open_only:
            sql += " AND ended_at IS NULL"
        return [dict(r) for r in self._conn.execute(sql + " ORDER BY started_at", (meeting_id,))]

    # ---- the end of a call -----------------------------------------------------------

    def end_meeting(self, meeting_id: str, reason: str, final_status: str = "processing",
                    at: Optional[str] = None) -> Tuple[Dict, bool]:
        """End a meeting: every open gap ends at the call's end (P3), never left open.
        Ending an already-ended meeting is a no-op.

        at: when the call really ended, if earlier than now (STORY-L01: a call left and not
        rejoined ends when it was left, not when the wait for a rejoin ran out). It must lie
        between the meeting's start and now; the audit line is still written now, with it."""
        meeting = self.meeting(meeting_id)
        if meeting is None:
            raise KeyError("no meeting %s" % meeting_id)
        if meeting["ended_at"] is not None:
            return meeting, False
        now = self._now()
        ts = now if at is None else format_ts(parse_ts(at))
        if not meeting["started_at"] <= ts <= now:
            raise ValueError("a meeting cannot end at %s: it ran from %s to now (%s)"
                             % (ts, meeting["started_at"], now))
        duration = int((parse_ts(ts) - parse_ts(meeting["started_at"])).total_seconds())
        with self._tx() as cur:
            for gap in self.gaps(meeting_id, open_only=True):
                # A gap opened after `at` (a pause while waiting for a rejoin) ends as it began.
                gap_end = max(ts, gap["started_at"])
                cur.execute("UPDATE capture_gaps SET ended_at = ? WHERE id = ?",
                            (gap_end, gap["id"]))
                self._write_audit(cur, "gap.closed", "ok", meeting_id,
                                  {"gap_id": gap["id"], "reason": "call ended"},
                                  "%s:closed" % gap["id"], now)
            cur.execute("UPDATE meetings SET ended_at = ?, duration_s = ? WHERE id = ?",
                        (ts, duration, meeting_id))
            self._set_status(cur, meeting_id, final_status)
            detail = {"reason": reason, "duration_s": duration}
            if ts != now:
                detail["ended_at"] = ts
            self._write_audit(cur, "meeting.ended", "ok", meeting_id, detail,
                              "%s:ended" % meeting_id, now)
        return self.meeting(meeting_id), True

    # ---- deletion (REQ-049) ------------------------------------------------------------

    def delete_meeting(self, meeting_id: str, deleted_by: str,
                       detail: Optional[Dict] = None) -> Tuple[Dict, bool]:
        """Mark an ended meeting deleted after its recordings are gone. The row stays as a
        tombstone (status 'deleted', title wiped) so the audit trail keeps pointing at
        something; one "meeting.deleted" line names who did it. Deleting a deleted meeting
        is a no-op (created=False). An open meeting is refused: stop recording first."""
        meeting = self.meeting(meeting_id)
        if meeting is None:
            raise KeyError("no meeting %s" % meeting_id)
        if meeting["status"] == "deleted":
            return meeting, False
        if meeting["ended_at"] is None:
            raise ValueError("meeting %s is still open; stop recording first" % meeting_id)
        ts = self._now()
        with self._tx() as cur:
            # A merge never outlives either of its meetings.
            for link in cur.execute("SELECT * FROM meeting_parts WHERE part_id = ? OR into_id = ?",
                                    (meeting_id, meeting_id)).fetchall():
                self._unlink(cur, link["part_id"], link["into_id"], "deleted", deleted_by, ts)
            cur.execute("UPDATE meetings SET title = NULL WHERE id = ?", (meeting_id,))
            self._set_status(cur, meeting_id, "deleted")
            self._write_audit(cur, "meeting.deleted", "ok", meeting_id,
                              dict(detail or {}, deleted_by=deleted_by),
                              "%s:deleted" % meeting_id, ts)
        return self.meeting(meeting_id), True

    # ---- merging (STORY-L01) -----------------------------------------------------------

    def call_code(self, meeting_id: str) -> Optional[str]:
        """The meeting code seen for this meeting's call, or None (never seen)."""
        codes = self.entries(meeting_id, "meeting.call_code")
        return codes[-1]["detail"]["code"] if codes else None

    def merged_into(self, meeting_id: str) -> Optional[str]:
        row = self._conn.execute("SELECT into_id FROM meeting_parts WHERE part_id = ?",
                                 (meeting_id,)).fetchone()
        return row["into_id"] if row else None

    def parts(self, meeting_id: str) -> List[Dict]:
        """The meetings merged into this one, in the order they happened."""
        return [dict(r) for r in self._conn.execute(
            "SELECT m.* FROM meeting_parts p JOIN meetings m ON m.id = p.part_id"
            " WHERE p.into_id = ? ORDER BY m.started_at", (meeting_id,))]

    def merge_meetings(self, first_id: str, second_id: str, merged_by: str) -> Tuple[Dict, bool]:
        """Merge a later meeting into an earlier one: one call that was left and rejoined.
        Only a link is written, with its "meeting.merged" audit line, in one transaction: a
        failure leaves both meetings as they were. Merging the same pair again is a no-op
        (created=False). Returns the audit entry."""
        first, second = self.meeting(first_id), self.meeting(second_id)
        for m, given in ((first, first_id), (second, second_id)):
            if m is None:
                raise KeyError("no meeting %s" % given)
            if m["status"] == "deleted":
                raise ValueError("meeting %s was deleted" % given)
            if m["ended_at"] is None:
                raise ValueError("meeting %s is still open; merge it once it has ended" % given)
        if first_id == second_id:
            raise ValueError("a meeting cannot be merged with itself")
        if self.merged_into(second_id) == first_id:
            merged = self.entries(second_id, "meeting.merged")
            return merged[-1], False
        problem = self.merge_problem(first_id, second_id)
        if problem:
            raise ValueError(problem)
        last_end = max(m["ended_at"] for m in [first] + self.parts(first_id)
                       if m["ended_at"] <= second["started_at"])     # what it was away from
        ts = self._now()
        detail = {"into_id": first_id, "part_id": second_id, "merged_by": merged_by,
                  "codes": [self.call_code(first_id) or "unknown",
                            self.call_code(second_id) or "unknown"],
                  "away_s": int((parse_ts(second["started_at"])
                                 - parse_ts(last_end)).total_seconds()),
                  "reason": ("the same meeting code came back within the rejoin window"
                             if merged_by == "automatic"
                             else "the user merged two meetings of one call")}
        n = len(self.entries(second_id, "meeting.merged"))
        with self._tx() as cur:
            cur.execute("INSERT INTO meeting_parts (part_id, into_id, merged_at) VALUES (?, ?, ?)",
                        (second_id, first_id, ts))
            self._write_audit(cur, "meeting.merged", "ok", second_id, detail,
                                      "%s:merged:%d" % (second_id, n), ts)
        return self.entries(second_id, "meeting.merged")[-1], True

    def merge_problem(self, first_id: str, second_id: str) -> Optional[str]:
        """Why `second_id` cannot be merged into `first_id` (both ended, not deleted, not the
        same), or None. Read-only: the check merge_meetings makes before it writes."""
        first, second = self.meeting(first_id), self.meeting(second_id)
        if self.merged_into(first_id) is not None:
            return ("meeting %s is already part of meeting %s; merge into that one"
                    % (first_id, self.merged_into(first_id)))
        if self.merged_into(second_id) is not None:
            return "meeting %s is already part of meeting %s" % (second_id,
                                                                 self.merged_into(second_id))
        if self.parts(second_id):
            return "meeting %s has merged parts of its own; merge it first" % second_id
        if first["platform"] != second["platform"]:
            return ("these meetings are in different apps (%s, %s): not one call"
                    % (first["platform"], second["platform"]))
        # It may fit between two parts (one that was separated goes back), but overlap none.
        if second["started_at"] < first["ended_at"] or any(
                second["started_at"] < p["ended_at"] and p["started_at"] < second["ended_at"]
                for p in self.parts(first_id)):
            return ("meeting %s starts before meeting %s ends; give the earlier meeting first"
                    % (second_id, first_id))
        return None

    def merge_candidates(self, meeting_id: str, limit: int = 20) -> List[Dict]:
        """Meetings that could be merged with this one, nearest in time first, each with the
        order it would be merged in: {"meeting": row, "first_id", "second_id"}."""
        me = self.meeting(meeting_id)
        if me is None or me["ended_at"] is None or me["status"] == "deleted":
            return []
        out = []
        for other in self.meetings():
            if other["id"] == meeting_id or other["ended_at"] is None \
                    or other["status"] == "deleted":
                continue
            first, second = ((other, me) if other["started_at"] < me["started_at"]
                             else (me, other))
            if self.merge_problem(first["id"], second["id"]) is None:
                out.append({"meeting": other, "first_id": first["id"],
                            "second_id": second["id"]})
        mine = parse_ts(me["started_at"])
        out.sort(key=lambda c: abs((parse_ts(c["meeting"]["started_at"]) - mine).total_seconds()))
        return out[:limit]

    def unmerge(self, part_id: str, unmerged_by: str) -> bool:
        """Undo a merge: the part is its own meeting again. False if it was not merged."""
        into = self.merged_into(part_id)
        if into is None:
            return False
        ts = self._now()
        with self._tx() as cur:
            self._unlink(cur, part_id, into, "the user undid the merge", unmerged_by, ts)
        return True

    def _unlink(self, cur, part_id: str, into_id: str, reason: str, by: str, ts: str) -> None:
        cur.execute("DELETE FROM meeting_parts WHERE part_id = ?", (part_id,))
        n = len(self.entries(part_id, "meeting.unmerged"))
        self._write_audit(cur, "meeting.unmerged", "ok", part_id,
                          {"into_id": into_id, "part_id": part_id, "reason": reason, "by": by},
                          "%s:unmerged:%d" % (part_id, n), ts)

    # ---- self-check ------------------------------------------------------------------

    def verify(self) -> List[str]:
        """Return every way the trail is incomplete or untrustworthy; empty means sound."""
        problems = []
        previous = None
        for e in self.entries():
            try:
                when = parse_ts(e["recorded_at"])
            except (TimestampError, ValueError):
                problems.append("entry %s has a bad timestamp %r" % (e["seq"], e["recorded_at"]))
                continue
            if when < EARLIEST_PLAUSIBLE:
                problems.append("entry %s is dated before 2020" % e["seq"])
            if previous is not None and when < previous - MAX_BACKWARD_STEP:
                problems.append("entry %s is dated %s, earlier than the entry before it"
                                % (e["seq"], e["recorded_at"]))
            previous = when
            if e["status"] not in AUDIT_STATUSES:
                problems.append("entry %s has an unknown status %r" % (e["seq"], e["status"]))
        keys = {e["event_key"] for e in self.entries()}
        events = {(e["meeting_id"], e["event"]) for e in self.entries()}
        for m in self.meetings():
            if "%s:detected" % m["id"] not in keys:
                problems.append("meeting %s has no meeting.detected entry" % m["id"])
            if m["ended_at"] is not None and "%s:ended" % m["id"] not in keys:
                problems.append("meeting %s ended with no meeting.ended entry" % m["id"])
            if m["status"] == "deleted" and "%s:deleted" % m["id"] not in keys:
                problems.append("meeting %s is deleted with no meeting.deleted entry" % m["id"])
            if (m["id"], "capture.started") in events and (m["id"], "consent.verified") not in events:
                problems.append("meeting %s started capture with no consent.verified entry" % m["id"])
            for g in self.gaps(m["id"]):
                if "%s:paused" % g["id"] not in keys:
                    problems.append("gap %s has no capture.paused entry" % g["id"])
                if g["ended_at"] is not None and "%s:closed" % g["id"] not in keys:
                    problems.append("gap %s closed with no resume or close entry" % g["id"])
                if m["ended_at"] is not None and g["ended_at"] is None:
                    problems.append("gap %s is still open after its meeting ended" % g["id"])
        return problems
