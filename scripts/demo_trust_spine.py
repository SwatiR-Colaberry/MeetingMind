"""Demo of STORY-059's criteria with a made-up call. Run: python3 scripts/demo_trust_spine.py"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from meetingmind.adapters import CallSignal, FakeAlerts, FakeCapture, FakeDetector  # noqa: E402
from meetingmind.clock import FakeClock  # noqa: E402
from meetingmind.engine import Engine  # noqa: E402
from meetingmind.store import Store  # noqa: E402

clock, detector = FakeClock(), FakeDetector()
store = Store(":memory:", clock)
engine = Engine(store, detector, FakeCapture(), FakeAlerts())


def show(title):
    print("\n" + title)
    for e in store.entries():
        print("  %3d  %s  %-20s %-7s" % (e["seq"], e["recorded_at"], e["event"], e["status"]))


detector.signals = [CallSignal("zoom", "demo-call", "zoom.us", in_call=True, call_audio=True)]
engine.tick()
show("1. First detection of a meeting:")
for _ in range(10):
    clock.advance(5)
    engine.tick()
show("2. Detection triggered 10 more times (no new lines):")
detector.fail_next = 1
clock.advance(5)
engine.tick()
clock.advance(5)
engine.tick()
show("3. A detection run that fails, then one that recovers:")
print("\nverify(): %s" % (store.verify() or "no problems"))
