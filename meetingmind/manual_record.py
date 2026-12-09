"""Manual recording: the user starts it, says everyone agreed, and stops it with Ctrl+C.

    python3 -m meetingmind record [--label X] [--platform discord] [--mic-only]

No call detection: the user is the trigger. Everything else is the same as a detected call:
a meeting row, a consent record naming the user's confirmation, encrypted audio, and every
interruption as a gap with its audit lines. If the capture helper dies mid-call it is
restarted (capped); each restart closes the gap it opened.
"""
import sys
import threading
import time
from contextlib import nullcontext
from datetime import datetime, timezone
from typing import Callable, Dict, List, Optional, Sequence

from .adapters import CaptureError, STOPPED
from .indicator import RECORDING_STATE, activity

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


def is_manual(meeting: Dict) -> bool:
    """A meeting the record command owns (it runs in its own process). The watcher must leave
    it alone: it has no call signal for it, so it would otherwise end it after end_silence_s
    while the audio is still being recorded."""
    return str(meeting.get("call_id") or "").startswith(MANUAL_CALL_PREFIX)


def record(store, capture, stop: threading.Event, sources: Sequence[str] = BOTH,
           platform: str = "discord", label: Optional[str] = None,
           call_id: Optional[str] = None, poll_s: float = 1.0, max_restarts: int = 3,
           status_every_s: float = 300.0, log=sys.stderr,
           monotonic: Callable[[], float] = None, data_dir: Optional[str] = None) -> Dict:
    """Record until stop is set. Returns the ended meeting. Raises CaptureError when capture
    cannot start at all (the meeting is then ended, never left open).

    With data_dir, a "recording" job file exists from just before capture starts until
    after it stops, so the menu-bar indicator shows this recording (STORY-004, REQ-019)."""
    monotonic = monotonic or time.monotonic
    sources = list(sources)
    # The job file first: if the indicator cannot be told, nothing is created and nothing is
    # recorded (REQ-019), and the OSError says why.
    lease = activity(data_dir, RECORDING_STATE, log=log) if data_dir else nullcontext()
    with lease:
        meeting, _ = store.detect_meeting(platform, call_id or manual_call_id(), title=label)
        mid = meeting["id"]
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
        open_gap_id, failures = None, 0
        try:
            store.capture_started(mid, consent["id"], sources)
            print("[MeetingMind] RECORDING %s (%s). Ctrl+C to stop." % (mid, ", ".join(sources)),
                  file=log)
            print("[MeetingMind] %s" % (REMINDER if others else MIC_ONLY_NOTE), file=log)
            while not stop.wait(poll_s):
                if open_gap_id is None and capture.state(mid) == STOPPED:
                    why = capture.last_error(mid) or "the capture helper exited"
                    print("[MeetingMind] capture stopped unexpectedly: %s; restarting" % why,
                          file=log)
                    open_gap_id = store.open_gap(mid, "crash",
                                                 "audio capture stopped: %s" % why)["id"]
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
    print("[MeetingMind] stopped. Meeting %s, %s s." % (mid, ended["duration_s"]), file=log)
    return ended


def sources_for(mic_only: bool) -> List[str]:
    return list(MIC_ONLY if mic_only else BOTH)
