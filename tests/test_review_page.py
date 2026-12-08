"""STORY-007: the Meeting Details page itself (REQ-021, decision Q45).

What it must guarantee: it loads nothing from outside this Mac, it never turns text selection
off, transcript text is never parsed as HTML, its script is valid, and the server hands it out
under a policy that lets only blob: audio and same-origin requests through. Behaviour (one
textarea per line, edits kept on a failed save, replay errors) is in review-page.test.mjs."""
import http.client
import io
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from meetingmind import review_server  # noqa: E402

PAGE = Path(review_server.PAGE_PATH).read_text(encoding="utf-8")


def script() -> str:
    found = re.findall(r"<script>(.*?)</script>", PAGE, re.S)
    assert len(found) == 1, "expected exactly one inline script"
    return found[0]


class ReviewPageSourceTests(unittest.TestCase):
    def test_nothing_is_loaded_from_outside(self):
        self.assertNotRegex(PAGE, r"(?i)https?://", "no absolute URLs at all")
        markup = re.sub(r"<script>.*?</script>", "", PAGE, flags=re.S)
        self.assertNotRegex(markup, r"(?i)\b(src|href)\s*=", "no src/href attributes in the markup")
        # In the script, src may only ever be set to the blob URL the page made from replay audio.
        assigned = re.findall(r"(?i)\.(?:src|href)\s*=\s*([^;]+);", script())
        self.assertEqual(assigned, ["state.audioUrl"], "src/href only set to the replay blob URL")
        self.assertNotRegex(script(), r"(?i)setAttribute\(\s*['\"](src|href)", "no src/href via setAttribute")
        self.assertNotRegex(markup, r"(?i)<link\b|@import|\burl\(", "no stylesheets, imports or CSS url()")
        self.assertNotRegex(script(), r"\b(import|importScripts)\s*\(|new\s+(Worker|WebSocket|EventSource)\b",
                            "no dynamic imports, workers or sockets in the script")
        self.assertNotRegex(PAGE, r"(?i)<script\s+[^>]*src", "no external scripts")

    def test_text_selection_is_never_turned_off(self):
        self.assertNotRegex(PAGE, r"(?i)user-select\s*:\s*none")
        self.assertNotIn("selectstart", PAGE)
        self.assertNotIn("contenteditable", PAGE.lower())   # one way to edit: the textarea

    def test_transcript_text_is_never_parsed_as_html(self):
        for sink in ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write", "eval("):
            self.assertNotIn(sink, script())

    @unittest.skipUnless(shutil.which("node"), "node is not installed")
    def test_the_script_is_valid_javascript(self):
        d = tempfile.mkdtemp()
        try:
            path = os.path.join(d, "page.js")
            with open(path, "w", encoding="utf-8") as f:
                f.write(script())
            run = subprocess.run(["node", "--check", path], capture_output=True, text=True,
                                 timeout=30)
            self.assertEqual(run.returncode, 0, run.stderr)
        finally:
            shutil.rmtree(d)


class ReviewPageServedTests(unittest.TestCase):
    def setUp(self):
        self.srv = review_server.ReviewServer(tempfile.mkdtemp(), "", "m-1", lambda: None, None,
                                              log=io.StringIO())
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def tearDown(self):
        self.srv.shutdown()
        self.srv.server_close()

    def get(self, path):
        conn = http.client.HTTPConnection("127.0.0.1", self.srv.server_address[1], timeout=5)
        conn.request("GET", path)
        res = conn.getresponse()
        body = res.read()
        conn.close()
        return res, body

    def test_the_server_hands_out_this_page_by_default(self):
        res, body = self.get("/?t=" + self.srv.token)
        self.assertEqual(res.status, 200)
        self.assertEqual(body, review_server.load_page())
        self.assertIn(b"MeetingMindReview", body)

    def test_the_policy_allows_blob_audio_and_nothing_from_elsewhere(self):
        res, _ = self.get("/?t=" + self.srv.token)
        csp = res.getheader("Content-Security-Policy")
        self.assertIn("default-src 'self'", csp)
        self.assertIn("media-src blob:", csp)
        self.assertIn("frame-ancestors 'none'", csp)
        self.assertNotIn("http", csp)
        self.assertNotIn("*", csp)

    def test_without_the_token_the_page_is_refused(self):
        res, body = self.get("/")
        self.assertEqual(res.status, 403)
        self.assertNotIn(b"MeetingMindReview", body)


if __name__ == "__main__":
    unittest.main()
