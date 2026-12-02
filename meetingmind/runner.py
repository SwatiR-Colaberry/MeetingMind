"""The process that runs MeetingMind: builds the real parts and calls Engine.tick() on a timer.

    python3 -m meetingmind run                 detect calls and capture them (Ctrl+C stops)
    python3 -m meetingmind record [--label X] [--platform discord] [--mic-only]
                                               record now, everyone has agreed (Ctrl+C stops)
    python3 -m meetingmind permissions [--request]
    python3 -m meetingmind export-wav FILE.mma OUT.wav    plain audio to listen to (NOT encrypted)
    python3 -m meetingmind delete MEETING-ID [--yes]       remove a meeting's recordings for good
    python3 -m meetingmind transcription-setup [--model auto|large-v3-turbo|small|base]

On quit, every meeting still capturing gets a "quit" gap starting at that moment
(Engine.shutdown), then every running capture is stopped. Started again during the same call,
MeetingMind resumes it and says so; otherwise the gap stays open until the meeting ends.
"""
import argparse
import getpass
import os
import signal
import sys
import threading
import traceback
from typing import Optional

from .adapters import (AudioActivityDetector, CaptureError, DetectorError, LogAlerts,
                       ProcessDetector)
from .audio_store import KeyringKeyStore, read_audio, write_wav
from .clock import SystemClock
from .engine import Engine
from .mac_capture import MacCapture
from . import delete_meeting, manual_record, transcription_settings
from .store import PLATFORMS, Store


def default_data_dir() -> str:
    return os.path.join(os.path.expanduser("~"), "Library", "Application Support", "MeetingMind")


def run_loop(engine, capture, store, interval_s: float, stop: threading.Event,
             max_ticks: Optional[int] = None, log=sys.stderr) -> int:
    """Ticks until stop is set. A failing tick is logged and written to the audit trail once
    per distinct error (not every few seconds), and the loop carries on."""
    ticks, last_error, recording = 0, None, set()
    try:
        while not stop.is_set() and (max_ticks is None or ticks < max_ticks):
            ticks += 1
            try:
                engine.tick()
                now = set(capture.active())
                for meeting_id in sorted(now - recording):
                    print("[MeetingMind] capture started for %s" % meeting_id, file=log)
                for meeting_id in sorted(recording - now):
                    print("[MeetingMind] capture stopped for %s" % meeting_id, file=log)
                recording = now
                if last_error is not None:
                    store.audit("engine.tick_recovered", "ok", detail={"after": last_error})
                    last_error = None
            except Exception as e:
                message = "%s: %s" % (type(e).__name__, e)
                print("[MeetingMind] tick failed: %s" % message, file=log)
                if message != last_error:
                    traceback.print_exc(file=log)
                    last_error = message
                    try:
                        store.audit("engine.tick_failed", "error", detail={"error": message})
                    except Exception as audit_error:
                        # The store itself may be what failed (disk full, locked): say so and
                        # keep running, so capture is still controlled.
                        print("[MeetingMind] could not write the failure to the audit trail: %s"
                              % audit_error, file=log)
            stop.wait(interval_s)
    finally:
        try:
            for meeting_id in engine.shutdown():
                print("[MeetingMind] %s: gap recorded from now (MeetingMind is quitting)"
                      % meeting_id, file=log)
        except Exception as e:
            print("[MeetingMind] could not record the quit in the audit trail: %s" % e, file=log)
            traceback.print_exc(file=log)
        for meeting_id in capture.active():
            print("[MeetingMind] stopping capture for %s (MeetingMind is quitting)" % meeting_id,
                  file=log)
            capture.stop(meeting_id)
    return ticks


def _capture(data_dir: str, helper: Optional[str]) -> MacCapture:
    if sys.platform != "darwin":
        raise SystemExit("Only macOS capture exists so far (docs/decisions/STORY-001-mac-capture.md).")
    return MacCapture(os.path.join(data_dir, "audio"), KeyringKeyStore(), helper=helper)


def choose_detector(helper: str, log=sys.stderr, open_calls=None):
    """Microphone-use detection where the helper supports it (macOS 14+), with Zoom's in-call
    process as a second sign; otherwise the process list alone, which cannot see a call start
    in Discord, Teams or a browser. Says which one it picked."""
    mic = AudioActivityDetector(helper, processes=ProcessDetector(), open_calls=open_calls)
    try:
        mic.poll()
    except DetectorError as e:
        print("[MeetingMind] call detection by microphone use unavailable (%s); using the"
              " process list, which sees only Zoom calls start" % e, file=log)
        return ProcessDetector()
    print("[MeetingMind] call detection: microphone use by call apps and browsers", file=log)
    return mic


def cmd_run(a) -> int:
    os.makedirs(a.data_dir, mode=0o700, exist_ok=True)
    capture = _capture(a.data_dir, a.helper)
    print("[MeetingMind] reading the audio key (macOS may ask to allow Keychain access)",
          file=sys.stderr)
    capture.prepare()
    perms = capture.permissions()
    print("[MeetingMind] permissions: %s" % perms, file=sys.stderr)
    store = Store(os.path.join(a.data_dir, "meetingmind.db"), SystemClock())
    open_calls = {m["platform"]: m["call_id"] for m in store.open_meetings()}
    engine = Engine(store, choose_detector(capture.helper, open_calls=open_calls), capture,
                    LogAlerts())
    stop = threading.Event()
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, lambda *_: stop.set())
    print("[MeetingMind] watching for calls every %ss; Ctrl+C to quit" % a.interval,
          file=sys.stderr)
    try:
        run_loop(engine, capture, store, a.interval, stop)
    finally:
        store.close()
    return 0


def cmd_record(a) -> int:
    os.makedirs(a.data_dir, mode=0o700, exist_ok=True)
    capture = _capture(a.data_dir, a.helper)
    print("[MeetingMind] reading the audio key (macOS may ask to allow Keychain access)",
          file=sys.stderr)
    capture.prepare()
    store = Store(os.path.join(a.data_dir, "meetingmind.db"), SystemClock())
    stop = threading.Event()
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, lambda *_: stop.set())
    try:
        ended = manual_record.record(store, capture, stop,
                                     sources=manual_record.sources_for(a.mic_only),
                                     platform=a.platform, label=a.label)
    except CaptureError as e:
        print("[MeetingMind] NOT RECORDING: %s" % e, file=sys.stderr)
        return 1
    finally:
        store.close()
    print("audio: %s" % os.path.join(a.data_dir, "audio", ended["id"]))
    return 0


def cmd_permissions(a) -> int:
    capture = _capture(a.data_dir, a.helper)
    perms = capture.request_permissions() if a.request else capture.permissions()
    print(perms)
    return 0


def cmd_export_wav(a) -> int:
    header, pcm, truncated = read_audio(a.file, KeyringKeyStore().get_or_create())
    write_wav(pcm, a.out, header.get("sample_rate", 16000))
    print("wrote %s: %.1f s of %s audio%s (NOT encrypted)"
          % (a.out, len(pcm) / 32000.0, header.get("source"),
             ", last second cut off by a crash" if truncated else ""))
    return 0


def cmd_delete(a, ask=input) -> int:
    db = os.path.join(a.data_dir, "meetingmind.db")
    if not os.path.exists(db):
        print("no MeetingMind data in %s" % a.data_dir, file=sys.stderr)
        return 1
    audio_dir = os.path.join(a.data_dir, "audio")
    store = Store(db, SystemClock())
    try:
        try:
            m = delete_meeting.describe(store, audio_dir, a.meeting_id)
        except ValueError as e:
            print("[MeetingMind] %s" % e, file=sys.stderr)
            return 1
        if m is None:
            print("[MeetingMind] no meeting %s" % a.meeting_id, file=sys.stderr)
            return 1
        if m["status"] == "deleted" and m["files"] == 0:
            print("[MeetingMind] meeting %s was already deleted; nothing to do" % m["id"])
            return 0
        print("Meeting %s: %s, started %s, %s s, %d recording file(s)."
              % (m["id"], m["platform"], m["started_at"], m["duration_s"], m["files"]))
        if not a.yes:
            answer = ask("Type 'delete' to remove its recordings permanently: ")
            if answer.strip() != "delete":
                print("[MeetingMind] not deleted")
                return 1
        try:
            _, _, files = delete_meeting.delete_meeting(store, audio_dir, a.meeting_id,
                                                        getpass.getuser())
        except (ValueError, delete_meeting.DeleteError) as e:
            print("[MeetingMind] NOT DELETED: %s" % e, file=sys.stderr)
            return 1
    finally:
        store.close()
    print("[MeetingMind] deleted meeting %s: %d recording file(s) removed" % (a.meeting_id, files))
    return 0


def cmd_transcription_setup(a) -> int:
    os.makedirs(a.data_dir, mode=0o700, exist_ok=True)
    if a.model is not None:
        store = Store(os.path.join(a.data_dir, "meetingmind.db"), SystemClock())
        try:
            _, changed = transcription_settings.save_model(a.data_dir, a.model, store)
        finally:
            store.close()
        print("model set to %s" % a.model if changed else "model already %s" % a.model)
    print(transcription_settings.report(a.data_dir))
    return 0


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog="python3 -m meetingmind")
    p.add_argument("--data-dir", default=default_data_dir())
    p.add_argument("--helper", default=None, help="path to mmcapture (default build/mmcapture)")
    sub = p.add_subparsers(dest="command", required=True)
    r = sub.add_parser("run")
    r.add_argument("--interval", type=float, default=2.0)
    r.set_defaults(func=cmd_run)
    m = sub.add_parser("record", help="record now; only when everyone on the call agreed")
    m.add_argument("--label", default=None, help="a name for this recording")
    m.add_argument("--platform", default="discord", choices=PLATFORMS)
    m.add_argument("--mic-only", action="store_true", help="record only your microphone")
    m.set_defaults(func=cmd_record)
    q = sub.add_parser("permissions")
    q.add_argument("--request", action="store_true", help="show the macOS prompts")
    q.set_defaults(func=cmd_permissions)
    x = sub.add_parser("export-wav")
    x.add_argument("file")
    x.add_argument("out")
    x.set_defaults(func=cmd_export_wav)
    d = sub.add_parser("delete", help="remove a meeting's recordings permanently")
    d.add_argument("meeting_id")
    d.add_argument("--yes", action="store_true", help="do not ask to confirm")
    d.set_defaults(func=cmd_delete)
    t = sub.add_parser("transcription-setup", help="show or set the on-device Whisper model")
    t.add_argument("--model", default=None,
                   choices=[transcription_settings.AUTO] + transcription_settings.MODEL_NAMES)
    t.set_defaults(func=cmd_transcription_setup)
    a = p.parse_args(argv)
    return a.func(a)
