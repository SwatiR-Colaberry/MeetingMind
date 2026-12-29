"""The process that runs MeetingMind: builds the real parts and calls Engine.tick() on a timer.

    python3 -m meetingmind run                 detect calls and capture them (Ctrl+C stops)
    python3 -m meetingmind record [--label X] [--platform discord] [--mic-only]
                                               record now, everyone has agreed (Ctrl+C stops)
    python3 -m meetingmind permissions [--request] [--json]
    python3 -m meetingmind export-wav FILE.mma OUT.wav    plain audio to listen to (NOT encrypted)
    python3 -m meetingmind delete MEETING-ID [--yes]       remove a meeting's recordings for good
    python3 -m meetingmind review MEETING-ID [--idle-minutes 30]
                                               Meeting Details in the browser: replay, correct
    python3 -m meetingmind transcription-setup [--model auto|large-v3-turbo|small|base]
    python3 -m meetingmind diarizer-setup              is the speaker diarizer installed (never downloads)
    python3 -m meetingmind autostart on|off|status [--app PATH]   start in the menu bar at login
    python3 -m meetingmind transcribe [MEETING-ID]     transcripts for ended meetings that lack one
    python3 -m meetingmind history [--json]            every meeting and where its transcript is
    python3 -m meetingmind merge FIRST SECOND          one call that became two meetings (--undo PART)

On quit, every meeting still capturing gets a "quit" gap starting at that moment
(Engine.shutdown), then every running capture is stopped. Started again during the same call,
MeetingMind resumes it and says so; otherwise the gap stays open until the meeting ends.
"""
import argparse
import functools
import getpass
import json
import os
import signal
import sys
import threading
from queue import SimpleQueue
import traceback
import webbrowser
from typing import Callable, Dict, List, Optional

from .call_codes import CallCodeReader
from .device_log import DeviceLog, record_switch
from .adapters import (AudioActivityDetector, CaptureError, DetectorError,
                       ProcessDetector)
from .audio_store import KeyringKeyStore, read_audio, write_wav
from .clock import SystemClock
from .engine import Engine, Settings
from .indicator import Indicator, current_state, indicator_path
from .mac_capture import MacCapture
from .live_session import TranscribingCapture, default_factory
from .notify import Notifier, outbox_dir
from . import (audio_enhance, autostart, data_processing, delete_meeting, diarizer_setup,
               mic_status,
               discord_auth, discord_mute, key_reminder, manual_record, post_meeting, review_server, transcript,
               transcription_settings, user_requests)
from .store import PLATFORMS, Store


def default_data_dir() -> str:
    return os.path.join(os.path.expanduser("~"), "Library", "Application Support", "MeetingMind")


def run_loop(engine, capture, store, interval_s: float, stop: threading.Event,
             max_ticks: Optional[int] = None, log=sys.stderr,
             parent_alive: Optional[Callable[[], bool]] = None,
             show_state: Optional[Callable[[], None]] = None,
             handle_requests: Optional[Callable[[], None]] = None) -> int:
    """Ticks until stop is set. A failing tick is logged and written to the audit trail once
    per distinct error (not every few seconds), and the loop carries on.

    parent_alive, when given, is checked before every tick. Once it says False the loop
    stops exactly as on Ctrl+C. The menu-bar app uses it (run --parent-pid): if the app dies,
    its icon is gone, and the watcher must not go on detecting and recording unseen.

    show_state, when given, publishes the activity indicator (STORY-004) after every tick,
    whether the tick worked or not, and once more after capture is stopped on the way out, so
    the file never keeps saying "recording" after a clean quit.

    handle_requests, when given, acts on the menu-bar app's requests (Stop recording) just
    before every tick; a failure there is handled like a failing tick."""
    ticks, last_error, recording = 0, None, set()
    last_show_error = [None]

    def show() -> None:
        # A failure here is logged (once per distinct error) and the loop goes on: stopping
        # capture over a status file would be worse, and the app shows a stale file as
        # "state unknown", never as "off".
        if show_state is None:
            return
        try:
            show_state()
            last_show_error[0] = None
        except Exception as e:
            message = "%s: %s" % (type(e).__name__, e)
            if message != last_show_error[0]:
                last_show_error[0] = message
                print("[MeetingMind] could not update the indicator: %s" % message, file=log)
                try:
                    store.audit("indicator.publish_failed", "error", detail={"error": message})
                except Exception as audit_error:
                    print("[MeetingMind] could not write that to the audit trail: %s"
                          % audit_error, file=log)

    try:
        while not stop.is_set() and (max_ticks is None or ticks < max_ticks):
            if parent_alive is not None and not parent_alive():
                print("[MeetingMind] parent gone: the menu-bar app is no longer running; "
                      "stopping", file=log)
                try:
                    store.audit("app.parent_gone", "error",
                                detail={"reason": "menu-bar app no longer running"})
                except Exception as audit_error:
                    print("[MeetingMind] could not write parent_gone to the audit trail: %s"
                          % audit_error, file=log)
                break
            ticks += 1
            try:
                if handle_requests is not None:
                    handle_requests()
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
            show()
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
        show()
    return ticks


def _mic_not_kept(meeting_id: str) -> bool:
    return False


def _mute_rule(platform: str, mic_only: bool):
    """STORY-L08: (the keep_mic check for capture, the Discord reader to start and stop or None).
    Only my voice (a room meeting) has no mute button to follow. A Discord call follows Discord.
    Any other app cannot be read yet, so the microphone is not kept."""
    if mic_only:
        return None, None
    if platform != "discord":
        print("[MeetingMind] microphone not kept: the mute state of this app cannot be read; "
              "call audio is still recorded", file=sys.stderr)
        return _mic_not_kept, None
    sign_in = discord_auth.SignIn()

    def get_token():            # asked before each connection, so a later sign-in is picked up
        token = sign_in.get_token()
        if token:
            follower.client_id = sign_in.store.load()["client_id"]
        return token
    follower = discord_mute.DiscordMute("", get_token)
    return (lambda meeting_id: follower.keep_mic()), follower


def _mic_status(data_dir: str, state) -> mic_status.MicStatus:
    return mic_status.MicStatus(
        data_dir, state,
        lambda: Store(os.path.join(data_dir, "meetingmind.db"), SystemClock()),
        lambda store: Notifier(store, outbox_dir(data_dir)))


def _capture(data_dir: str, helper: Optional[str]) -> MacCapture:
    if sys.platform != "darwin":
        raise SystemExit("Only macOS capture exists so far (docs/decisions/STORY-001-mac-capture.md).")
    on_device_change = functools.partial(       # STORY-011: the watcher and "record" alike
        record_switch, lambda: Store(os.path.join(data_dir, "meetingmind.db"), SystemClock()),
        outbox=outbox_dir(data_dir))
    # Not kept unless the command says otherwise.
    return MacCapture(os.path.join(data_dir, "audio"), KeyringKeyStore(), helper=helper,
                      on_device_change=on_device_change, keep_mic=_mic_not_kept)


def _with_transcription(capture, data_dir: str) -> TranscribingCapture:
    """Every captured meeting is transcribed live on this computer (STORY-006)."""
    db = os.path.join(data_dir, "meetingmind.db")

    def store_factory():
        return Store(db, SystemClock())
    return TranscribingCapture(capture, data_dir, store_factory,
                               default_factory(data_dir, store_factory))


def choose_detector(helper: str, log=sys.stderr, open_calls=None, grace_for=None,
                    open_codes=None):
    """Microphone-use detection where the helper supports it (macOS 14+), with Zoom's in-call
    process as a second sign; otherwise the process list alone, which cannot see a call start
    in Discord, Teams or a browser. Says which one it picked."""
    mic = AudioActivityDetector(helper, processes=ProcessDetector(), open_calls=open_calls,
                                grace_for=grace_for, codes=CallCodeReader(helper),
                                open_codes=open_codes)
    try:
        mic.poll()
    except DetectorError as e:
        print("[MeetingMind] call detection by microphone use unavailable (%s); using the"
              " process list, which sees only Zoom calls start" % e, file=log)
        return ProcessDetector()
    print("[MeetingMind] call detection: microphone use by call apps and browsers", file=log)
    return mic


STARTUP_MODES = ("manual", "automatic")


def parent_check(parent_pid: Optional[int], getppid=os.getppid) -> Optional[Callable[[], bool]]:
    """True while the process that started us is still our parent. When a parent dies, macOS
    hands its children to launchd, so getppid() changes; that is the signal to stop."""
    if parent_pid is None:
        return None
    return lambda: getppid() == parent_pid


def watch_parent(parent_alive: Optional[Callable[[], bool]], stop: threading.Event,
                 every_s: float = 1.0, log=sys.stderr) -> Optional[threading.Thread]:
    """For record --parent-pid: set stop once the menu-bar app is gone, so a recording started
    from its menu never goes on without its icon (the same rule as the watcher)."""
    if parent_alive is None:
        return None

    def check() -> None:
        while not stop.wait(every_s):
            if not parent_alive():
                print("[MeetingMind] parent gone: the menu-bar app is no longer running; "
                      "stopping the recording", file=log)
                stop.set()

    t = threading.Thread(target=check, name="parent-watch", daemon=True)
    t.start()
    return t


def log_startup(store, mode: str, log=None) -> None:
    """One app.started line per launch, saying how it was started (STORY-002 trust criterion).
    "automatic" only comes from the login LaunchAgent (autostart.py); anything else is manual.
    Every launch is a real event, so this is deliberately not deduplicated."""
    if mode not in STARTUP_MODES:
        raise ValueError("startup mode must be one of %s" % ", ".join(STARTUP_MODES))
    store.audit("app.started", "ok", None, {"startup": mode, "pid": os.getpid()})
    print("[MeetingMind] started (%s)" % mode, file=log or sys.stderr)


ELSEWHERE_TEXT = {
    "stop": "Still recording: this recording was started with the record command. Stop it "
            "there with Ctrl+C.",
    "pause": "Not paused: this recording was started with the record command, and the menu "
             "cannot pause it. Ctrl+C there stops it.",
}


def handle_requests(engine, store, data_dir: str, log=sys.stderr, now=None) -> List[Dict]:
    """Acts on the menu-bar app's requests: stop (Q3), pause and resume (Q7). Each one gets one
    audit line (keyed by its id) naming the meetings it acted on, which may be none."""
    done = []
    for req in user_requests.take_requests(data_dir, store, now=now, log=log):
        action = req["action"]
        failed: List[Dict] = []
        if action == "stop":
            key, acted = "ended", engine.stop_by_user()
        elif action == "pause":
            key, acted = "paused", engine.pause_by_user()
        else:
            key, (acted, failed) = "resumed", engine.resume_by_user()
        print("[MeetingMind] %s recording chosen in the menu: %s"
              % (action.capitalize(), "%s %s" % (key, ", ".join(acted)) if acted
                 else "no detected call to act on"), file=log)
        for f in failed:
            print("[MeetingMind] resume failed for %s: %s" % (f["meeting_id"], f["error"]),
                  file=log)
        # A recording run by `meetingmind record` in a terminal is another process: the
        # watcher cannot stop or pause it. The user is told so, never left believing it did.
        elsewhere = ([m["id"] for m in store.open_meetings() if manual_record.is_manual(m)]
                     if action in ELSEWHERE_TEXT else [])
        for mid in elsewhere:
            print("[MeetingMind] not acted on: %s is recorded by a `record` command" % mid,
                  file=log)
            engine.alerts.show(mid, "recorded_elsewhere", ELSEWHERE_TEXT[action])
        detail = {"id": req["id"], "requested_at": req["requested_at"], key: acted,
                  "not_%s" % key: elsewhere}
        if failed:
            detail["failed"] = failed
        store.audit("user.%s_requested" % action, "error" if failed else "ok", detail=detail,
                    event_key="request:%s" % req["id"])
        result = {"id": req["id"], "action": action, key: acted}
        if failed:
            result["failed"] = failed
        done.append(result)
    return done


def _post_meeting(data_dir: str, keystore, is_busy=None) -> post_meeting.PostMeeting:
    """STORY-008: the after-the-call job, with its own store (call on the thread that uses it)."""
    store = Store(os.path.join(data_dir, "meetingmind.db"), SystemClock())
    return post_meeting.PostMeeting(store, data_dir, keystore,
                                    notifier=Notifier(store, outbox_dir(data_dir)),
                                    is_busy=is_busy)


def post_meeting_worker(data_dir: str, capture) -> post_meeting.Worker:
    def make_job():
        job = _post_meeting(data_dir, capture.keystore, is_busy=capture.busy)
        return job, job.store.close
    return post_meeting.Worker(make_job).start()


def cmd_run(a) -> int:
    os.makedirs(a.data_dir, mode=0o700, exist_ok=True)
    store = Store(os.path.join(a.data_dir, "meetingmind.db"), SystemClock())
    capture = None
    worker = None
    mic = None
    try:
        # First, so a start that fails later (Keychain, permissions) is still on record.
        log_startup(store, a.startup)
        mac = _capture(a.data_dir, a.helper)
        # STORY-L08: a detected call is an app we cannot read (Discord is never detected, see
        # Settings.excluded_apps): the mic is not kept, and that is logged, shown and warned.
        mic = _mic_status(a.data_dir, lambda: (False, mic_status.UNSUPPORTED))
        mac.keep_mic = mic.keep_mic
        capture = _with_transcription(mac, a.data_dir)
        print("[MeetingMind] reading the audio key (macOS may ask to allow Keychain access)",
              file=sys.stderr)
        capture.prepare()
        perms = capture.permissions()
        print("[MeetingMind] permissions: %s" % perms, file=sys.stderr)
        # STORY-L05: tell a new user once that the key needs a backup (never creates a key)
        key_reminder.remind_if_needed(store, Notifier(store, outbox_dir(a.data_dir)),
                                      capture.keystore)
        open_calls = {m["platform"]: m["call_id"] for m in store.open_meetings()
                      if not manual_record.is_manual(m)}
        open_codes = {m["platform"]: store.call_code(m["id"]) for m in store.open_meetings()
                      if not manual_record.is_manual(m) and store.call_code(m["id"])}
        settings = Settings()
        detector = choose_detector(capture.helper, open_calls=open_calls,
                                   grace_for=settings.end_delay_s, open_codes=open_codes)
        engine = Engine(store, detector, capture, Notifier(store, outbox_dir(a.data_dir)),
                        settings)
        stop = threading.Event()
        for sig in (signal.SIGINT, signal.SIGTERM):
            signal.signal(sig, lambda *_: stop.set())
        print("[MeetingMind] watching for calls every %ss; Ctrl+C to quit" % a.interval,
              file=sys.stderr)
        indicator = Indicator(store, indicator_path(a.data_dir))
        worker = post_meeting_worker(a.data_dir, capture)
        mic.start()
        devices = DeviceLog(store, mac.list_devices)                    # STORY-011

        def before_tick() -> None:
            devices.check()
            manual_record.close_abandoned(store, capture, a.data_dir)    # STORY-010
            handle_requests(engine, store, a.data_dir)

        run_loop(engine, capture, store, a.interval, stop,
                 parent_alive=parent_check(a.parent_pid),
                 show_state=lambda: indicator.publish(
                     current_state(store, capture, a.data_dir),
                     calls_using_mic=getattr(detector, "mic_platforms", None)),
                 handle_requests=before_tick)
    finally:
        if worker is not None:
            worker.stop()
        if capture is not None:
            capture.close()                 # wait for the last transcripts to be saved
        if mic is not None:
            mic.stop()                      # after capture, so every change is audited
        store.close()
    return 0


def pause_resume_signals() -> SimpleQueue:
    """The menu-bar app pauses and resumes its own recording with SIGUSR1 / SIGUSR2 (STORY-046,
    Q7); in a terminal: kill -USR1 / -USR2 <pid>. Each signal puts "pause" or "resume" on the
    queue the record loop reads (SimpleQueue.put is safe in a signal handler)."""
    requests: SimpleQueue = SimpleQueue()
    signal.signal(signal.SIGUSR1, lambda *_: requests.put("pause"))
    signal.signal(signal.SIGUSR2, lambda *_: requests.put("resume"))
    return requests


def cmd_discord_setup(a, sign_in=None) -> int:
    """STORY-L08. Running it again when already signed in asks nothing and changes nothing."""
    sign_in = sign_in or discord_auth.SignIn()
    os.makedirs(a.data_dir, mode=0o700, exist_ok=True)
    store = Store(os.path.join(a.data_dir, "meetingmind.db"), SystemClock())
    try:
        record = sign_in.store.load()
        if record.get("access_token") and not a.again:
            sign_in.get_token()                 # renews it if it is about to run out
            print("Already signed in to Discord.")
            return 0
        if a.credentials:
            with open(a.credentials) as f:
                record = json.load(f)
        client_id = record.get("client_id") or input("Discord client ID: ").strip()
        secret = record.get("client_secret") or getpass.getpass("Discord client secret: ").strip()
        print("Approve MeetingMind in the pop-up in Discord (2 minutes).")
        sign_in.approve(client_id, secret)
        store.audit("discord.sign_in", "ok")
        print("Signed in. The sign-in is kept in the Keychain.")
        return 0
    except (discord_mute.Unavailable, OSError, ValueError, AttributeError, EOFError) as e:
        reason = str(e) if isinstance(e, discord_mute.Unavailable) else type(e).__name__
        store.audit("discord.sign_in", "error", None, {"reason": reason})
        print("[MeetingMind] not signed in to Discord: %s" % reason, file=sys.stderr)
        return 1
    finally:
        store.close()


def cmd_record(a) -> int:
    os.makedirs(a.data_dir, mode=0o700, exist_ok=True)
    mac = _capture(a.data_dir, a.helper)
    mac.keep_mic, follower = _mute_rule(a.platform, a.mic_only)
    mic = None
    if mac.keep_mic is not None:            # STORY-L08: show and log what is done with the mic
        mic = _mic_status(
            a.data_dir,
            follower.state if follower else lambda: (False, mic_status.UNSUPPORTED))
        mac.keep_mic = mic.keep_mic
    capture = _with_transcription(mac, a.data_dir)
    print("[MeetingMind] reading the audio key (macOS may ask to allow Keychain access)",
          file=sys.stderr)
    capture.prepare()
    store = Store(os.path.join(a.data_dir, "meetingmind.db"), SystemClock())
    stop = threading.Event()
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, lambda *_: stop.set())
    requests = pause_resume_signals()
    watch_parent(parent_check(a.parent_pid), stop)
    try:
        if follower is not None:
            follower.start()
        if mic is not None:
            mic.start()
        ended = manual_record.record(store, capture, stop,
                                     sources=manual_record.sources_for(a.mic_only),
                                     platform=a.platform, label=a.label,
                                     data_dir=a.data_dir, requests=requests,
                                     alerts=Notifier(store, outbox_dir(a.data_dir)))
    except CaptureError as e:
        print("[MeetingMind] NOT RECORDING: %s" % e, file=sys.stderr)
        return 1
    finally:
        if mic is not None:
            mic.stop()                      # before the reader, so "stopped" is not logged
        if follower is not None:
            follower.stop()
        capture.close()                     # wait for the transcript to be saved
        store.close()
    print("audio: %s" % os.path.join(a.data_dir, "audio", ended["id"]))
    job = _post_meeting(a.data_dir, capture.keystore, is_busy=lambda _id: False)  # closed above
    try:
        result = job.process(ended["id"])   # STORY-008: no live transcript -> made now
    finally:
        job.store.close()
    print("transcript: %s" % result["status"])
    # "busy": the running app holds this meeting's lock and is finishing it.
    return 0 if result["status"] in ("ready", "generated", "skipped", "busy") else 1


def cmd_transcribe(a) -> int:
    """Transcripts for ended meetings that have none yet (STORY-008). The running app does this
    by itself; this is for when it is not running, or to see what happens."""
    job = _post_meeting(a.data_dir, KeyringKeyStore())
    try:
        ids = [a.meeting_id] if a.meeting_id else [m["id"] for m in post_meeting.pending(job.store)]
        if not ids:
            print("Every ended meeting already has its transcript.")
        worst = 0
        for mid in ids:
            result = job.process(mid)
            print("%s: %s%s" % (mid, result["status"],
                                " (%s)" % result["error"] if "error" in result else ""))
            if result["status"] in ("failed", "gave_up"):
                worst = 1
        return worst
    finally:
        job.store.close()


def cmd_merge(a) -> int:
    """STORY-L01: one call that became two meetings (left and rejoined where no meeting code
    could tell): link the later one to the earlier one. --undo makes it its own meeting again."""
    store = Store(os.path.join(a.data_dir, "meetingmind.db"), SystemClock())
    try:
        if a.undo:
            if not store.unmerge(a.first, "the user, from the merge command"):
                print("meeting %s is not merged into another" % a.first, file=sys.stderr)
                return 1
            print("meeting %s is its own meeting again" % a.first)
            return 0
        if a.second is None:
            print("give two meetings: the earlier one, then the later one", file=sys.stderr)
            return 2
        try:
            entry, created = store.merge_meetings(a.first, a.second,
                                                  "the user, from the merge command")
        except (KeyError, ValueError) as e:
            print("not merged: %s" % (e.args[0] if e.args else e), file=sys.stderr)
            return 1
        print(("merged: %s is now part of %s (rejoined after %d s)" if created else
               "already merged: %s is part of %s (rejoined after %d s)")
              % (a.second, a.first, entry["detail"]["away_s"]))
        return 0
    finally:
        store.close()


def cmd_history(a) -> int:
    store = Store(os.path.join(a.data_dir, "meetingmind.db"), SystemClock())
    try:
        rows = post_meeting.history(store, a.data_dir)
    finally:
        store.close()
    print(json.dumps(rows) if a.json else post_meeting.render_history(rows))
    return 0


def cmd_permissions(a) -> int:
    """--json: one line, {"microphone": ..., "system_audio": ...} with granted, denied or
    unsupported. The menu-bar app reads it. If the helper cannot answer, exit 1 and print
    nothing on stdout, so no caller mistakes silence for "granted"."""
    capture = _capture(a.data_dir, a.helper)
    try:
        perms = capture.request_permissions() if a.request else capture.permissions()
    except CaptureError as e:
        print("[MeetingMind] cannot check permissions: %s" % e, file=sys.stderr)
        return 1
    print(json.dumps(perms, sort_keys=True) if a.json else perms)
    return 0


def latest_live_meeting(data_dir: str) -> Optional[str]:
    """The meeting whose working transcript changed most recently, if any is being written."""
    folder = os.path.join(data_dir, "transcripts")
    try:
        names = [n for n in os.listdir(folder) if n.endswith(".live.json")]
    except FileNotFoundError:
        return None
    times = {}
    for n in names:
        try:
            times[n] = os.path.getmtime(os.path.join(folder, n))
        except FileNotFoundError:
            continue                    # that meeting was just saved; its working copy is gone
    if not times:
        return None
    newest = max(times, key=times.get)
    return newest[:-len(".live.json")]


def follow_live(data_dir: str, meeting_id: str, out=None, poll_s: float = 0.5,
                stop: Optional[threading.Event] = None, wait_s: float = 60.0) -> int:
    """Print the meeting's transcript lines as they appear; return when it is saved.
    Lines print as they arrive; the saved file is the ordered record."""
    from .live_transcriber import live_path
    from . import transcript
    out = out or sys.stdout
    stop = stop or threading.Event()
    shown = set()
    live, final = live_path(data_dir, meeting_id), transcript.transcript_path(data_dir, meeting_id)
    waited = 0.0

    def show(segments):
        for seg in transcript.merge(segments):
            if seg not in shown:
                shown.add(seg)
                print(transcript.render_line(seg), file=out, flush=True)

    while not stop.is_set():
        if os.path.exists(live):
            waited = 0.0
            try:
                show(transcript.load(live)[1])
            except (ValueError, KeyError, OSError) as e:
                # being replaced right now, or damaged: say so, try again next poll
                print("[MeetingMind] working transcript not readable yet: %s" % e,
                      file=sys.stderr)
        elif os.path.exists(final):
            show(transcript.load(final)[1])
            print("-- transcript saved: %s" % final, file=out, flush=True)
            return 0
        else:
            waited += poll_s
            if waited >= wait_s:
                print("no transcript for %s after %ss" % (meeting_id, wait_s), file=sys.stderr)
                return 1
        stop.wait(poll_s)
    return 0


def cmd_live(a) -> int:
    meeting_id = a.meeting or latest_live_meeting(a.data_dir)
    if meeting_id is None:
        print("no meeting is being transcribed right now", file=sys.stderr)
        return 1
    stop = threading.Event()
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, lambda *_: stop.set())
    print("-- live transcript of %s (Ctrl+C to stop watching)" % meeting_id)
    return follow_live(a.data_dir, meeting_id, stop=stop)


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
        if m["status"] == "deleted" and m["files"] == 0 and m["transcripts"] == 0:
            print("[MeetingMind] meeting %s was already deleted; nothing to do" % m["id"])
            return 0
        print("Meeting %s: %s, started %s, %s s, %d recording file(s), %d transcript file(s)."
              % (m["id"], m["platform"], m["started_at"], m["duration_s"], m["files"],
                 m["transcripts"]))
        if not a.yes:
            answer = ask("Type 'delete' to remove its recordings and transcript permanently: ")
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


REVIEW_IDLE_MINUTES = 30.0


def _positive_minutes(value: str) -> float:
    try:
        minutes = float(value)
    except ValueError:
        raise argparse.ArgumentTypeError("%r is not a number of minutes" % value)
    if not minutes > 0 or minutes == float("inf"):
        raise argparse.ArgumentTypeError("give a number of minutes above 0")
    return minutes


def cmd_encrypt_transcripts(a) -> int:
    """STORY-009: encrypt transcripts saved before encryption existed. Dry run unless --apply."""
    import time
    from . import encrypt_existing
    store = Store(os.path.join(a.data_dir, "meetingmind.db"), SystemClock())
    try:
        r = encrypt_existing.run(a.data_dir, store, a.apply, time.time())
    finally:
        store.close()
    verb = "encrypted" if a.apply else "would encrypt"
    print("[MeetingMind] %s %d transcript(s); %d already encrypted; %d left alone; %d failed"
          % (verb, r["converted"] if a.apply else r["would_convert"], r["already_encrypted"],
             len(r["skipped"]), len(r["failed"])))
    for s in r["skipped"]:
        print("  left alone: %s (%s)" % (s["file"], s["why"]))
    for f in r["failed"]:
        print("  FAILED: %s (%s); the plain file is unchanged" % (f["file"], f["error"]))
    if not a.apply and r["would_convert"]:
        print("  Nothing was changed. Run again with --apply to encrypt them.")
    return 1 if r["failed"] else 0


def cmd_export_transcript(a) -> int:
    """STORY-009: write one meeting's transcript to a plain, UNENCRYPTED file the user chose."""
    from . import export_transcript
    store = Store(os.path.join(a.data_dir, "meetingmind.db"), SystemClock())
    try:
        r = export_transcript.run(a.data_dir, store, a.meeting_id, a.out, a.format, a.force)
    except export_transcript.ExportError as e:
        print("[MeetingMind] not exported: %s" % e, file=sys.stderr)
        return 1
    finally:
        store.close()
    print("[MeetingMind] wrote %d line(s) to %s" % (r["segments"], a.out))
    print("  WARNING: this copy is NOT encrypted. Anyone who can open that file can read the "
          "meeting. Delete it when you are done.")
    return 0


def cmd_key_status(a, keystore=None) -> int:
    """STORY-L03: is the encryption key there, and does it open saved files? Read-only."""
    from . import key_status
    from .audio_store import KeyStoreError
    try:
        r = key_status.check(a.data_dir, os.path.join(a.data_dir, "audio"),
                             keystore or KeyringKeyStore())
    except KeyStoreError as e:
        print("[MeetingMind] cannot check the key: %s" % e, file=sys.stderr)
        return 1
    print("\n".join(key_status.lines(r)))
    return 0 if r["ok"] else 1


def cmd_key_backup(a, keystore=None) -> int:
    """STORY-L03: show the recovery key once, on this terminal only."""
    from . import key_backup
    from .audio_store import KeyStoreError
    store = Store(os.path.join(a.data_dir, "meetingmind.db"), SystemClock())
    try:
        return key_backup.show(a.data_dir, os.path.join(a.data_dir, "audio"),
                               keystore or KeyringKeyStore(), store, sys.stdout, sys.stdin)
    except KeyStoreError as e:
        print("[MeetingMind] cannot read the key: %s" % e, file=sys.stderr)
        return 1
    finally:
        store.close()


def cmd_key_restore(a, keystore=None, ask=None) -> int:
    """STORY-L03: put the key back from the recovery phrase (typed, hidden)."""
    import getpass
    from . import key_backup
    from .audio_store import KeyStoreError
    store = Store(os.path.join(a.data_dir, "meetingmind.db"), SystemClock())
    try:
        return key_backup.restore(
            a.data_dir, os.path.join(a.data_dir, "audio"), keystore or KeyringKeyStore(), store,
            sys.stdout, sys.stdin,
            ask or (lambda: getpass.getpass("Recovery key (typing is hidden): ")), a.replace)
    except KeyStoreError as e:
        print("[MeetingMind] cannot use the key store: %s" % e, file=sys.stderr)
        return 1
    finally:
        store.close()


def cmd_review(a, open_url=None, keystore=None, stop=None) -> int:
    """Meeting Details (STORY-007): open one meeting's transcript in the browser to replay
    lines and correct them. Serves until Ctrl+C, or until the page goes unused for
    --idle-minutes. The page's link carries a one-time key, printed only if no browser opens."""
    db = os.path.join(a.data_dir, "meetingmind.db")
    if not os.path.exists(db):
        print("no MeetingMind data in %s" % a.data_dir, file=sys.stderr)
        return 1
    store = Store(db, SystemClock())
    try:
        meeting = store.meeting(a.meeting_id)
    finally:
        store.close()
    if meeting is None:
        print("[MeetingMind] no meeting %s" % a.meeting_id, file=sys.stderr)
        return 1
    if not os.path.exists(transcript.transcript_path(a.data_dir, a.meeting_id)):
        print("[MeetingMind] meeting %s has no saved transcript yet%s" % (
            a.meeting_id, "; it is still being recorded (watch it with: python3 -m meetingmind "
                          "live)" if meeting["ended_at"] is None else ""), file=sys.stderr)
        return 1
    server = review_server.ReviewServer(
        a.data_dir, os.path.join(a.data_dir, "audio"), a.meeting_id,
        lambda: Store(db, SystemClock()), keystore or KeyringKeyStore())
    if stop is None:
        stop = threading.Event()
        for sig in (signal.SIGINT, signal.SIGTERM):
            signal.signal(sig, lambda *_: stop.set())
    try:
        opened = (open_url or webbrowser.open)(server.url)
    except webbrowser.Error as e:
        print("[MeetingMind] could not open a browser: %s" % e, file=sys.stderr)
        opened = False
    if opened:
        print("[MeetingMind] Meeting details for %s are open in your browser. Ctrl+C stops; "
              "it also stops after %g minutes unused." % (a.meeting_id, a.idle_minutes))
    else:
        print("[MeetingMind] Open this link in a browser on this Mac. It is the key to this "
              "meeting while the review runs; do not share it:\n  %s" % server.url)
    why = review_server.run(server, stop, a.idle_minutes * 60)
    print("[MeetingMind] review of %s stopped%s" % (
        a.meeting_id, " after %g minutes unused" % a.idle_minutes if why == "idle" else ""))
    return 0


def cmd_audio_settings(a) -> int:
    os.makedirs(a.data_dir, mode=0o700, exist_ok=True)
    changes = {name: value == "on" for name, value in
               (("noise_reduction", a.noise_reduction), ("enhancement", a.enhancement))
               if value is not None}
    if changes:
        store = Store(os.path.join(a.data_dir, "meetingmind.db"), SystemClock())
        try:
            changed = audio_enhance.save_settings(a.data_dir, changes, store)
        finally:
            store.close()
        print("changed: %s" % ", ".join(changed) if changed else "nothing to change")
    for name, value in audio_enhance.load_settings(a.data_dir).items():
        print("%s: %s" % (name.replace("_", " "), "on" if value else "off"))
    print("ffmpeg: %s" % (audio_enhance.find_ffmpeg()
                          or "not installed (audio is used as recorded)"))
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


def cmd_diarizer_setup(a) -> int:
    print(diarizer_setup.report(a.data_dir))
    return 0 if diarizer_setup.status(a.data_dir)["ready"] else 1


def cmd_autostart(a, home=None) -> int:
    if a.action != "status":
        os.makedirs(a.data_dir, mode=0o700, exist_ok=True)
        store = Store(os.path.join(a.data_dir, "meetingmind.db"), SystemClock())
        try:
            if a.action == "on":
                changed = autostart.enable(a.app or autostart.default_app_path(), a.data_dir,
                                           store, home)
            else:
                changed = autostart.disable(store, home)
        except autostart.AutostartError as e:
            print("[MeetingMind] %s" % e, file=sys.stderr)
            return 1
        finally:
            store.close()
        print("auto-start turned %s" % a.action if changed else "auto-start already %s" % a.action)
    try:
        text = autostart.report(home)
        enabled, problems = autostart.status(home)
    except autostart.AutostartError as e:
        print("[MeetingMind] %s; run 'autostart on' to replace it, or 'autostart off' to "
              "remove it" % e, file=sys.stderr)
        return 1
    print(text)
    return 1 if problems else 0


def cmd_data_processing(a) -> int:
    """Prints what is processed locally and what is sent out (REQ-067). A broken list is an
    error, never a blank or partial answer."""
    if a.set is not None or a.history:
        os.makedirs(a.data_dir, mode=0o700, exist_ok=True)
        store = Store(os.path.join(a.data_dir, "meetingmind.db"), SystemClock())
        try:
            if a.history:
                for e in data_processing.history(store):
                    d = e["detail"]
                    print("%s  %-7s  %s -> %s%s" % (e["recorded_at"], e["status"], d["old"],
                                                   d["new"], "  (%s)" % d["reason"]
                                                   if d.get("reason") else ""))
                return 0
            _, changed = data_processing.set_mode(a.data_dir, a.set, store)
            print("%s set to %s" % (data_processing.SETTING, a.set) if changed
                  else "%s already %s" % (data_processing.SETTING, a.set))
            return 0
        except (data_processing.SettingRefused, ValueError) as e:
            print("[MeetingMind] %s" % e, file=sys.stderr)
            return 1
        finally:
            store.close()
    try:
        if a.markdown:
            print(data_processing.markdown(), end="")
        elif a.json:
            print(data_processing.as_json(a.data_dir))
        else:
            print(data_processing.report(a.data_dir))
    except data_processing.FlowError as e:
        print("[MeetingMind] data processing information is unavailable: %s" % e,
              file=sys.stderr)
        return 1
    return 0


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog="python3 -m meetingmind")
    p.add_argument("--data-dir", default=default_data_dir())
    p.add_argument("--helper", default=None, help="path to mmcapture (default build/mmcapture)")
    sub = p.add_subparsers(dest="command", required=True)
    r = sub.add_parser("run")
    r.add_argument("--interval", type=float, default=2.0)
    r.add_argument("--startup", default="manual", choices=STARTUP_MODES,
                   help="how this launch began; the login LaunchAgent passes automatic")
    r.add_argument("--parent-pid", type=int, default=None,
                   help="stop when this process (the menu-bar app) is gone")
    r.set_defaults(func=cmd_run)
    m = sub.add_parser("record", help="record now; only when everyone on the call agreed")
    m.add_argument("--label", default=None, help="a name for this recording")
    m.add_argument("--platform", default="discord", choices=PLATFORMS)
    m.add_argument("--mic-only", action="store_true", help="record only your microphone")
    m.add_argument("--parent-pid", type=int, default=None,
                   help="stop when this process (the menu-bar app) is gone")
    m.set_defaults(func=cmd_record)
    lv = sub.add_parser("live", help="show the transcript of the meeting being recorded")
    lv.add_argument("--meeting", default=None, help="meeting id (default: the current one)")
    lv.set_defaults(func=cmd_live)
    q = sub.add_parser("permissions")
    q.add_argument("--request", action="store_true", help="show the macOS prompts")
    q.add_argument("--json", action="store_true", help="one JSON line (for the menu-bar app)")
    q.set_defaults(func=cmd_permissions)
    e = sub.add_parser("encrypt-transcripts",
                       help="encrypt transcripts saved before encryption existed (dry run by default)")
    e.add_argument("--apply", action="store_true", help="really encrypt them")
    e.set_defaults(func=cmd_encrypt_transcripts)
    ex = sub.add_parser("export-transcript",
                        help="write one meeting's transcript to a plain, unencrypted file")
    ex.add_argument("meeting_id")
    ex.add_argument("out", help="where to write it (outside MeetingMind's data folder)")
    ex.add_argument("--format", choices=("text", "json"), default="text")
    ex.add_argument("--force", action="store_true", help="replace the file if it exists")
    ex.set_defaults(func=cmd_export_transcript)
    ds = sub.add_parser("discord-setup",
                        help="sign in to Discord once, to follow your mute there")
    ds.add_argument("--credentials", default=None,
                    help="JSON file with client_id and client_secret (else you are asked)")
    ds.add_argument("--again", action="store_true", help="ask Discord to approve again")
    ds.set_defaults(func=cmd_discord_setup)
    ks = sub.add_parser("key-status",
                        help="say whether the encryption key is there and opens saved files")
    ks.set_defaults(func=cmd_key_status)
    kb = sub.add_parser("key-backup",
                        help="show the recovery key once, on screen, to keep somewhere safe")
    kb.set_defaults(func=cmd_key_backup)
    kr = sub.add_parser("key-restore",
                        help="put the encryption key back from the recovery key")
    kr.add_argument("--replace", action="store_true",
                    help="replace a different key already on this Mac")
    kr.set_defaults(func=cmd_key_restore)
    x = sub.add_parser("export-wav")
    x.add_argument("file")
    x.add_argument("out")
    x.set_defaults(func=cmd_export_wav)
    d = sub.add_parser("delete", help="remove a meeting's recordings permanently")
    d.add_argument("meeting_id")
    d.add_argument("--yes", action="store_true", help="do not ask to confirm")
    d.set_defaults(func=cmd_delete)
    rv = sub.add_parser("review", help="replay and correct a meeting's transcript in the browser")
    rv.add_argument("meeting_id")
    rv.add_argument("--idle-minutes", type=_positive_minutes, default=REVIEW_IDLE_MINUTES,
                    help="stop after this long with the page unused (default 30)")
    rv.set_defaults(func=cmd_review)
    t = sub.add_parser("transcription-setup", help="show or set the on-device Whisper model")
    t.add_argument("--model", default=None,
                   choices=[transcription_settings.AUTO] + transcription_settings.MODEL_NAMES)
    t.set_defaults(func=cmd_transcription_setup)
    au = sub.add_parser("audio-settings",
                        help="show or set noise reduction and audio enhancement")
    au.add_argument("--noise-reduction", default=None, choices=["on", "off"])
    au.add_argument("--enhancement", default=None, choices=["on", "off"])
    au.set_defaults(func=cmd_audio_settings)
    dz = sub.add_parser("diarizer-setup", help="show whether the speaker diarizer is installed")
    dz.set_defaults(func=cmd_diarizer_setup)
    tr = sub.add_parser("transcribe", help="make the transcripts ended meetings are missing")
    tr.add_argument("meeting_id", nargs="?", default=None)
    tr.set_defaults(func=cmd_transcribe)
    hi = sub.add_parser("history", help="every meeting and where its transcript is")
    hi.add_argument("--json", action="store_true", help="one JSON line (for the menu-bar app)")
    hi.set_defaults(func=cmd_history)
    mg = sub.add_parser("merge", help="make two meetings of one call into one (or --undo)")
    mg.add_argument("first", help="the earlier meeting (with --undo: the part to separate)")
    mg.add_argument("second", nargs="?", default=None, help="the later meeting")
    mg.add_argument("--undo", action="store_true", help="separate a merged part again")
    mg.set_defaults(func=cmd_merge)
    s = sub.add_parser("autostart", help="start MeetingMind in the menu bar at login, or not")
    s.add_argument("action", choices=["on", "off", "status"])
    s.add_argument("--app", default=None, help="path to MeetingMind.app (default build/)")
    s.set_defaults(func=cmd_autostart)
    dp = sub.add_parser("data-processing",
                        help="what is processed on this computer and what is sent out")
    dp.add_argument("--json", action="store_true", help="one JSON line (for the menu-bar app)")
    dp.add_argument("--markdown", action="store_true",
                    help="the policy document, docs/DATA_PROCESSING.md")
    dp.add_argument("--set", default=None, choices=data_processing.MODES,
                    help="change the setting; the change is logged with its time")
    dp.add_argument("--history", action="store_true", help="every logged change of the setting")
    dp.set_defaults(func=cmd_data_processing)
    a = p.parse_args(argv)
    transcript.use_key_store_if_unset(KeyringKeyStore())     # STORY-009: transcripts are encrypted
    return a.func(a)
