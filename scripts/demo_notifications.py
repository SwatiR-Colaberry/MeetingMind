"""Demo of STORY-003's criteria: the engine with the real Notifier, a made-up Zoom call and the
fake audio capture (no real audio, no real meeting). Notifications go to a temporary outbox;
the menu-bar app is not involved (tests/test_menubar.py covers that half).
Run: python3 scripts/demo_notifications.py"""
import io
import os
import shutil
import sys
import tempfile
from datetime import timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from meetingmind.adapters import CallSignal, FakeCapture, FakeDetector  # noqa: E402
from meetingmind.clock import FakeClock  # noqa: E402
from meetingmind.engine import Engine, Settings  # noqa: E402
from meetingmind.notify import Notifier, outbox_dir, transcript_ready  # noqa: E402
from meetingmind.store import Store  # noqa: E402

clock, detector = FakeClock(), FakeDetector()
store = Store(":memory:", clock)
outbox = outbox_dir(tempfile.mkdtemp(prefix="mm-demo-"))
notifier = Notifier(store, outbox, log=io.StringIO())
engine = Engine(store, detector, FakeCapture(), notifier, Settings())


def queued():
    return sorted(os.listdir(outbox)) if os.path.isdir(outbox) else []


def trail():
    for e in store.entries(event="notification.sent"):
        print("    audit  %s  notification.sent  type=%s channel=%s"
              % (e["recorded_at"], e["detail"]["type"], e["detail"]["channel"]))


def run_for(seconds, every=5):
    for _ in range(int(seconds // every)):
        clock.advance(every)
        engine.tick()


print("1. A Zoom call starts (criterion 1)")
detector.signals = [CallSignal("zoom", "demo-call", "zoom.us", in_call=True)]
engine.tick()
run_for(60)                                           # a minute of ticks: still one notification
mid = store.open_meeting("zoom", "demo-call")["id"]
print("    queued for the app:", [n.split("-")[0] for n in queued()])
trail()

print("2. The user pauses for 2 minutes, then the call ends")
gap = engine.pause(mid, "user", "the user")
run_for(120)                                          # the call goes on while paused
engine.resume(gap["id"], "user resumed")
detector.signals = []
run_for(60)
print("    meeting status:", store.meeting(mid)["status"])
for name in queued():
    os.remove(os.path.join(outbox, name))             # what the app does after showing it
trail()

print("3. Transcription finishes: STORY-008 will call transcript_ready() (criterion 2's hook)")
first = transcript_ready(notifier, store.meeting(mid), timezone.utc)
again = transcript_ready(notifier, store.meeting(mid), timezone.utc)
print("    first call: %s, second call: %s" % (first["status"], again["status"]))
trail()

print("4. Failure path: the outbox cannot be written")
other, _ = store.detect_meeting("teams", "demo-call-2")
shutil.rmtree(outbox)
with open(outbox, "w") as f:
    f.write("a file where the folder should be")
result = notifier.show(other["id"], "detected", "MeetingMind detected a teams call.")
failed = store.entries(event="notification.failed")[-1]
print("    result: %s; audit: notification.failed type=%s error=%s"
      % (result["status"], failed["detail"]["type"], failed["detail"]["error"].split(":")[0]))
print("audit trail verifies:", store.verify() == [])
