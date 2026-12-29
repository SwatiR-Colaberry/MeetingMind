"""STORY-003: notifications for meeting detection and transcript readiness (REQ-005, C3).

Python decides *what* to tell the user; the menu-bar app decides *how* it looks. They meet in
an outbox folder (`<data dir>/notifications/outbox/`): each notification is one small JSON
file, which the app shows and then deletes. Any process can drop a file there, so the watcher
(meeting detected) and the `transcribe` command (transcript ready) use the same path.

Channels (docs/decisions/STORY-003-notifications.md, D1):
- "private": the private alert, a banner on the user's own screen that is kept out of screen
  shares, with a sound. Everything that happens during a call uses it, because system
  notifications may be silenced or visible while the user is presenting.
- "system": a macOS notification, for after-call events (transcript ready, gap reminder).

Each notification gets one audit line: `notification.sent` (type, channel, time) or
`notification.failed` (type, reason). Kinds in ONCE_PER_MEETING are shown at most once per
meeting: the audit line's unique event key is the record that it was sent, so a second call,
or a restart, finds it and sends nothing. The message text is not written to the audit trail.
"""
import json
import os
import re
import sys
import threading
import uuid
from typing import Dict, Optional

from datetime import tzinfo
from typing import List

from .store import format_ts, parse_ts

# One notification per meeting for these; others (capture_lost, late_joiner…) may repeat.
ONCE_PER_MEETING = ("detected", "transcript_ready", "gap_reminder", "device_switched",
                    "mic_not_kept")
# After the call: a normal macOS notification. Everything else uses the private alert.
SYSTEM_KINDS = ("transcript_ready", "gap_reminder", "key_backup")
# STORY-L05: shown at most once per install (not tied to a meeting).
ONCE_PER_INSTALL = ("key_backup",)

# Plain words for each capture-gap cause. Never the gap's caused_by: it can hold a name.
GAP_CAUSES = {
    "consent": "waiting for consent",
    "crash": "audio capture stopped",
    "quit": "MeetingMind was not running",
    "user": "paused",
    "device": "audio device changed",
    "disk": "disk full",
    "left": "you left the call",
}
PLATFORM_NAMES = {"zoom": "Zoom", "teams": "Teams", "meet": "Google Meet",
                  "webex": "Webex", "discord": "Discord", "other": "browser"}


def outbox_dir(data_dir: str) -> str:
    return os.path.join(data_dir, "notifications", "outbox")


def channel_for(kind: str) -> str:
    return "system" if kind in SYSTEM_KINDS else "private"


def _safe(text: str) -> str:
    """File-name-safe version of a meeting id or kind."""
    return re.sub(r"[^A-Za-z0-9_-]", "_", text)


class Notifier:
    """Has the same show(meeting_id, kind, message) as LogAlerts, so the engine can use it."""

    def __init__(self, store, outbox: str, log=None):
        self.store = store
        self.outbox = outbox
        self.log = log if log is not None else sys.stderr
        self._lock = threading.Lock()   # the check-then-send below is one step per process

    def show(self, meeting_id: Optional[str], kind: str, message: str) -> Dict:
        """Queues one notification for the menu-bar app. Returns {"status": "sent" |
        "duplicate" | "failed", ...}. Never raises for a notification that cannot be written:
        that is logged as notification.failed and printed to the log instead."""
        channel = channel_for(kind)
        once = kind in ONCE_PER_MEETING and meeting_id is not None
        key = "notify:%s:%s" % (meeting_id, kind) if once else None
        if kind in ONCE_PER_INSTALL:
            once, key = True, "notify:install:%s" % kind
            meeting_id = None
        with self._lock:
            if key is not None:
                existing = self.store.entry_by_key(key)
                if existing is not None:
                    return {"status": "duplicate", "entry": existing}
            # A once-only notification always has the same file name, so even a second writer
            # would replace the file, not add another one.
            name = ("%s-%s" % (_safe(kind), _safe(meeting_id or "install")) if once
                    else "%s-%s" % (_safe(kind), uuid.uuid4().hex))
            note = {"id": name, "type": kind, "channel": channel, "meeting_id": meeting_id,
                    "created_at": format_ts(self.store.clock.now()), "message": message}
            try:
                self._write(name, note)
            except OSError as e:
                reason = "%s: %s" % (type(e).__name__, e)
                print("[MeetingMind] notification %s could not be queued (%s); it said: %s"
                      % (kind, reason, message), file=self.log)
                entry, _ = self.store.audit("notification.failed", "error", meeting_id,
                                            {"type": kind, "channel": channel, "error": reason})
                return {"status": "failed", "entry": entry, "error": reason}
            try:
                entry, _ = self.store.audit("notification.sent", "ok", meeting_id,
                                            {"type": kind, "channel": channel, "file": name},
                                            event_key=key)
            except Exception:
                # Never shown without its audit line (criterion 3): take the file back before
                # the app picks it up (it polls every second), then let the error be seen.
                try:
                    os.remove(os.path.join(self.outbox, name + ".json"))
                except OSError as e:
                    print("[MeetingMind] could not take back notification %s: %s" % (name, e),
                          file=self.log)
                raise
            print("[MeetingMind] notification %s (%s): %s" % (kind, channel, message),
                  file=self.log)
            return {"status": "sent", "entry": entry, "file": name}

    def _write(self, name: str, note: Dict) -> None:
        """Writes the whole file under a temporary name, then renames it, so the app never
        reads half a notification."""
        os.makedirs(self.outbox, exist_ok=True)
        final = os.path.join(self.outbox, name + ".json")
        tmp = os.path.join(self.outbox, "." + name + ".tmp")
        try:
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(note, f)
            os.replace(tmp, final)
        except OSError:
            try:
                os.remove(tmp)
            except FileNotFoundError:
                pass
            except OSError as cleanup:
                print("[MeetingMind] could not remove %s: %s" % (tmp, cleanup), file=self.log)
            raise


# ---- the messages -----------------------------------------------------------------------

def clock_time(ts: str, tz: Optional[tzinfo] = None) -> str:
    """'2026-11-30T14:38:00.000Z' -> '2:38 PM' in the user's time zone (tz for tests)."""
    local = parse_ts(ts).astimezone(tz)
    return local.strftime("%I:%M %p").lstrip("0")


def gap_reminder_text(gaps: List[Dict], tz: Optional[tzinfo] = None) -> str:
    """'Not recorded: 2:38 PM–2:41 PM (waiting for consent); …' for the post-call reminder."""
    parts = []
    for g in gaps:
        end = clock_time(g["ended_at"], tz) if g.get("ended_at") else "the end of the call"
        parts.append("%s–%s (%s)" % (clock_time(g["started_at"], tz), end,
                                     GAP_CAUSES.get(g["cause"], g["cause"])))
    return "Not recorded: " + "; ".join(parts)


def transcript_ready(notifier: "Notifier", meeting: Dict, tz: Optional[tzinfo] = None) -> Dict:
    """STORY-008 calls this once a meeting's transcript is written. Shown once per meeting."""
    platform = PLATFORM_NAMES.get(meeting["platform"], meeting["platform"])
    return notifier.show(meeting["id"], "transcript_ready",
                         "Your %s call transcript (%s) is ready."
                         % (platform, clock_time(meeting["started_at"], tz)))


# ---- the user paused and may have forgotten (STORY-046 Q7; SCENARIOS P1, P2) ---------------

PAUSE_REMINDER_S = 300.0


def remind_if_paused_long(store, alerts, gap: Dict, after_s: float = PAUSE_REMINDER_S) -> bool:
    """One reminder per user pause, once it has lasted after_s. The audit line (keyed by the
    gap) is written first, so a second call, or a restarted watcher, never reminds twice.
    Returns True when it reminded now."""
    if gap.get("ended_at") is not None or gap.get("cause") != "user":
        return False
    paused_s = (store.clock.now() - parse_ts(gap["started_at"])).total_seconds()
    if paused_s < after_s:
        return False
    _, created = store.audit("pause.reminded", "ok", gap["meeting_id"],
                             {"gap_id": gap["id"], "paused_s": int(paused_s)},
                             event_key="%s:reminded" % gap["id"])
    if created:
        alerts.show(gap["meeting_id"], "pause_reminder",
                    "Still paused: this call has not been recorded for %d min. Choose Resume "
                    "recording in the menu to record again." % (paused_s // 60))
    return created
