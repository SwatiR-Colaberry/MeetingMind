"""Manual recording: the user starts it, says everyone agreed, and stops it with Ctrl+C.

    python3 -m meetingmind record [--label X] [--platform discord] [--mic-only]

No call detection: the user is the trigger. Everything else is the same as a detected call:
a meeting row, a consent record naming the user's confirmation, encrypted audio, and every
interruption as a gap with its audit lines. If the capture helper dies mid-call it is
restarted (capped); each restart closes the gap it opened.
"""
import fcntl
import os
import sys
import threading
import time
from contextlib import contextmanager
from queue import SimpleQueue
from datetime import datetime, timezone
from typing import Callable, Dict, List, Optional, Sequence

from .adapters import CaptureError, PAUSED, RECORDING, STOPPED
from .indicator import RECORDING_STATE, activity
from .notify import PAUSE_REMINDER_S, remind_if_paused_long
from .store import format_ts

BOTH = ["microphone", "system_audio"]
MIC_ONLY = ["microphone"]
REMINDER = ("Reminder: tell everyone on the call that it is being recorded"
            " before you carry on.")
CONSENT_NOTICE = "user confirmed everyone on the call agreed to be recorded"
MIC_ONLY_NOTE = ("Microphone only: your own voice. Use earphones so other people's voices"
                 " do not reach the mic.")
MIC_ONLY_NOTICE = "only the user's own microphone is recorded; no other participant's audio"


MANUAL_CALL_PREFIX = "manual-"


def manual_call_id(now: Optional[datetime] = None) -> str:
    now = now or datetime.now(timezone.utc)
    return MANUAL_CALL_PREFIX + now.strftime("%Y%m%dT%H%M%SZ")


def lost_at(store, capture, meeting_id: str) -> Optional[str]:
    """STORY-010: when a capture that died really stopped (its last audio on disk), kept inside
    the meeting and not later than now. None (= now) when the capture cannot say."""
    last = getattr(capture, "last_audio_at", lambda _id: None)(meeting_id)
    if last is None:
        return None
    # Never before the meeting, nor inside an earlier gap (a pause, then no audio written).
    floor = max([store.meeting(meeting_id)["started_at"]]
                + [g["ended_at"] for g in store.gaps(meeting_id) if g["ended_at"]])
    return max(floor, min(last, format_ts(store.clock.now())))


def _lock_path(data_dir: str, meeting_id: str) -> str:
    return os.path.join(data_dir, "record-locks", "%s.lock" % meeting_id)


@contextmanager
def alive(data_dir: Optional[str], meeting_id: str):
    """STORY-010: held by the record process while it owns the meeting. The system drops it
    when the process dies, which is how close_abandoned() knows."""
    if not data_dir:
        yield
        return
    path = _lock_path(data_dir, meeting_id)
    os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
    with open(path, "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield


def close_abandoned(store, capture, data_dir: str, log=None) -> List[str]:
    """STORY-010: end each manual recording whose process died (crash, power loss), where its
    audio stops, so it gets its transcript. A meeting with no lock file is left alone."""
    closed = []
    for meeting in store.open_meetings():
        mid = meeting["id"]
        path = _lock_path(data_dir, mid)
        if not is_manual(meeting) or not os.path.exists(path):
            continue
        with open(path, "a") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError:
                continue                    # still recording
            if store.meeting(mid)["ended_at"] is not None:
                continue
            at = lost_at(store, capture, mid)
            if store.meeting(mid)["status"] == "capturing":
                store.open_gap(mid, "crash", "the recording process stopped", at=at)
            store.audit("recovery.resumed", "ok", mid, {"step": "manual_recording"},
                        event_key="recovery.resumed:%s:manual" % mid)
            store.end_meeting(mid, "the recording process stopped", at=at)
            print("[MeetingMind] %s: the recording had stopped unexpectedly; ended where its "
                  "audio stops" % mid, file=log or sys.stderr)
            closed.append(mid)
    return closed


def is_manual(meeting: Dict) -> bool:
    """A meeting the record command owns (it runs in its own process). The watcher must leave
    it alone: it has no call signal for it, so it would otherwise end it after end_silence_s
    while the audio is still being recorded."""
    return str(meeting.get("call_id") or "").startswith(MANUAL_CALL_PREFIX)


class _Lease:
    """The indicator's "recording" job file, held while audio is kept and given back while the
    user has paused, so the icon shows the pause (STORY-004, REQ-019)."""

    def __init__(self, data_dir: Optional[str], log):
        self.data_dir, self.log, self._cm = data_dir, log, None

    def take(self) -> None:
        """Raises OSError when the indicator cannot be told: then nothing is recorded."""
        if self.data_dir and self._cm is None:
            cm = activity(self.data_dir, RECORDING_STATE, log=self.log)
            cm.__enter__()
            self._cm = cm

    def give_back(self) -> None:
        cm, self._cm = self._cm, None
        if cm is not None:
            cm.__exit__(None, None, None)


class _PrintAlerts:
    def __init__(self, log):
        self.log = log

    def show(self, meeting_id, kind, message) -> None:
        print("[MeetingMind %s] %s" % (kind, message), file=self.log)


def record(store, capture, stop: threading.Event, sources: Sequence[str] = BOTH,
           platform: str = "discord", label: Optional[str] = None,
           call_id: Optional[str] = None, poll_s: float = 1.0, max_restarts: int = 3,
           status_every_s: float = 300.0, log=sys.stderr,
           monotonic: Callable[[], float] = None, data_dir: Optional[str] = None,
           requests: Optional[SimpleQueue] = None, alerts=None,
           pause_reminder_s: float = PAUSE_REMINDER_S) -> Dict:
    """Record until stop is set. Returns the ended meeting. Raises CaptureError when capture
    cannot start at all (the meeting is then ended, never left open).

    With data_dir, a "recording" job file exists while audio is being kept (from just before
    capture starts until after it stops, minus any pause), so the menu-bar indicator shows this
    recording (STORY-004, REQ-019).

    requests: "pause" and "resume" put there (by SIGUSR1 / SIGUSR2 from the menu-bar app,
    STORY-046 Q7). A pause is a "user" gap; only a resume ends it, never a restart. A pause
    that does not take stops the recording; a resume that fails stays paused and says so."""
    monotonic = monotonic or time.monotonic
    alerts = alerts or _PrintAlerts(log)
    sources = list(sources)
    lease = _Lease(data_dir, log)
    # The job file first: if the indicator cannot be told, nothing is created and nothing is
    # recorded (REQ-019), and the OSError says why.
    lease.take()
    owned = None
    try:
        meeting, _ = store.detect_meeting(platform, call_id or manual_call_id(), title=label)
        mid = meeting["id"]
        owned = alive(data_dir, mid)
        owned.__enter__()
        others = "system_audio" in sources           # other people's voices are recorded
        consent = store.record_consent(
            mid, "granted", "confirmed_by_user" if others else "own_voice_only",
            {"notice": CONSENT_NOTICE if others else MIC_ONLY_NOTICE, "mode": "manual"})
        try:
            capture.start(mid, sources)
        except CaptureError as e:
            store.audit("capture.failed", "error", mid, {"error": str(e), "sources": sources})
            store.end_meeting(mid, "capture could not start: %s" % e, final_status="done")
            raise
        started = last_status = monotonic()
        open_gap_id, failures, paused_gap = None, 0, None
        try:
            store.capture_started(mid, consent["id"], sources)
            print("[MeetingMind] RECORDING %s (%s). Ctrl+C to stop." % (mid, ", ".join(sources)),
                  file=log)
            print("[MeetingMind] %s" % (REMINDER if others else MIC_ONLY_NOTE), file=log)
            while not stop.wait(poll_s):
                while requests is not None and not requests.empty() and not stop.is_set():
                    action = requests.get_nowait()
                    if action == "pause" and paused_gap is None:
                        paused_gap = _pause(store, capture, mid, stop, lease, log)
                    elif action == "resume" and paused_gap is not None:
                        if _resume(store, capture, mid, sources, paused_gap, open_gap_id,
                                   lease, alerts, log):
                            paused_gap, open_gap_id, failures = None, None, 0
                    else:
                        print("[MeetingMind] %s chosen: already %s" % (
                            action, "paused" if paused_gap else "recording"), file=log)
                if paused_gap is not None:
                    if remind_if_paused_long(store, alerts, store.gap(paused_gap),
                                             pause_reminder_s):
                        print("[MeetingMind] still paused: reminded the user", file=log)
                    continue                          # paused: nothing is restarted
                if open_gap_id is None and capture.state(mid) == STOPPED:
                    why = capture.last_error(mid) or "the capture helper exited"
                    print("[MeetingMind] capture stopped unexpectedly: %s; restarting" % why,
                          file=log)
                    open_gap_id = store.open_gap(mid, "crash",
                                                 "audio capture stopped: %s" % why,
                                                 at=lost_at(store, capture, mid))["id"]
                if open_gap_id is not None:
                    if failures >= max_restarts:
                        continue                      # gave up; waits for Ctrl+C, gap stays open
                    try:
                        capture.start(mid, sources)
                    except CaptureError as e:
                        failures += 1
                        store.audit("capture.restart_failed", "error", mid,
                                    {"error": str(e), "attempt": failures})
                        print("[MeetingMind] restart %d/%d failed: %s" % (failures, max_restarts, e),
                              file=log)
                        if failures >= max_restarts:
                            print("[MeetingMind] NOT RECORDING. Gave up restarting; press Ctrl+C"
                                  " and run the command again.", file=log)
                        continue
                    store.close_gap(open_gap_id, resumed=True, reason="capture restarted")
                    print("[MeetingMind] recording again (a gap is noted in the audit trail)",
                          file=log)
                    open_gap_id, failures = None, 0
                now = monotonic()
                if now - last_status >= status_every_s:
                    last_status = now
                    print("[MeetingMind] still recording: %d min" % ((now - started) // 60), file=log)
        finally:
            try:
                capture.stop(mid)
            finally:
                ended, _ = store.end_meeting(mid, "stopped by user")
    finally:
        lease.give_back()
        if owned is not None:
            owned.__exit__(None, None, None)
    print("[MeetingMind] stopped. Meeting %s, %s s." % (mid, ended["duration_s"]), file=log)
    return ended


def _pause(store, capture, mid: str, stop: threading.Event, lease: _Lease, log) -> Optional[str]:
    """Pause capture and open the user gap. Returns the gap id; None when the pause did not
    take, and then the recording stops (it never says "paused" while audio is still kept)."""
    error = None
    try:
        capture.pause(mid)
    except CaptureError as e:
        error = str(e)
    if error is None and capture.state(mid) not in (PAUSED, STOPPED):
        error = "capture is still %s" % capture.state(mid)
    if error is not None:
        store.audit("capture.halt_error", "error", mid, {"error": error, "action": "pause"})
        print("[MeetingMind] could not pause (%s); stopping the recording instead" % error,
              file=log)
        stop.set()
        return None
    gap_id = store.open_gap(mid, "user", "paused by the user from the menu")["id"]
    lease.give_back()
    print("[MeetingMind] PAUSED: nothing is recorded until Resume recording.", file=log)
    return gap_id


def _resume(store, capture, mid: str, sources: List[str], paused_gap: str,
            crash_gap: Optional[str], lease: _Lease, alerts, log) -> bool:
    """Capture goes on in the same meeting and the user gap closes. False: still paused, the
    user is told why, and the gap stays open."""
    try:
        lease.take()
        if capture.state(mid) == STOPPED:
            capture.start(mid, sources)          # the helper went while paused
        else:
            capture.resume(mid)
        if capture.state(mid) != RECORDING:
            raise CaptureError("capture did not resume")
    except (CaptureError, OSError) as e:
        lease.give_back()
        store.audit("capture.resume_failed", "error", mid,
                    {"gap_id": paused_gap, "error": "%s: %s" % (type(e).__name__, e)})
        print("[MeetingMind] could not resume (%s); still paused" % e, file=log)
        alerts.show(mid, "resume_failed", "MeetingMind could not resume recording (%s). It is "
                    "still paused; try Resume recording again." % e)
        return False
    if crash_gap is not None:                    # the restart it was waiting for just happened
        store.close_gap(crash_gap, resumed=False, reason="capture restarted on resume")
    store.close_gap(paused_gap, resumed=True, reason="resumed by the user from the menu")
    print("[MeetingMind] RECORDING again (the pause is noted as a gap).", file=log)
    return True


def sources_for(mic_only: bool) -> List[str]:
    return list(MIC_ONLY if mic_only else BOTH)
