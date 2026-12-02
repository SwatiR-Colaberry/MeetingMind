# STORY-020 — Decisions: deleting a meeting (`python3 -m meetingmind delete <id>`)

2026-12-02. Built ahead of the rest of STORY-020 (export, dashboard) because the user promised
the participants of the 2026-12-01 Discord call that the recording would be deleted.
Covers REQ-049; REQ-017's export half is not built yet.

## D1. What "permanently removed" removes

**Decision.** All recordings go: the whole `audio/<meeting-id>/` folder (every segment, every
source). The meeting row stays as a tombstone: status `deleted`, title wiped; platform, call
id, start/end times and duration stay.

**Why.** The audit trail (`audit_entries`, consent records, gaps) points at the meeting id and
`verify()` checks every meeting has its lines. Deleting the row would either break that trail
or force deleting the audit lines, which is the evidence the deletion happened. Nothing kept
in the tombstone is call content.

## D2. Order and retries

Remove the audio, check the folder is gone, then mark the meeting deleted with one
`meeting.deleted` line (`deleted_by` = the macOS user name, `files_removed`). If removal fails,
a `meeting.delete_failed` error line is written and the meeting is left as it was, so it never
looks deleted while audio remains; running the command again finishes the job. A second run on
a deleted meeting removes nothing and writes nothing.

## D3. Confirmation

The command shows the meeting (platform, start, duration, number of files) and asks the user
to type `delete`; `--yes` skips the prompt. A meeting still recording is refused.

## Not covered

WAV files made with `export-wav` live wherever the user saved them and are not tracked;
delete those by hand.
