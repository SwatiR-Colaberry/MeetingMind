"""Everything the engine needs from the operating system, behind small interfaces.

- Detector.poll() -> list of CallSignal: which call apps are in a call, and whether call audio
  is flowing. Raises DetectorError when it cannot tell.
- AudioCapture: permissions(), start/pause/resume/stop/discard, state(). Raises CaptureError.
- Alerts.show(): the private alert (SCENARIOS rule 2). The real banner, kept out of screen
  share, is STORY-003/004; until then LogAlerts writes to stderr.

Fakes for tests sit next to each interface. ProcessDetector is the first real detector: it
reads the process list with a timeout and capped retries.
"""
import os
import subprocess
import sys
from dataclasses import dataclass, field
from typing import Callable, Dict, List, Optional, Sequence

GRANTED, DENIED, UNSUPPORTED = "granted", "denied", "unsupported"
RECORDING, PAUSED, STOPPED = "recording", "paused", "stopped"


class DetectorError(Exception):
    pass


class CaptureError(Exception):
    pass


@dataclass(frozen=True)
class CallSignal:
    platform: str               # zoom | meet | teams | webex | skype | whatsapp | other
    call_id: str                # stable for the life of one call
    app: str                    # the process or app name, matched against excluded apps
    in_call: bool               # the platform says it is in a call
    call_audio: Optional[bool] = None   # call audio is flowing; None when unknown


# ---- detector ----------------------------------------------------------------------------

class FakeDetector:
    def __init__(self):
        self.signals: List[CallSignal] = []
        self.fail_next = 0
        self.polls = 0

    def poll(self) -> List[CallSignal]:
        self.polls += 1
        if self.fail_next:
            self.fail_next -= 1
            raise DetectorError("detector unavailable")
        return list(self.signals)


# The process that exists only while that app is in a call. Zoom starts CptHost for the
# length of a meeting on macOS and Windows. For the others the process list shows only that
# the app is open, not that a call is running, so they need call-audio detection (later
# adapter) and are reported with in_call=False here.
IN_CALL_PROCESSES = {"zoom": ("cpthost", "cpthost.exe")}
APP_PROCESSES = {
    "zoom": ("zoom.us", "zoom", "zoom.exe"),
    "teams": ("msteams", "microsoft teams", "ms-teams", "ms-teams.exe", "teams.exe"),
    "webex": ("webex", "ciscowebexstart", "webexmta", "webexhost.exe"),
    "skype": ("skype", "skype.exe"),
    "whatsapp": ("whatsapp", "whatsapp.exe"),
}


def _run_ps(timeout_s: float) -> str:
    result = subprocess.run(["ps", "-axo", "comm="], capture_output=True, text=True,
                            timeout=timeout_s, check=True)
    return result.stdout


class ProcessDetector:
    """Detects call apps from the process list. Google Meet runs in a browser tab and cannot
    be seen this way (SCENARIOS D2, still open)."""

    def __init__(self, runner: Callable[[float], str] = _run_ps, timeout_s: float = 2.0,
                 retries: int = 2):
        self.runner = runner
        self.timeout_s = timeout_s
        self.retries = retries

    def _process_names(self) -> List[str]:
        last_error = None
        for _ in range(1 + self.retries):
            try:
                out = self.runner(self.timeout_s)
                return [os.path.basename(line.strip()).lower()
                        for line in out.splitlines() if line.strip()]
            except (subprocess.TimeoutExpired, subprocess.CalledProcessError, OSError) as e:
                last_error = e
        raise DetectorError("could not read the process list after %d attempts: %s"
                            % (1 + self.retries, last_error))

    def poll(self) -> List[CallSignal]:
        names = set(self._process_names())
        signals = []
        for platform, app_names in APP_PROCESSES.items():
            running = sorted(names.intersection(app_names))
            in_call = bool(names.intersection(IN_CALL_PROCESSES.get(platform, ())))
            if running or in_call:
                signals.append(CallSignal(platform=platform, call_id="%s-active" % platform,
                                          app=(running or [platform])[0], in_call=in_call))
        return signals


# ---- audio capture -----------------------------------------------------------------------

class FakeCapture:
    def __init__(self):
        self.perms = {"microphone": GRANTED, "system_audio": GRANTED}
        self.states: Dict[str, str] = {}
        self.sources: Dict[str, List[str]] = {}
        self.fail_start = 0           # number of start() calls that raise
        self.start_silently_fails = False   # start() returns but nothing is recording
        self.stuck = False            # stop() and pause() return but audio keeps recording
        self.discarded: List[str] = []
        self.calls: List[str] = []

    def permissions(self) -> Dict[str, str]:
        return dict(self.perms)

    def start(self, meeting_id: str, sources: Sequence[str]) -> None:
        self.calls.append("start")
        if self.fail_start:
            self.fail_start -= 1
            raise CaptureError("audio device busy")
        if not self.start_silently_fails:
            self.states[meeting_id] = RECORDING
            self.sources[meeting_id] = list(sources)

    def pause(self, meeting_id: str) -> None:
        self.calls.append("pause")
        if not self.stuck and self.states.get(meeting_id) == RECORDING:
            self.states[meeting_id] = PAUSED

    def resume(self, meeting_id: str) -> None:
        self.calls.append("resume")
        if self.states.get(meeting_id) == PAUSED:
            self.states[meeting_id] = RECORDING

    def stop(self, meeting_id: str) -> None:
        self.calls.append("stop")
        if not self.stuck:
            self.states[meeting_id] = STOPPED

    def discard(self, meeting_id: str) -> None:
        self.discarded.append(meeting_id)

    def state(self, meeting_id: str) -> str:
        return self.states.get(meeting_id, STOPPED)

    def active(self) -> List[str]:
        return [m for m, s in self.states.items() if s != STOPPED]


# ---- the private alert -------------------------------------------------------------------

@dataclass
class FakeAlerts:
    shown: List[Dict] = field(default_factory=list)

    def show(self, meeting_id: Optional[str], kind: str, message: str) -> None:
        self.shown.append({"meeting_id": meeting_id, "kind": kind, "message": message})

    def kinds(self) -> List[str]:
        return [a["kind"] for a in self.shown]


class LogAlerts:
    def show(self, meeting_id: Optional[str], kind: str, message: str) -> None:
        print("[MeetingMind %s] %s" % (kind, message), file=sys.stderr)
