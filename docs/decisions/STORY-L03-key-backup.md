# STORY-L03: backing up the encryption key (REQ-016)

STORY-009 encrypted transcripts with the same key as the audio: one random 256-bit value in the
macOS Keychain (service `MeetingMind`, account `audio-key-v1`), with no other copy. This story adds
a way to keep a copy and put it back. Built as three commands, one step at a time, each approved
by the user before the next.

## Q&A with the user (2026-12-16)

**Q1. Write it up as its own story?**
The user asked for the key-loss risk (a known limit of STORY-009) to become a story.
**Answer: yes**, planned as local story STORY-L03 (the portal cap of 50 is full), alongside L04.

**Q2. "Why does it ask for a key?" / what do I enter?** (the user's question, paraphrased from the
session handoff; the exact wording was not kept)
Answer: in normal use it never asks. The key is made once and kept in the Keychain, and the app
reads it itself. The recovery phrase is only for the day the Keychain item is lost, and only
`key-restore` asks for it. **Outcome:** the user ran `key-backup` themselves and has a phrase.

**Q3. How is the key written down: words, or characters with a checksum?**
Chosen: `MM1-` plus 64 characters in groups of 4 (base32, A-Z and 2-7, so no 0/O or 1/I mix-ups)
holding the key and an 8-byte checksum. A mistyped phrase is caught by the checksum instead of
restoring a wrong key. Case, spaces and dashes are ignored when typed back.

**Q4. Where may the recovery key appear?**
Only on a terminal, once, with a warning; never a file, the log, the audit trail or a command
argument. `key-backup` refuses when output is redirected or no person is at the keyboard; the
screen and its scrollback are cleared after Enter. The audit trail records that it was shown
(`key.backup_shown`), never the key. `key-restore` takes the phrase from a hidden prompt.

**Q5. What if a key already exists when restoring?**
Refused unless `--replace`, because replacing it can orphan what it saved. The same key twice is a
harmless no-op. Before writing, the phrase is proved by opening a saved file; a phrase that opens
nothing is refused and nothing changes.

**Q6. Should `get_or_create` keep silently making a new key?**
Not changed (it is STORY-009 behaviour and recording needs it). The new commands use a
non-creating `peek()`, so checking or backing up can never create a key that would hide the loss.

## Review findings fixed at close (2026-12-16)

1. `key-backup` left the key on screen if the wait for Enter was interrupted (Ctrl+C, end of
   input). The clear now runs in a `finally`.
2. `key-restore` wrote the audit line `key.restored ok` before the Keychain write, so a locked
   Keychain left a line saying it worked. The line is now written after the write succeeds.

## Still open for the user

- Where the user keeps the phrase (password manager, paper, both): the command cannot choose.
- Whether MeetingMind should remind them, once, until a phrase has been shown.
- Whether iCloud Keychain sync is wanted instead. It would back the key up without a phrase but
  puts the key with Apple, a privacy decision of its own.
- Suggested later step: a friendly in-app backup button, since the commands suit the builder only.

## Limits

- The recovery phrase is only as safe as where the user keeps it; anyone with it and the
  encrypted files can read the meetings.
- Restoring proves the key on the oldest and newest saved transcript and recording only, not on
  every file.
- If a Keychain item is lost and a recording is made before restoring, a new key exists; restore
  then needs `--replace`, and files written with the new key become unreadable.
