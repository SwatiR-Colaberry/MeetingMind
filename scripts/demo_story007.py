"""STORY-007 demo on made-up data: replay a line, correct it, save, show the audit."""
import http.client, json, os, struct, sys, tempfile, threading, wave, io
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from meetingmind import audio_store as A, review_server, transcript as T
from meetingmind.clock import FakeClock
from meetingmind.store import Store

d = tempfile.mkdtemp(); db = os.path.join(d, "m.db"); audio = os.path.join(d, "audio")
s = Store(db, FakeClock()); mid = s.detect_meeting("zoom", "demo-call")[0]["id"]; s.end_meeting(mid, "call ended")
T.save(T.transcript_path(d, mid), mid, [T.make_segment("microphone", 1000, 2500, "lets meat on friday"),
                                        T.make_segment("system_audio", 2600, 4000, "friday works for me")], s)
s.close()
keys = A.MemoryKeyStore()
for src in ("microphone", "system_audio"):
    w = A.EncryptedAudioWriter(A.segment_path(audio, mid, src, 1), keys.get_or_create(), mid, src, 1)
    w.write(struct.pack("<h", 900) * A.SAMPLE_RATE * 5); w.close()
srv = review_server.ReviewServer(d, audio, mid, lambda: Store(db, FakeClock()), keys, page=b"<p>page</p>", log=io.StringIO())
threading.Thread(target=srv.serve_forever, daemon=True).start()
def call(m, p, body=None):
    c = http.client.HTTPConnection("127.0.0.1", srv.server_address[1], timeout=5)
    h = {"X-MeetingMind-Token": srv.token}
    if body is not None: h["Content-Type"] = "application/json"
    c.request(m, p, body=json.dumps(body).encode() if body is not None else None, headers=h)
    r = c.getresponse(); raw = r.read(); c.close(); return r.status, raw
st, raw = call("GET", "/api/transcript"); tr = json.loads(raw)
print("1. transcript:", [(l["line"], l["speaker"], l["start"], l["text"]) for l in tr["lines"]])
st, wav = call("GET", "/api/audio?line=0")
with wave.open(io.BytesIO(wav)) as w: print("   replay line 0: HTTP %d, WAV %.2f s, %d Hz" % (st, w.getnframes() / w.getframerate(), w.getframerate()))
st, raw = call("POST", "/api/save", {"base_sha256": tr["sha256"], "edit_id": "demo-1", "edits": {"0": "let's meet on Friday"}})
print("2. save: HTTP %d %s" % (st, raw.decode()))
line = json.loads(call("GET", "/api/transcript")[1])["lines"][0]
print("   stored: text=%r original_text=%r" % (line["text"], line["original_text"]))
st, raw = call("POST", "/api/save", {"base_sha256": tr["sha256"], "edit_id": "demo-1", "edits": {"0": "let's meet on Friday"}})
print("   same Save sent again: HTTP %d %s" % (st, raw.decode()))
s = Store(db, FakeClock())
for e in s.entries(mid, "transcript.corrected"):
    print("3. audit transcript.corrected:", json.dumps({k: e["detail"][k] for k in ("line", "speaker", "start_ms", "end_ms", "edit_id")}),
          "words in audit:", "meet" in json.dumps(e["detail"]))
print("   audit lines: corrected=%d saved=%d" % (len(s.entries(mid, "transcript.corrected")), len(s.entries(mid, "transcript.saved"))))
print("   file mode: %o" % (os.stat(T.transcript_path(d, mid)).st_mode & 0o777))
st, raw = call("GET", "/api/audio?line=5"); print("   failure path, no such line: HTTP %d %s" % (st, raw.decode()))
srv.shutdown(); srv.server_close()
