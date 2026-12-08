# STORY-007 demo — transcript correction and audio replay (REQ-021)

## 1. Made-up data (reproducible)

`python3 scripts/demo_story007.py` builds a made-up meeting (two lines, encrypted tone audio),
starts the real review server on 127.0.0.1 and talks to it over HTTP, as the page does.

```
1. transcript: [(0, 'You', '00:00:01.000', 'lets meat on friday'), (1, 'Remote', '00:00:02.600', 'friday works for me')]
   replay line 0: HTTP 200, WAV 2.00 s, 16000 Hz
2. save: HTTP 200 {"changed": 1, "sha256": "f4c882a3312718ff7ff7a2e1bfce06cc46a40965a7f1710ae23200d4687de3d1"}
   stored: text="let's meet on Friday" original_text='lets meat on friday'
   same Save sent again: HTTP 200 {"changed": 0, "sha256": "f4c882a3312718ff7ff7a2e1bfce06cc46a40965a7f1710ae23200d4687de3d1"}
3. audit transcript.corrected: {"line": 0, "speaker": "You", "start_ms": 1000, "end_ms": 2500, "edit_id": "demo-1"} words in audit: False
   audit lines: corrected=1 saved=2
   file mode: 600
   failure path, no such line: HTTP 404 {"error": "no_line", "message": "there is no line 5"}
```

- Criterion 1 (replay and correct): line 0's audio comes back as WAV (the line plus 250 ms
  either side), and the line is corrected through the same endpoint the page's Save uses.
- Criterion 2 (stored with the corrections): the file holds the new text and, beside it, what
  speech-to-text heard. Sending the same Save again changes nothing.
- Criterion 3 (audit): one `transcript.corrected` entry per changed line, with times, speaker,
  edit id and hashes, but not the words; then `transcript.saved`.

## 2. Real meeting, in the browser (2026-12-09)

`python3 -m meetingmind review <meeting id>` on a real STORY-006 meeting (800 lines, about
20 minutes of transcript), page checked in a browser. Meeting words are not copied here.

| Check | Result |
|---|---|
| Page loads | platform, start time and 800 lines; each line has time, speaker, ▶ and a text box |
| Replay is the right moment | Whisper (small) run on two returned clips gave the same words as the transcript for a Remote line, and the line's words for a You line, which showed a wrong word |
| Both speakers have sound | clips 2.5–3.5 s, not silent |
| Edit | the line is highlighted; Save and Discard appear; leaving the page warns |
| Discard | asks first; then restores the text and hides the buttons |
| Text selection | text boxes are selectable (`user-select: auto`) |
| Save | "Saved 1 correction."; after a reload the line shows "edited — heard: …"; the file has `original_text` on that one line only |
| Audit | `transcript.corrected` (line, speaker, times, hashes, edit id; no words) then `transcript.saved` |

Found while checking: the time column was too narrow for `hh:mm:ss.mmm` and overlapped the
speaker name; widened (`review_page.html`).
