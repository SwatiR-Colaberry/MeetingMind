"""STORY-L01 demo: one line per acceptance criterion, run on a fake clock with made-up Meet
codes. No microphone, no real call, no real person. Run: python3 scripts/demo_story_l01.py"""
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from test_call_codes import Call, X, Y  # noqa: E402


def fresh():
    shim = unittest.TestCase()
    shim.addCleanup = lambda fn, *a, **k: None       # the demo closes nothing it must verify
    return Call(shim)


def line(n, text, ok):
    print("%d. %-78s %s" % (n, text, "OK" if ok else "FAILED"))
    return ok


def main() -> int:
    results = []
    c = fresh(); c.join(X); c.leave(60); c.join(X); c.leave(60)
    first, second = c.meetings()
    results.append(line(1, "same code back within 5 min: merged into one meeting, by 'automatic'",
                        c.store.merged_into(second["id"]) == first["id"]
                        and c.entries("meeting.merged")[0]["detail"]["merged_by"] == "automatic"))
    c = fresh(); c.join(X); c.leave(10); c.join(Y)
    results.append(line(2, "different code seconds later: a new meeting, the first one closed",
                        len(c.meetings()) == 2 and c.meetings()[0]["ended_at"] is not None))
    c = fresh(); c.join(X); c.leave(400); c.join(X); c.leave(60)
    first, second = c.meetings()
    results.append(line(3, "same code after more than 5 min: a new meeting, not merged",
                        c.store.merged_into(second["id"]) is None))
    c = fresh(); c.join(X); c.join(None, seconds=30)
    results.append(line(4, "code hidden by another tab: the meeting carries on unchanged",
                        len(c.meetings()) == 1 and c.meetings()[0]["ended_at"] is None))
    c = fresh(); c.join(None); c.leave(60); c.join(None); c.leave(60)
    results.append(line(5, "no code seen: two separate meetings, never merged by itself",
                        len(c.meetings()) == 2 and not c.entries("meeting.merged")))
    c = fresh(); c.join(X); c.leave(60); c.join(X); c.leave(60)
    [m] = c.entries("meeting.merged")
    results.append(line(6, "the merge is logged with both codes, the reason and the time",
                        m["detail"]["codes"] == [X, X] and "same meeting code" in m["detail"]["reason"]
                        and bool(m["recorded_at"])))
    c = fresh(); c.join(X); c.leave(25)
    results.append(line(7, "a left call closes within 20 s (user's decision, 2026-12-15)",
                        c.meetings()[0]["ended_at"] is not None))
    print("demo: %s" % ("all criteria shown" if all(results) else "FAILED"))
    return 0 if all(results) else 1


if __name__ == "__main__":
    sys.exit(main())
