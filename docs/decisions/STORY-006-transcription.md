# STORY-006 — Real-time transcription with speaker identification (REQ-003, 004, 039, 040, 041)

## Q41: How does the transcript tell speakers apart?

**Decision (user, 2026-12-07): by audio source.** The microphone stream is labelled **You**, the
call's system-audio stream is labelled **Remote**.

Options considered:

| Option | What it needs | Why not / why |
|---|---|---|
| **By audio source** (chosen) | Nothing new: capture already records `microphone` and `system_audio` as separate encrypted streams | Fully local, no new dependency, and overlap is exact: two people talking at once are on two streams, so both statements are kept and neither is guessed |
| Source + voice clustering (Remote 1/2/3) | A pip dependency (e.g. sherpa-onnx) and a speaker-embedding model download | More work, accuracy uncertain on this machine; can be added later without changing the transcript format |
| pyannote | torch plus a Hugging Face access token (a credential) | Heavy, and the token is a secret to manage; the project prefers local processing |

What was found on the machine: Python 3.9 with the standard library only (no numpy or torch);
`whisper-cli` with `large-v3-turbo`. whisper-cli's own `-tdrz` marks speaker *turns* only (no
identity, English-only model), and `--diarize` needs one stereo file, so neither replaces this.

**Known limitation:** several remote participants all appear as **Remote**. Telling them apart
is an open item for a later story. The transcript keeps `source` on every segment, so a later
diarizer can split `Remote` into named speakers without changing the format.

**Overlap and order (REQ-040, REQ-041):** each source is transcribed on its own; the transcript
is the segments of all sources sorted by start time (ties broken by source, then end time), so
order is deterministic and overlapping speech appears as two interleaved statements with
overlapping time ranges.

**Timestamps (REQ-039):** measured from the audio itself (byte offset in the stream / 32,000
bytes per second), not the wall clock, so they cannot drift away from the audio segment they
describe.

## Q42: How does the live transcript keep up with the meeting (REQ-003, 2–5 s)?

**Decision (user, 2026-12-08): a smaller model for the live transcript.** The `small` model
(488 MB, from the same Hugging Face address `transcription-setup` already lists) does the live
pass. STORY-008 can later redo the saved transcript with `large-v3-turbo` for accuracy.

What was measured on this Mac (Apple M2, 16 GB, Metal GPU in use):

| Setup | Time per ~4 s window |
|---|---|
| `whisper-cli` + large-v3-turbo (model loaded each run) | 2.9–4.1 s |
| `whisper-server` + large-v3-turbo (model kept loaded) | 3.0–3.5 s |
| `whisper-cli` + large-v3-turbo with `--audio-ctx 256` | 3.3 s, and it repeated words ("Marketing Marketing …") |

Whisper always processes a fixed 30 s of audio per call, so a short window costs about the same
as a long one; loading the model was not the bottleneck. With two sources, every 4 s of meeting
made ~6 s of work: the live transcript would fall further and further behind.

Options considered: the `small` model (chosen); the `base` model (148 MB, fastest, weaker on
names and numbers); keep large-v3-turbo with ~8 s windows (keeps up, but text ~8–11 s late,
outside REQ-003's 2–5 s).

## Q43: Should `delete` also remove transcripts, though it is a STORY-020 file?

**Decision (user, 2026-12-08): yes, as part of STORY-006.** `delete <meeting>` removed only the
audio folder, so the transcripts this story creates would have survived a "permanent" delete,
breaking the guardrail that users can delete their data permanently. It now also removes
`transcripts/<id>.json`, the live working copy and any half-written `.tmp`, checks they are gone,
and names them in the `meeting.deleted` audit line (`transcripts_removed`). A transcript that will
not go leaves the meeting not deleted, with a `meeting.delete_failed` line; running it again
finishes. "Not a meeting" (discard) removes the transcript too, with `transcript.discarded`.

Options: fix it in this story (chosen, because this story creates the files); a separate STORY-020
commit; leave it open.

## Found in the close-out review: a meeting's transcript must never be overwritten

Capture can stop and start again within one meeting (the engine turns a pause that will not
take into a stop; resuming calls start), and MeetingMind itself can restart while a meeting is
open. Both used to start a fresh transcriber whose save replaced the earlier part. Now the new
transcriber continues the earlier part (from memory, or from the saved or live file on disk),
and keeps counting time from the meeting's recorded audio (the encrypted files are measured
with capture's own key), so timestamps stay aligned with the audio. A restart of MeetingMind is
a `transcript.gap` line saying where it continued and how the times were found.
