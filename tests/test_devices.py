"""STORY-011: the audio devices are identified and every change is in the audit trail."""
import io
import json
import os
import subprocess
import tempfile
import unittest
from unittest import mock

from meetingmind import runner
from meetingmind.adapters import CaptureError
from meetingmind.clock import SystemClock
from meetingmind.device_log import DeviceLog, record_switch
from meetingmind.mac_capture import MacCapture, _Session
from meetingmind.store import Store


def device(uid, default=False, transport="built_in"):
    return {"uid": uid, "name": "Test " + uid, "transport": transport, "default": default}


BUILT_IN = {"inputs": [device("mic", True)], "outputs": [device("speaker", True)]}
HEADSET = {"inputs": [device("mic"), device("headset", True, "bluetooth")],
           "outputs": [device("speaker", True)]}


class DeviceLogTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.store = Store(os.path.join(folder.name, "m.db"), SystemClock())
        self.addCleanup(self.store.close)
        self.now = BUILT_IN
        self.log = io.StringIO()
        self.devices = DeviceLog(self.store, self.list_devices, log=self.log)

    def list_devices(self):
        if isinstance(self.now, Exception):
            raise self.now
        return self.now

    def lines(self, event="audio.devices"):
        return self.store.entries(event=event)

    def test_logs_all_devices_once_until_something_changes(self):
        self.devices.check()
        self.devices.check()
        self.assertEqual([e["detail"] for e in self.lines()], [BUILT_IN])
        self.now = HEADSET
        self.devices.check()
        self.assertEqual(len(self.lines()), 2)
        self.assertEqual(len(self.lines()[-1]["detail"]["inputs"]), 2)

    def test_a_new_order_is_not_a_change(self):
        self.now = HEADSET
        self.devices.check()
        self.now = {"inputs": HEADSET["inputs"][::-1], "outputs": HEADSET["outputs"]}
        self.devices.check()
        self.assertEqual(len(self.lines()), 1)

    def test_no_microphone_is_an_error_line(self):
        self.now = {"inputs": [], "outputs": BUILT_IN["outputs"]}
        self.devices.check()
        self.assertEqual(self.lines()[0]["status"], "error")
        self.assertEqual(self.lines()[0]["detail"]["problem"], "no microphone found")

    def test_a_failed_write_does_not_stop_the_tick_and_is_tried_again(self):
        write = self.store.audit
        self.store.audit = mock.Mock(side_effect=OSError("disk full"))
        self.devices.check()
        self.assertIn("could not write", self.log.getvalue())
        self.store.audit = write
        self.devices.check()
        self.assertEqual(len(self.lines()), 1)

    def test_a_failure_is_logged_once_and_recovery_is_logged(self):
        self.devices.check()
        self.now = CaptureError("helper timed out")
        self.devices.check()
        self.devices.check()
        self.assertEqual(len(self.lines("audio.devices_failed")), 1)
        self.now = BUILT_IN
        self.devices.check()
        self.assertEqual(len(self.lines()), 2)


class SwitchTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = os.path.join(folder.name, "meetingmind.db")
        self.store = Store(self.path, SystemClock())
        self.addCleanup(self.store.close)
        meeting, _ = self.store.detect_meeting("zoom", "call-1")
        self.mid = meeting["id"]
        self.log = io.StringIO()
        self.capture = MacCapture(
            "unused", None, helper="mmcapture", log=self.log,
            on_device_change=lambda *a: record_switch(
                lambda: Store(self.path, SystemClock()), *a))
        self.session = _Session(self.mid, None, 1)

    def switch(self, **event):
        self.capture._on_event(self.session, dict({"event": "device_changed"}, **event))

    def test_the_meeting_keeps_its_status_and_gets_one_closed_device_gap(self):
        before = self.store.meeting(self.mid)["status"]
        self.switch(lost_s=1.4, attempts=1)
        gaps = self.store.gaps(self.mid)
        self.assertEqual([g["cause"] for g in gaps], ["device"])
        self.assertIsNotNone(gaps[0]["ended_at"])
        self.assertEqual(self.store.meeting(self.mid)["status"], before)
        self.assertEqual(self.store.entries(event="audio.device_switched")[0]["detail"],
                         {"lost_s": 1.4, "attempts": 1})

    def test_the_user_is_told_once_per_call_without_device_names(self):
        outbox = os.path.join(os.path.dirname(self.path), "outbox")
        for key in ("1:1", "1:2"):
            record_switch(lambda: Store(self.path, SystemClock()), self.mid, key, 0.3, 1,
                          outbox=outbox)
        self.assertEqual(len(os.listdir(outbox)), 1)

    def test_every_capture_records_switches_manual_recordings_too(self):
        with mock.patch.object(runner.sys, "platform", "darwin"):
            capture = runner._capture(os.path.dirname(self.path), "mmcapture")
        capture.on_device_change(self.mid, "1:1", 0.3, 1)
        self.assertEqual(len(self.store.entries(event="audio.device_switched")), 1)

    def test_the_same_switch_is_recorded_once(self):
        for _ in range(2):
            record_switch(lambda: Store(self.path, SystemClock()), self.mid, "1:1", 2.0, 1)
        self.assertEqual(len(self.store.gaps(self.mid)), 1)
        self.assertEqual(len(self.store.entries(event="audio.device_switched")), 1)

    def test_a_bad_event_is_reported_and_does_not_stop_the_reader(self):
        self.switch(attempts=1)
        self.assertIn("could not record the device change", self.log.getvalue())
        self.assertEqual(self.store.gaps(self.mid), [])


class ListDevicesTest(unittest.TestCase):
    def capture(self, run):
        return MacCapture("unused", None, helper="mmcapture", run=run)

    def answering(self, text):
        return self.capture(lambda args, **kw: subprocess.CompletedProcess(args, 0, text, ""))

    def test_returns_the_list(self):
        self.assertEqual(self.answering(json.dumps(HEADSET)).list_devices(), HEADSET)

    def test_an_unexpected_answer_is_refused(self):
        for bad in ('[]', '{"inputs": []}', '{"inputs": [{"uid": "x"}], "outputs": []}'):
            with self.assertRaises(CaptureError):
                self.answering(bad).list_devices()

    def test_a_hung_helper_is_tried_twice_with_a_timeout(self):
        timeouts = []

        def hang(args, **kw):
            timeouts.append(kw["timeout"])
            raise subprocess.TimeoutExpired(args, kw["timeout"])
        with self.assertRaises(CaptureError):
            self.capture(hang).list_devices()
        self.assertEqual(timeouts, [3.0, 3.0])


if __name__ == "__main__":
    unittest.main()
