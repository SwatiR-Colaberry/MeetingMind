# STORY-L03 — Back up the encryption key, so losing it does not lose every meeting

As a user whose recordings and transcripts are encrypted, I want a way to keep a copy of the key and to restore it, so that a lost Keychain, a wiped Mac or a new computer does not make every meeting unreadable.

**Release:** r1 · Real-Time Transcription (after STORY-009)
**Owner:** User
**Blocked by:** STORY-009
**Local story:** like STORY-L01, it lives only in this repo (the portal cap is 50). It is not in
`.colaberry/plan.json` or `progress.json`.
**Status:** built and closed 2026-12-16 (three commands: `key-status`, `key-backup`, `key-restore`). Three open questions below are still the user's to decide.

## Why this story exists

STORY-009 made transcripts AES-256-GCM encrypted with the same key as the audio. That key is one
random 256-bit value, created the first time MeetingMind recorded and kept in the macOS login
Keychain (service `MeetingMind`, account `audio-key-v1`). **There is no copy of it anywhere else.**
If that Keychain item is deleted, the Mac is wiped or replaced, or the login keychain is reset,
every transcript and recording becomes unreadable, permanently. STORY-009 recorded this as a known
limit ("Losing the Keychain key loses every transcript and recording; there is no key backup").
The user asked for it to be written up as its own story (2026-12-16).

## The requirement this satisfies

- **REQ-016** (Safety, must): the system must encrypt stored transcripts and audio recordings.
  Encryption that can destroy the user's own data by accident is only half of that requirement.
  The requirements do not say anything about key loss, so this story extends REQ-016; it should be
  added to `docs/REQUIREMENTS.md` when the story starts.

## How to build it (proposed, to be decided with the user)

1. **A key check, read-only.** `python3 -m meetingmind key-status` says whether the key exists and
   whether it opens one saved transcript and one saved recording. It never prints the key.
2. **A recovery key, shown once.** `python3 -m meetingmind key-backup` shows the key as a recovery
   phrase (words or groups of characters with a checksum) on the screen only, with a warning, and
   asks the user to keep it somewhere safe (a password manager or on paper). It is not written to a
   file, the audit trail, the log or the shell history.
3. **Restore.** `python3 -m meetingmind key-restore` asks for the phrase at a prompt (never as a
   command argument), checks the checksum, and puts the key back in the Keychain. It refuses when a
   key already exists, unless the user says to replace it, and it proves the restored key by opening
   a saved file before it reports success.

## Failure paths you must handle

- The phrase is mistyped or incomplete: refuse, say so, change nothing.
- A key already exists and the user restores a different one: refuse unless told to replace; never
  silently orphan the data written with the old key.
- The recovery key leaks into a log, the audit trail, a file or the shell history: it must not;
  tests look for it.
- The Keychain prompt is not answered, or the Keychain is locked: fail with a clear message within
  the usual timeout; change nothing.

## Acceptance — your stop condition

- [x] Given a key exists, when I ask for the status, then it says the key is present and opens a saved transcript and a saved recording, and the key is not shown
- [x] Given a key exists, when I ask for a recovery key, then it is shown once on screen with a warning, and it is not written to any file, log or audit line
- [x] Given the Keychain item is gone, when I restore with my recovery key, then an existing transcript and recording open again
- [x] Given I mistype the recovery key, when I restore, then it is refused and nothing changes; and given a different key already exists, it is refused unless I say replace
- [x] Trust: the key never appears in the audit trail, the logs or the Build Notes, and nothing is sent outside this computer

## Open questions for the user

- Where should the user keep the recovery key (password manager, paper, both)? The command can only
  show it; it cannot choose for them.
- Should MeetingMind remind the user, once, until a recovery key has been shown?
- Is iCloud Keychain sync wanted instead? It would back the key up without a phrase, but it puts the
  key with Apple, which is a privacy decision of its own.
