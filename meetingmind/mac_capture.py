"""MacCapture: the real AudioCapture adapter for macOS (STORY-001).

It drives the native helper build/mmcapture (native/macos/mmcapture.swift), one helper process
per meeting, and writes what it streams to encrypted files through audio_store. The helper's
frame protocol is described at the top of mmcapture.swift.

Honesty rules, so the engine's checks mean something:
- state() says RECORDING only after the helper reports that audio is really flowing, and
  STOPPED as soon as the helper process is gone, whatever the last event said.
- Every wait has a timeout. A helper that will not stop is terminated, then killed.
- A failure is raised as CaptureError or left visible in state(); nothing is dropped silently.

Listener (STORY-006): on_audio(meeting_id, source, pcm) is called with each chunk after it is
written to the encrypted file, so the live transcriber sees exactly the recorded audio. A
listener that raises is logged and recording carries on: losing the transcript must never
lose the recording.

Mute (STORY-L08): with keep_mic set, keep_mic(meeting_id) is asked for every microphone chunk.
Anything but True, including an error, writes silence of the same length in its place, so the
file and the transcriber get no speech and the two sources stay lined up. None: no check.
"""
import json
import os
import shutil
import struct
import subprocess
import sys
import threading
import time
from datetime import datetime, timezone
from typing import Callable, Dict, List, Optional, Sequence

from .adapters import (CaptureError, DENIED, GRANTED, PAUSED, RECORDING, STOPPED,
                       UNSUPPORTED)
from .store import format_ts
from .audio_store import (BYTES_PER_SECOND, EncryptedAudioWriter, KeyStoreError, next_segment,
                          segment_path)

FRAME_EVENT, FRAME_MIC, FRAME_SYSTEM = b"E", b"M", b"S"
FRAME_SOURCES = {FRAME_MIC: "microphone", FRAME_SYSTEM: "system_audio"}
PERMISSION_VALUES = {"granted": GRANTED, "denied": DENIED, "not_determined": DENIED,
                     "unsupported": UNSUPPORTED}


def default_helper() -> str:
    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    return os.path.join(here, "build", "mmcapture")


def _spawn(args: List[str]):
    # Its own process group: Ctrl+C in the terminal reaches only MeetingMind, which then
    # pauses and stops the helper cleanly. Before this, Ctrl+C killed the helper first and
    # every quit logged capture.halt_error (live test, 2026-12-01). If MeetingMind dies, the
    # helper still stops: its stdin closes.
    return subprocess.Popen(args, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                            stderr=sys.stderr, bufsize=0, start_new_session=True)


class _Session:
    def __init__(self, meeting_id: str, proc, segment: int):
        self.meeting_id = meeting_id
        self.proc = proc
        self.segment = segment
        self.status = "starting"          # starting | recording | paused | stopped | dead
        self.error: Optional[str] = None
        self.writers: Dict[str, EncryptedAudioWriter] = {}
        self.cond = threading.Condition()
        self.reader: Optional[threading.Thread] = None
        # Timing, for the stream-offset diagnosis (2026-12-11): when each source's first audio
        # arrived and how much of it came, against the clock. Nothing here changes the audio.
        self.began = time.monotonic()
        self.first_audio: Dict[str, float] = {}
        self.audio_bytes: Dict[str, int] = {}
        self.paused_s = 0.0
        self.paused_at: Optional[float] = None
        self.switches = 0                 # microphone restarts after a device change

    def timing_line(self, now: Optional[float] = None) -> str:
        """One line saying when each source began and how much audio it delivered. A source
        whose audio is shorter than the clock lost sound, or began late; the two sources'
        starts differing is an offset between their timelines."""
        now = time.monotonic() if now is None else now
        parts = []
        for source in sorted(self.audio_bytes):
            got = self.audio_bytes[source] / float(BYTES_PER_SECOND)
            parts.append("%s began +%.2f s, %.1f s of audio" % (
                source, self.first_audio[source] - self.began, got))
        elapsed = now - self.began - self.paused_s
        return "%s; session %.1f s%s" % ("; ".join(parts) or "no audio", elapsed,
                                         " (paused earlier)" if self.paused_s else "")

    def alive(self) -> bool:
        return self.status != "dead" and self.proc.poll() is None


class MacCapture:
    def __init__(self, audio_dir: str, keystore, helper: Optional[str] = None,
                 start_timeout_s: float = 10.0, command_timeout_s: float = 5.0,
                 permission_timeout_s: float = 5.0, permission_retries: int = 2,
                 spawn: Callable = _spawn, run: Callable = subprocess.run,
                 on_audio: Optional[Callable[[str, str, bytes], None]] = None, log=None,
                 on_device_change: Optional[Callable[[str, str, float, int], None]] = None,
                 keep_mic: Optional[Callable[[str], bool]] = None):
        self.keep_mic = keep_mic
        self.mic_check_errors: Dict[str, int] = {}        # meeting -> failed keep_mic calls
        self.audio_dir = audio_dir
        self.on_audio = on_audio
        self.on_device_change = on_device_change
        self.log = log or sys.stderr
        self.listener_errors: Dict[str, int] = {}         # meeting -> failed listener calls
        self.keystore = keystore
        self.helper = helper or default_helper()
        self.start_timeout_s = start_timeout_s
        self.command_timeout_s = command_timeout_s
        self.permission_timeout_s = permission_timeout_s
        self.permission_retries = permission_retries
        self._spawn = spawn
        self._run = run
        self._sessions: Dict[str, _Session] = {}
        self._lock = threading.Lock()

    def prepare(self) -> None:
        """Fetch the audio key before watching for calls. The first read of the Keychain can
        show an "allow access" prompt with no timeout; done here, it never blocks a tick in
        the middle of starting a capture. Later reads come from the key store's cache."""
        try:
            self.keystore.get_or_create()
        except KeyStoreError as e:
            raise CaptureError(str(e))

    # ---- permissions -------------------------------------------------------------------

    def _helper_json(self, command: str, timeout_s: float, retries: int) -> Dict[str, str]:
        last_error = None
        for _ in range(1 + retries):
            try:
                result = self._run([self.helper, command], capture_output=True, text=True,
                                   timeout=timeout_s, check=True)
                return json.loads(result.stdout.strip().splitlines()[-1])
            except (subprocess.TimeoutExpired, subprocess.CalledProcessError, OSError,
                    ValueError, IndexError) as e:
                last_error = e
        raise CaptureError("capture helper '%s %s' failed after %d attempts: %s"
                           % (os.path.basename(self.helper), command, 1 + retries, last_error))

    def permissions(self) -> Dict[str, str]:
        raw = self._helper_json("permissions", self.permission_timeout_s, self.permission_retries)
        return {name: PERMISSION_VALUES.get(raw.get(name), DENIED)
                for name in ("microphone", "system_audio")}

    def request_permissions(self, timeout_s: float = 150.0) -> Dict[str, str]:
        """Shows the macOS prompts once. Not retried: the user is answering a dialog."""
        raw = self._helper_json("request-permissions", timeout_s, 0)
        return {name: PERMISSION_VALUES.get(raw.get(name), DENIED)
                for name in ("microphone", "system_audio")}

    # ---- devices (STORY-011) -----------------------------------------------------------

    def list_devices(self, timeout_s: float = 3.0, retries: int = 1) -> Dict[str, List[Dict]]:
        """Every audio input and output now: uid, name, transport, default. Raises
        CaptureError if the helper cannot say. The timeout is short: this runs in the tick."""
        raw = self._helper_json("devices", timeout_s, retries)
        keys = {"uid", "name", "transport", "default"}
        if not (isinstance(raw, dict) and all(
                isinstance(raw.get(kind), list)
                and all(isinstance(d, dict) and keys <= set(d) for d in raw[kind])
                for kind in ("inputs", "outputs"))):
            raise CaptureError("capture helper 'devices' returned an unexpected list")
        return raw

    # ---- the helper's output -------------------------------------------------------------

    def _read_frames(self, s: _Session) -> None:
        out = s.proc.stdout
        try:
            while True:
                head = _read_exact(out, 5)
                if head is None:
                    break
                kind, (length,) = head[:1], struct.unpack(">I", head[1:])
                payload = _read_exact(out, length) if length else b""
                if payload is None:
                    break
                if kind == FRAME_EVENT:
                    self._on_event(s, json.loads(payload.decode("utf-8")))
                elif kind in FRAME_SOURCES:
                    self._on_audio(s, FRAME_SOURCES[kind], payload)
                else:
                    raise ValueError("unknown frame type %r" % kind)
        except Exception as e:
            # Garbled output or a write failure (disk full, key gone): stop this capture so
            # state() reports it and the engine's lost-capture rule takes over.
            with s.cond:
                s.error = s.error or "capture output failed: %s" % e
            print("[MeetingMind capture] %s" % s.error, file=sys.stderr)
            _terminate(s.proc, 2.0)
        finally:
            write_errors = []
            try:
                for pipe in (s.proc.stdout, s.proc.stdin):
                    try:
                        pipe.close()
                    except Exception as e:
                        print("[MeetingMind capture] closing helper pipe: %s" % e,
                              file=sys.stderr)
                for w in s.writers.values():
                    try:
                        w.close()           # every writer is closed, whatever one raises
                    except Exception as e:
                        write_errors.append("%s: %s" % (type(e).__name__, e))
            finally:
                print("[MeetingMind capture] timing for %s: %s"
                      % (s.meeting_id, s.timing_line()), file=self.log)
                with s.cond:
                    if write_errors and not s.error:
                        s.error = "could not finish the audio file: %s" % "; ".join(write_errors)
                    s.status = "dead"
                    s.cond.notify_all()

    def _on_event(self, s: _Session, ev: Dict) -> None:
        name = ev.get("event")
        with s.cond:
            if name in ("recording", "resumed"):
                s.status = "recording"
                if s.paused_at is not None:
                    s.paused_s += time.monotonic() - s.paused_at
                    s.paused_at = None
            elif name == "paused":
                s.status = "paused"
                s.paused_at = time.monotonic()
            elif name == "stopped":
                s.status = "stopped"
            elif name == "error":
                s.error = ev.get("message", "capture helper error")
                print("[MeetingMind capture] %s" % s.error, file=sys.stderr)
            s.cond.notify_all()
        if name == "device_changed":
            self._on_device_changed(s, ev)

    def _on_device_changed(self, s: _Session, ev: Dict) -> None:
        s.switches += 1
        try:
            if self.on_device_change is not None:
                # The key is the same for a repeat of this switch, so it is recorded once.
                self.on_device_change(s.meeting_id, "%d:%d" % (s.segment, s.switches),
                                      float(ev["lost_s"]), int(ev["attempts"]))
        except Exception as e:          # the record failed; the recording must go on
            print("[MeetingMind capture] could not record the device change for %s: %s: %s"
                  % (s.meeting_id, type(e).__name__, e), file=self.log)

    def _on_audio(self, s: _Session, source: str, pcm: bytes) -> None:
        s.first_audio.setdefault(source, time.monotonic())
        s.audio_bytes[source] = s.audio_bytes.get(source, 0) + len(pcm)
        w = s.writers.get(source)
        if w is None:
            path = segment_path(self.audio_dir, s.meeting_id, source, s.segment)
            w = EncryptedAudioWriter(path, self.keystore.get_or_create(), s.meeting_id,
                                     source, s.segment)
            s.writers[source] = w
        if source == "microphone" and not self._mic_kept(s.meeting_id):
            pcm = bytes(len(pcm))
        w.write(pcm)
        if self.on_audio is not None:
            try:
                self.on_audio(s.meeting_id, source, pcm)
            except Exception as e:
                n = self.listener_errors.get(s.meeting_id, 0) + 1
                self.listener_errors[s.meeting_id] = n
                if n == 1 or n % 100 == 0:          # logged, not once per 100 ms chunk
                    print("[MeetingMind capture] audio listener failed (%d so far) for %s: "
                          "%s: %s" % (n, s.meeting_id, type(e).__name__, e), file=self.log)

    def _mic_kept(self, meeting_id: str) -> bool:
        if self.keep_mic is None:
            return True
        try:
            return self.keep_mic(meeting_id) is True
        except Exception as e:          # cannot tell means not kept; the recording goes on
            n = self.mic_check_errors.get(meeting_id, 0) + 1
            self.mic_check_errors[meeting_id] = n
            if n == 1 or n % 100 == 0:
                print("[MeetingMind capture] mute check failed (%d so far) for %s, microphone "
                      "not kept: %s" % (n, meeting_id, type(e).__name__), file=self.log)
            return False

    def _wait_for(self, s: _Session, statuses: Sequence[str], timeout_s: float) -> bool:
        deadline = time.monotonic() + timeout_s
        with s.cond:
            while s.status not in statuses and s.status != "dead":
                left = deadline - time.monotonic()
                if left <= 0:
                    return False
                s.cond.wait(left)
            return s.status in statuses

    def _send(self, s: _Session, command: str) -> None:
        try:
            s.proc.stdin.write((command + "\n").encode("ascii"))
            s.proc.stdin.flush()
        except (BrokenPipeError, OSError, ValueError) as e:
            raise CaptureError("capture helper is gone (%s): %s" % (command, s.error or e))

    # ---- AudioCapture ------------------------------------------------------------------

    def start(self, meeting_id: str, sources: Sequence[str]) -> None:
        with self._lock:
            current = self._sessions.get(meeting_id)
            if current is not None and current.alive():
                if current.status == "recording":
                    return                        # idempotent: already recording
                if current.status == "paused":
                    raise CaptureError("capture is paused; resume it instead of starting")
                self._stop_session(current)       # a half-started helper: replace it
            elif current is not None:
                self._stop_session(current)       # a dead helper: reap it before replacing it
            try:
                self.keystore.get_or_create()     # no key, no recording
            except KeyStoreError as e:
                raise CaptureError(str(e))
            # Private even if the folder above it is not (only this user can list meetings).
            os.makedirs(self.audio_dir, mode=0o700, exist_ok=True)
            os.chmod(self.audio_dir, 0o700)
            segment = next_segment(self.audio_dir, meeting_id)
            try:
                proc = self._spawn([self.helper, "record", "--sources", ",".join(sources)])
            except OSError as e:
                raise CaptureError("cannot run the capture helper %s: %s" % (self.helper, e))
            s = _Session(meeting_id, proc, segment)
            s.reader = threading.Thread(target=self._read_frames, args=(s,), daemon=True,
                                        name="mmcapture-%s" % meeting_id)
            s.reader.start()
            self._sessions[meeting_id] = s
        if not self._wait_for(s, ("recording",), self.start_timeout_s):
            reason = s.error or ("helper exited" if s.status == "dead" else
                                 "no audio within %ss" % self.start_timeout_s)
            self._stop_session(s)
            raise CaptureError("capture did not start: %s" % reason)

    def pause(self, meeting_id: str) -> None:
        s = self._live(meeting_id)
        if s is None or s.status == "paused":
            return
        self._send(s, "pause")
        if not self._wait_for(s, ("paused",), self.command_timeout_s):
            raise CaptureError(self._why_not(s, "pause", self.command_timeout_s))

    def resume(self, meeting_id: str) -> None:
        s = self._live(meeting_id)
        if s is None:
            raise CaptureError("no capture to resume for %s" % meeting_id)
        if s.status == "recording":
            return
        self._send(s, "resume")
        if not self._wait_for(s, ("recording",), self.start_timeout_s):
            # Status is left as the helper last reported it (still paused), never invented.
            raise CaptureError(self._why_not(s, "resume", self.start_timeout_s))

    def _why_not(self, s: _Session, action: str, timeout_s: float) -> str:
        if s.status == "dead":
            return "capture did not %s: the helper exited (%s)" % (
                action, s.error or "exit code %s" % s.proc.poll())
        return "capture did not %s within %ss (helper status: %s)" % (
            action, timeout_s, s.status)

    def stop(self, meeting_id: str) -> None:
        s = self._sessions.get(meeting_id)
        if s is not None:
            self._stop_session(s)

    def _stop_session(self, s: _Session) -> None:
        if s.alive():
            try:
                self._send(s, "stop")
            except CaptureError as e:
                # Already exiting. Keep the reason; the wait below confirms it is gone.
                with s.cond:
                    s.error = s.error or str(e)
            if not self._wait_for(s, ("dead",), self.command_timeout_s):
                _terminate(s.proc, 2.0)
        _terminate(s.proc, 2.0)                   # no-op when it has exited
        if s.reader is not None:
            s.reader.join(self.command_timeout_s)

    def discard(self, meeting_id: str) -> None:
        """Not a meeting: stop and delete everything recorded for it."""
        self.stop(meeting_id)
        segment_path(self.audio_dir, meeting_id, "microphone", 1)   # validates the id
        folder = os.path.join(self.audio_dir, meeting_id)
        if os.path.isdir(folder):
            shutil.rmtree(folder)

    def state(self, meeting_id: str) -> str:
        s = self._sessions.get(meeting_id)
        if s is None or not s.alive():
            return STOPPED
        return {"recording": RECORDING, "paused": PAUSED}.get(s.status, STOPPED)

    def active(self) -> List[str]:
        return [m for m in list(self._sessions) if self.state(m) != STOPPED]

    def last_audio_at(self, meeting_id: str) -> Optional[str]:
        """STORY-010: when audio last reached the disk for this meeting (each second is flushed),
        so a crash gap starts where recording really stopped. None when nothing is there."""
        folder = os.path.join(self.audio_dir, meeting_id)
        try:
            times = [os.path.getmtime(os.path.join(folder, n)) for n in os.listdir(folder)
                     if n.endswith(".mma")]
        except FileNotFoundError:
            return None
        return format_ts(datetime.fromtimestamp(max(times), timezone.utc)) if times else None

    def last_error(self, meeting_id: str) -> Optional[str]:
        s = self._sessions.get(meeting_id)
        return s.error if s else None

    def _live(self, meeting_id: str) -> Optional[_Session]:
        s = self._sessions.get(meeting_id)
        return s if s is not None and s.alive() else None


def _read_exact(stream, n: int) -> Optional[bytes]:
    buf = bytearray()
    while len(buf) < n:
        chunk = stream.read(n - len(buf))
        if not chunk:
            return None
        buf.extend(chunk)
    return bytes(buf)


def _terminate(proc, grace_s: float) -> None:
    if proc.poll() is not None:
        return
    proc.terminate()
    try:
        proc.wait(grace_s)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait(grace_s)
