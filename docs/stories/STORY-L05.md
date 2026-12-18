# STORY-L05 — Tell a new user how to recover their key, and back it up from the app

As someone who installs MeetingMind, I want to be told on first use that my meetings can be read only with a key kept on my Mac, and to back it up without a terminal, so that a lost Keychain does not lose every meeting.

**Release:** r1 · Real-Time Transcription (after STORY-L03)
**Owner:** User
**Blocked by:** STORY-L03
**Local story:** like STORY-L03, it lives only in this repo. It is not in `.colaberry/plan.json` or `progress.json`.
**Status:** closed 2026-12-18. Criterion 3 was checked on the user's Mac: the menu item shows, opens Terminal with `key-backup`, and the audit trail has a `key.backup_shown` line holding only the format.

## Why

STORY-L03 built `key-status`, `key-backup` and `key-restore`, which suit the builder. Another person
who installs the app would learn of them only after losing data. Each install has its own key, in
that Mac's Keychain, and there is no other copy.

## The requirement this satisfies

- **REQ-016** (Safety, must): the system must encrypt stored transcripts and audio recordings. Like STORY-L03, this extends it: encryption is only safe to use if a lost key can be recovered.

## How to build it (proposed, to be decided with the user)

1. A short user guide (`docs/USER_GUIDE.md`): what the key is, that it is per Mac, how to back it up and restore it, that anyone with the phrase can read the meetings.
2. A one-time message the first time the app makes a key, until a phrase has been shown (`key.backup_shown`).
3. A "Back up my key" item in the menu bar that runs the same checks as `key-backup`.

## Failure paths you must handle

- The phrase must never go to a file, the audit trail or a log.
- The prompt is shown once, and does not nag after the user has backed up.
- Backing up refuses if the key does not open the saved files.

## Acceptance — your stop condition

- [x] Given a first run with no key, when the key is made, then the user is told once how to back it up
- [x] Given a phrase has been shown, when the app starts again, then no reminder appears
- [x] Given I choose Back up my key in the menu bar, then the phrase is shown once, on screen only, and the audit trail records only that it was shown
- [x] Given the key does not open the saved files, when I back up, then it is refused and nothing is shown
- [x] Trust: nothing is sent outside this computer, and the phrase is in no file or log

## Built

- `docs/USER_GUIDE.md`; `meetingmind/key_reminder.py` (one notice per install, sent when the watcher starts); `ONCE_PER_INSTALL` in `notify.py`.
- Menu item "Back up my key…" opens Terminal running `key-backup`, so the phrase, the refusal and the audit line are STORY-L03's tested code. The app never sees the phrase.
- Criterion 3: checked by the user on their Mac, after a rebuild and relaunch (a Mac still running the older build shows no item). Criterion 4 is `key-backup`'s own refusal (tests in test_key_backup.py).

- Close-out review: the watcher's call to the reminder had no test; `WatcherWiringTests` now proves it runs after `prepare()` and before the call loop. On this Mac the first-run notice was not seen, correctly: a phrase had been shown on 2026-12-16, so the reminder stays quiet. The notice itself is covered only by unit tests; a fresh install will be its first real run.
