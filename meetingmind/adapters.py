"""Everything the engine needs from the operating system, behind small interfaces.

- Detector.poll() -> list of CallSignal: which call apps are in a call, and whether call audio
  is flowing. Raises DetectorError when it cannot tell.
- AudioCapture: permissions(), start/pause/resume/stop/discard, state(). Raises CaptureError.
- Alerts.show(): the private alert (SCENARIOS rule 2). The real banner, kept out of screen
  share, is STORY-003/004; until then LogAlerts writes to stderr.

Fakes for tests sit next to each interface. ProcessDetector is the first real detector: it
reads the process list with a timeout and capped retries.
"""
import json
import os
import subprocess
import sys
from dataclasses import dataclass, field
from typing import Callable, Dict, List, Optional, Sequence, Set

GRANTED, DENIED, UNSUPPORTED = "granted", "denied", "unsupported"
RECORDING, PAUSED, STOPPED = "recording", "paused", "stopped"


class DetectorError(Exception):
    pass


class CaptureError(Exception):
    pass


@dataclass(frozen=True)
class CallSignal:
    platform: str               # zoom | meet | teams | webex | skype | whatsapp | discord | other
    call_id: str                # stable for the life of one call
    app: str                    # the process or app name, matched against excluded apps
    in_call: bool               # the platform says it is in a call
    call_audio: Optional[bool] = None   # call audio is flowing; None when unknown
    code: Optional[str] = None  # the meeting code seen for this call (STORY-L01); None: unknown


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
    result = subprocess.run(["ps", "-axo", "pid=,comm="], capture_output=True, text=True,
                            timeout=timeout_s, check=True)
    return result.stdout


def _parse_ps_line(line: str):
    """'  646 /path/to/App' -> (646, 'app'); a line without a pid -> (None, 'app')."""
    line = line.strip()
    parts = line.split(None, 1)
    if len(parts) == 2 and parts[0].isdigit():
        return int(parts[0]), os.path.basename(parts[1].strip()).lower()
    return None, os.path.basename(line).lower()


class ProcessDetector:
    """Detects call apps from the process list. Google Meet runs in a browser tab and cannot
    be seen this way (SCENARIOS D2, still open)."""

    def __init__(self, runner: Callable[[float], str] = _run_ps, timeout_s: float = 2.0,
                 retries: int = 2):
        self.runner = runner
        self.timeout_s = timeout_s
        self.retries = retries
        self._call_ids: Dict[str, str] = {}   # platform -> id of the call still in progress

    def _processes(self) -> List[tuple]:
        last_error = None
        for _ in range(1 + self.retries):
            try:
                out = self.runner(self.timeout_s)
                return [_parse_ps_line(line) for line in out.splitlines() if line.strip()]
            except (subprocess.TimeoutExpired, subprocess.CalledProcessError, OSError) as e:
                last_error = e
        raise DetectorError("could not read the process list after %d attempts: %s"
                            % (1 + self.retries, last_error))

    def poll(self) -> List[CallSignal]:
        procs = self._processes()
        names = {name for _, name in procs}
        signals = []
        for platform, app_names in APP_PROCESSES.items():
            running = sorted(names.intersection(app_names))
            call_pids = sorted(pid for pid, name in procs
                               if name in IN_CALL_PROCESSES.get(platform, ()) and pid is not None)
            in_call = bool(names.intersection(IN_CALL_PROCESSES.get(platform, ())))
            if running or in_call:
                # Each meeting gets a new in-call process, so its pid tells one call from the
                # next: two calls are never merged into one meeting (found 2026-12-01).
                # The id is kept while the call lasts: if Zoom restarts its in-call process
                # mid-call (a reconnect), the pid changes but it is still the same meeting.
                if in_call and platform in self._call_ids:
                    call_id = self._call_ids[platform]
                elif call_pids:
                    call_id = "%s-call-%d" % (platform, call_pids[0])
                else:
                    call_id = "%s-active" % platform
                if in_call:
                    self._call_ids[platform] = call_id
                else:
                    self._call_ids.pop(platform, None)
                signals.append(CallSignal(platform=platform, call_id=call_id,
                                          app=(running or [platform])[0], in_call=in_call))
        return signals


# Bundle ids (macOS) of apps whose microphone use means a call. A helper process carries its
# parent's id plus a suffix (com.hnc.Discord.helper.Renderer), so matching is by prefix.
# Browsers host Meet, and also Zoom/Teams on the web; which tab is using the mic cannot be
# seen from here, so a browser call is platform "other" (docs/decisions/STORY-001-mic-detection.md).
CALL_APP_BUNDLES = [
    ("zoom", "us.zoom.xos"),
    ("teams", "com.microsoft.teams2"),
    ("teams", "com.microsoft.teams"),
    ("webex", "Cisco-Systems.Spark"),
    ("webex", "com.webex.meetingmanager"),
    ("skype", "com.skype.skype"),
    ("whatsapp", "net.whatsapp.WhatsApp"),
    ("whatsapp", "desktop.WhatsApp"),
    ("discord", "com.hnc.Discord"),
]
BROWSER_BUNDLES = [
    ("Google Chrome", "com.google.Chrome"),
    ("Microsoft Edge", "com.microsoft.edgemac"),
    ("Brave", "com.brave.Browser"),
    ("Arc", "company.thebrowser.Browser"),
    ("Firefox", "org.mozilla.firefox"),
    ("Safari", "com.apple.Safari"),
    ("Safari", "com.apple.WebKit.GPU"),       # Safari's audio runs in a shared WebKit process
]


def _bundle_matches(bundle: str, prefix: str) -> bool:
    return bundle == prefix or bundle.startswith(prefix + ".")


def platform_for_bundle(bundle: str) -> Optional[tuple]:
    """(platform, app) for a call app or browser, else None (music players, the system)."""
    for platform, prefix in CALL_APP_BUNDLES:
        if _bundle_matches(bundle, prefix):
            return platform, prefix
    for name, prefix in BROWSER_BUNDLES:
        if _bundle_matches(bundle, prefix):
            return "other", name
    return None


def _run_audio_activity(helper: str, timeout_s: float) -> str:
    result = subprocess.run([helper, "audio-activity"], capture_output=True, text=True,
                            timeout=timeout_s, check=True)
    return result.stdout


class AudioActivityDetector:
    """Detects calls by microphone use (macOS 14+, via `mmcapture audio-activity`): a call app
    or browser whose audio input is running is in a call. Works for every platform, Meet in a
    browser and Discord included, which the process list cannot tell apart from "app open".

    One call keeps one call id while it lasts, and for its grace period after its microphone
    stops (muting can stop the input), so a mute never splits a meeting in two. After that the
    next microphone use is a new call. The grace period is grace_for(platform) when given (the
    engine's Settings.end_delay_s: short for apps that keep the microphone on while muted),
    else grace_s. A ProcessDetector, when given, adds Zoom's in-call process
    as a second sign of a Zoom call.

    open_calls ({platform: call_id} of the meetings still open in the store) makes a restart
    mid-call continue the same meeting instead of starting a second one; open_codes
    ({platform: code}) gives those calls back their meeting codes.

    codes (a CallCodeReader, STORY-L01) tells calls apart by their meeting code: a different
    code is a new call at once, even while the microphone stays on. A call whose code was seen
    is held for hold_s after its grace period, and the next microphone use on that platform
    with the same code, or with no code visible yet, gets the same call id (a rejoin). The
    engine decides what a rejoin means for the meeting. Without codes (none seen, the titles
    cannot be read, the reader fails) everything works as before: the time rule.
    code_status says how the last reading went: None (not asked), "readable", "unreadable" or
    "error: ..."."""

    def __init__(self, helper: str, runner: Callable[[str, float], str] = _run_audio_activity,
                 timeout_s: float = 3.0, retries: int = 2, grace_s: float = 60.0,
                 grace_for: Optional[Callable[[str], float]] = None,
                 processes: Optional["ProcessDetector"] = None,
                 monotonic: Callable[[], float] = None, wall: Callable[[], float] = None,
                 open_calls: Optional[Dict[str, str]] = None,
                 codes=None, hold_s: float = 330.0,
                 open_codes: Optional[Dict[str, str]] = None):
        import time
        self.helper = helper
        self.runner = runner
        self.timeout_s = timeout_s
        self.retries = retries
        self.grace_s = grace_s
        self.grace_for = grace_for
        self.processes = processes
        self.monotonic = monotonic or time.monotonic
        self.wall = wall or time.time
        self._calls: Dict[str, dict] = {}   # platform -> {"id", "app", "last_input", "code"}
        self.codes = codes
        self.hold_s = hold_s
        self._held: Dict[str, dict] = {}    # platform -> {"id", "app", "code", "left"}
        self.code_status: Optional[str] = None
        # Platforms whose app has the microphone running at the last poll, excluded ones
        # (Discord) included; None until a poll worked or after one failed. The menu offers
        # Start recording only while this is not empty (STORY-046, Q6).
        self.mic_platforms: Optional[List[str]] = None
        for platform, call_id in (open_calls or {}).items():
            # Counted as just heard: if the call is really over, the grace period ends it.
            self._calls[platform] = {"id": call_id, "app": platform,
                                     "last_input": self.monotonic(),
                                     "code": (open_codes or {}).get(platform)}

    def _activity(self) -> List[dict]:
        last_error = None
        for _ in range(1 + self.retries):
            try:
                rows = json.loads(self.runner(self.helper, self.timeout_s))
                if not isinstance(rows, list) or not all(isinstance(r, dict) for r in rows):
                    raise ValueError("expected a list of objects, got %.80r" % (rows,))
                return rows
            except (subprocess.TimeoutExpired, subprocess.CalledProcessError, OSError,
                    ValueError) as e:
                last_error = e
        raise DetectorError("could not read audio activity after %d attempts: %s"
                            % (1 + self.retries, last_error))

    def poll(self) -> List[CallSignal]:
        now = self.monotonic()
        self.mic_platforms = None           # unknown until this reading works
        mic: Dict[str, str] = {}            # platform -> app, microphone running now
        sound: Set[str] = set()             # platforms with any audio running now
        for row in self._activity():
            hit = platform_for_bundle(str(row.get("bundle") or ""))
            if hit is None:
                continue
            platform, app = hit
            if row.get("input"):
                mic.setdefault(platform, app)
            if row.get("input") or row.get("output"):
                sound.add(platform)
        if self.processes is not None:
            for s in self.processes.poll():
                if s.in_call:               # Zoom's CptHost: in a call even if muted
                    mic.setdefault(s.platform, s.app)
                    sound.add(s.platform)
        self.mic_platforms = sorted(mic)
        for platform in list(self._held):
            if now - self._held[platform]["left"] >= self.hold_s:
                del self._held[platform]    # too long away: the same code is a new meeting
        visible = self._read_codes() if (mic or self._calls) else {}
        for platform, app in mic.items():
            call = self._calls.get(platform)
            seen = self._seen(visible.get(platform, set()), call)
            if call is not None and seen and call.get("code") and seen != call["code"]:
                call = None                 # a different meeting code: a different call
            if call is None:
                held = self._held.pop(platform, None)
                if held is not None and (seen is None or seen == held["code"]):
                    call = {"id": held["id"], "app": held["app"], "code": held["code"]}
                else:
                    call = {"id": "%s-%d" % (platform, int(self.wall() * 1000)), "app": app,
                            "code": seen}
                self._calls[platform] = call
            elif seen and not call.get("code"):
                call["code"] = seen
            call["last_input"] = now
        for platform, call in self._calls.items():
            if platform not in mic and not call.get("code"):
                # Muted or away: a code seen now still belongs to this call.
                call["code"] = self._seen(visible.get(platform, set()), call)
        signals = []
        for platform in sorted(self._calls):
            call = self._calls[platform]
            grace = self.grace_for(platform) if self.grace_for else self.grace_s
            if platform not in mic and now - call["last_input"] >= grace:
                del self._calls[platform]   # the call is over; the next one gets a new id ...
                if call.get("code"):        # ... unless it is rejoined by its code in time
                    self._held[platform] = {"id": call["id"], "app": call["app"],
                                            "code": call["code"], "left": now}
                continue
            signals.append(CallSignal(platform=platform, call_id=call["id"], app=call["app"],
                                      in_call=platform in mic,
                                      call_audio=platform in sound, code=call.get("code")))
        return signals

    def _read_codes(self) -> Dict[str, Set[str]]:
        if self.codes is None:
            return {}
        from .call_codes import CallCodeError
        try:
            reading = self.codes.read()
        except CallCodeError as e:
            self.code_status = "error: %s" % e
            return {}
        self.code_status = "readable" if reading.readable else "unreadable"
        return reading.codes

    @staticmethod
    def _seen(codes: Set[str], call: Optional[dict]) -> Optional[str]:
        """The code this platform shows now: the call's own if it is among them, else the
        only one shown; None when none is shown or several are (unknown, not a change)."""
        if call is not None and call.get("code") in codes:
            return call["code"]
        return next(iter(codes)) if len(codes) == 1 else None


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
