"""STORY-L08: say what capture did with the microphone.

`MicStatus.keep_mic` is the check capture asks for every microphone chunk, so what is shown and
logged here is what was saved. It only notes the answer (it runs on the capture thread); a
second thread does the rest:

- one `mic.changed` audit line each time the mic starts or stops being kept (time, reason);
- `<data dir>/mic.json`, rewritten about once a second, which the menu-bar app shows:
  {"kept": true | false | null, "written_at", "pid"}; null means no mic audio is arriving;
- one private warning per meeting when the mute state cannot be read (muted is not a warning).

The watcher and a `record` command can run at once and share mic.json. The one that says more
wins (kept, then not kept, then nothing arriving), so a mic being kept is never hidden.
"""
import json
import os
import sys
import threading
import time
from collections import deque
from typing import Callable, Optional, Tuple

from . import discord_mute
from .clock import SystemClock
from .store import format_ts

EVENT = "mic.changed"
UNSUPPORTED = "MeetingMind cannot read this app's mute button"
CHECK_FAILED = "the mute check failed"
WARNING = ("Your microphone is not being recorded: %s. Call audio is still recorded.")
RANK = {None: 0, False: 1, True: 2}          # which of two writers of mic.json is shown


def status_path(data_dir: str) -> str:
    return os.path.join(data_dir, "mic.json")


class MicStatus:
    def __init__(self, data_dir: str, state: Callable[[], Tuple[bool, str]], store_factory,
                 alerts_factory, clock=None, warn_after_s: float = 3.0,
                 quiet_after_s: float = 3.0, every_s: float = 0.2, write_every_s: float = 1.0,
                 monotonic=time.monotonic, log=None):
        self.path = status_path(data_dir)
        self.state = state
        self.store_factory = store_factory
        self.alerts_factory = alerts_factory        # alerts_factory(store) -> Notifier
        self.clock = clock or SystemClock()
        self.warn_after_s = warn_after_s            # time for Discord to connect
        self.quiet_after_s = quiet_after_s
        self.every_s = every_s
        self.write_every_s = write_every_s
        self.monotonic = monotonic
        self.log = log or sys.stderr
        self._lock = threading.Lock()
        self._changes = deque()         # (meeting_id, kept, reason, at) not yet audited
        self._last = {}                 # meeting_id -> kept, as last answered
        self._latest = None             # (meeting_id, kept, reason, monotonic)
        self._unreadable_since = None
        self._warned = set()
        self._written = None            # (kept, monotonic) of the last file write
        self._failed = None             # the last failure printed, so it is printed once
        self._stop = threading.Event()
        self._thread = None

    def keep_mic(self, meeting_id: str) -> bool:
        try:
            kept, reason = self.state()
        except Exception as e:          # cannot tell means not kept
            kept, reason = False, "%s (%s)" % (CHECK_FAILED, type(e).__name__)
        kept = kept is True
        now = self.monotonic()
        with self._lock:
            if self._last.get(meeting_id) is not kept:
                self._last[meeting_id] = kept
                self._changes.append((meeting_id, kept, reason, format_ts(self.clock.now())))
            if kept or reason == discord_mute.MUTED:
                self._unreadable_since = None
            elif self._unreadable_since is None:
                self._unreadable_since = now
            self._latest = (meeting_id, kept, reason, now)
        return kept

    def start(self) -> None:
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, name="mm-mic-status", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        """Write what is left to the audit trail and take the status file away."""
        self._stop.set()
        if self._thread is not None:
            self._thread.join(10)
            self._thread = None

    def _run(self) -> None:
        store = None
        try:
            while True:
                stopping = self._stop.wait(self.every_s)
                try:
                    if store is None:
                        store = self.store_factory()
                    self.publish(store)
                    self._failed = None
                except Exception as e:      # tried again next round; capture is not affected
                    self._report("microphone status not saved: %s: %s" % (type(e).__name__, e))
                if stopping:
                    break
        finally:
            if store is not None:
                store.close()
            self._remove()

    def publish(self, store) -> None:
        """One round: audit the changes, warn if due, write the status file."""
        while True:
            with self._lock:
                if not self._changes:
                    break
                meeting_id, kept, reason, at = self._changes[0]
            status = "ok" if kept or reason == discord_mute.MUTED else "blocked"
            store.audit(EVENT, status, meeting_id, {"kept": kept, "reason": reason, "at": at})
            with self._lock:
                self._changes.popleft()         # only once it is in the audit trail
        now = self.monotonic()
        with self._lock:
            latest, since = self._latest, self._unreadable_since
        if latest is None:
            return
        meeting_id, kept, reason, heard = latest
        if now - heard > self.quiet_after_s:
            if (store.meeting(meeting_id) or {}).get("ended_at"):
                self._forget(meeting_id)        # the watcher goes on; its call is over
                return
            kept = None
        elif since is not None and now - since >= self.warn_after_s \
                and meeting_id not in self._warned:
            self.alerts_factory(store).show(meeting_id, "mic_not_kept", WARNING % reason)
            self._warned.add(meeting_id)
        if (self._written is None or self._written[0] is not kept
                or now - self._written[1] >= self.write_every_s):
            self._write({"kept": kept, "written_at": format_ts(self.clock.now()),
                         "pid": os.getpid()})
            self._written = (kept, now)

    def _forget(self, meeting_id: str) -> None:
        with self._lock:
            if self._latest is None or self._latest[0] != meeting_id:
                return                  # another call's audio has arrived meanwhile
            self._latest = self._unreadable_since = None
            self._last.pop(meeting_id, None)
        self._written = None
        self._remove()

    def _on_file(self):
        """What mic.json says now, or {} when there is none or it cannot be read."""
        try:
            with open(self.path, encoding="utf-8") as f:
                data = json.load(f)
        except FileNotFoundError:
            return {}
        except (OSError, ValueError) as e:
            self._report("could not read %s: %s" % (self.path, e))
            return {}
        return data if isinstance(data, dict) else {}

    def _remove(self) -> None:
        """Take the status file away, unless another process wrote it."""
        if self._on_file().get("pid", os.getpid()) != os.getpid():
            return
        try:
            os.remove(self.path)
        except FileNotFoundError:
            pass
        except OSError as e:
            self._report("could not remove %s: %s" % (self.path, e))

    def _outranked(self, kept) -> bool:
        """Is another live process saying more than we would?"""
        other = self._on_file()
        if other.get("pid", os.getpid()) == os.getpid():
            return False
        try:
            age = time.time() - os.path.getmtime(self.path)
        except OSError:
            return False                # gone since it was read
        return age <= self.quiet_after_s and RANK.get(other.get("kept"), 0) > RANK[kept]

    def _write(self, data) -> None:
        if self._outranked(data["kept"]):
            return
        tmp = "%s.%d.tmp" % (self.path, os.getpid())
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f)
        os.replace(tmp, self.path)

    def _report(self, message: str) -> None:
        if message != self._failed:
            print("[MeetingMind] %s" % message, file=self.log)
            self._failed = message
