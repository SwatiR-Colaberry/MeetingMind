"""Audit which audio devices exist and which are in use (STORY-011, REQ-029).

check() runs before every tick. It writes "audio.devices" the first time, and again only when
a device appears or disappears or a default changes. A list that cannot be read is written
once per distinct error and never stops the tick: knowing the devices is for the record,
capture does not depend on it.

Device names can contain a person's name. They stay in the local audit trail.
"""
import sys
from typing import Callable, Dict, List, Optional

from .notify import Notifier


def record_switch(store_factory: Callable, meeting_id: str, key: str, lost_s: float,
                  attempts: int, outbox: Optional[str] = None) -> None:
    """A microphone restart during a call: one audit line, and a "device" gap for the time
    lost. Runs on the capture reader's thread, so it opens its own store."""
    store = store_factory()
    try:
        store.audit("audio.device_switched", "ok", meeting_id,
                    {"lost_s": lost_s, "attempts": attempts},
                    "audio.device_switched:%s:%s" % (meeting_id, key))
        meeting = store.meeting(meeting_id)
        if meeting is not None and meeting["ended_at"] is None and lost_s > 0:
            store.add_closed_gap(meeting_id, "device", "audio device changed", lost_s, key)
        if outbox is not None:
            # Once per call. No device name: it can hold a person's name.
            Notifier(store, outbox).show(
                meeting_id, "device_switched",
                "The audio devices changed during this call. MeetingMind records the Mac's "
                "default microphone; check System Settings, Sound if that is not the one.")
    finally:
        store.close()


class DeviceLog:
    def __init__(self, store, list_devices: Callable[[], Dict[str, List[Dict]]], log=None):
        self.store = store
        self.list_devices = list_devices
        self.log = log or sys.stderr
        self._last = None
        self._last_error = None

    def check(self) -> None:
        """Never raises: a failed write must not cost the tick its call detection."""
        try:
            self._check()
        except Exception as e:
            print("[MeetingMind] could not write the audio devices to the audit trail: %s: %s"
                  % (type(e).__name__, e), file=self.log)

    def _check(self) -> None:
        try:
            devices = self.list_devices()
        except Exception as e:
            self._failed("%s: %s" % (type(e).__name__, e))
            return
        snapshot = {kind: sorted(devices[kind], key=lambda d: d["uid"])
                    for kind in ("inputs", "outputs")}
        if snapshot == self._last and self._last_error is None:
            return
        detail = dict(snapshot)
        if not snapshot["inputs"]:
            detail["problem"] = "no microphone found"
        self.store.audit("audio.devices", "error" if "problem" in detail else "ok", detail=detail)
        # Only after the line is written, so a failed write is tried again.
        self._last, self._last_error = snapshot, None

    def _failed(self, message: str) -> None:
        if message == self._last_error:
            return
        print("[MeetingMind] could not list the audio devices: %s" % message, file=self.log)
        self.store.audit("audio.devices_failed", "error", detail={"error": message})
        self._last_error = message
