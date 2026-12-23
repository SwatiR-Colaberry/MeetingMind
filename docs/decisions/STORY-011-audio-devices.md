# STORY-011: decisions on audio devices (2026-12-23)

## What was decided

1. **Use Apple's Core Audio and AVFoundation.** The story asks to check before using a "platform-specific
   audio API". The capture helper already uses both, so nothing new is installed. User agreed.
2. **"Without interruption" means the same meeting carries on by itself,** with the lost time marked as a
   gap (scenario H1: within 2 s). A switch cannot be instant. User agreed.
3. **Follow the Mac's default microphone.** Weighed: matching the meeting app's own choice (needs a per-app
   reading that was not built). User agreed. A meeting app set to another microphone is not matched.
4. **Lost time is written as silence** into the microphone audio, up to 30 s, so both sides stay in step.
5. **One private alert per call when the devices change,** without device names. Added by the review.
6. **Criterion 2 stays unticked.** It names a Bluetooth headset; only a wired USB one was available.
   Weighed: counting the wired test, or rewording the criterion. User decided to leave it open.

## Checked on real calls (counts and times only)

- Built-in and USB microphone, both directions: 0.3-0.4 s lost, one attempt each.
- A switch while paused opened no microphone; a switch after resume was recorded.
