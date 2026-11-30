"""Demo of STORY-001's criteria: the real process-list detector reading a made-up process list,
driving the engine with the fake audio capture (no real audio is recorded).
Run: python3 scripts/demo_detection.py"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from meetingmind.adapters import FakeAlerts, FakeCapture, ProcessDetector  # noqa: E402
from meetingmind.clock import FakeClock  # noqa: E402
from meetingmind.engine import Engine  # noqa: E402
from meetingmind.store import Store  # noqa: E402

ZOOM_OPEN = "/Applications/zoom.us.app/Contents/MacOS/zoom.us\n/usr/sbin/cfprefsd\n"
ZOOM_IN_CALL = ZOOM_OPEN + "/Applications/zoom.us.app/Contents/Frameworks/cpthost.app/Contents/MacOS/CptHost\n"
processes = {"now": ZOOM_OPEN}

clock, capture = FakeClock(), FakeCapture()
store = Store(":memory:", clock)
engine = Engine(store, ProcessDetector(lambda timeout_s: processes["now"]), capture, FakeAlerts())


def step(label, seconds=0, every=5):
    for _ in range(max(1, int(seconds // every))):
        if seconds:
            clock.advance(every)
        engine.tick()
    meeting = (store.meetings() or [None])[-1]
    state = capture.state(meeting["id"]) if meeting else "-"
    print("%-46s meeting: %-10s capture: %s" % (label, meeting["status"] if meeting else "none", state))


step("Zoom open, not in a call")
processes["now"] = ZOOM_IN_CALL
step("Zoom joins a meeting (CptHost appears)")
started = store.entries(event="capture.started")[0]["detail"]
print("  capture.started: meeting_started_at=%s consent_record_id=%s... sources=%s"
      % (started["meeting_started_at"], started["consent_record_id"][:8], started["sources"]))
processes["now"] = ZOOM_OPEN
step("Meeting over, window left open: +55 s", 55)
step("+5 s more (60 s with no call)", 5)
print("\nAudit trail:")
for e in store.entries():
    print("  %s  %-17s %s" % (e["recorded_at"], e["event"], e["status"]))
print("verify(): %s" % (store.verify() or "no problems"))
