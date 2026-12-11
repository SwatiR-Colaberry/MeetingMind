"""STORY-001: real macOS capture. The Python side of it (MacCapture, encrypted audio files, the
key store) against a fake helper that speaks the real protocol. The Swift helper itself is
proven by scripts/check_mac_capture.py on a Mac with a live call.

Run with: python3 -m unittest discover -s tests -q"""
import os
import shutil
import stat
import struct
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from meetingmind.adapters import (CallSignal, CaptureError, DENIED, FakeAlerts,  # noqa: E402
                                  FakeDetector, GRANTED, PAUSED, RECORDING, STOPPED)
from meetingmind.audio_store import (AudioIntegrityError, EncryptedAudioWriter,  # noqa: E402
                                     KeyringKeyStore, KeyStoreError, MAGIC, MemoryKeyStore,
                                     next_segment, read_audio, segment_path)
from meetingmind.clock import FakeClock  # noqa: E402
from meetingmind.engine import Engine  # noqa: E402
from meetingmind.mac_capture import MacCapture  # noqa: E402
from meetingmind.store import Store  # noqa: E402

def _read(path):
    with open(path, "rb") as f:
        return f.read()


def _write(path, data):
    with open(path, "wb") as f:
        f.write(data)


FAKE = str(Path(__file__).resolve().parent / "fake_mmcapture.py")
SOURCES = ["microphone", "system_audio"]


class Tmp(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="mm-test-")
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.key = MemoryKeyStore().get_or_create()


# ---- encrypted audio files ---------------------------------------------------------------

class EncryptedAudioTest(Tmp):
    def write(self, pcm, name="m1", record_bytes=1000):
        path = segment_path(self.dir, name, "microphone", 1)
        w = EncryptedAudioWriter(path, self.key, name, "microphone", 1, record_bytes=record_bytes)
        w.write(pcm)
        w.close()
        return path

    def test_round_trip_and_no_plain_audio_on_disk(self):
        pcm = bytes(range(256)) * 10                     # 2560 bytes -> 3 records
        path = self.write(pcm)
        header, back, truncated = read_audio(path, self.key)
        self.assertEqual(back, pcm)
        self.assertFalse(truncated)
        self.assertEqual(header["source"], "microphone")
        raw = _read(path)
        self.assertTrue(raw.startswith(MAGIC))
        self.assertNotIn(bytes(range(64)), raw)          # the audio itself is not readable

    def test_file_and_folder_are_private(self):
        path = self.write(b"x" * 10)
        self.assertEqual(stat.S_IMODE(os.stat(path).st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(os.stat(os.path.dirname(path)).st_mode), 0o700)

    def test_never_overwrites_an_existing_file(self):
        self.write(b"x" * 10)
        with self.assertRaises(FileExistsError):
            self.write(b"y" * 10)

    def test_changed_byte_is_detected(self):
        path = self.write(b"a" * 2500)
        data = bytearray(_read(path))
        data[-5] ^= 1
        _write(path, bytes(data))
        with self.assertRaises(AudioIntegrityError):
            read_audio(path, self.key)

    def test_reordered_records_are_detected(self):
        path = self.write(b"a" * 1000 + b"b" * 1000)     # two records of equal length
        data = _read(path)
        (hlen,) = struct.unpack(">I", data[len(MAGIC):len(MAGIC) + 4])
        start = len(MAGIC) + 4 + hlen
        (rlen,) = struct.unpack(">I", data[start:start + 4])
        one, two = data[start:start + 4 + rlen], data[start + 4 + rlen:]
        _write(path, data[:start] + two + one)
        with self.assertRaises(AudioIntegrityError):
            read_audio(path, self.key)

    def test_wrong_key_is_refused(self):
        path = self.write(b"a" * 100)
        with self.assertRaises(AudioIntegrityError):
            read_audio(path, MemoryKeyStore().get_or_create())

    def test_crash_mid_record_keeps_every_complete_second(self):
        path = segment_path(self.dir, "m1", "microphone", 1)
        w = EncryptedAudioWriter(path, self.key, "m1", "microphone", 1, record_bytes=1000)
        w.write(b"a" * 1000 + b"b" * 1000)       # two records written, never closed: a crash
        _write(path, _read(path)[:-10])          # and the second one only half on disk
        _, back, truncated = read_audio(path, self.key)
        self.assertTrue(truncated)
        self.assertEqual(back, b"a" * 1000)

    def test_cutting_whole_seconds_off_the_end_is_reported(self):
        # Review finding: a cut on a record boundary read as complete before the end record.
        path = self.write(b"a" * 1000 + b"b" * 1000)
        data = _read(path)
        (hlen,) = struct.unpack(">I", data[len(MAGIC):len(MAGIC) + 4])
        start = len(MAGIC) + 4 + hlen
        (rlen,) = struct.unpack(">I", data[start:start + 4])
        _write(path, data[:start + 4 + rlen])    # keep only the first second
        _, back, truncated = read_audio(path, self.key)
        self.assertEqual(back, b"a" * 1000)
        self.assertTrue(truncated)

    def test_a_closed_file_reads_as_complete(self):
        _, _, truncated = read_audio(self.write(b"a" * 1500), self.key)
        self.assertFalse(truncated)

    def test_unsafe_names_are_refused(self):
        for bad in ("../x", "a/b", ""):
            with self.assertRaises(ValueError):
                segment_path(self.dir, bad, "microphone", 1)

    def test_segments_count_up(self):
        self.assertEqual(next_segment(self.dir, "m1"), 1)
        self.write(b"x")
        self.assertEqual(next_segment(self.dir, "m1"), 2)


class FakeKeyring:
    def __init__(self, fail=False):
        self.data, self.fail, self.sets = {}, fail, 0

    def get_password(self, service, account):
        if self.fail:
            raise RuntimeError("keychain locked")
        return self.data.get((service, account))

    def set_password(self, service, account, value):
        self.sets += 1
        self.data[(service, account)] = value


class KeyStoreTest(unittest.TestCase):
    def test_creates_once_and_reuses(self):
        backend = FakeKeyring()
        first = KeyringKeyStore(backend=backend).get_or_create()
        second = KeyringKeyStore(backend=backend).get_or_create()   # a later run of the app
        self.assertEqual(first, second)
        self.assertEqual(len(first), 32)
        self.assertEqual(backend.sets, 1)

    def test_key_is_read_from_the_store_once_per_run(self):
        # After the first read (where macOS may prompt), no further Keychain calls block.
        backend = FakeKeyring()
        calls = []
        real_get = backend.get_password
        backend.get_password = lambda *a: calls.append(a) or real_get(*a)
        store = KeyringKeyStore(backend=backend)
        for _ in range(5):
            store.get_or_create()
        self.assertEqual(len(calls), 2)          # one miss, one read-back after creating it

    def test_an_unanswered_keychain_prompt_times_out(self):
        backend = FakeKeyring()
        backend.get_password = lambda *a: time.sleep(5)
        with self.assertRaises(KeyStoreError) as ctx:
            KeyringKeyStore(backend=backend, timeout_s=0.2).get_or_create()
        self.assertIn("no answer", str(ctx.exception))

    def test_store_failure_is_reported(self):
        with self.assertRaises(KeyStoreError):
            KeyringKeyStore(backend=FakeKeyring(fail=True)).get_or_create()

    def test_damaged_key_is_refused(self):
        backend = FakeKeyring()
        backend.data[("MeetingMind", "audio-key-v1")] = "c2hvcnQ="
        with self.assertRaises(KeyStoreError):
            KeyringKeyStore(backend=backend).get_or_create()


# ---- MacCapture against the fake helper --------------------------------------------------

class CaptureCase(Tmp):
    mode = "normal"

    def setUp(self):
        super().setUp()
        self.log = os.path.join(self.dir, "helper.log")
        env = {"FAKE_MMCAPTURE_MODE": self.mode, "FAKE_MMCAPTURE_LOG": self.log}
        patcher = mock.patch.dict(os.environ, env)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.keys = MemoryKeyStore(self.key)
        self.audio = os.path.join(self.dir, "audio")
        self.capture = self.make()
        self.addCleanup(self.stop_all)

    def make(self, **kw):
        kw.setdefault("start_timeout_s", 2.0)
        kw.setdefault("command_timeout_s", 2.0)
        return MacCapture(self.audio, self.keys, helper=FAKE,
                          spawn=lambda args: _spawn_fake(args), **kw)

    def stop_all(self):
        for m in self.capture.active():
            self.capture.stop(m)

    def helper_log(self):
        if not os.path.exists(self.log):
            return []
        with open(self.log) as f:
            return f.read().splitlines()

    def wait_until(self, check, timeout=3.0):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if check():
                return True
            time.sleep(0.02)
        return False


def _spawn_fake(args):
    import subprocess
    return subprocess.Popen([sys.executable, FAKE] + args[1:], stdin=subprocess.PIPE,
                            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, bufsize=0)


def _run_fake(args, **kw):
    import subprocess
    return subprocess.run([sys.executable, FAKE] + args[1:], **kw)


class MacCaptureTest(CaptureCase):
    def test_start_records_both_sources_encrypted_and_stop_finishes_files(self):
        self.capture.start("m1", SOURCES)
        self.assertEqual(self.capture.state("m1"), RECORDING)
        self.assertEqual(self.capture.active(), ["m1"])
        time.sleep(0.3)
        self.capture.stop("m1")
        self.assertEqual(self.capture.state("m1"), STOPPED)
        self.assertEqual(self.capture.active(), [])
        for source in SOURCES:
            path = segment_path(self.audio, "m1", source, 1)
            header, pcm, truncated = read_audio(path, self.key)
            self.assertEqual(header["source"], source)
            self.assertGreater(len(pcm), 0)
            self.assertFalse(truncated)

    def test_the_timing_line_shows_when_each_source_began_and_how_much_it_gave(self):
        import io
        from meetingmind.mac_capture import _Session
        s = _Session("m1", None, 1)
        s.began = 100.0
        s.first_audio = {"microphone": 100.0, "system_audio": 103.5}
        s.audio_bytes = {"microphone": 32000 * 20, "system_audio": 32000 * 16}
        line = s.timing_line(now=120.0)
        self.assertIn("microphone began +0.00 s, 20.0 s of audio", line)
        self.assertIn("system_audio began +3.50 s, 16.0 s of audio", line)
        self.assertIn("session 20.0 s", line)
        s.paused_s = 5.0
        self.assertIn("session 15.0 s (paused earlier)", s.timing_line(now=120.0))

    def test_audio_is_counted_per_source_and_the_session_logs_its_timing_on_stop(self):
        import io
        log = io.StringIO()
        self.capture.log = log
        self.capture.start("m1", SOURCES)
        time.sleep(0.3)
        self.capture.stop("m1")
        time.sleep(0.2)
        text = log.getvalue()
        self.assertIn("timing for m1:", text)
        for source in SOURCES:
            self.assertIn("%s began +" % source, text)

    def test_listener_gets_exactly_the_recorded_audio(self):
        heard = {}
        self.capture = self.make(on_audio=lambda m, src, pcm: heard.setdefault(
            (m, src), bytearray()).extend(pcm))
        self.capture.start("m1", SOURCES)
        time.sleep(0.3)
        self.capture.stop("m1")
        for source in SOURCES:
            _, pcm, _ = read_audio(segment_path(self.audio, "m1", source, 1), self.key)
            self.assertEqual(bytes(heard[("m1", source)]), pcm)

    def test_a_crashing_listener_does_not_stop_the_recording(self):
        import io
        log = io.StringIO()

        def broken(m, src, pcm):
            raise RuntimeError("transcriber is gone")
        self.capture = self.make(on_audio=broken, log=log)
        self.capture.start("m1", SOURCES)
        time.sleep(0.3)
        self.assertEqual(self.capture.state("m1"), RECORDING)
        self.capture.stop("m1")
        for source in SOURCES:
            _, pcm, truncated = read_audio(segment_path(self.audio, "m1", source, 1), self.key)
            self.assertGreater(len(pcm), 0)
            self.assertFalse(truncated)
        self.assertGreater(self.capture.listener_errors["m1"], 0)
        self.assertIn("audio listener failed", log.getvalue())
        self.assertIn("transcriber is gone", log.getvalue())

    def test_audio_root_folder_is_private(self):
        os.makedirs(self.audio, mode=0o755)
        os.chmod(self.audio, 0o755)               # as an earlier version left it
        self.capture.start("m1", SOURCES)
        self.assertEqual(stat.S_IMODE(os.stat(self.audio).st_mode), 0o700)

    def test_start_twice_runs_one_helper(self):
        self.capture.start("m1", SOURCES)
        self.capture.start("m1", SOURCES)
        self.assertEqual([l for l in self.helper_log() if l.startswith("start")],
                         ["start microphone,system_audio"])

    def test_pause_stops_audio_and_resume_brings_it_back(self):
        self.capture.start("m1", SOURCES)
        self.capture.pause("m1")
        self.assertEqual(self.capture.state("m1"), PAUSED)
        self.capture.resume("m1")
        self.assertEqual(self.capture.state("m1"), RECORDING)
        self.assertEqual([l for l in self.helper_log() if l.startswith("cmd")],
                         ["cmd pause", "cmd resume"])

    def test_restart_writes_a_new_segment_and_keeps_the_old_one(self):
        self.capture.start("m1", SOURCES)
        time.sleep(0.1)
        self.capture.stop("m1")
        self.capture.start("m1", SOURCES)
        time.sleep(0.1)
        self.capture.stop("m1")
        for seg in (1, 2):
            self.assertTrue(os.path.exists(segment_path(self.audio, "m1", "microphone", seg)))

    def test_discard_deletes_the_audio(self):
        self.capture.start("m1", SOURCES)
        time.sleep(0.1)
        self.capture.discard("m1")
        self.assertFalse(os.path.exists(os.path.join(self.audio, "m1")))
        self.assertEqual(self.capture.state("m1"), STOPPED)

    def test_no_key_no_recording(self):
        class Broken:
            def get_or_create(self):
                raise KeyStoreError("keychain locked")
        self.capture.keystore = Broken()
        with self.assertRaises(CaptureError):
            self.capture.start("m1", SOURCES)
        self.assertEqual(self.helper_log(), [])          # the helper never ran

    def test_helper_runs_in_its_own_process_group(self):
        # Ctrl+C in a terminal signals the whole foreground group; the helper must not get it.
        capture = MacCapture(self.audio, self.keys, helper=FAKE, start_timeout_s=2.0)
        capture.start("m1", SOURCES)
        self.addCleanup(capture.stop, "m1")
        helper_pid = capture._sessions["m1"].proc.pid
        self.assertNotEqual(os.getpgid(helper_pid), os.getpgid(0))

    def test_prepare_reads_the_key_up_front_and_reports_failure(self):
        self.capture.prepare()
        self.assertIsNotNone(self.keys.key)

        class Broken:
            def get_or_create(self):
                raise KeyStoreError("user denied Keychain access")
        self.capture.keystore = Broken()
        with self.assertRaises(CaptureError):
            self.capture.prepare()

    def test_missing_helper_is_a_capture_error(self):
        capture = MacCapture(self.audio, self.keys, helper="/nonexistent/mmcapture")
        with self.assertRaises(CaptureError):
            capture.start("m1", SOURCES)


class SilentHelperTest(CaptureCase):
    mode = "silent"

    def test_start_without_audio_fails_and_kills_the_helper(self):
        self.capture = self.make(start_timeout_s=0.5)
        with self.assertRaises(CaptureError) as ctx:
            self.capture.start("m1", SOURCES)
        self.assertIn("no audio", str(ctx.exception))
        self.assertEqual(self.capture.state("m1"), STOPPED)
        self.assertEqual(self.capture.active(), [])


class CrashingHelperTest(CaptureCase):
    mode = "crash"

    def test_a_crash_shows_as_stopped_with_the_reason(self):
        self.capture.start("m1", SOURCES)
        self.assertTrue(self.wait_until(lambda: self.capture.state("m1") == STOPPED))
        self.assertIn("device lost", self.capture.last_error("m1"))


class HangingHelperTest(CaptureCase):
    mode = "hang_stop"

    def test_a_helper_that_ignores_stop_is_killed(self):
        self.capture = self.make(command_timeout_s=0.3)
        self.capture.start("m1", SOURCES)
        started = time.monotonic()
        self.capture.stop("m1")
        self.assertLess(time.monotonic() - started, 4.0)
        self.assertEqual(self.capture.state("m1"), STOPPED)


class DeniedHelperTest(CaptureCase):
    mode = "denied"

    def test_permission_refusal_is_a_capture_error_with_the_reason(self):
        with self.assertRaises(CaptureError) as ctx:
            self.capture.start("m1", SOURCES)
        self.assertIn("permission missing", str(ctx.exception))


class DiesOnPauseTest(CaptureCase):
    mode = "die_on_pause"

    def test_a_helper_dying_mid_pause_is_reported_as_exited_not_a_timeout(self):
        self.capture.start("m1", SOURCES)
        started = time.monotonic()
        with self.assertRaises(CaptureError) as ctx:
            self.capture.pause("m1")
        self.assertIn("helper exited", str(ctx.exception))
        self.assertLess(time.monotonic() - started, 1.5)   # no waiting out the timeout
        self.assertEqual(self.capture.state("m1"), STOPPED)


class StuckResumeTest(CaptureCase):
    mode = "stuck_paused"

    def test_a_resume_that_never_confirms_stays_paused_and_names_the_real_timeout(self):
        self.capture = self.make(start_timeout_s=0.4, command_timeout_s=2.0)
        self.capture.start("m1", SOURCES)
        self.capture.pause("m1")
        with self.assertRaises(CaptureError) as ctx:
            self.capture.resume("m1")
        self.assertIn("within 0.4s", str(ctx.exception))
        self.assertEqual(self.capture.state("m1"), PAUSED)   # not a made-up "stopped"


class WriterCloseFailureTest(CaptureCase):
    def test_a_writer_failing_to_close_still_ends_the_session_and_closes_the_others(self):
        self.capture.start("m1", SOURCES)
        time.sleep(0.1)
        s = self.capture._sessions["m1"]

        def boom():
            raise RuntimeError("seal failed")
        s.writers["microphone"].close = boom
        started = time.monotonic()
        self.capture.stop("m1")
        self.assertLess(time.monotonic() - started, 1.5)
        self.assertEqual(self.capture.state("m1"), STOPPED)
        self.assertTrue(s.writers["system_audio"].closed)
        self.assertIn("seal failed", self.capture.last_error("m1"))


class PermissionsTest(CaptureCase):
    def test_not_yet_asked_counts_as_denied(self):
        with mock.patch.dict(os.environ, {"FAKE_MMCAPTURE_PERMS":
                                          '{"microphone": "not_determined", "system_audio": "granted"}'}):
            capture = MacCapture(self.audio, self.keys, helper=FAKE, run=_run_fake)
            self.assertEqual(capture.permissions(),
                             {"microphone": DENIED, "system_audio": GRANTED})

    def test_failing_helper_is_retried_then_reported(self):
        calls = []

        def run(args, **kw):
            calls.append(args)
            raise OSError("no such file")
        capture = MacCapture(self.audio, self.keys, helper=FAKE, run=run, permission_retries=2)
        with self.assertRaises(CaptureError):
            capture.permissions()
        self.assertEqual(len(calls), 3)


    def test_unknown_system_audio_permission_counts_as_denied(self):
        # The helper answers "unknown" when macOS's permission check cannot be loaded (Q47):
        # recording must never start on a guess.
        with mock.patch.dict(os.environ, {"FAKE_MMCAPTURE_PERMS":
                                          '{"microphone": "granted", "system_audio": "unknown"}'}):
            capture = MacCapture(self.audio, self.keys, helper=FAKE, run=_run_fake)
            self.assertEqual(capture.permissions(),
                             {"microphone": GRANTED, "system_audio": DENIED})


class AudioOnlyHelperTest(unittest.TestCase):
    """Q47: system audio through a Core Audio tap, audio only. ScreenCaptureKit needs a video
    stream, so macOS showed MeetingMind as sharing the screen and badged every window."""
    NATIVE = Path(__file__).resolve().parent.parent / "native" / "macos"

    def test_helper_uses_a_process_tap_not_screen_capture(self):
        src = (self.NATIVE / "mmcapture.swift").read_text()
        self.assertIn("AudioHardwareCreateProcessTap", src)
        self.assertIn("monoGlobalTapButExcludeProcesses", src)
        for gone in ("import ScreenCaptureKit", "SCStream", "CGRequestScreenCaptureAccess"):
            self.assertNotIn(gone, src)
        # STORY-L01: call-codes only checks whether window titles can be read (no prompt, no
        # screen stream, no "sharing the screen" badge), and nothing else may use it.
        self.assertEqual(src.count("CGPreflightScreenCaptureAccess"), 1)
        call_codes = src[src.index("func printCallCodes"):]
        call_codes = call_codes[:call_codes.index("\n}\n")]
        self.assertIn("CGPreflightScreenCaptureAccess", call_codes)

    def test_both_bundles_explain_the_audio_capture_permission(self):
        import plistlib
        for name in ("Info.plist", "MenuBar-Info.plist"):
            with open(self.NATIVE / name, "rb") as f:
                info = plistlib.load(f)
            self.assertIn("NSAudioCaptureUsageDescription", info, name)
            self.assertIn("NSMicrophoneUsageDescription", info, name)

    def test_builds_target_the_first_macos_with_process_taps(self):
        scripts = Path(__file__).resolve().parent.parent / "scripts"
        for name in ("build_mmcapture.sh", "build_menubar.sh"):
            text = (scripts / name).read_text()
            self.assertIn("-apple-macos14.2", text, name)
            self.assertNotIn("macos13.0", text, name)

# ---- the engine driving real capture code ------------------------------------------------

class EngineWithMacCaptureTest(CaptureCase):
    def test_call_starts_capture_and_its_end_stops_it(self):
        clock = FakeClock()
        store = Store(":memory:", clock)
        self.addCleanup(store.close)
        detector = FakeDetector()
        self.capture.permissions = lambda: {"microphone": GRANTED, "system_audio": GRANTED}
        engine = Engine(store, detector, self.capture, FakeAlerts())

        detector.signals = [CallSignal("zoom", "zoom-active", "zoom.us", in_call=True)]
        engine.tick()
        meeting = store.open_meeting("zoom", "zoom-active")
        self.assertEqual(meeting["status"], "capturing")
        self.assertEqual(self.capture.state(meeting["id"]), RECORDING)

        detector.signals = []                            # Zoom's call process is gone
        for _ in range(13):
            clock.advance(5)
            engine.tick()
        self.assertEqual(self.capture.state(meeting["id"]), STOPPED)
        self.assertIsNone(store.open_meeting("zoom", "zoom-active"))
        events = [e["event"] for e in store.entries(meeting["id"])]
        self.assertIn("capture.started", events)
        self.assertIn("capture.stopped", events)
        _, pcm, _ = read_audio(segment_path(self.audio, meeting["id"], "microphone", 1), self.key)
        self.assertGreater(len(pcm), 0)
        self.assertEqual(store.verify(), [])


if __name__ == "__main__":
    unittest.main()
