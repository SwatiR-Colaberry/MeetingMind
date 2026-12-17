"""STORY-L02 demo: a made-up call with four voices, some talking at once, and a known answer.

    python3 scripts/demo_story_l02.py [--threshold 0.8] [--keep FOLDER] [--min-right 11]

macOS only (the voices come from `say`). It needs the diarizer installed
(`python3 -m meetingmind diarizer-setup`). No microphone, no real call, no real person, and
nothing leaves this computer. It makes the call, runs the app's own diarizer and labeller on it,
and says how many of the lines got the right voice. --keep FOLDER keeps call.wav and truth.json
so you can listen to it. Exit 1 if fewer than --min-right (default 11) of the 19 lines are right.

Measured 2026-12-17 (threshold 0.8), two builds of this call that differ by a fraction of a
second: 14 and 12 of 19 lines right. Lines nobody talks over: 12 of 13 and 10 of 12. Lines where two
people talk at once: 2 of 6 and 2 of 7. A line gets one voice, so overlap is the weak spot, and one
short call is noisy (after choosing the voice heard alone: 68 of 95 over five speeds, 64 before): read the result as "about two in three", not as a precise score.
"""
import argparse
import array
import collections
import os
import subprocess
import sys
import tempfile
import wave
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from meetingmind import diarizer, voices  # noqa: E402
from meetingmind.transcript import make_segment  # noqa: E402

RATE = 16000
VOICE = {"A": "Aman", "B": "Tara", "C": "Daniel", "D": "Karen"}   # en_IN, en_IN, en_GB, en_AU
# (speaker, words, seconds after the previous line ends); a negative gap means talking over it.
CALL = [
    ("A", "Good morning everyone, thanks for joining. Today we need to decide the release date for the new billing module.", 0),
    ("C", "Morning. Before we start, I want to be clear that our finance team needs this before the end of the quarter.", 0.6),
    ("B", "We can do that, but the testing is not finished yet.", 0.7),
    ("B", "We still have eleven defects open, and four of them are serious.", 2.2),     # a pause mid-turn
    ("D", "Actually, sorry, can I add something about the serious ones?", -0.2),
    ("C", "No, wait, the serious ones are the payment ones, right?", -3.0),             # at once
    ("A", "One at a time please. Karen, please go ahead.", 0.4),
    ("D", "Thank you. Three of the four serious defects are fixed and waiting for retest. Only the refund one is still open.", 0.5),
    ("C", "Okay, good.", 0.2),
    ("A", "So what I hear is, the date depends on the refund defect, and on the retest.", 0.5),
    ("B", "I can retest by Thursday, if the fix is merged today.", -2.5),               # cuts in
    ("A", "Tara, please go ahead.", 0.3),
    ("B", "Sorry. I said I can retest by Thursday if the fix is merged today.", 0.4),
    ("C", "Then I am fine with the first of next month, but not later than that.", 0.7),
    ("A", "Agreed. Karen, can you confirm the test plan?", 0.5),
    ("D", "Yes, I will send it this afternoon.", 0.3),
    ("C", "Thank you very much.", 0.6),
    ("B", "Thanks, bye everyone.", -1.2),                                              # at once
    ("A", "Thanks all, we will close here.", 0.8),
]


def speak(folder, i, who, words):
    aiff, wav = "%s/u%d.aiff" % (folder, i), "%s/u%d.wav" % (folder, i)
    subprocess.run(["say", "-v", VOICE[who], "-r", "175", "-o", aiff, words], check=True)
    subprocess.run(["afconvert", "-f", "WAVE", "-d", "LEI16@16000", "-c", "1", aiff, wav],
                   check=True, stdout=subprocess.DEVNULL)
    with wave.open(wav) as w:
        s = array.array("h")
        s.frombytes(w.readframes(w.getnframes()))
    lo = next(k for k, v in enumerate(s) if abs(v) > 330)               # trim the silence
    hi = len(s) - next(k for k, v in enumerate(reversed(s)) if abs(v) > 330)
    return s[lo:hi]


def build(folder):
    cur, truth, parts = 0.0, [], []
    for i, (who, words, gap) in enumerate(CALL):
        s = speak(folder, i, who, words)
        start = max(0.0, cur + gap)
        end = start + len(s) / RATE
        parts.append((int(start * RATE), s))
        truth.append({"speaker": who, "text": words, "start": start, "end": end})
        cur = end
    mix = [0] * int((cur + 1) * RATE)
    for at, s in parts:
        for k, v in enumerate(s):
            mix[at + k] += v
    peak = max(abs(v) for v in mix) or 1
    pcm = array.array("h", (int(v * 29000 / peak) for v in mix))
    with wave.open(folder + "/call.wav", "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(RATE)
        w.writeframes(pcm.tobytes())
    return pcm.tobytes(), truth


def overlapped(truth, i):
    t = truth[i]
    return any(j != i and o["start"] < t["end"] and t["start"] < o["end"]
               for j, o in enumerate(truth))


def main(argv=None) -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--threshold", type=float, default=diarizer.THRESHOLD)
    p.add_argument("--keep", default=None)
    p.add_argument("--min-right", type=int, default=11)
    p.add_argument("--data-dir", default=os.path.expanduser("~/Library/Application Support/MeetingMind"))
    a = p.parse_args(argv)
    if sys.platform != "darwin":
        print("this demo needs macOS (`say`)", file=sys.stderr)
        return 2
    with tempfile.TemporaryDirectory(prefix="mm-demo-") as tmp:
        pcm, truth = build(tmp)
        if a.keep:
            os.makedirs(a.keep, exist_ok=True)
            os.replace(tmp + "/call.wav", a.keep + "/call.wav")
            import json
            with open(a.keep + "/truth.json", "w") as f:
                json.dump(truth, f, indent=1)
    try:
        turns = diarizer.diarize(pcm, a.data_dir, threshold=a.threshold)
    except diarizer.DiarizerFailed as e:
        print("the diarizer is not ready: %s" % e, file=sys.stderr)
        return 1
    lines = [make_segment("system_audio", int(t["start"] * 1000), int(t["end"] * 1000), t["text"])
             for t in truth]
    got = [s.speaker for s in voices.label_voices(lines, turns)]
    by = collections.defaultdict(collections.Counter)
    for t, g in zip(truth, got):
        by[g][t["speaker"]] += 1
    major = {g: c.most_common(1)[0][0] for g, c in by.items()}
    ok = [major[g] == t["speaker"] for t, g in zip(truth, got)]
    clear = [i for i in range(len(truth)) if not overlapped(truth, i)]
    over = [i for i in range(len(truth)) if overlapped(truth, i)]
    print("4 people, %d lines, %d voices found at threshold %g" % (len(truth), len(set(got)), a.threshold))
    for i, (t, g) in enumerate(zip(truth, got)):
        print("  %-6s %5.1f-%5.1f %-8s %s%s" % (VOICE[t["speaker"]], t["start"], t["end"], g,
              "ok" if ok[i] else "WRONG", "  (talking over each other)" if i in over else ""))
    print("right: %d of %d; where nobody talks over: %d of %d; where two talk at once: %d of %d"
          % (sum(ok), len(ok), sum(ok[i] for i in clear), len(clear),
             sum(ok[i] for i in over), len(over)))
    return 0 if sum(ok) >= a.min_right else 1


if __name__ == "__main__":
    sys.exit(main())
