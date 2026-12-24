"""The Meeting Details page's local server: read a transcript, replay a line, save corrections
(STORY-007, REQ-021; decision Q45, docs/decisions/STORY-007-correction.md).

It serves one meeting to the browser on this Mac and nothing else:

- it listens on 127.0.0.1 only, on a port the system picks;
- every request must carry a random token made when the server starts (in the page's URL, or
  the X-MeetingMind-Token header), compared in constant time;
- the Host header must be exactly 127.0.0.1:<port>, so a web page that points its own domain
  at this machine (DNS rebinding) is refused;
- decrypted audio exists only in memory, for the one line asked for (replay.clip);
- the clip is cleaned as the audio settings say (STORY-012) before it is sent; the stored
  recording is not changed, and each play writes an "audio.enhanced" audit line;
- requests are handled one at a time, so two saves can never interleave;
- the request log never contains the token (it is in the query string, which is not logged);
- run() stops it on request (Ctrl+C) or once the page has gone unused for a while, so a
  forgotten review does not keep a port open.

Saving is refused while the transcript may still be written by the live transcriber (meeting
still open, or its .live.json copy still there): its final save would overwrite the corrections.

    GET  /api/transcript            lines (each with likely_echo, decision Q48), the file's sha256,
                                    and whether it can be corrected
    GET  /api/audio?line=N          the line's audio as WAV
    GET  /api/ping                  keeps the review running while the page has unsaved edits
    POST /api/rename                {"base_sha256", "edit_id", "from": "Voice 2", "to": "Name"}
    POST /api/save                  {"base_sha256", "edit_id", "edits": {"N": "text"}}
"""
import hashlib
import hmac
import json
import os
import secrets
import sqlite3
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from typing import Callable, Dict, List, Optional, Tuple
from urllib.parse import parse_qs, urlsplit

from . import audio_enhance, audio_store, live_transcriber, replay, transcript
from .store import parse_ts

PAGE_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "review_page.html")
MAX_BODY = 1 << 20                 # 1 MB of corrections is far more than any transcript needs
SOCKET_TIMEOUT_S = 10              # a stuck browser connection cannot hold the server

MEETING_FIELDS = ("id", "platform", "title", "started_at", "ended_at")
OFFER_WITHIN_S = 12 * 3600      # the page offers to combine only recordings this close


class ApiError(Exception):
    def __init__(self, status: int, reason: str, message: str):
        super().__init__(message)
        self.status, self.reason = status, reason


def load_page() -> bytes:
    """The Meeting Details page (review_page.html): self-contained, no external loads."""
    with open(PAGE_PATH, "rb") as f:
        return f.read()


def _int(value, what: str) -> int:
    if isinstance(value, int) and not isinstance(value, bool):
        return value
    if isinstance(value, str) and value.isdigit():
        return int(value)
    raise ApiError(400, "bad_request", "%s must be a line number" % what)


class ReviewServer(HTTPServer):
    """One meeting's review server. `store_factory()` opens a Store; it is called in the
    serving thread for each request (SQLite connections stay in the thread that made them)."""

    def __init__(self, data_dir: str, audio_dir: str, meeting_id: str,
                 store_factory: Callable, keystore, page: Optional[bytes] = None,
                 log=None, port: int = 0, clock: Callable[[], float] = time.monotonic):
        super().__init__(("127.0.0.1", port), _Handler)
        self.data_dir, self.audio_dir, self.meeting_id = data_dir, audio_dir, meeting_id
        self.store_factory, self.keystore = store_factory, keystore
        self.page = page if page is not None else load_page()
        self.log = log or sys.stderr
        self.token = secrets.token_urlsafe(32)
        self.host = "127.0.0.1:%d" % self.server_address[1]
        self.clock = clock
        self.last_request = clock()     # last request that carried the token (see run())
        self._floors: Dict[Tuple[str, str], float] = {}   # noise floor per recording

    @property
    def url(self) -> str:
        return "http://%s/?t=%s" % (self.host, self.token)

    @property
    def path(self) -> str:
        return transcript.transcript_path(self.data_dir, self.meeting_id)

    # -- the three operations ---------------------------------------------------------------

    def _read(self) -> Tuple[bytes, Dict]:
        try:
            raw = transcript.read_bytes(self.path)       # the text; the file may be encrypted
        except FileNotFoundError:
            raise ApiError(404, "no_transcript", "this meeting has no saved transcript yet")
        except transcript.transcript_crypto.TranscriptCryptoError as e:
            raise ApiError(500, "cannot_decrypt", "the transcript cannot be decrypted: %s" % e)
        return raw, json.loads(raw.decode("utf-8"))

    def _calls(self, store) -> List[Dict]:
        """This meeting, then the meetings merged into it (STORY-L01), oldest first."""
        meeting = store.meeting(self.meeting_id)
        if meeting is None:
            raise ApiError(404, "no_meeting", "this meeting no longer exists")
        return [meeting] + store.parts(self.meeting_id)

    def _merged(self, calls: List[Dict]) -> Tuple[bytes, List[Dict]]:
        """A merged meeting read as one: each part's lines in order, times counted from the
        first part's start. Read-only: each part's file stays its own."""
        raws, lines = [], []
        start = parse_ts(calls[0]["started_at"])
        previous_end = None
        for call in calls:
            path = transcript.transcript_path(self.data_dir, call["id"])
            try:
                raw = transcript.read_bytes(path)
            except FileNotFoundError:
                raw = b""
            except transcript.transcript_crypto.TranscriptCryptoError as e:
                raise ApiError(500, "cannot_decrypt", "a part cannot be decrypted: %s" % e)
            raws.append(raw)
            segments = transcript.from_dict(json.loads(raw.decode("utf-8"))) if raw else []
            echo = transcript.likely_echo(segments)
            offset = int((parse_ts(call["started_at"]) - start).total_seconds() * 1000)
            note = None
            if previous_end is not None:
                away = int((parse_ts(call["started_at"]) - parse_ts(previous_end)).total_seconds())
                note = "left and rejoined: %s not recorded" % (
                    "%d min" % round(away / 60) if away >= 60 else "%d s" % away)
                if not segments:
                    note += "; no transcript for the rejoined part"
            for i, seg in enumerate(segments):
                lines.append({"part": call["id"], "part_line": i, "speaker": seg.speaker,
                              "source": seg.source, "start_ms": seg.start_ms + offset,
                              "end_ms": seg.end_ms + offset,
                              "start": transcript.fmt_ms(seg.start_ms + offset),
                              "text": seg.text, "original_text": seg.original_text,
                              "likely_echo": echo[i], "part_note": note if i == 0 else None})
            previous_end = call["ended_at"]
        for n, line in enumerate(lines):
            line["line"] = n
        if not any(raws):
            raise ApiError(404, "no_transcript", "this meeting has no saved transcript yet")
        return b"\0".join(raws), lines

    def _locked_reason(self, store) -> Optional[str]:
        """Why the transcript cannot be corrected right now, or None."""
        calls = self._calls(store)
        meeting = calls[0]
        if len(calls) > 1:
            return ("this call is %d recordings combined, so corrections are turned off"
                    % len(calls))
        if meeting["ended_at"] is None:
            return "the meeting is still being recorded; correct it once it has ended"
        if os.path.exists(live_transcriber.live_path(self.data_dir, self.meeting_id)):
            return "the transcript is still being finished; try again in a moment"
        return None

    def transcript(self) -> Dict:
        store = self.store_factory()
        try:
            locked = self._locked_reason(store)
            calls = self._calls(store)
            meeting = calls[0]
            merge = self._merge_info(store, calls)
            # A browser call whose window title showed a Meet code is a Google Meet call.
            shown = dict(meeting)
            if shown["platform"] == "other" and store.entries(self.meeting_id,
                                                              "meeting.call_code"):
                shown["platform"] = "meet"
        finally:
            store.close()
        if len(calls) > 1:
            raw, lines = self._merged(calls)
            return {"meeting": {k: shown[k] for k in MEETING_FIELDS},
                    "sha256": hashlib.sha256(raw).hexdigest(), "editable": False,
                    "locked_reason": locked, "merge": merge, "lines": lines}
        raw, data = self._read()
        segments = transcript.from_dict(data)
        echo = transcript.likely_echo(segments)
        return {"meeting": {k: shown[k] for k in MEETING_FIELDS},
                "sha256": hashlib.sha256(raw).hexdigest(),
                "editable": locked is None, "locked_reason": locked, "merge": merge,
                "lines": [{"line": i, "speaker": s.speaker, "source": s.source,
                           "start_ms": s.start_ms, "end_ms": s.end_ms,
                           "start": transcript.fmt_ms(s.start_ms), "text": s.text,
                           "original_text": s.original_text, "likely_echo": echo[i]}
                          for i, s in enumerate(segments)]}

    def _merge_info(self, store, calls: List[Dict]) -> Dict:
        """What the page needs for the merge controls: meetings this one could be merged with,
        the parts already merged into it (each can be undone), and the meeting it is itself
        part of (when opened on its own)."""
        def brief(m):
            return {k: m[k] for k in ("id", "platform", "started_at", "ended_at")}
        def near(m):    # a call left and rejoined is close in time; days apart is another call
            return any((parse_ts(m["started_at"]) - parse_ts(r["ended_at"])).total_seconds()
                       <= OFFER_WITHIN_S
                       and (parse_ts(r["started_at"]) - parse_ts(m["ended_at"])).total_seconds()
                       <= OFFER_WITHIN_S for r in calls)
        return {"candidates": [dict(brief(c["meeting"])) for c in
                               store.merge_candidates(self.meeting_id) if near(c["meeting"])],
                "parts": [brief(p) for p in calls[1:]],
                "merged_into": store.merged_into(self.meeting_id)}

    def merge(self, body: Dict) -> Dict:
        """Merge another meeting with this one (STORY-L01's link, from Meeting Details). The
        earlier of the two becomes the meeting shown. Same idempotent store call as the
        merge command: asking twice changes nothing the second time."""
        other = body.get("other_id")
        if not isinstance(other, str) or not other:
            raise ApiError(400, "bad_request", "say which meeting to merge with")
        store = self.store_factory()
        try:
            me = store.meeting(self.meeting_id)
            them = store.meeting(other)
            if me is None or them is None:
                raise ApiError(404, "no_meeting", "that meeting no longer exists")
            first, second = ((them, me) if them["started_at"] < me["started_at"] else (me, them))
            try:
                _entry, created = store.merge_meetings(first["id"], second["id"],
                                                       "the user, in Meeting Details")
            except (KeyError, ValueError) as e:
                raise ApiError(409, "cannot_merge", "not merged: %s" % (e.args[0] if e.args else e))
        finally:
            store.close()
        self.meeting_id = first["id"]
        return {"ok": True, "created": created, "meeting_id": self.meeting_id}

    def unmerge(self, body: Dict) -> Dict:
        """Undo a merge: a part of this meeting (or this meeting itself, when it was opened
        as a part) is its own meeting again."""
        part = body.get("part_id")
        if not isinstance(part, str) or not part:
            raise ApiError(400, "bad_request", "say which part to separate")
        store = self.store_factory()
        try:
            if part != self.meeting_id and part not in [p["id"] for p in store.parts(self.meeting_id)]:
                raise ApiError(400, "bad_request", "that meeting is not part of this one")
            done = store.unmerge(part, "the user, in Meeting Details")
        finally:
            store.close()
        return {"ok": True, "changed": done, "meeting_id": self.meeting_id}

    def audio(self, line: int) -> Tuple[bytes, Dict]:
        store = self.store_factory()
        try:
            calls = self._calls(store)
        finally:
            store.close()
        if len(calls) > 1:
            lines = self._merged(calls)[1]
            if not 0 <= line < len(lines):
                raise ApiError(404, "no_line", "there is no line %d" % line)
            part, i = lines[line]["part"], lines[line]["part_line"]
            segments = transcript.from_dict(json.loads(transcript.read_bytes(
                transcript.transcript_path(self.data_dir, part)).decode("utf-8")))
        else:
            part, i = self.meeting_id, line
            segments = transcript.from_dict(self._read()[1])
        if not 0 <= i < len(segments):
            raise ApiError(404, "no_line", "there is no line %d" % line)
        s = segments[i]
        failures: List[str] = []

        def clean(pcm: bytes) -> bytes:
            pcm, failure = self._enhance(pcm, part, s.source, line)
            if failure:
                failures.append(failure)
            return pcm
        try:
            wav, info = replay.clip(self.audio_dir, self.keystore, part, s.source,
                                    s.start_ms, s.end_ms, transform=clean)
            return wav, dict(info, as_recorded=bool(failures))
        except replay.ReplayError as e:
            raise ApiError(400 if e.reason == "bad_request" else 422, e.reason, str(e))

    def _enhance(self, pcm: bytes, part: str, source: str,
                 line: int) -> Tuple[bytes, Optional[str]]:
        """The clip with the audio settings applied, or as recorded when that fails; either
        way the audit log says which (STORY-012)."""
        settings, filters, failure = None, (), None
        try:
            settings = audio_enhance.load_settings(self.data_dir)
        except (ValueError, OSError) as e:
            failure = "the audio settings cannot be read: %s" % e
        if settings is not None:
            floor = 0.0
            if settings["noise_reduction"]:
                key = (part, source)
                try:
                    if key not in self._floors:     # reads the whole recording, so only once
                        self._floors[key] = audio_enhance.noise_floor_db(*replay.recording(
                            self.audio_dir, self.keystore, part, source))
                    floor = self._floors[key]
                except (audio_store.AudioIntegrityError, audio_store.KeyStoreError,
                        OSError) as e:      # damage elsewhere must not stop this line playing
                    failure = "the noise level of the recording cannot be measured: %s" % e
            if failure is None:
                pcm, filters, failure = audio_enhance.process(pcm, floor_db=floor, **settings)
        if failure:
            print("[MeetingMind review] line %d plays as recorded: %s" % (line, failure),
                  file=self.log)
        try:
            store = self.store_factory()
            try:
                store.audit("audio.enhanced", "error" if failure else "ok", part,
                            {"source": source, "settings": settings, "applied": list(filters),
                             "reason": failure})
            finally:
                store.close()
        except sqlite3.Error as e:          # a busy database must not stop the playback
            print("[MeetingMind review] line %d: the play was not logged: %s" % (line, e),
                  file=self.log)
        return pcm, failure

    def save(self, body: Dict) -> Dict:
        edits_in = body.get("edits")
        if not isinstance(edits_in, dict) or not edits_in:
            raise ApiError(400, "bad_request", "no corrections were sent")
        edits = {_int(k, "edit"): v for k, v in edits_in.items()}
        store = self.store_factory()
        try:
            locked = self._locked_reason(store)
            if locked:
                raise ApiError(409, "locked", locked)
            if not os.path.exists(self.path):
                raise ApiError(404, "no_transcript", "this meeting has no saved transcript yet")
            try:
                return transcript.correct(self.path, edits, store, body.get("base_sha256"),
                                          body.get("edit_id"))
            except transcript.StaleTranscriptError as e:
                raise ApiError(409, "stale", str(e))
            except transcript.TranscriptError as e:
                raise ApiError(400, "bad_request", str(e))
            except transcript.CorrectionNotSaved as e:
                print("[MeetingMind] %s" % e, file=self.log)
                raise ApiError(500, "not_saved", str(e))
        finally:
            store.close()

    def rename(self, body: Dict) -> Dict:
        """Give a voice a name for this meeting (STORY-L02): {"base_sha256", "edit_id", "from",
        "to"}. Same lock, stale check and error mapping as save."""
        old, new = body.get("from"), body.get("to")
        if not isinstance(old, str) or not isinstance(new, str):
            raise ApiError(400, "bad_request", "a rename needs the voice and the new name")
        store = self.store_factory()
        try:
            locked = self._locked_reason(store)
            if locked:
                raise ApiError(409, "locked", locked)
            if not os.path.exists(self.path):
                raise ApiError(404, "no_transcript", "this meeting has no saved transcript yet")
            try:
                return transcript.rename_speaker(self.path, old, new, store,
                                                 body.get("base_sha256"), body.get("edit_id"))
            except transcript.StaleTranscriptError as e:
                raise ApiError(409, "stale", str(e))
            except transcript.TranscriptError as e:
                raise ApiError(400, "bad_request", str(e))
            except transcript.CorrectionNotSaved as e:
                print("[MeetingMind] %s" % e, file=self.log)
                raise ApiError(500, "not_saved", str(e))
        finally:
            store.close()


class _Handler(BaseHTTPRequestHandler):
    server: ReviewServer
    timeout = SOCKET_TIMEOUT_S
    server_version = "MeetingMind"
    sys_version = ""

    def log_message(self, fmt, *args):        # path only: the token stays out of the log
        print("[MeetingMind review] %s %s" % (self.command, urlsplit(self.path).path),
              file=self.server.log)

    def _send(self, status: int, body: bytes, ctype: str, extra: Optional[Dict] = None):
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy",
                         "default-src 'self'; script-src 'unsafe-inline'; "
                         "style-src 'unsafe-inline'; media-src blob:; "
                         "frame-ancestors 'none'; base-uri 'none'; form-action 'none'")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def _json(self, status: int, data: Dict):
        self._send(status, json.dumps(data).encode("utf-8"), "application/json")

    def _allowed(self, query: Dict) -> bool:
        if self.headers.get("Host") != self.server.host:
            return False
        given = self.headers.get("X-MeetingMind-Token") or (query.get("t") or [""])[0]
        return hmac.compare_digest(given.encode("utf-8"), self.server.token.encode("utf-8"))

    def _handle(self, work):
        url = urlsplit(self.path)
        query = parse_qs(url.query)
        if not self._allowed(query):
            return self._json(403, {"error": "forbidden", "message": "not allowed"})
        self.server.last_request = self.server.clock()   # refused requests do not keep it alive
        try:
            work(url.path, query)
        except ApiError as e:
            self._json(e.status, {"error": e.reason, "message": str(e)})
        except Exception as e:      # unreadable file, busy database...: answer, log, never drop
            print("[MeetingMind review] %s failed: %s: %s"
                  % (url.path, type(e).__name__, e), file=self.server.log)
            self._json(500, {"error": "failed", "message": "%s: %s" % (type(e).__name__, e)})

    def do_GET(self):
        def work(path, query):
            if path == "/":
                self._send(200, self.server.page, "text/html; charset=utf-8")
            elif path == "/api/ping":                     # the page, while edits are unsaved
                self._json(200, {"ok": True})
            elif path == "/api/transcript":
                self._json(200, self.server.transcript())
            elif path == "/api/audio":
                wav, info = self.server.audio(_int((query.get("line") or [""])[0], "line"))
                self._send(200, wav, "audio/wav",
                           {"X-MeetingMind-Cut-Short": "1" if info["cut_short"] else "0",
                            "X-MeetingMind-As-Recorded": "1" if info["as_recorded"] else "0"})
            else:
                raise ApiError(404, "not_found", "no such page")
        self._handle(work)

    def do_POST(self):
        def work(path, query):
            handlers = {"/api/save": self.server.save, "/api/merge": self.server.merge,
                        "/api/unmerge": self.server.unmerge,
                        "/api/rename": self.server.rename}
            if path not in handlers:
                raise ApiError(404, "not_found", "no such page")
            if self.headers.get("Content-Type", "").split(";")[0].strip() != "application/json":
                raise ApiError(415, "bad_request", "send the corrections as JSON")
            length = _int(self.headers.get("Content-Length", ""), "Content-Length")
            if length > MAX_BODY:
                raise ApiError(413, "bad_request", "too much data")
            try:
                body = json.loads(self.rfile.read(length).decode("utf-8"))
            except ValueError:
                raise ApiError(400, "bad_request", "the corrections are not valid JSON")
            if not isinstance(body, dict):
                raise ApiError(400, "bad_request", "the corrections are not valid JSON")
            self._json(200, handlers[path](body))
        self._handle(work)


def run(server: ReviewServer, stop: threading.Event, idle_s: float, poll_s: float = 0.5) -> str:
    """Serve until `stop` is set ("stopped") or no request with the token has come for
    `idle_s` seconds ("idle"). The server is shut down and its port closed either way."""
    worker = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": poll_s},
                              name="meetingmind-review", daemon=True)
    worker.start()
    try:
        while not stop.wait(poll_s):
            if server.clock() - server.last_request >= idle_s:
                return "idle"
        return "stopped"
    finally:
        server.shutdown()
        server.server_close()
        worker.join(timeout=SOCKET_TIMEOUT_S)
