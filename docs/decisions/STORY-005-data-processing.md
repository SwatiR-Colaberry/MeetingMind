# STORY-005 — Data processing transparency (REQ-067)

## Q: Where does "what is processed locally, what is sent out" live?

One list, `FLOWS` in `meetingmind/data_processing.py`. Everything else is generated from it:

- `python3 -m meetingmind data-processing` (and `--json`)
- the menu-bar item **Data processing…**, which runs that command
- `docs/DATA_PROCESSING.md`, the policy document (`--markdown`)

A test fails when the committed document differs from what the list generates, and another
checks the paths in the list against the functions that build them. So the document cannot
drift from the code without a red test. This is how criterion 2 ("the documentation accurately
reflects data processing practices") is checked, not by reading it once.

`check()` refuses entries that would mislead: an external flow with no destination, a local
flow with one, an empty "protection", duplicates, missing fields. A broken list is an error
everywhere it is shown (CLI exit 1, the menu window says "unavailable" and offers the document),
never a blank or partial list.

## Q: What does the list say, and what did writing it turn up?

- Nothing leaves the computer today. The code imports no network client; a test keeps it so.
- Audio is encrypted (AES-256-GCM, key in the Keychain). The meeting database, settings, status
  files and logs are **not** encrypted; the list says so rather than leave it out.
- Consent: capture starts once a consent record is written for the meeting (the notice shown to
  the call). The user is not asked to confirm each time. The first draft said "after you confirm
  consent"; that was wrong and was corrected before it shipped.
- Transcription (on-device Whisper) and cloud AI are listed as **planned, not built**.
- The only outside address anywhere is the Hugging Face model URL that `transcription-setup`
  prints for a manual download. The app downloads nothing.

## Q: What are "data processing settings" (criterion 3)? — decided by the user

A new setting, `data_processing.mode` in `settings.json`: `local-only` (default) or
`allow-cloud`. Chosen over "treat the transcription model setting as criterion 3" because it is
the setting the guardrail about local versus cloud processing will need.

- `allow-cloud` is **refused while no cloud flow is built**, and the refusal is logged
  (`settings.changed`, status `blocked`). The setting must not claim a cloud path the app does
  not have. When a cloud engine is built and its FLOWS entry becomes `built`, the same code
  accepts it.
- Every change is a `settings.changed` audit line with `{setting, old, new}`; the store stamps
  `recorded_at` (UTC). The same value again logs nothing.
- Order: write the new file aside, write the audit line, then swap the file in. A change that
  cannot be logged is not made. If the swap fails after logging, a second line with status
  `error` says so. (The older `transcription.model` setting writes the file first; left as is,
  outside this story.)
- `--history` prints every logged change and refusal of the setting.

## Open items

- Changing the setting is CLI only. The menu window shows the current value but has no switch:
  with one usable value there is nothing to switch to yet.
- `transcription.model` writes before it logs, so a failed audit write leaves an unlogged change.
- The audit database is created readable by other users of the Mac (`-rw-r--r--`); seen in the
  scratch-folder check below. It comes from the existing Store code, not this story.

## Checks in the real app and CLI (2026-12-07)

**Menu bar (criterion 1).** After rebuilding the app (quit, `scripts/build_menubar.sh`,
`lsregister -f`, `tccutil reset ScreenCapture`), the user chose **Data processing…**. The window
"What MeetingMind does with your data" opened with the list in two sections and the "Open policy
document" button. The app log showed `Data processing chosen by the user` then
`data processing shown: MeetingMind data processing`. The user's screenshot showed every path
repeating the full data folder and wrapping; the report now names the folder once and writes
paths from `<data dir>` (Python only, no rebuild).

**Setting (criterion 3), in a scratch data folder outside the repo**
(`~/Documents/MeetingMind-demo`, deleted afterwards), so the real audit trail was untouched:

| Command | Result |
|---|---|
| `data-processing --set local-only` | `already local-only`, exit 0, nothing logged |
| `data-processing --set allow-cloud` | refused: `stays local-only: no cloud processing is built`, exit 1 |
| `data-processing --history` | `2026-12-07T16:11:54.824Z  blocked  local-only -> allow-cloud  (no cloud processing is built; …)` |
| `data-processing` | `Data leaving this computer today: none`; `Your setting (data_processing.mode): local-only` |

Only `meetingmind.db` was created: a refused change leaves `settings.json` untouched. An accepted
change (status `ok`) can only be shown in the tests while no cloud engine exists
(`tests/test_data_processing.py`, `SettingTest`).

## Review at close-out

- A `settings.json` whose `data_processing` value is not an object (or a file that is a list)
  made `current_mode` raise `AttributeError`, which `report()` does not catch: the information
  page itself crashed. Now a `ValueError`, and the report still shows the list with the setting
  marked unreadable. Test: `test_a_settings_file_of_the_wrong_shape_is_an_error_and_the_report_still_shows`.
- The "no network client" test only matched `import X`; `from urllib import request` slipped
  through. Now one regex covers both forms and more clients. Test:
  `test_the_network_check_catches_every_import_form`.
