"""STORY-007: the Meeting Details server (REQ-021). A real server on 127.0.0.1, real HTTP.

What it must guarantee: only the page it hands out can use it (token, exact Host); a line's
audio plays or says why not; corrections are saved and audited, refused while the live
transcriber may still overwrite them, and a failed save says so."""
import hashlib
import http.client
import io
import json
import os
import struct
import sys
import tempfile
import threading
import unittest
import unittest.mock
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from meetingmind import audio_enhance  # noqa: E402
from meetingmind import audio_store as A  # noqa: E402
from meetingmind import live_transcriber, review_server  # noqa: E402
from meetingmind import transcript as T  # noqa: E402
from meetingmind.clock import FakeClock  # noqa: E402
from meetingmind.store import Store  # noqa: E402
from meetingmind import transcript as _transcript_for_keys  # noqa: E402
from meetingmind.audio_store import MemoryKeyStore as _MemoryKeys  # noqa: E402
_transcript_for_keys.set_key_store(_MemoryKeys())   # STORY-009: transcripts are saved encrypted


class ReviewServerTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.db = os.path.join(self.dir, "m.db")
        self.audio_dir = os.path.join(self.dir, "audio")
        store = Store(self.db, FakeClock())
        self.mid = store.detect_meeting("zoom", "call-1")[0]["id"]
        store.end_meeting(self.mid, "call ended")
        T.save(T.transcript_path(self.dir, self.mid),
               self.mid, [T.make_segment("microphone", 100, 600, "so the plan is"),
                          T.make_segment("system_audio", 200, 900, "can you here me")], store)
        store.close()
        self.keys = A.MemoryKeyStore()
        for source in ("microphone", "system_audio"):
            w = A.EncryptedAudioWriter(A.segment_path(self.audio_dir, self.mid, source, 1),
                                       self.keys.get_or_create(), self.mid, source, 1)
            w.write(struct.pack("<h", 5) * A.SAMPLE_RATE)
            w.close()
        self.log = io.StringIO()
        self.srv = review_server.ReviewServer(
            self.dir, self.audio_dir, self.mid, lambda: Store(self.db, FakeClock()), self.keys,
            page=b"<!DOCTYPE html><p>page</p>", log=self.log)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def tearDown(self):
        self.srv.shutdown()
        self.srv.server_close()

    def call(self, method, path, body=None, token=True, headers=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.srv.server_address[1], timeout=5)
        h = dict(headers or {})
        if token:
            h.setdefault("X-MeetingMind-Token", self.srv.token)
        data = None
        if body is not None:
            data = json.dumps(body).encode("utf-8")
            h.setdefault("Content-Type", "application/json")
        conn.request(method, path, body=data, headers=h)
        r = conn.getresponse()
        raw = r.read()
        conn.close()
        if r.getheader("Content-Type") == "application/json":
            return r.status, json.loads(raw), r
        return r.status, raw, r

    def test_a_transcript_the_key_cannot_open_is_refused_loudly(self):
        """STORY-009: the wrong key must give a clear error, never an empty or partial page."""
        previous = T._KEY_STORE
        self.addCleanup(T.set_key_store, previous)
        T.set_key_store(A.MemoryKeyStore())                 # not the key it was saved with
        status, body, _ = self.call("GET", "/api/transcript")
        self.assertEqual(status, 500)
        self.assertEqual(body["error"], "cannot_decrypt")
        self.assertNotIn("forty", json.dumps(body))

    def entries(self, event):
        store = Store(self.db, FakeClock())
        try:
            return store.entries(self.mid, event)
        finally:
            store.close()

    def save(self, edits, base=None, edit_id="save-1"):
        if base is None:
            base = self.call("GET", "/api/transcript")[1]["sha256"]
        return self.call("POST", "/api/save",
                         {"base_sha256": base, "edit_id": edit_id, "edits": edits})

    # -- who may use it -------------------------------------------------------------------

    def test_listens_on_this_mac_only(self):
        self.assertEqual(self.srv.server_address[0], "127.0.0.1")
        self.assertTrue(self.srv.url.startswith("http://127.0.0.1:"))

    def test_no_token_or_wrong_token_is_refused(self):
        self.assertEqual(self.call("GET", "/api/transcript", token=False)[0], 403)
        self.assertEqual(self.call("GET", "/api/transcript",
                                   headers={"X-MeetingMind-Token": "guess"})[0], 403)
        self.assertEqual(self.call("GET", "/?t=" + self.srv.token, token=False)[0], 200)

    def test_another_host_name_is_refused(self):
        # DNS rebinding: a web page's own domain resolving to 127.0.0.1
        port = self.srv.server_address[1]
        status = self.call("GET", "/api/transcript",
                           headers={"Host": "evil.example:%d" % port})[0]
        self.assertEqual(status, 403)

    def test_the_token_is_never_logged(self):
        self.call("GET", "/?t=" + self.srv.token, token=False)
        self.assertIn("GET /", self.log.getvalue())
        self.assertNotIn(self.srv.token, self.log.getvalue())

    # -- reading and replaying --------------------------------------------------------------

    def test_transcript_lists_every_line_with_speaker_and_time(self):
        status, data, _ = self.call("GET", "/api/transcript")
        self.assertEqual(status, 200)
        self.assertTrue(data["editable"])
        self.assertEqual([(l["line"], l["speaker"], l["start"]) for l in data["lines"]],
                         [(0, "You", "00:00:00.100"), (1, "Remote", "00:00:00.200")])
        self.assertEqual([l["likely_echo"] for l in data["lines"]], [False, False])
        self.assertEqual(data["sha256"], hashlib.sha256(
            T.read_bytes(T.transcript_path(self.dir, self.mid))).hexdigest())   # of the text

    def test_likely_echo_is_marked_and_the_file_is_left_as_it_was(self):
        path = T.transcript_path(self.dir, self.mid)
        store = Store(self.db, FakeClock())
        T.save(path, self.mid, [T.make_segment("system_audio", 1000, 3000, "Yes, I can hear you clearly."),
                                T.make_segment("microphone", 1050, 3050, "Yes, I can hear you clearly."),
                                T.make_segment("microphone", 4000, 6000, "Good, then let us begin.")],
               store)
        store.close()
        with open(path, "rb") as f:
            before = f.read()
        data = self.call("GET", "/api/transcript")[1]
        self.assertEqual([(l["speaker"], l["likely_echo"]) for l in data["lines"]],
                         [("Remote", False), ("You", True), ("You", False)])
        with open(path, "rb") as f:
            self.assertEqual(f.read(), before)

    def merge_a_rejoined_part(self):
        """STORY-L01: a second meeting, 2 min after this one, merged into it."""
        clock = FakeClock()
        clock.advance(10 * 60)
        store = Store(self.db, clock)
        part = store.detect_meeting("zoom", "call-2")[0]["id"]
        clock.advance(60)
        store.end_meeting(part, "call ended")
        T.save(T.transcript_path(self.dir, part), part,
               [T.make_segment("microphone", 500, 900, "sorry, I dropped out")], store)
        store.merge_meetings(self.mid, part, "tester")
        store.close()
        w = A.EncryptedAudioWriter(A.segment_path(self.audio_dir, part, "microphone", 1),
                                   self.keys.get_or_create(), part, "microphone", 1)
        w.write(struct.pack("<h", 7) * A.SAMPLE_RATE)
        w.close()
        return part

    def test_a_separated_middle_recording_can_be_combined_again(self):
        middle = self.merge_a_rejoined_part()
        store = Store(self.db, FakeClock())
        try:
            later = dict(store.meeting(middle))
            later.update(id="later", call_id="later", started_at="2099-01-01T10:00:00.000Z",
                         ended_at="2099-01-01T10:05:00.000Z")
            with store._tx() as cur:
                cur.execute("INSERT INTO meetings (%s) VALUES (%s)" % (
                    ",".join(later), ",".join("?" * len(later))), list(later.values()))
            store.merge_meetings(self.mid, "later", "test")
            store.unmerge(middle, "test")
            self.assertIn(middle, [c["meeting"]["id"] for c in store.merge_candidates(self.mid)])
            entry, created = store.merge_meetings(self.mid, middle, "test")
            self.assertTrue(created)
            self.assertGreaterEqual(entry["detail"]["away_s"], 0)
            self.assertEqual([p["id"] for p in store.parts(self.mid)], [middle, "later"])
        finally:
            store.close()

    def test_a_recording_from_days_later_is_not_offered(self):
        store = Store(self.db, FakeClock())
        try:
            later = dict(store.meeting(self.mid))
            later.update(id="later", call_id="later", started_at="2099-01-01T10:00:00.000Z",
                         ended_at="2099-01-01T10:05:00.000Z")
            with store._tx() as cur:
                cur.execute("INSERT INTO meetings (%s) VALUES (%s)" % (
                    ",".join(later), ",".join("?" * len(later))), list(later.values()))
            self.assertTrue(store.merge_candidates(self.mid), "the store would allow it")
        finally:
            store.close()
        _status, data, _ = self.call("GET", "/api/transcript")
        self.assertEqual(data["merge"]["candidates"], [])

    def test_a_merged_meeting_reads_as_one_read_only_transcript(self):
        part = self.merge_a_rejoined_part()
        status, data, _ = self.call("GET", "/api/transcript")
        self.assertEqual(status, 200)
        self.assertFalse(data["editable"])
        self.assertIn("2 recordings combined", data["locked_reason"])
        self.assertNotIn(part, data["locked_reason"], "no ID codes on screen")
        lines = data["lines"]
        self.assertEqual([(l["line"], l["part"], l["text"]) for l in lines],
                         [(0, self.mid, "so the plan is"), (1, self.mid, "can you here me"),
                          (2, part, "sorry, I dropped out")])
        self.assertEqual(lines[2]["start_ms"], 10 * 60 * 1000 + 500, "counted from the first start")
        self.assertIsNone(lines[0]["part_note"])
        self.assertRegex(lines[2]["part_note"], r"^left and rejoined: \d+ min not recorded$")
        status, body, _ = self.call("POST", "/api/save", {"base_sha256": data["sha256"],
                                                          "edit_id": "e1", "edits": {"0": "x"}})
        self.assertEqual(status, 409)

    def another_meeting(self, platform="zoom", code="call-2"):
        """An ended meeting that starts 10 min after this one (not merged)."""
        clock = FakeClock()
        clock.advance(10 * 60)
        store = Store(self.db, clock)
        mid = store.detect_meeting(platform, code)[0]["id"]
        clock.advance(60)
        store.end_meeting(mid, "call ended")
        store.close()
        return mid

    def test_the_page_is_offered_the_meetings_it_could_merge_with(self):
        other = self.another_meeting()
        self.another_meeting("teams", "call-3")      # a different app: never offered
        data = self.call("GET", "/api/transcript")[1]
        self.assertEqual([c["id"] for c in data["merge"]["candidates"]], [other])
        self.assertEqual(data["merge"]["parts"], [])
        self.assertIsNone(data["merge"]["merged_into"])

    def test_merge_from_meeting_details_links_the_calls_once_and_audits_it(self):
        other = self.another_meeting()
        status, out, _ = self.call("POST", "/api/merge", {"other_id": other})
        self.assertEqual((status, out["created"], out["meeting_id"]), (200, True, self.mid))
        again = self.call("POST", "/api/merge", {"other_id": other})
        self.assertEqual((again[0], again[1]["created"]), (200, False))
        store = Store(self.db, FakeClock())
        try:
            merged = store.entries(other, "meeting.merged")
            self.assertEqual(len(merged), 1, "asking twice writes one audit line")
            self.assertEqual(merged[0]["detail"]["merged_by"], "the user, in Meeting Details")
            self.assertEqual(store.merged_into(other), self.mid)
        finally:
            store.close()
        data = self.call("GET", "/api/transcript")[1]
        self.assertEqual([p["id"] for p in data["merge"]["parts"]], [other])

    def test_merging_into_a_later_meeting_shows_the_earlier_one(self):
        other = self.another_meeting()
        self.srv.meeting_id = other                    # the page was opened on the later call
        status, out, _ = self.call("POST", "/api/merge", {"other_id": self.mid})
        self.assertEqual((status, out["meeting_id"]), (200, self.mid))
        self.assertEqual(self.srv.meeting_id, self.mid)

    def test_a_merge_that_is_refused_changes_nothing(self):
        other = self.another_meeting("teams", "call-3")
        status, out, _ = self.call("POST", "/api/merge", {"other_id": other})
        self.assertEqual((status, out["error"]), (409, "cannot_merge"))
        self.assertIn("different apps", out["message"])
        self.assertEqual(self.call("POST", "/api/merge", {})[0], 400)
        self.assertEqual(self.call("POST", "/api/merge", {"other_id": "nope"})[0], 404)
        store = Store(self.db, FakeClock())
        try:
            self.assertEqual(store.entries(other, "meeting.merged"), [])
            self.assertIsNone(store.merged_into(other))
        finally:
            store.close()

    def test_undo_separates_a_part_and_refuses_a_stranger(self):
        part = self.merge_a_rejoined_part()
        stranger = self.another_meeting("zoom", "call-9")
        self.assertEqual(self.call("POST", "/api/unmerge", {"part_id": stranger})[0], 400)
        status, out, _ = self.call("POST", "/api/unmerge", {"part_id": part})
        self.assertEqual((status, out["changed"]), (200, True))
        store = Store(self.db, FakeClock())
        try:
            self.assertIsNone(store.merged_into(part))
            self.assertEqual(len(store.entries(part, "meeting.unmerged")), 1)
        finally:
            store.close()
        self.assertEqual(self.call("GET", "/api/transcript")[1]["merge"]["parts"], [])

    def test_a_line_of_a_merged_part_plays_that_parts_audio(self):
        self.merge_a_rejoined_part()
        status, body, headers = self.call("GET", "/api/audio?line=2")
        self.assertEqual(status, 200)
        self.assertEqual(body[:4], b"RIFF")

    def test_a_line_plays_as_wav(self):
        status, wav, r = self.call("GET", "/api/audio?line=1")
        self.assertEqual((status, r.getheader("Content-Type")), (200, "audio/wav"))
        self.assertTrue(wav.startswith(b"RIFF"))
        self.assertEqual(r.getheader("Cache-Control"), "no-store")

    def plays(self):
        store = Store(self.db, FakeClock())
        try:
            return store.entries(event="audio.enhanced")
        finally:
            store.close()

    def test_a_played_line_is_cleaned_and_logged_and_the_recording_is_not_changed(self):
        path = A.segment_path(self.audio_dir, self.mid, "system_audio", 1)
        with open(path, "rb") as f:
            stored = f.read()
        status, wav, _ = self.call("GET", "/api/audio?line=1")
        self.assertEqual(status, 200)
        line = self.plays()[-1]
        self.assertEqual((line["status"], line["meeting_id"]), ("ok", self.mid))
        self.assertEqual(line["detail"]["settings"],
                         {"noise_reduction": True, "enhancement": False})
        self.assertEqual(line["detail"]["applied"][0], "highpass=f=80")
        with open(path, "rb") as f:
            self.assertEqual(f.read(), stored)

    def test_with_both_settings_off_the_line_plays_as_recorded(self):
        audio_enhance.save_settings(self.dir, {"noise_reduction": False})
        status, wav, _ = self.call("GET", "/api/audio?line=1")
        self.assertEqual(status, 200)
        self.assertEqual(set(struct.unpack("<%dh" % ((len(wav) - 44) // 2), wav[44:])), {5})
        self.assertEqual(self.plays()[-1]["detail"]["applied"], [])

    def test_when_noise_reduction_fails_the_line_still_plays_and_the_log_says_why(self):
        with unittest.mock.patch.object(audio_enhance, "find_ffmpeg", lambda: None):
            status, wav, r = self.call("GET", "/api/audio?line=1")
        self.assertEqual((status, r.getheader("X-MeetingMind-As-Recorded")), (200, "1"))
        self.assertEqual(set(struct.unpack("<%dh" % ((len(wav) - 44) // 2), wav[44:])), {5})
        line = self.plays()[-1]
        self.assertEqual((line["status"], line["detail"]["reason"]),
                         ("error", "ffmpeg is not installed"))

    def test_a_damaged_file_elsewhere_in_the_recording_does_not_stop_a_line_playing(self):
        with open(A.segment_path(self.audio_dir, self.mid, "microphone", 2), "wb") as f:
            f.write(b"junk")
        status, _, r = self.call("GET", "/api/audio?line=0")
        self.assertEqual((status, r.getheader("X-MeetingMind-As-Recorded")), (200, "1"))
        line = self.plays()[-1]
        self.assertEqual(line["status"], "error")
        self.assertIn("cannot be measured", line["detail"]["reason"])

    def test_audio_that_cannot_play_says_why(self):
        # failure path: audio segment fails to replay
        os.remove(A.segment_path(self.audio_dir, self.mid, "system_audio", 1))
        status, data, _ = self.call("GET", "/api/audio?line=1")
        self.assertEqual((status, data["error"]), (422, "no_audio"))
        self.assertIn("call (system) audio", data["message"])
        self.assertEqual(self.call("GET", "/api/audio?line=0")[0], 200)   # the other still plays
        self.assertEqual(self.call("GET", "/api/audio?line=9")[0], 404)
        self.assertEqual(self.call("GET", "/api/audio?line=x")[0], 400)

    # -- saving -----------------------------------------------------------------------------

    def test_corrections_are_saved_and_audited(self):
        status, data, _ = self.save({"1": "can you hear me"})
        self.assertEqual((status, data["changed"]), (200, 1))
        line = self.call("GET", "/api/transcript")[1]["lines"][1]
        self.assertEqual((line["text"], line["original_text"]),
                         ("can you hear me", "can you here me"))
        self.assertEqual(len(self.entries("transcript.corrected")), 1)

    def test_no_saving_while_the_meeting_is_open(self):
        store = Store(self.db, FakeClock())
        open_id = store.detect_meeting("zoom", "call-2")[0]["id"]
        T.save(T.transcript_path(self.dir, open_id), open_id,
               [T.make_segment("microphone", 0, 500, "hello")], store)
        store.close()
        self.srv.meeting_id = open_id
        data = self.call("GET", "/api/transcript")[1]
        self.assertFalse(data["editable"])
        self.assertIn("still being recorded", data["locked_reason"])
        status, data, _ = self.save({"0": "hello there"}, base=data["sha256"])
        self.assertEqual((status, data["error"]), (409, "locked"))

    def test_no_saving_while_the_transcript_is_being_finished(self):
        live = live_transcriber.live_path(self.dir, self.mid)
        with open(live, "w") as f:
            f.write("{}")
        status, data, _ = self.save({"1": "can you hear me"})
        self.assertEqual((status, data["error"]), (409, "locked"))

    def test_a_page_opened_before_another_save_is_refused(self):
        old = self.call("GET", "/api/transcript")[1]["sha256"]
        self.save({"1": "can you hear me"}, base=old)
        status, data, _ = self.save({"0": "so the plan was"}, base=old, edit_id="save-2")
        self.assertEqual((status, data["error"]), (409, "stale"))

    def test_bad_saves_are_refused(self):
        self.assertEqual(self.save({"1": "  "})[0], 400)
        self.assertEqual(self.save({"one": "x"})[0], 400)
        self.assertEqual(self.save({})[0], 400)
        self.assertEqual(self.call("POST", "/api/save", {"edits": {"1": "x"}},
                                   headers={"Content-Type": "text/plain"})[0], 415)
        self.assertEqual(self.entries("transcript.corrected"), [])

    def test_a_failed_save_says_so_and_changes_nothing(self):
        # failure path: transcript corrections are not saved
        before = self.call("GET", "/api/transcript")[1]
        with mock.patch.object(T.os, "replace", side_effect=OSError("disk full")):
            status, data, _ = self.save({"1": "can you hear me"})
        self.assertEqual((status, data["error"]), (500, "not_saved"))
        self.assertIn("disk full", data["message"])
        self.assertEqual(self.call("GET", "/api/transcript")[1], before)
        self.assertEqual(len(self.entries("transcript.save_failed")), 1)


    def test_an_unexpected_failure_still_answers_not_saved(self):
        # failure path: corrections not saved because the database is busy; the page must get
        # an answer it can show, not a dropped connection
        import sqlite3
        before = self.call("GET", "/api/transcript")[1]
        with mock.patch.object(review_server.transcript, "correct",
                               side_effect=sqlite3.OperationalError("database is locked")):
            status, data, _ = self.save({"1": "can you hear me"})
        self.assertEqual(status, 500)
        self.assertIn("database is locked", data["message"])
        self.assertEqual(self.call("GET", "/api/transcript")[1], before)
        self.assertIn("database is locked", self.log.getvalue())

    def test_a_ping_keeps_the_review_alive(self):
        # unsaved edits: the page pings while you type, so the idle stop cannot strand them
        self.srv.last_request = -1.0
        status, data, _ = self.call("GET", "/api/ping")
        self.assertEqual((status, data), (200, {"ok": True}))
        self.assertGreater(self.srv.last_request, 0)
        status, _, _ = self.call("GET", "/api/ping", token=False)
        self.assertEqual(status, 403)

    # STORY-L02: give a voice a name
    def give_voice(self):
        store = Store(self.db, FakeClock())
        from dataclasses import replace
        path = T.transcript_path(self.dir, self.mid)
        segs = [replace(x, speaker="Voice 1") if x.source == "system_audio" else x
                for x in T.load(path)[1]]
        T.save(path, self.mid, segs, store)
        store.close()

    def rename(self, old="Voice 1", new="Priya", edit_id="r1", base=None):
        if base is None:
            base = self.call("GET", "/api/transcript")[1]["sha256"]
        return self.call("POST", "/api/rename", {"base_sha256": base, "edit_id": edit_id,
                                                 "from": old, "to": new})

    def test_a_voice_is_renamed_and_the_page_reads_the_new_name(self):
        self.give_voice()
        status, data, _ = self.rename()
        self.assertEqual((status, data["changed"]), (200, 1))
        lines = self.call("GET", "/api/transcript")[1]["lines"]
        self.assertEqual([x["speaker"] for x in lines], ["You", "Priya"])

    def test_renaming_twice_changes_nothing_more(self):
        self.give_voice()
        self.rename()
        status, data, _ = self.rename()                      # the page sent it again
        self.assertEqual((status, data["changed"]), (200, 0))
        self.assertEqual(len(self.entries("transcript.speaker_renamed")), 1)

    def test_bad_renames_are_refused_and_a_stale_page_is_told_to_reload(self):
        self.give_voice()
        self.assertEqual(self.rename(new="You")[0], 400)
        self.assertEqual(self.rename(old="You")[0], 400)
        self.assertEqual(self.call("POST", "/api/rename", {"edit_id": "x"})[0], 400)
        status, data, _ = self.rename(base="0" * 64)
        self.assertEqual((status, data["error"]), (409, "stale"))
        self.assertEqual(self.entries("transcript.speaker_renamed"), [])

    def test_no_renaming_while_the_transcript_is_being_finished(self):
        self.give_voice()
        with open(live_transcriber.live_path(self.dir, self.mid), "w") as f:
            f.write("{}")
        self.assertEqual(self.rename(base="x")[1]["error"], "locked")


if __name__ == "__main__":
    unittest.main()
