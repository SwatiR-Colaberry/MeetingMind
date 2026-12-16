"""STORY-007: `python3 -m meetingmind review MEETING-ID` (REQ-021).

What it must guarantee: the page opens in the browser and is served until Ctrl+C or until it
goes unused; the port is closed afterwards; the link's key is shown only when no browser could
open it; a missing meeting or transcript is a clear error before any port is opened."""
import argparse
import contextlib
import http.client
import io
import os
import socket
import sys
import tempfile
import threading
import time
import unittest
import webbrowser
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from meetingmind import audio_store as A  # noqa: E402
from meetingmind import review_server, runner  # noqa: E402
from meetingmind import transcript as T  # noqa: E402
from meetingmind.clock import FakeClock  # noqa: E402
from meetingmind.store import Store  # noqa: E402
from meetingmind import transcript as _transcript_for_keys  # noqa: E402
from meetingmind.audio_store import MemoryKeyStore as _MemoryKeys  # noqa: E402
_transcript_for_keys.set_key_store(_MemoryKeys())   # STORY-009: transcripts are saved encrypted


def get(port, path, token=None):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    try:
        conn.request("GET", path, headers={"X-MeetingMind-Token": token} if token else {})
        res = conn.getresponse()
        return res.status, res.read()
    finally:
        conn.close()


def refused(port) -> bool:
    try:
        socket.create_connection(("127.0.0.1", port), timeout=1).close()
    except ConnectionRefusedError:
        return True
    return False


class Fixture(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.db = os.path.join(self.dir, "meetingmind.db")
        store = Store(self.db, FakeClock())
        self.mid = store.detect_meeting("zoom", "call-1")[0]["id"]
        store.end_meeting(self.mid, "call ended")
        T.save(T.transcript_path(self.dir, self.mid), self.mid,
               [T.make_segment("microphone", 100, 600, "so the plan is")], store)
        self.open_mid = store.detect_meeting("teams", "call-2")[0]["id"]
        store.close()


class RunTests(Fixture):
    """review_server.run(): the serve loop, with a clock the test moves."""

    def setUp(self):
        super().setUp()
        self.now = [0.0]
        self.srv = review_server.ReviewServer(
            self.dir, os.path.join(self.dir, "audio"), self.mid,
            lambda: Store(self.db, FakeClock()), A.MemoryKeyStore(), page=b"<p>page</p>",
            log=io.StringIO(), clock=lambda: self.now[0])
        self.port = self.srv.server_address[1]
        self.stop = threading.Event()
        self.result = []
        self.worker = threading.Thread(
            target=lambda: self.result.append(review_server.run(self.srv, self.stop, 10, 0.02)),
            daemon=True)
        self.worker.start()

    def tearDown(self):
        self.stop.set()
        self.worker.join(5)

    def test_stops_when_unused_and_closes_the_port(self):
        self.assertEqual(get(self.port, "/", self.srv.token)[0], 200)
        self.now[0] = 10.5
        self.worker.join(5)
        self.assertEqual(self.result, ["idle"])
        self.assertTrue(refused(self.port), "the port must be closed after an idle stop")

    def test_a_request_with_the_key_keeps_it_alive_and_one_without_does_not(self):
        self.now[0] = 9
        self.assertEqual(get(self.port, "/api/transcript", self.srv.token)[0], 200)
        self.now[0] = 15
        time.sleep(0.2)
        self.assertTrue(self.worker.is_alive(), "used 6 s ago: still serving")
        self.assertEqual(get(self.port, "/api/transcript")[0], 403)   # no key
        self.now[0] = 19.5
        self.worker.join(5)
        self.assertEqual(self.result, ["idle"], "a refused request must not keep it alive")

    def test_ctrl_c_stops_it_and_closes_the_port(self):
        self.stop.set()
        self.worker.join(5)
        self.assertEqual(self.result, ["stopped"])
        self.assertTrue(refused(self.port))


class CommandTests(Fixture):
    def args(self, meeting_id=None, idle=30.0):
        return argparse.Namespace(data_dir=self.dir, meeting_id=meeting_id or self.mid,
                                  idle_minutes=idle)

    def review(self, args, open_url):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = runner.cmd_review(args, open_url=open_url, keystore=A.MemoryKeyStore(),
                                     stop=self.stop)
        return code, out.getvalue(), err.getvalue()

    def setUp(self):
        super().setUp()
        self.stop = threading.Event()
        self.urls, self.fetched = [], []

    def browser_that_loads_the_page(self, url):
        """Like a browser: fetch the page from the link, then the user presses Ctrl+C."""
        self.urls.append(url)
        port = int(url.split("127.0.0.1:")[1].split("/")[0])
        token = url.split("?t=")[1]

        def visit():
            try:
                self.fetched.append(get(port, "/?t=" + token))
                self.fetched.append(get(port, "/api/transcript", token))
            finally:
                self.stop.set()
        threading.Thread(target=visit, daemon=True).start()
        return True

    def test_opens_the_page_in_the_browser_and_serves_it_until_stopped(self):
        code, out, err = self.review(self.args(), self.browser_that_loads_the_page)
        self.assertEqual(code, 0, err)
        self.assertEqual(len(self.urls), 1)
        self.assertRegex(self.urls[0], r"^http://127\.0\.0\.1:\d+/\?t=[\w-]{40,}$")
        self.assertEqual(self.fetched[0][0], 200)
        self.assertIn(b"Meeting details", self.fetched[0][1], "the real review page is served")
        self.assertEqual(self.fetched[1][0], 200)
        self.assertIn(b"so the plan is", self.fetched[1][1])
        self.assertIn("open in your browser", out)
        self.assertNotIn(self.urls[0].split("?t=")[1], out + err,
                         "the key is not printed when the browser opened the page")
        self.assertIn("stopped", out)
        port = int(self.urls[0].split("127.0.0.1:")[1].split("/")[0])
        self.assertTrue(refused(port), "the port is closed once the review stops")

    def test_without_a_browser_the_link_is_printed_to_open_by_hand(self):
        for opener in (lambda url: False, self.raising):
            with self.subTest(opener=opener):
                self.stop.set()
                code, out, err = self.review(self.args(), opener)
                self.assertEqual(code, 0)
                self.assertRegex(out, r"http://127\.0\.0\.1:\d+/\?t=[\w-]{40,}")
                self.assertIn("do not share it", out)

    @staticmethod
    def raising(url):
        raise webbrowser.Error("no runnable browser")

    def test_stops_by_itself_when_the_page_goes_unused(self):
        code, out, err = self.review(self.args(idle=0.002), lambda url: True)   # 0.12 s
        self.assertEqual(code, 0, err)
        self.assertIn("stopped after 0.002 minutes unused", out)

    def test_unknown_meeting_is_an_error_and_no_browser_opens(self):
        code, out, err = self.review(self.args("no-such-meeting"), self.urls.append)
        self.assertEqual(code, 1)
        self.assertIn("no meeting no-such-meeting", err)
        self.assertEqual(self.urls, [])

    def test_meeting_still_recording_without_a_transcript_points_to_live(self):
        code, out, err = self.review(self.args(self.open_mid), self.urls.append)
        self.assertEqual(code, 1)
        self.assertIn("no saved transcript yet", err)
        self.assertIn("meetingmind live", err)
        self.assertEqual(self.urls, [])

    def test_no_data_folder_is_an_error(self):
        args = self.args()
        args.data_dir = os.path.join(self.dir, "missing")
        code, out, err = self.review(args, self.urls.append)
        self.assertEqual(code, 1)
        self.assertIn("no MeetingMind data", err)
        self.assertEqual(self.urls, [])

    def test_idle_minutes_must_be_a_positive_number(self):
        for bad in ("0", "-5", "abc", "inf", "nan"):
            with self.subTest(bad=bad), contextlib.redirect_stderr(io.StringIO()):
                with self.assertRaises(SystemExit):
                    runner.main(["--data-dir", self.dir, "review", self.mid,
                                 "--idle-minutes", bad])


if __name__ == "__main__":
    unittest.main()
