# STORY-006 demo — live transcript with speaker labels

Shows, on the real app: a live transcript appearing within a few seconds, each statement
labelled **You** or **Remote** with a timestamp, an interruption and overlapping speech kept in
order, and the saved transcript with its audit line. Nobody has to talk.

## How it works without talking

| Voice | Played by | Reaches MeetingMind as | Labelled |
|---|---|---|---|
| Remote (Daniel) | the Mac, in QuickTime | system audio (every app's sound) | **Remote** |
| You (Samantha) | your phone, held next to the Mac | the Mac's microphone | **You** |

**Wear headphones on the Mac.** Without them the microphone also hears the Remote voice from
the Mac's speakers and those words show up a second time as "You" (echo; MeetingMind has no
echo cancellation yet).

## Steps

1. Make the audio: `scripts/demo_story006.sh --audio`
   It writes `~/MeetingMind-demo/remote.wav` and `~/MeetingMind-demo/you.m4a`.
2. Send `you.m4a` to your phone (AirDrop) and have it ready to play.
3. Headphones on the Mac. Run: `scripts/demo_story006.sh`
4. When it prints `>>> START THE PHONE NOW`, press play on the phone, held near the Mac's
   microphone. The Mac starts the Remote voice 3 s later.
5. Watch the lines appear. After ~35 s it stops recording by itself (like Ctrl+C), then prints
   the saved transcript and its `transcript.saved` audit line.

**No phone?** Run `scripts/demo_story006.sh --speak` instead, with earphones on the Mac. Do not
play `you.m4a` on the Mac itself: anything the Mac plays is recorded as Remote, and its microphone
hears its own speakers, so both voices would appear under both names. With `--speak` the script
shows each You line as `>>> SAY: ...` at its moment; read it aloud into the microphone.

The demo uses its own data folder, `~/MeetingMind-demo/data`, so your real meetings and audit
trail are not touched. It borrows your downloaded whisper models.

## The dialogue

| Starts at | Who | Line |
|---|---|---|
| 0.0 s | You | Good morning everyone. Today we review the budget for the second quarter. |
| 3.0 s | Remote | Sorry to jump in. I have the spreadsheet open. *(interrupts You)* |
| 8.5 s | You | Great. Marketing asked for more money this quarter. |
| 12.5 s | Remote | Spending went up by twelve percent. Most of it was travel. |
| | | *(pause of about 4 s)* |
| 22.0 s | You | Then let us cut travel next month. |
| 24.0 s | Remote | Agreed. I will send the numbers on Friday. *(talks over You)* |
| 29.0 s | You | Thanks everyone. That is all for today. |

## What to expect

The two tracks fed straight into the transcriber (2026-12-08, `small` model) gave:

```
[00:00:00.000] You: Good morning everyone, today we review the budget
[00:00:02.050] Remote: Sorry to jump in.
[00:00:02.750] You: for the second quarter.
[00:00:04.200] Remote: I have the spreadsheet open.
[00:00:06.850] You: Great!
[00:00:09.000] You: Marketing asked for more money this quarter.
[00:00:12.400] Remote: Spending went up by 12%.
[00:00:14.650] Remote: Most of it was travel.
[00:00:21.700] You: Then let us cut travel next month.
[00:00:22.850] Remote: Agreed. I will stop.
[00:00:25.100] Remote: send the numbers on Friday.
[00:00:28.350] You: Thanks everyone, that is all for now.
[00:00:30.800] You: for today.
```

Through the phone and the microphone the words will differ a little. What should hold:

- every line says **You** or **Remote**, and the right one;
- lines are in time order, and the interruption at ~3 s and the overlap at ~24 s keep both
  speakers' words;
- each line appears a few seconds after it is spoken;
- at the end: `transcript.saved ok` with the segment count, `["Remote", "You"]` and a sha256.

Known weak spots, visible above: a sentence can be split where a 3-second window ends
("…the budget / for the second quarter"), and whisper sometimes mishears a word at that cut
("I will stop." / "for now."). Timestamps are accurate to about a second, because whisper places
the start of a statement within its window only roughly. STORY-008's full-quality pass after
the meeting is where these get better.

## If something goes wrong

- `recording did not start` with a permissions message: grant Microphone and Screen & System
  Audio Recording to the terminal (System Settings > Privacy & Security), then run it again.
- No `You` lines: the phone was too quiet or too far from the microphone.
- `Remote` words also appear as `You`: the Mac's speakers are on; use headphones.
- `QuickTime Player got an error: Application isn't running (-600)`: fixed; the script now
  opens QuickTime and waits for it before playing. If it still appears, open QuickTime once, then
  run the script again.
- `transcript.unavailable`: no whisper model found in `~/Library/Application Support/MeetingMind/models`.
