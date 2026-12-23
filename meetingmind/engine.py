"""The meeting detection engine (STORY-001), headless.

Call tick() on a short interval. Each tick asks the detector which calls are running, starts
capture for a new call once permissions and consent are in place, and ends a meeting when
the end-of-call rule holds (D4): no call audio and no "in call" state for that app's end delay
(Settings.end_delay_s: a few seconds, or 60 s for apps that switch the microphone off on mute).

Consent (C1, C2): a late joiner pauses capture for everyone, opens a capture gap and shows
the private alert. Only the user's confirmation resumes it, never a timer. With the setting
late_joiner = "notice_covers" and a meeting notice to point to, capture carries on and the
audit trail names the notice.

Every pause, whatever the cause, is a capture gap plus a pause line and a resume line (or a
close line at the call's end) in the audit trail: rule 1, enforced in store.py.
"""
from dataclasses import dataclass, field
from datetime import datetime
from typing import Dict, List, Optional, Set, Tuple

from .adapters import (CaptureError, DetectorError, CallSignal, DENIED, GRANTED, PAUSED,
                       RECORDING, STOPPED, UNSUPPORTED)
from .manual_record import is_manual, lost_at
from .notify import PAUSE_REMINDER_S, gap_reminder_text, remind_if_paused_long
from .store import format_ts, parse_ts

LATE_JOINER_OPTIONS = ("pause_and_alert", "notice_covers")
# Gaps the engine closes by itself when the call is still live: capture died, or MeetingMind
# was quit and started again during the same call. Consent gaps never are.
RECOVERABLE_GAPS = ("crash", "quit")


class ConsentPending(Exception):
    """Capture cannot resume: someone in the call has not been confirmed."""


@dataclass
class Settings:
    late_joiner: str = "pause_and_alert"
    # Discord is manual-only (`record`): people sit in voice rooms all day, muted, and the
    # microphone stays in use, so "in the room" cannot be told from "in a meeting"
    # (docs/decisions/STORY-001-mic-detection.md, Q1). Matched against platform or app name.
    excluded_apps: Tuple[str, ...] = ("discord",)
    # How long a call stays open after its last call signal (D4; STORY-046 Q5). A few seconds
    # for apps that keep the microphone running while muted: leaving the call ends the
    # recording almost at once. mute_end_silence_s for apps that switch the microphone off on
    # mute, or may (a browser hosts many call sites; WhatsApp is unmeasured): there a mute of
    # under that long must not end the meeting and lose the other side's audio.
    end_silence_s: float = 5.0
    pause_reminder_s: float = PAUSE_REMINDER_S     # a user pause reminds once after this (P1)
    mute_end_silence_s: float = 20.0
    mic_off_when_muted: Tuple[str, ...] = ("other", "whatsapp")
    # STORY-L01: a call whose meeting code was seen can be kept open, paused, this long after it
    # is left; the same code back within it is the same meeting (a "left and rejoined" gap).
    # 0 (the user's decision, 2026-12-15): a left call is closed at once instead, and
    # auto_merge_window_s below joins the same code back into it.
    rejoin_window_s: float = 0.0
    # When a coded meeting ends, it is merged into an earlier ended meeting of the same app and
    # code that ended no more than this long before it began.
    auto_merge_window_s: float = 300.0
    max_start_attempts: int = 3
    max_stop_attempts: int = 3
    consent_notice: str = "consent notice shown to the call at the start"

    def __post_init__(self):
        if self.late_joiner not in LATE_JOINER_OPTIONS:
            raise ValueError("late_joiner must be one of %s" % (LATE_JOINER_OPTIONS,))
        if self.end_silence_s <= 0 or self.mute_end_silence_s <= 0:
            raise ValueError("end_silence_s and mute_end_silence_s must be positive")

    def end_delay_s(self, platform: str) -> float:
        """Seconds a call of this platform stays open after its last call signal."""
        if platform.lower() in {p.lower() for p in self.mic_off_when_muted}:
            return self.mute_end_silence_s
        return self.end_silence_s


@dataclass
class _CallState:
    last_active: datetime
    start_attempts: int = 0
    consent_record_id: Optional[str] = None
    blocked: bool = False             # an OS permission is missing; never worked around
    gave_up: bool = False             # capture failed max_start_attempts times
    declined: bool = False            # the user stopped capture after a late joiner
    recover_attempts: int = 0         # restarts tried since capture was lost mid-call
    sources: List[str] = field(default_factory=list)
    pending_consent: Set[str] = field(default_factory=set)
    code: Optional[str] = None        # the call's meeting code, once seen (STORY-L01)
    rejoin_attempts: int = 0          # resumes tried after a rejoin that did not take


class Engine:
    def __init__(self, store, detector, capture, alerts, settings: Settings = None):
        self.store = store
        self.detector = detector
        self.capture = capture
        self.alerts = alerts
        self.settings = settings or Settings()
        self._calls: Dict[str, _CallState] = {}
        self._dismissed: Set[Tuple[str, str]] = set()
        self._detector_down = False
        self._code_status: Optional[str] = None

    # ---- the loop --------------------------------------------------------------------

    def tick(self) -> None:
        now = self.store.clock.now()
        try:
            signals = self.detector.poll()
        except DetectorError as e:
            # Without a reading we cannot tell whether calls ended: change nothing, say so once.
            if not self._detector_down:
                self._detector_down = True
                self.store.audit("detection.failed", "error", detail={"error": str(e)})
                self.alerts.show(None, "detection_failed",
                                 "MeetingMind cannot see your call apps right now: %s" % e)
            self._stop_orphans()
            return
        if self._detector_down:
            self._detector_down = False
            self.store.audit("detection.recovered")
        self._note_code_status()

        live: Set[str] = set()
        coded: List[Tuple[str, str, str]] = []     # (platform, meeting id, code) live now
        seen_calls = set()
        for s in signals:
            if self._excluded(s):
                continue
            seen_calls.add((s.platform, s.call_id))
            if (s.platform, s.call_id) in self._dismissed:
                continue
            active = s.in_call or bool(s.call_audio)
            meeting = self.store.open_meeting(s.platform, s.call_id)
            if meeting is None and s.in_call:
                meeting, _ = self.store.detect_meeting(s.platform, s.call_id)
                self.alerts.show(meeting["id"], "detected",
                                 "MeetingMind detected a %s call. Not a meeting? Tell it so."
                                 % s.platform)
            if meeting is None:
                continue
            state = self._state(meeting["id"], now)
            if s.code and state.code != s.code:
                state.code = s.code
                self.store.audit("meeting.call_code", "ok", meeting["id"], {"code": s.code},
                                 event_key="%s:call_code:%s" % (meeting["id"], s.code))
            if active:
                state.last_active = now
                live.add(meeting["id"])
                if s.code:
                    coded.append((s.platform, meeting["id"], s.code))
                if self._rejoin(meeting["id"], state, now):
                    meeting = self.store.meeting(meeting["id"])
            if meeting["status"] == "detected":
                self._try_start(meeting, state)
            elif meeting["id"] in live:
                self._check_capture(meeting["id"], state)

        # A dismissed call is forgotten once it is gone, so the next call is detected again.
        self._dismissed &= seen_calls
        for platform, mid, code in coded:
            self._end_other_calls(platform, mid, code, now)

        window = self.settings.rejoin_window_s
        for meeting in self.store.open_meetings():
            if meeting["id"] in live or is_manual(meeting):
                continue                    # a manual recording ends when its process says so
            state = self._state(meeting["id"], now)
            left = self._left_gap(meeting["id"])
            if left is not None:
                if (now - parse_ts(left["started_at"])).total_seconds() >= window:
                    self._end(meeting["id"], "left the call (meeting code %s) and did not rejoin"
                              " within %ds" % (state.code, window), at=left["started_at"])
                continue
            delay = self.settings.end_delay_s(meeting["platform"])
            if (now - state.last_active).total_seconds() < delay:
                continue
            if meeting["status"] == "capturing" and self.capture.state(meeting["id"]) == STOPPED:
                # STORY-010: recording died and the call is over (MeetingMind was down when it
                # ended). No wait for a rejoin; _end records the part that is missing.
                self._end(meeting["id"], "recording had stopped and the call is over")
                continue
            if state.code and window > 0:
                # The code says which call this was: wait for a rejoin before ending it.
                gap = self.pause(meeting["id"], "left",
                                 "left the call; kept open %ds for a rejoin" % window,
                                 at=self._left_at(meeting, state))
                self.store.audit("meeting.left", "ok", meeting["id"],
                                 {"code": state.code, "gap_id": gap["id"],
                                  "rejoin_window_s": int(window)},
                                 event_key="%s:left" % gap["id"])
            else:
                self._end(meeting["id"], "no call audio and no in-call state for %ds" % delay)
        for meeting in self.store.open_meetings():
            if is_manual(meeting):
                continue                    # the record command reminds for its own pauses
            for gap in self.store.gaps(meeting["id"], open_only=True):
                remind_if_paused_long(self.store, self.alerts, gap, self.settings.pause_reminder_s)
        self._stop_orphans()

    # ---- starting capture ------------------------------------------------------------

    def _try_start(self, meeting: Dict, state: _CallState) -> None:
        mid = meeting["id"]
        if state.blocked or state.gave_up or state.declined:
            return
        perms = self.capture.permissions()
        mic, system = perms.get("microphone", DENIED), perms.get("system_audio", DENIED)
        if mic != GRANTED or system == DENIED:
            state.blocked = True
            missing = [n for n, v in (("microphone", mic), ("system audio", system))
                       if v not in (GRANTED, UNSUPPORTED)]
            self.store.record_consent(mid, DENIED, "not asked: OS permission missing",
                                      {"missing": missing})
            self.alerts.show(mid, "permission",
                             "MeetingMind is not recording: allow %s access in System Settings."
                             % " and ".join(missing))
            return
        sources = ["microphone"] + (["system_audio"] if system == GRANTED else [])
        state.sources = sources
        if state.consent_record_id is None:
            state.consent_record_id = self.store.record_consent(
                mid, GRANTED, self.settings.consent_notice, {"sources": sources})["id"]

        state.start_attempts += 1
        error = None
        try:
            self.capture.start(mid, sources)
        except CaptureError as e:
            error = str(e)
        if error is None and self.capture.state(mid) != RECORDING:
            error = "capture reported started but is not recording"
        if error is not None:
            self.store.audit("capture.start_failed", "error", mid,
                             {"error": error, "attempt": state.start_attempts,
                              "max_attempts": self.settings.max_start_attempts})
            if state.start_attempts >= self.settings.max_start_attempts:
                state.gave_up = True
                self.alerts.show(mid, "capture_failed",
                                 "MeetingMind detected your call but could not start recording.")
            return
        self.store.capture_started(mid, state.consent_record_id, sources)

    # ---- consent: late joiners (C1, C2) ----------------------------------------------

    def participant_joined(self, meeting_id: str, name: str,
                           notice: Optional[str] = None) -> Optional[Dict]:
        """Someone joined after the consent notice. Returns the capture gap it opened, or None
        when the meeting notice covers them (setting on and a notice to point to)."""
        meeting = self._open(meeting_id)
        if self.settings.late_joiner == "notice_covers" and notice:
            self.store.record_consent(meeting_id, GRANTED, "%s: covered by the meeting notice" % name,
                                      {"participant": name, "notice_relied_on": notice})
            return None
        state = self._state(meeting_id)
        open_consent = [g for g in self.store.gaps(meeting_id, open_only=True)
                        if g["cause"] == "consent"]
        gap = open_consent[0] if open_consent else self.pause(meeting_id, "consent", name)
        # Written to the trail, not only kept in memory, so a restart still waits for them.
        self.store.audit("consent.pending", "ok", meeting_id,
                         {"participant": name, "gap_id": gap["id"]},
                         event_key="%s:pending:%s" % (gap["id"], name))
        state.pending_consent.add(name)
        self.alerts.show(meeting_id, "late_joiner",
                         "%s joined after the consent notice. Confirm they agreed, "
                         "or capture stays paused." % name)
        return gap

    def confirm_participant(self, meeting_id: str, name: str) -> Optional[Dict]:
        """The user confirms a late joiner agreed. Resumes once nobody is pending."""
        self._open(meeting_id)
        state = self._state(meeting_id)
        if state.declined:
            raise ConsentPending("capture was stopped for this call and does not restart")
        if name not in state.pending_consent:
            raise KeyError("%s is not waiting for consent" % name)
        self.store.record_consent(meeting_id, GRANTED, "%s: confirmed by the user" % name,
                                  {"participant": name})
        state.pending_consent.discard(name)
        if state.pending_consent:
            return None
        gaps = [g for g in self.store.gaps(meeting_id, open_only=True) if g["cause"] == "consent"]
        return self.resume(gaps[0]["id"], "late joiner confirmed") if gaps else None

    def decline_participant(self, meeting_id: str) -> None:
        """The user stops capture rather than confirm. The transcript ends at the join; the
        gap stays open until the call ends (P3)."""
        self._open(meeting_id)
        self._state(meeting_id).declined = True
        self._halt(meeting_id, stop=True)
        self.store.audit("capture.stopped", "ok", meeting_id,
                         {"reason": "late joiner not confirmed"},
                         event_key="%s:capture_stopped" % meeting_id)

    # ---- pause and resume (rule 1) ---------------------------------------------------

    def pause(self, meeting_id: str, cause: str, caused_by: str,
              at: Optional[str] = None) -> Dict:
        self._open(meeting_id)
        self._halt(meeting_id, stop=False)
        return self.store.open_gap(meeting_id, cause, caused_by, at=at)

    def resume(self, gap_id: str, reason: str) -> Dict:
        gap = self.store.gap(gap_id)
        if gap is None or gap["ended_at"] is not None:
            raise KeyError("no open gap %s" % gap_id)
        mid = gap["meeting_id"]
        state = self._state(mid)
        if state.declined:
            raise ConsentPending("capture was stopped for this call and does not restart")
        if gap["cause"] == "consent" and state.pending_consent:
            raise ConsentPending("waiting for consent from %s"
                                 % ", ".join(sorted(state.pending_consent)))
        others = [g for g in self.store.gaps(mid, open_only=True) if g["id"] != gap_id]
        if others:
            # Another pause is still in force: this cause is cleared, capture stays paused.
            gap, _ = self.store.close_gap(gap_id, resumed=False, reason="%s; still paused: %s"
                                          % (reason, others[0]["cause"]))
            return gap
        if state.consent_record_id is None:
            # Capture never started (the pause came first): hand back to the normal start.
            gap, _ = self.store.close_gap(gap_id, resumed=False, reason=reason)
            self.store.set_status(mid, "detected", "capture.awaiting_start")
            self._try_start(self.store.meeting(mid), state)
            return gap
        error = None
        try:
            current = self.capture.state(mid)
            if current == PAUSED:
                self.capture.resume(mid)
            elif current == STOPPED:
                self.capture.start(mid, state.sources)
        except CaptureError as e:
            error = str(e)
        if error is None and self.capture.state(mid) != RECORDING:
            error = "capture did not resume"
        if error is not None:
            self.store.audit("capture.resume_failed", "error", mid,
                             {"gap_id": gap_id, "error": error})
            raise CaptureError(error)
        gap, _ = self.store.close_gap(gap_id, resumed=True, reason=reason)
        return gap

    # ---- the user says it is not a meeting (D3) --------------------------------------

    def not_a_meeting(self, meeting_id: str) -> None:
        meeting = self._open(meeting_id)
        self._halt(meeting_id, stop=True)
        self.capture.discard(meeting_id)
        self._dismissed.add((meeting["platform"], meeting["call_id"]))
        self.store.audit("meeting.dismissed", "ok", meeting_id,
                         {"reason": "not a meeting", "audio": "discarded"},
                         event_key="%s:dismissed" % meeting_id)
        self.store.end_meeting(meeting_id, "not a meeting", final_status="done")
        self._calls.pop(meeting_id, None)

    # ---- the user stops recording from the menu bar (STORY-046, Q3) ------------------

    def stop_by_user(self) -> List[str]:
        """End every call this watcher is handling, now, keeping what was recorded. Each call
        is then ignored until it is over (like "not a meeting"), so it is not detected again
        while the user is still in it. Manual recordings are not ours: their process stops
        them. Returns the meetings ended; none is fine (nothing was being recorded here)."""
        ended = []
        for meeting in self.store.open_meetings():
            if is_manual(meeting):
                continue
            self._dismissed.add((meeting["platform"], meeting["call_id"]))
            self._end(meeting["id"], "stopped by user", stop_reason="stopped by the user")
            ended.append(meeting["id"])
        return ended

    # ---- the end of a call (D4, P3) --------------------------------------------------

    # ---- the user pauses and resumes from the menu bar (STORY-046, Q7) -----------------

    def pause_by_user(self) -> List[str]:
        """Pause every call this watcher is recording: a "user" gap each, which only the user
        ends (the watcher never resumes it). Manual recordings are not ours. Returns the
        meetings paused now; one already paused by the user is left as it is."""
        paused = []
        for meeting in self.store.open_meetings():
            if is_manual(meeting) or meeting["status"] not in ("capturing", "paused"):
                continue
            if any(g["cause"] == "user" for g in self.store.gaps(meeting["id"], open_only=True)):
                continue
            self.pause(meeting["id"], "user", "paused by the user from the menu")
            paused.append(meeting["id"])
        return paused

    def resume_by_user(self) -> Tuple[List[str], List[Dict]]:
        """End each user pause: capture goes on in the same meeting. A resume that fails
        leaves the call paused, says so, and is returned in the second list."""
        resumed, failed = [], []
        for meeting in self.store.open_meetings():
            if is_manual(meeting):
                continue
            for gap in self.store.gaps(meeting["id"], open_only=True):
                if gap["cause"] != "user":
                    continue
                try:
                    self.resume(gap["id"], "resumed by the user from the menu")
                    resumed.append(meeting["id"])
                except (CaptureError, ConsentPending) as e:
                    failed.append({"meeting_id": meeting["id"], "error": str(e)})
                    self.alerts.show(meeting["id"], "resume_failed",
                                     "MeetingMind could not resume recording (%s). The call "
                                     "stays paused; try Resume recording again." % e)
        return resumed, failed

    # ---- which call is it (STORY-L01) ------------------------------------------------

    def _note_code_status(self) -> None:
        """Meeting codes cannot be read (no permission to read window titles, or the helper
        fails): calls are told apart by the time rule alone. Said in the audit trail once
        each time it changes, never per poll."""
        status = getattr(self.detector, "code_status", None)
        if status is None or status == self._code_status:
            return
        if status == "readable":
            if self._code_status is not None:
                self.store.audit("call_codes.recovered")
        else:
            self.store.audit("call_codes.unavailable", "error",
                             detail={"status": status,
                                     "fallback": "calls are told apart by time alone"})
        self._code_status = status

    def _left_gap(self, meeting_id: str) -> Optional[Dict]:
        return next((g for g in self.store.gaps(meeting_id, open_only=True)
                     if g["cause"] == "left"), None)

    def _rejoin(self, meeting_id: str, state: _CallState, now: datetime) -> bool:
        """The call is live again while its "left" gap is open: the same call was rejoined in
        time. Capture resumes in the same meeting. Returns True when the meeting changed."""
        gap = self._left_gap(meeting_id)
        if gap is None or state.rejoin_attempts >= self.settings.max_start_attempts:
            return False
        away_s = int((now - parse_ts(gap["started_at"])).total_seconds())
        try:
            self.resume(gap["id"], "left and rejoined")
        except ConsentPending as e:
            # Capture must not restart (the user declined, or consent is pending): the gap
            # ends as a rejoin, the meeting stays as it was.
            self.store.close_gap(gap["id"], resumed=False,
                                 reason="left and rejoined; still paused: %s" % e)
        except CaptureError as e:
            # resume() wrote capture.resume_failed; the gap stays open and is tried again.
            state.rejoin_attempts += 1
            if state.rejoin_attempts >= self.settings.max_start_attempts:
                self.alerts.show(meeting_id, "capture_failed",
                                 "MeetingMind could not restart recording this call after "
                                 "you rejoined it (%s)." % e)
            return False
        state.rejoin_attempts = 0
        self.store.audit("meeting.rejoined", "ok", meeting_id,
                         {"code": state.code or "unknown", "gap_id": gap["id"], "away_s": away_s},
                         event_key="%s:rejoined" % gap["id"])
        return True

    def _left_at(self, meeting: Dict, state: _CallState) -> str:
        """When the call was left: the last moment its microphone was seen on, never before the
        meeting began."""
        return max(format_ts(state.last_active), meeting["started_at"])

    def _end_other_calls(self, platform: str, meeting_id: str, code: str, now: datetime) -> None:
        """A call with this code is live: an open meeting of the same app with another code
        is a different call, and it is over now, even seconds after it was left."""
        for other in self.store.open_meetings():
            if other["id"] == meeting_id or other["platform"] != platform or is_manual(other):
                continue
            state = self._state(other["id"], now)
            if not state.code or state.code == code:
                continue
            left = self._left_gap(other["id"])
            self.store.audit("meeting.split", "ok", other["id"],
                             {"code": state.code, "new_code": code, "new_meeting_id": meeting_id,
                              "reason": "a call with a different meeting code started"},
                             event_key="%s:split" % other["id"])
            self._end(other["id"], "a different call started (meeting code %s)" % code,
                      at=left["started_at"] if left else self._left_at(other, state))

    def _end(self, meeting_id: str, reason: str, stop_reason: str = "call ended",
             at: Optional[str] = None) -> None:
        was_capturing = self.capture.state(meeting_id) != STOPPED
        if not was_capturing and self.store.meeting(meeting_id)["status"] == "capturing":
            # STORY-010: the trail says recording, nothing is: say from when.
            self.store.open_gap(meeting_id, "crash", "audio capture stopped unexpectedly",
                                at=lost_at(self.store, self.capture, meeting_id))
        stopped = self._halt(meeting_id, stop=True)
        if was_capturing and stopped:
            self.store.audit("capture.stopped", "ok", meeting_id, {"reason": stop_reason},
                             event_key="%s:capture_stopped" % meeting_id)
        self.store.end_meeting(meeting_id, reason, at=at)
        self._calls.pop(meeting_id, None)
        # C3: after the call, one reminder lists every part that was not recorded. The wait
        # for a rejoin that never came is not a part of the call.
        gaps = [g for g in self.store.gaps(meeting_id)
                if not (g["cause"] == "left" and g["started_at"] == g["ended_at"])]
        if gaps:
            self.alerts.show(meeting_id, "gap_reminder", gap_reminder_text(gaps))
        self._auto_merge(meeting_id)

    def _auto_merge(self, meeting_id: str) -> None:
        """The same meeting code came back soon after it was left: this meeting is one call
        with the earlier one. Merge it into the earliest, as the user's own merge would, and
        write a refusal to the trail instead of dropping it."""
        meeting = self.store.meeting(meeting_id)
        code = self.store.call_code(meeting_id)
        if meeting is None or not code or is_manual(meeting) or meeting["ended_at"] is None:
            return
        began = parse_ts(meeting["started_at"])
        best, best_gap = None, None
        for other in self.store.meetings():
            if (other["id"] == meeting_id or other["platform"] != meeting["platform"]
                    or other["ended_at"] is None or other["status"] == "deleted"
                    or self.store.merged_into(other["id"]) is not None
                    or self.store.call_code(other["id"]) != code
                    or self.store.entries(other["id"], "meeting.dismissed")):
                continue                   # the user said that one was not a meeting
            last_end = max(m["ended_at"] for m in [other] + self.store.parts(other["id"]))
            gap = (began - parse_ts(last_end)).total_seconds()
            if 0 <= gap <= self.settings.auto_merge_window_s and (
                    best_gap is None or gap < best_gap):
                best, best_gap = other, gap
        if best is None:
            return
        try:
            self.store.merge_meetings(best["id"], meeting_id, "automatic")
        except (ValueError, KeyError) as e:
            self.store.audit("meeting.auto_merge_skipped", "error", meeting_id,
                             {"into_id": best["id"], "code": code, "error": str(e)},
                             event_key="%s:auto_merge_skipped" % meeting_id)

    def _stop_orphans(self) -> None:
        """Audio must never keep recording for a meeting that is over, or that is paused."""
        for mid in self.capture.active():
            meeting = self.store.meeting(mid)
            over = meeting is None or meeting["ended_at"] is not None
            paused = meeting is not None and meeting["status"] == "paused"
            if over or (paused and self.capture.state(mid) == RECORDING):
                self._halt(mid, stop=over or self._state(mid).declined)

    def _halt(self, meeting_id: str, stop: bool) -> bool:
        """Pause or stop capture and check that it took. Retries up to max_stop_attempts, then
        records the failure and tells the user. Returns True when audio is no longer recording."""
        wanted = (STOPPED,) if stop else (PAUSED, STOPPED)
        if self.capture.state(meeting_id) in wanted:
            return True
        for _ in range(self.settings.max_stop_attempts):
            try:
                if stop:
                    self.capture.stop(meeting_id)
                else:
                    self.capture.pause(meeting_id)
            except CaptureError as e:
                self.store.audit("capture.halt_error", "error", meeting_id, {"error": str(e)})
            if self.capture.state(meeting_id) in wanted:
                return True
            if not stop:
                stop, wanted = True, (STOPPED,)   # a pause that will not take becomes a stop
        self.store.audit("capture.stop_failed", "error", meeting_id,
                         {"attempts": self.settings.max_stop_attempts},
                         event_key="%s:stop_failed" % meeting_id)
        self.alerts.show(meeting_id, "capture_stuck",
                         "MeetingMind could not stop recording. Quit MeetingMind to stop it.")
        return False

    # ---- helpers ---------------------------------------------------------------------

    def _excluded(self, s: CallSignal) -> bool:
        excluded = {x.lower() for x in self.settings.excluded_apps}
        return s.app.lower() in excluded or s.platform.lower() in excluded

    def _state(self, meeting_id: str, now: datetime = None) -> _CallState:
        if meeting_id not in self._calls:
            self._calls[meeting_id] = self._rebuild(meeting_id, now or self.store.clock.now())
        return self._calls[meeting_id]

    def _rebuild(self, meeting_id: str, now: datetime) -> _CallState:
        """Per-call state, rebuilt from the audit trail so a restart forgets nothing that
        matters: who still has to agree, whether the user stopped capture, the consent and
        sources capture started with, and how many start attempts already failed."""
        state = _CallState(last_active=now)
        for e in self.store.entries(meeting_id):
            d = e["detail"]
            if e["event"] == "consent.verified" and "sources" in d:
                state.consent_record_id, state.sources = d["consent_record_id"], d["sources"]
            elif e["event"] == "consent.verified" and "participant" in d:
                state.pending_consent.discard(d["participant"])
            elif e["event"] == "meeting.call_code":
                state.code = d["code"]
            elif e["event"] == "consent.pending":
                state.pending_consent.add(d["participant"])
            elif e["event"] == "consent.refused":
                state.blocked = True
            elif e["event"] == "capture.start_failed":
                state.start_attempts += 1
            elif e["event"] == "capture.stopped" and d.get("reason") == "late joiner not confirmed":
                state.declined = True
        state.gave_up = state.start_attempts >= self.settings.max_start_attempts
        return state

    def _check_capture(self, meeting_id: str, state: _CallState) -> None:
        """A live call the trail says is capturing must really be recording. If capture died
        (a crash, a restart, a device gone), open a gap, tell the user and restart it, up to
        max_start_attempts. Never past a consent pause: only crash and quit gaps
        (RECOVERABLE_GAPS) are retried here, and resuming after a quit shows an alert."""
        if self.store.meeting(meeting_id)["status"] == "capturing" \
                and self.capture.state(meeting_id) != RECORDING:
            self.store.open_gap(meeting_id, "crash", "audio capture stopped unexpectedly",
                                at=lost_at(self.store, self.capture, meeting_id))
            self.alerts.show(meeting_id, "capture_lost",
                             "MeetingMind stopped recording this call unexpectedly. Restarting.")
            state.recover_attempts = 0
        if self.store.meeting(meeting_id)["status"] != "paused":
            return
        open_gaps = self.store.gaps(meeting_id, open_only=True)
        if not open_gaps or any(g["cause"] not in RECOVERABLE_GAPS for g in open_gaps) \
                or state.recover_attempts >= self.settings.max_start_attempts:
            return
        state.recover_attempts += 1
        try:
            self.resume(open_gaps[0]["id"], "capture restarted")
            if any(g["cause"] == "quit" for g in open_gaps):
                # Never silent: the user may have quit MeetingMind to stop recording.
                self.alerts.show(meeting_id, "capture_resumed",
                                 "MeetingMind was started again during this call and is "
                                 "recording it again.")
        except CaptureError:
            # resume() has written capture.resume_failed; the gap stays open and visible.
            if state.recover_attempts >= self.settings.max_start_attempts:
                self.alerts.show(meeting_id, "capture_failed",
                                 "MeetingMind could not restart recording this call.")

    def shutdown(self) -> List[str]:
        """MeetingMind is quitting: every meeting still capturing gets a "quit" gap starting
        now, so the trail shows when capture really stopped. Returns those meeting ids."""
        quit_ids, errors = [], []
        for meeting in self.store.open_meetings():
            if meeting["status"] != "capturing":
                continue
            try:
                self.pause(meeting["id"], "quit", "MeetingMind was quit")
                quit_ids.append(meeting["id"])
            except Exception as e:     # one meeting failing must not skip the others
                errors.append("%s: %s" % (meeting["id"], e))
        if errors:
            raise RuntimeError("could not record the quit for %s" % "; ".join(errors))
        return quit_ids

    def _open(self, meeting_id: str) -> Dict:
        meeting = self.store.meeting(meeting_id)
        if meeting is None or meeting["ended_at"] is not None:
            raise KeyError("no open meeting %s" % meeting_id)
        return meeting
