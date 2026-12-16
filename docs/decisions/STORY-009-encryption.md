# STORY-009: encrypting stored transcripts (REQ-016)

Audio recordings were already AES-256-GCM encrypted (`audio_store.py`, earlier stories). This
story makes transcripts match, using the same key from the macOS Keychain.

## Q&A with the user (2026-12-16)

**Q1. How does the code that saves a transcript get its key?**
Options: (A) the key store is set once when the app starts, and saving fails closed (writes
nothing) if none is set; the other options were ways of handing the key to every save and read
call separately (the exact wording of those two options was not kept).
**Answer: (A).** Why it matters: with (A) a forgotten call site cannot quietly write a plain
transcript; it stops with an error instead. Cost: tests must set an in-memory key store first
(8 test files did).

**Q2. Two production readers (`retime`, the review page) opened the transcript file directly and
broke once files were encrypted. Fix them in this story?**
**Answer: yes.** Both now read through `transcript.read_bytes`, and a wrong key is a clear error
(`cannot_decrypt`, or a `RetimeError`), never an empty page or a half-done move.

**Q3. Does this work with other transcript apps, and is it standard practice?**
Answer given: no, other tools cannot read an encrypted transcript. Encrypting stored meeting text
is standard for cloud and enterprise products and less common for local-first apps, which often
keep plain files. The cost is accepted because REQ-016 says "must encrypt". The way out is the
`export-transcript` command (plain text or JSON, on request, to a place the user names, with a
warning). **Answer: go ahead with (A) and the export command.**

**Q4. Convert the transcripts that already exist?**
Answer: a one-time `encrypt-transcripts` command, a dry run unless `--apply`, that checks
decrypt-equals-original before replacing each file. **Answer: yes, go ahead.** Run on 2026-12-16
after a plain backup copy in `~/Documents` (the user deletes it once satisfied): 41 files
converted (40 transcripts and 1 `.before-retime` copy), 0 failed; a second run converted 0.

**Q5. "What key do I enter? I am not even sure what I need to enter."**
Answer: none. The key is made once and kept in the Keychain; the audio already used it, so it was
reused, not recreated. If macOS asks anything, it is for the Mac login password, to unlock the
Keychain, and the user clicks Always Allow. A prompt left unanswered for 2 minutes stops the
command with an error and changes nothing. **Outcome: ran with no prompt.**

**Q6. In the review page the sentences are cut off at the end of the conversations.**
Answer: not caused by encryption. All 40 encrypted transcripts decrypt to exactly the same bytes
as the plain backup. The cut-off text was already in the transcripts. **Outcome: kept out of this
story; to be written up as its own story (how the audio is split for speech-to-text).**

## Design (mine, the user was not asked)

- Format `b"MMT1" | 12-byte nonce | ciphertext+tag`; the meeting id is authenticated data, so a
  transcript copied under another meeting's name is refused.
- The audit line holds the hash of the plain text, so "the same transcript" is the same hash
  before and after encryption.
- The live working copy is encrypted too (it holds the same words).
- `save()` proves the encrypted bytes decrypt back to the original before storing them.
- Old plain transcripts are still readable until migrated, so nothing breaks on upgrade.

## Known limits

- Speech-to-text (whisper) briefly writes a plain WAV and JSON to a private temp folder that is
  deleted afterwards. During those seconds the words exist unencrypted on disk.
- Losing the Keychain key makes every transcript and every recording unreadable; there is no
  key backup. Not handled.
- `export-transcript` checks that the target does not exist and then replaces it; a file created
  in the same instant by another program could be overwritten. Not handled (needs a race).
- The plain backup copy made on 2026-12-16 is outside this program's control.
