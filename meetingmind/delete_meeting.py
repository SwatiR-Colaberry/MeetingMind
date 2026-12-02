"""Delete one meeting's recordings for good (REQ-049, STORY-020).

    python3 -m meetingmind delete <meeting-id> [--yes]

Order matters, so a failure never leaves a meeting that looks deleted but still has audio:
1. refuse an unknown id, an unsafe id, or a meeting still recording;
2. remove audio/<meeting-id>/ and check it is really gone (a failure writes a
   "meeting.delete_failed" audit line and raises; the meeting stays as it was, so running
   the command again retries);
3. mark the meeting deleted with one "meeting.deleted" audit line naming who did it.
Running it again on a deleted meeting removes nothing and writes nothing.

Not covered: WAV files the user made with export-wav. They live wherever the user put
them, outside MeetingMind's data folder, and are not tracked.
"""
import os
import shutil
from typing import Dict, Optional, Tuple

from .audio_store import SAFE_NAME


class DeleteError(Exception):
    pass


def audio_folder(audio_dir: str, meeting_id: str) -> str:
    if not SAFE_NAME.match(meeting_id) or meeting_id in (".", ".."):
        raise ValueError("not a meeting id: %r" % meeting_id)
    return os.path.join(audio_dir, meeting_id)


def recording_files(audio_dir: str, meeting_id: str) -> int:
    folder = audio_folder(audio_dir, meeting_id)
    if not os.path.isdir(folder):
        return 0
    return sum(len(files) for _, _, files in os.walk(folder))


def describe(store, audio_dir: str, meeting_id: str) -> Optional[Dict]:
    """What a delete would remove, for the confirmation prompt. None for an unknown id."""
    audio_folder(audio_dir, meeting_id)
    m = store.meeting(meeting_id)
    if m is None:
        return None
    return dict(m, files=recording_files(audio_dir, meeting_id))


def delete_meeting(store, audio_dir: str, meeting_id: str,
                   deleted_by: str) -> Tuple[Dict, bool, int]:
    """Returns (meeting, created, files_removed). created=False: it was already deleted."""
    folder = audio_folder(audio_dir, meeting_id)
    m = store.meeting(meeting_id)
    if m is None:
        raise KeyError("no meeting %s" % meeting_id)
    if m["ended_at"] is None:
        raise ValueError("meeting %s is still open; stop recording first" % meeting_id)
    files = recording_files(audio_dir, meeting_id)
    try:
        if os.path.isdir(folder):
            shutil.rmtree(folder)
        if os.path.exists(folder):
            raise OSError("the folder is still there after removing it")
    except OSError as e:
        store.audit("meeting.delete_failed", "error", meeting_id,
                    {"error": str(e), "deleted_by": deleted_by})
        raise DeleteError("could not remove the recordings of %s: %s" % (meeting_id, e))
    meeting, created = store.delete_meeting(meeting_id, deleted_by, {"files_removed": files})
    return meeting, created, files
