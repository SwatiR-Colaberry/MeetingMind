"""Demo of STORY-001 criterion 1 with call detection by microphone use, on made-up data:
the real AudioActivityDetector and Engine read a scripted `mmcapture audio-activity` output.
Nothing is recorded (FakeCapture). Run: python3 scripts/demo_mic_detection.py"""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from meetingmind.adapters import AudioActivityDetector, FakeAlerts, FakeCapture  # noqa: E402
from meetingmind.clock import FakeClock  # noqa: E402
from meetingmind.engine import Engine  # noqa: E402
from meetingmind.store import Store  # noqa: E402

DISCORD = {"pid": 11, "bundle": "com.hnc.Discord.helper.Renderer", "input": True, "output": True}
rows, t = [], [0.0]
clock = FakeClock()
store = Store(":memory:", clock)
capture = FakeCapture()


def helper(_path, _timeout):
    return json.dumps(rows)


def detector(**kw):
    return AudioActivityDetector("mmcapture", runner=helper, monotonic=lambda: t[0],
                                 wall=lambda: 1796212423.160 + t[0], **kw)


engine = Engine(store, detector(), capture, FakeAlerts())


def step(label, new_rows, seconds=0, ticks=1, eng=None):
    global rows
    rows = new_rows
    for _ in range(ticks):
        t[0] += seconds
        clock.advance(seconds)
        (eng or engine).tick()
    open_ = store.open_meetings()
    m = open_[0] if open_ else (store.meetings() or [None])[-1]
    state = capture.state(m["id"]) if m else "-"
    print("%-50s meeting: %-11s capture: %s" % (label, m["status"] if m else "none", state))


step("Muted in a Discord room all day (manual only)", [DISCORD])
teams = {"pid": 22, "bundle": "com.microsoft.teams2", "input": True, "output": True}
step("Teams call starts: its microphone input runs", [DISCORD, teams], 2)
step("Muted in Teams for 30 s (input stops)", [DISCORD, dict(teams, input=False)], 5, 6)
step("Unmuted", [DISCORD, teams], 2)
before = store.open_meetings()[0]["id"]
engine = Engine(store, detector(open_calls={m["platform"]: m["call_id"]
                                            for m in store.open_meetings()}),
                capture, FakeAlerts())
step("MeetingMind restarts mid-call", [DISCORD, teams], 2)
print("  same meeting after restart: %s" % (store.open_meetings()[0]["id"] == before))
step("Leaves the call: +60 s with no Teams audio", [DISCORD], 5, 12)

mid = store.meetings()[0]["id"]
print("\nAudit trail (%s):" % store.meetings()[0]["platform"])
for e in store.entries(mid):
    print("  %s  %-17s %s" % (e["recorded_at"], e["event"], e["status"]))
print("meetings: %d   verify(): %s" % (len(store.meetings()), store.verify() or "no problems"))
