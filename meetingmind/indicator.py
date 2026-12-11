"""STORY-004: the activity indicator (REQ-019, SCENARIOS C3).

Python decides *which* state is true; the menu-bar app decides how it looks
(docs/decisions/STORY-004-indicator.md). They meet in one file, `<data dir>/indicator.json`,
which the watcher rewrites every tick:

    {"state": "recording", "since": "<when this state began>", "written_at": "<this write>"}

The app treats a file whose written_at is too old as "unknown", never as "off": if the watcher
has died it cannot prove that capture stopped.

States, in the order they win (a live call is never hidden behind a background job):
    recording     some meeting's audio capture is running
    paused        a meeting is open and paused (no audio is being kept)
    transcribing  a transcription job is running on this computer
    off           none of the above

Each change of state writes one audit line, `indicator.changed`, with the old and new state;
the line's recorded_at is the timestamp. Nothing else (no titles, no names) goes into it.

Work done outside the watcher's own capture announces itself with `activity(data_dir, kind)`:
a job file named `<kind>-<id>.json` holding the process id, removed when the work ends. The
`record` command (manual recording, another process) uses kind "recording"; a transcriber uses
`transcribing(data_dir)`. A file left by a process that crashed is ignored and removed once
that process no longer exists, so a crash cannot leave the indicator on. The kind is in the
file name, so even an unreadable file says what it was for.
"""
import json
import os
import sys
import uuid
from contextlib import contextmanager
from typing import Dict, Iterator, List, Optional, Set

from .adapters import RECORDING
from .store import format_ts

RECORDING_STATE, PAUSED_STATE, TRANSCRIBING_STATE, OFF_STATE = (
    "recording", "paused", "transcribing", "off")
STATES = (RECORDING_STATE, PAUSED_STATE, TRANSCRIBING_STATE, OFF_STATE)
EVENT = "indicator.changed"
ACTIVITY_KINDS = (RECORDING_STATE, TRANSCRIBING_STATE)


def indicator_path(data_dir: str) -> str:
    return os.path.join(data_dir, "indicator.json")


def jobs_dir(data_dir: str) -> str:
    return os.path.join(data_dir, "indicator", "jobs")


# ---- transcription jobs ------------------------------------------------------------------

def _process_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True             # it exists, it just belongs to someone else
    return True


@contextmanager
def activity(data_dir: str, kind: str, pid: Optional[int] = None, log=None) -> Iterator[str]:
    """Wrap work in this. While inside, the indicator shows `kind` (unless a stronger state
    wins). The file is removed on the way out, even when the work raises."""
    log = log or sys.stderr
    if kind not in ACTIVITY_KINDS:
        raise ValueError("unknown activity kind %r" % kind)
    folder = jobs_dir(data_dir)
    os.makedirs(folder, exist_ok=True)
    path = os.path.join(folder, "%s-%s.json" % (kind, uuid.uuid4()))
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump({"pid": pid if pid is not None else os.getpid(), "kind": kind}, f)
    os.replace(tmp, path)
    try:
        yield path
    finally:
        try:
            os.remove(path)
        except FileNotFoundError:
            # Already removed by running_activities(), because its process was gone (only
            # possible when pid names another process). The work itself is not affected.
            print("[MeetingMind] indicator: job file %s was already removed"
                  % os.path.basename(path), file=log)


def transcribing(data_dir: str, pid: Optional[int] = None, log=None):
    """The hook a transcriber wraps its work in (STORY-006/008)."""
    return activity(data_dir, TRANSCRIBING_STATE, pid, log=log)


def running_activities(data_dir: str, log=None) -> Set[str]:
    """The kinds with a live job file. Files whose process is gone are removed and logged.
    A file that cannot be read counts as running (it cannot be proved over); one whose name
    gives no known kind counts as "recording", the stronger claim."""
    log = log or sys.stderr
    folder = jobs_dir(data_dir)
    if not os.path.isdir(folder):
        return set()
    kinds = set()
    for name in sorted(os.listdir(folder)):
        if not name.endswith(".json"):
            continue
        kind = name.split("-", 1)[0]
        if kind not in ACTIVITY_KINDS:
            print("[MeetingMind] indicator: job file %s has no known kind; counting it as "
                  "recording" % name, file=log)
            kind = RECORDING_STATE
        path = os.path.join(folder, name)
        try:
            with open(path, encoding="utf-8") as f:
                pid = int(json.load(f)["pid"])
        except FileNotFoundError:
            continue            # the work ended between listdir and open
        except (OSError, ValueError, KeyError, TypeError) as e:
            print("[MeetingMind] indicator: unreadable job file %s (%s); counting it as "
                  "running" % (name, e), file=log)
            kinds.add(kind)
            continue
        if _process_alive(pid):
            kinds.add(kind)
        else:
            print("[MeetingMind] indicator: %s job %s ended without cleaning up "
                  "(process %d is gone); removing its file" % (kind, name, pid), file=log)
            try:
                os.remove(path)
            except FileNotFoundError:
                pass
    return kinds


def transcription_running(data_dir: str, log=None) -> bool:
    return TRANSCRIBING_STATE in running_activities(data_dir, log=log)


# ---- the state ---------------------------------------------------------------------------

def _only_left(store, meeting_id: str) -> bool:
    """A call that was left and may be rejoined (STORY-L01) is not a paused recording: the user
    is not in a call, so the menu bar shows nothing for it."""
    gaps = store.gaps(meeting_id, open_only=True)
    return bool(gaps) and all(g["cause"] == "left" for g in gaps)


def current_state(store, capture, data_dir: str, log=None) -> str:
    """Which state is true right now. Capture is asked directly, because the audio running
    is what matters: a meeting marked paused whose capture still runs shows "recording".
    Recording in another process (the `record` command) is seen through its job file."""
    elsewhere = running_activities(data_dir, log=log)
    if (any(capture.state(mid) == RECORDING for mid in capture.active())
            or RECORDING_STATE in elsewhere):
        return RECORDING_STATE
    if any(m["status"] == "paused" and not _only_left(store, m["id"])
           for m in store.open_meetings()):
        return PAUSED_STATE
    if TRANSCRIBING_STATE in elsewhere:
        return TRANSCRIBING_STATE
    return OFF_STATE


class Indicator:
    """Publishes the state for the app and audits each change.

    The last audited state is read back from the audit trail at start, so a restart that
    finds the same state writes no new line (publishing twice changes nothing)."""

    def __init__(self, store, path: str, log=None):
        self.store = store
        self.path = path
        self.log = log or sys.stderr
        last = store.entries(event=EVENT)
        if last:
            self.state = last[-1]["detail"]["state"]
            self.since = last[-1]["recorded_at"]
        else:
            self.state, self.since = None, None

    def publish(self, state: str, calls_using_mic: Optional[List[str]] = None) -> Optional[Dict]:
        """Write the file; return the audit line if the state changed, else None.

        calls_using_mic: the call apps (platforms) with the microphone running, for the menu's
        Start recording (STORY-046, Q6); None when unknown. Not audited: it is not a state."""
        if state not in STATES:
            raise ValueError("unknown indicator state %r" % state)
        entry = None
        if state != self.state:
            entry, _ = self.store.audit(EVENT, detail={"state": state, "previous": self.state})
            print("[MeetingMind] indicator: %s -> %s at %s"
                  % (self.state or "none", state, entry["recorded_at"]), file=self.log)
            self.state, self.since = state, entry["recorded_at"]
        self._write({"state": state, "since": self.since,
                     "written_at": format_ts(self.store.clock.now()),
                     "calls_using_mic": calls_using_mic})
        return entry

    def _write(self, data: Dict) -> None:
        """Whole file under a temporary name, then rename: the app never reads half of it."""
        folder = os.path.dirname(self.path) or "."
        tmp = os.path.join(folder, ".indicator.json.tmp")
        try:
            os.makedirs(folder, exist_ok=True)
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(data, f)
            os.replace(tmp, self.path)
        except OSError as e:
            print("[MeetingMind] indicator: could not write %s: %s" % (self.path, e),
                  file=self.log)
            try:
                os.remove(tmp)
            except FileNotFoundError:
                pass
            except OSError as cleanup:
                print("[MeetingMind] could not remove %s: %s" % (tmp, cleanup), file=self.log)
            raise
