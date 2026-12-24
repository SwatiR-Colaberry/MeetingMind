# STORY-012: noise reduction and audio enhancement

Decided with the user on 2026-12-24.

## Decisions

1. **The stored recording is never changed.** A copy is cleaned when a line is played on the
   review page. A filter that distorts the sound loses nothing, and can be turned off.
2. **ffmpeg, on this computer.** `highpass`, `afftdn` for noise, `dynaudnorm` for enhancement.
   If it is missing, fails, hangs, changes the length or clips the sound, the audio is used as
   recorded and the audit log says why.
3. **Noise reduction is on by default, enhancement is off.**
4. **The noise level is measured from the whole recording** (its quietest tenth). A fixed
   level only worked on very quiet noise, and ffmpeg's `tn=1` tracking made it worse.
5. **Transcription uses the original audio** (measurement below).

## Questions the user asked during the build

**Does it record me while I am muted in Zoom, without headphones?** Yes. The call app's mute
only stops your voice reaching the others; MeetingMind reads the Mac's microphone directly, with
or without headphones. The muted speech is in the encrypted recording and may be in the
transcript. Today: "Pause recording" stops it, but stops the call audio too; only the whole
meeting can be deleted. Options: a "Don't record my microphone" switch in MeetingMind (works for
every call app, flipped separately from the app's mute), or following each app's mute button
(extra permission, different per app, breaks when apps change). **Decided:** the switch, for
every call app, as a new story after STORY-012.

**What should I listen for when comparing?** Whether hiss, hum or fan noise is quieter, and
whether voices still sound natural, not muffled, watery or cut off.

## Enhancement and background noise (measured 2026-12-24)

On the microphone side of a real 10-minute recording (levels only), enhancement raised the
quietest fifth by 9 dB and the loudest by 4 dB. A threshold (`t=0.01`) brings that to 4 dB and
2 dB: less boost to noise, and less lift to voices. It is reduced, not removed, and enhancement
stays off by default. Noise reduction alone lowered the quietest fifth 3 dB (a quiet room) and
left voice level unchanged. The user compared by ear and thought noise reduction "on" sounded
better, but was not certain.

## Does cleaning help transcription? (measured 2026-12-24)

Six sentences (90 words) spoken by six macOS `say` voices, noise added at set signal-to-noise
ratios, transcribed by the app's `transcribe_window`. Words wrong out of 90:

| Noise, signal-to-noise | As recorded | Noise reduction | With enhancement too |
|---|---|---|---|
| none | 2 | 2 | 2 |
| white 20 dB | 2 | 2 | 2 |
| white 10 dB | 5 | 5 | 5 |
| white 5 dB | 9 | 6 | 6 |
| white 0 dB | 17 | 17 | 21 |
| pink 10 dB | 2 | 4 | 4 |
| pink 5 dB | 6 | 6 | 4 |
| pink 0 dB | 12 | 11 | 10 |
| brown 5 dB | 4 | 5 | 5 |
| brown 0 dB | 3 | 4 | 4 |
| **Total (900 words)** | **62** | **62** | **63** |

No overall gain, so cleaning is not used for transcripts.

## Limits

- Synthetic voices and steady generated noise. Real rooms, keyboards and other people talking
  were not tested.
- One noise level per recording: noise that changes during a call is handled less well.
- A recording with no pauses would measure too high a noise level and could dull quiet speech.
- `export-wav` writes the audio as recorded.

## Found in the close-out review

- A damaged audio file elsewhere in the recording stopped a good line playing. The line now
  plays as recorded and the log says why.
- Changing a setting and changing it back during a meeting left the last log line wrong.
- When cleaning failed, the review page said nothing. It now says it is playing as recorded.
