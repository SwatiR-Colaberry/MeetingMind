#!/bin/zsh
# STORY-006 demo: live transcript with speaker labels, on the real app, without anyone talking.
#
#   scripts/demo_story006.sh            make the audio, then run the demo
#   scripts/demo_story006.sh --audio    only make the audio files (to copy you.m4a to a phone)
#   scripts/demo_story006.sh --speak    no phone: you read the "You" lines aloud when prompted
#
# Setup (see docs/demo/STORY-006-demo.md):
#   - headphones on the Mac, so the microphone does not hear the "Remote" voice;
#   - you.m4a on your phone, ready to play next to the Mac's microphone.
# The Mac plays remote.wav in QuickTime (recorded as system audio -> "Remote"); the phone plays
# the "You" lines into the microphone (-> "You"). A separate data folder keeps your real
# meetings and audit trail untouched; it borrows your downloaded whisper models.
set -euo pipefail
zmodload zsh/datetime                       # EPOCHREALTIME, for the --speak prompts
REPO=${0:A:h:h}
OUT=${DEMO_DIR:-$HOME/MeetingMind-demo}
DATA=$OUT/data
MODELS="$HOME/Library/Application Support/MeetingMind/models"
mkdir -p "$OUT" "$DATA"
chmod 700 "$DATA"
[[ -e "$DATA/models" ]] || ln -s "$MODELS" "$DATA/models"

# ---- 1. the two voices, from the dialogue (timings in seconds from the start) ----------------
python3 - "$OUT" <<'EOF'
import os, subprocess, sys, wave
out = sys.argv[1]
LINES = [  # (start s, who, text)  -- keep in step with docs/demo/STORY-006-demo.md
    (0.0,  "You",    "Good morning everyone. Today we review the budget for the second quarter."),
    (3.0,  "Remote", "Sorry to jump in. I have the spreadsheet open."),
    (8.5,  "You",    "Great. Marketing asked for more money this quarter."),
    (12.5, "Remote", "Spending went up by twelve percent. Most of it was travel."),
    (22.0, "You",    "Then let us cut travel next month."),
    (24.0, "Remote", "Agreed. I will send the numbers on Friday."),
    (29.0, "You",    "Thanks everyone. That is all for today."),
]
VOICE = {"You": "Samantha", "Remote": "Daniel"}
RATE, tracks = 16000, {"You": bytearray(), "Remote": bytearray()}
for i, (start, who, text) in enumerate(LINES):
    aiff, wav = os.path.join(out, "line%d.aiff" % i), os.path.join(out, "line%d.wav" % i)
    subprocess.run(["say", "-v", VOICE[who], "-o", aiff, text], check=True, timeout=60)
    subprocess.run(["afconvert", "-f", "WAVE", "-d", "LEI16@16000", "-c", "1", aiff, wav],
                   check=True, timeout=60)
    with wave.open(wav) as w:
        pcm = w.readframes(w.getnframes())
    t, at = tracks[who], int(start * RATE) * 2
    t.extend(b"\0" * max(0, at - len(t)))
    t[at:at + len(pcm)] = pcm
    os.remove(aiff); os.remove(wav)
end = max(len(t) for t in tracks.values()) + RATE * 2 * 3          # 3 s of quiet at the end
for who, name in (("You", "you"), ("Remote", "remote")):
    t = tracks[who]; t.extend(b"\0" * (end - len(t)))
    with wave.open(os.path.join(out, name + ".wav"), "wb") as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(RATE); w.writeframes(bytes(t))
with open(os.path.join(out, "you_lines.tsv"), "w") as f:   # the prompts for --speak
    f.writelines("%s\t%s\n" % (start, text) for start, who, text in LINES if who == "You")
subprocess.run(["afconvert", "-f", "m4af", "-d", "aac", os.path.join(out, "you.wav"),
                os.path.join(out, "you.m4a")], check=True, timeout=60)
print("audio: %s/remote.wav (Mac) and %s/you.m4a (phone), %.0f s each" % (out, out, end / 32000))
EOF
[[ "${1:-}" == "--audio" ]] && exit 0
SPEAK=0; [[ "${1:-}" == "--speak" ]] && SPEAK=1
LENGTH=$(python3 -c "import wave;w=wave.open('$OUT/remote.wav');print(int(w.getnframes()/w.getframerate())+1)")

# ---- 2. record, watch the live transcript, play "Remote" ------------------------------------
cd "$REPO"
LOG=$OUT/record.log
python3 -m meetingmind --data-dir "$DATA" record --label story6-demo --platform zoom > "$LOG" 2>&1 &
REC=$!
LIVE=""
cleanup() {                                 # on any early exit, do not leave a recorder running
  [[ -n "$LIVE" ]] && kill $LIVE 2>/dev/null
  kill -INT $REC 2>/dev/null && wait $REC 2>/dev/null
  return 0
}
trap cleanup EXIT
MID=""
for _ in {1..40}; do                        # up to 20 s for capture to start
  MID=$(grep -oE "RECORDING [0-9a-f-]+" "$LOG" | awk '{print $2}' || true)
  [[ -n "$MID" ]] && break
  kill -0 $REC 2>/dev/null || break
  sleep 0.5
done
if [[ -z "$MID" ]]; then
  echo "recording did not start:"; cat "$LOG"; kill $REC 2>/dev/null || true; exit 1
fi
echo "recording meeting $MID"
open -g -a "QuickTime Player"               # AppleScript fails with -600 until QuickTime is running
for _ in {1..20}; do pgrep -xq "QuickTime Player" && break; sleep 0.5; done
pgrep -xq "QuickTime Player" || { echo "QuickTime Player did not start"; exit 1; }
sleep 1
if (( SPEAK )); then
  echo ">>> Read each line marked SAY aloud as it appears. Starting in 3 s; your first line:"
  echo ">>>   $(head -n 1 "$OUT/you_lines.tsv" | cut -f2)"
else
  echo ">>> START THE PHONE NOW (you.m4a). The Mac starts the Remote voice in 3 s."
fi
sleep 3
osascript -e "tell application \"QuickTime Player\" to play (open POSIX file \"$OUT/remote.wav\")" >/dev/null
if (( SPEAK )); then                        # same clock as remote.wav, so the turns line up
  ( t0=$EPOCHREALTIME
    while IFS=$'\t' read -r at text; do
      wait_s=$(( at - (EPOCHREALTIME - t0) )); (( wait_s > 0 )) && sleep $wait_s
      echo ">>> SAY: $text"
    done < "$OUT/you_lines.tsv" ) &
fi
python3 -m meetingmind --data-dir "$DATA" live --meeting "$MID" &
LIVE=$!
sleep $LENGTH
osascript -e 'tell application "QuickTime Player" to close every document saving no' >/dev/null || true
kill -INT $REC                              # same as Ctrl+C: stop and save
wait $REC || true
wait $LIVE || true
trap - EXIT

# ---- 3. what was saved ------------------------------------------------------------------------
echo; echo "== record log"; cat "$LOG"
echo; echo "== saved transcript and its audit line"
python3 - "$DATA" "$MID" <<'EOF'
import os, sys, sqlite3, json
sys.path.insert(0, ".")
from meetingmind import transcript as T
data, mid = sys.argv[1:]
path = T.transcript_path(data, mid)
if not os.path.exists(path):
    sys.exit("no saved transcript at %s" % path)
segs = T.load(path)[1]
for s in segs:
    print("  " + T.render_line(s))
print("  %d statements, speakers %s, %d overlapping pairs"
      % (len(segs), sorted({s.speaker for s in segs}), len(T.overlaps(segs))))
db = sqlite3.connect(os.path.join(data, "meetingmind.db"))
for ev, st, detail in db.execute("SELECT event, status, detail FROM audit_entries WHERE "
                                 "meeting_id = ? AND event LIKE 'transcript.%' ORDER BY seq", (mid,)):
    print("  audit: %s %s %s" % (ev, st, detail))
EOF
