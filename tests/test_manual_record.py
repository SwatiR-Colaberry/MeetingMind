"""Manual recording (python3 -m meetingmind record) against the fake capture helper.

Run with: python3 -m unittest discover -s tests -q"""
import io
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from meetingmind import manual_record  # noqa: E402
from meetingmind.adapters import CaptureError  # noqa: E402
from meetingmind.audio_store import MemoryKeyStore  # noqa: E402
from meetingmind.clock import SystemClock  # noqa: E402
from meetingmind.mac_capture import MacCapture  # noqa: E402
from meetingmind.store import Store  # noqa: E402

FAKE = str(Path(__file__).resolve().parent / "fake_mmcapture.py")


def _spawn_fake(args):
    return subprocess.Popen([sys.executable, FAKE] + args[1:], stdin=subprocess.PIPE,
                            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, bufsize=0)


class ManualRecordCase(unittest.TestCase):
    mode = "normal"

    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="mm-rec-")
        self.addCleanup(shutil.rmtree, self.dir, True)
        patcher = mock.patch.dict(os.environ, {"FAKE_MMCAPTURE_MODE": self.mode})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.audio = os.path.join(self.dir, "audio")
        self.capture = MacCapture(self.audio, MemoryKeyStore(), helper=FAKE,
                                  start_timeout_s=2.0, command_timeout_s=2.0,
                                  spawn=_spawn_fake)
        self.store = Store(os.path.join(self.dir, "mm.db"), SystemClock())
        self.addCleanup(self.store.close)
        self.stop = threading.Event()
        self.log = io.StringIO()

    def run_for(self, seconds, **kw):
        threading.Timer(seconds, self.stop.set).start()
        kw.setdefault("poll_s", 0.05)
        return manual_record.record(self.store, self.capture, self.stop, log=self.log, **kw)

    def run_until(self, text, timeout=10.0, **kw):
        """Record until `text` shows in the log (capped), not for a fixed time: under load the
        helper takes longer to start, and a fixed window misses the crash it waits for."""
        def watch():
            deadline = time.monotonic() + timeout
            while text not in self.log.getvalue() and time.monotonic() < deadline:
                time.sleep(0.02)
            time.sleep(0.1)                       # let the loop write what follows the line
            self.stop.set()
        threading.Thread(target=watch, daemon=True).start()
        kw.setdefault("poll_s", 0.05)
        return manual_record.record(self.store, self.capture, self.stop, log=self.log, **kw)

    def events(self, mid):
        return [e["event"] for e in self.store.entries(meeting_id=mid)]

    def files(self, mid):
        folder = os.path.join(self.audio, mid)
        return sorted(os.listdir(folder)) if os.path.isdir(folder) else []


class ManualRecordTest(ManualRecordCase):
    def test_records_both_sides_with_consent_and_ends_on_stop(self):
        ended = self.run_for(0.5, label="team call")
        mid = ended["id"]
        self.assertEqual(ended["platform"], "discord")
        self.assertEqual(ended["title"], "team call")
        self.assertTrue(ended["call_id"].startswith("manual-"))
        self.assertIsNotNone(ended["ended_at"])
        self.assertEqual(ended["status"], "processing")
        consent = self.store.consents(mid)
        self.assertEqual([c["participant_consent"] for c in consent], ["confirmed_by_user"])
        started = self.store.entries(meeting_id=mid, event="capture.started")[0]
        self.assertEqual(started["detail"]["sources"], ["microphone", "system_audio"])
        self.assertEqual(started["detail"]["consent_record_id"], consent[0]["id"])
        self.assertEqual(self.files(mid), ["microphone-001.mma", "system_audio-001.mma"])
        self.assertIn("tell everyone on the call", self.log.getvalue())
        self.assertEqual(self.capture.active(), [])
        self.assertEqual(self.store.open_meetings(), [])
        self.assertEqual(self.store.verify(), [])

    def test_mic_only_records_only_the_microphone(self):
        ended = self.run_for(0.4, sources=manual_record.sources_for(True))
        mid = ended["id"]
        self.assertEqual(self.files(mid), ["microphone-001.mma"])
        consent = self.store.consents(mid)[0]
        self.assertEqual(consent["participant_consent"], "own_voice_only")
        started = self.store.entries(meeting_id=mid, event="capture.started")[0]
        self.assertEqual(started["detail"]["participant_consent"], "own_voice_only")
        self.assertNotIn("tell everyone", self.log.getvalue())    # nobody else is recorded
        self.assertIn("Microphone only", self.log.getvalue())

    def test_two_recordings_are_two_meetings(self):
        a = self.run_for(0.3, call_id="manual-a")
        self.stop.clear()
        b = self.run_for(0.3, call_id="manual-b")
        self.assertNotEqual(a["id"], b["id"])
        self.assertEqual(len(self.store.meetings()), 2)


class ManualRecordCannotStartTest(ManualRecordCase):
    mode = "denied"

    def test_failure_to_start_raises_and_leaves_no_open_meeting(self):
        with self.assertRaises(CaptureError):
            self.run_for(0.2)
        self.assertEqual(self.store.open_meetings(), [])
        mid = self.store.meetings()[0]["id"]
        self.assertIn("capture.failed", self.events(mid))
        self.assertNotIn("capture.started", self.events(mid))
        self.assertNotIn("RECORDING", self.log.getvalue())


class ManualRecordCrashTest(ManualRecordCase):
    mode = "crash"                                # helper dies ~0.3 s after each start

    def test_helper_death_is_a_gap_and_capture_restarts(self):
        ended = self.run_until("recording again")
        mid = ended["id"]
        gaps = self.store.gaps(mid)
        self.assertGreaterEqual(len(gaps), 1)
        self.assertEqual(gaps[0]["cause"], "crash")
        self.assertIsNotNone(gaps[0]["ended_at"])
        self.assertIn("capture.resumed", self.events(mid))
        self.assertIn("microphone-002.mma", self.files(mid))     # a new segment after restart
        self.assertEqual(self.store.verify(), [])

    def test_gives_up_after_capped_restarts_and_closes_the_gap_at_the_end(self):
        real_start = self.capture.start
        calls = []

        def start(mid, sources):
            calls.append(mid)
            if len(calls) > 1:
                raise CaptureError("permission missing: system_audio")
            real_start(mid, sources)

        self.capture.start = start
        ended = self.run_until("NOT RECORDING", max_restarts=2)
        mid = ended["id"]
        self.assertEqual(len(calls), 3)                            # first start + 2 restarts
        self.assertEqual(len(self.store.entries(mid, "capture.restart_failed")), 2)
        self.assertIn("NOT RECORDING", self.log.getvalue())
        gaps = self.store.gaps(mid)
        self.assertEqual(len(gaps), 1)
        self.assertIsNotNone(gaps[0]["ended_at"])                  # closed at the call's end
        self.assertEqual(self.store.open_meetings(), [])


if __name__ == "__main__":
    unittest.main()
