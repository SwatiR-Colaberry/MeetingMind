"""Delete one meeting's recordings for good (REQ-049, STORY-020).

    python3 -m meetingmind delete <meeting-id> [--yes]

Order matters, so a failure never leaves a meeting that looks deleted but still has audio:
1. refuse an unknown id, an unsafe id, or a meeting still recording;
2. remove audio/<meeting-id>/ and the meeting's transcript files (transcripts/<id>.json, its
   live working copy and every copy beside them, such as .tmp or .before-remake; STORY-006) and check they are really gone
   (a failure writes a "meeting.delete_failed" audit line and raises; the meeting stays as
   it was, so running the command again retries);
3. mark the meeting deleted with one "meeting.deleted" audit line naming who did it.
Running it again on a deleted meeting removes nothing and writes nothing.

Not covered: WAV files the user made with export-wav. They live wherever the user put
them, outside MeetingMind's data folder, and are not tracked.
"""
import os
import shutil
from typing import Dict, List, Optional, Tuple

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


def transcript_files(audio_dir: str, meeting_id: str,
                     transcripts_dir: Optional[str] = None) -> List[str]:
    """The meeting's transcript files that exist. transcripts/ sits next to audio/ in the data
    folder (meetingmind.transcript.transcript_path), so it is found from audio_dir by default."""
    audio_folder(audio_dir, meeting_id)                  # same id check as for the audio
    folder = transcripts_dir or os.path.join(os.path.dirname(audio_dir), "transcripts")
    # Also every copy made beside them: .tmp, .before-remake, .before-voices, .one-pass, ...
    names = ("%s.json" % meeting_id, "%s.live.json" % meeting_id)
    copies = tuple(n + "." for n in names)
    try:
        found = os.listdir(folder)
    except FileNotFoundError:
        return []
    return [os.path.join(folder, n) for n in sorted(found)
            if n in names or n.startswith(copies)]


def describe(store, audio_dir: str, meeting_id: str) -> Optional[Dict]:
    """What a delete would remove, for the confirmation prompt. None for an unknown id."""
    audio_folder(audio_dir, meeting_id)
    m = store.meeting(meeting_id)
    if m is None:
        return None
    return dict(m, files=recording_files(audio_dir, meeting_id),
                transcripts=len(transcript_files(audio_dir, meeting_id)))


def delete_meeting(store, audio_dir: str, meeting_id: str, deleted_by: str,
                   transcripts_dir: Optional[str] = None) -> Tuple[Dict, bool, int]:
    """Returns (meeting, created, files_removed). created=False: it was already deleted."""
    folder = audio_folder(audio_dir, meeting_id)
    m = store.meeting(meeting_id)
    if m is None:
        raise KeyError("no meeting %s" % meeting_id)
    if m["ended_at"] is None:
        raise ValueError("meeting %s is still open; stop recording first" % meeting_id)
    files = recording_files(audio_dir, meeting_id)
    try:
        texts = transcript_files(audio_dir, meeting_id, transcripts_dir)
        if os.path.isdir(folder):
            shutil.rmtree(folder)
        if os.path.exists(folder):
            raise OSError("the folder is still there after removing it")
        for path in texts:
            os.remove(path)
        left = transcript_files(audio_dir, meeting_id, transcripts_dir)
        if left:
            raise OSError("transcript still there after removing it: %s"
                          % ", ".join(os.path.basename(p) for p in left))
    except OSError as e:
        store.audit("meeting.delete_failed", "error", meeting_id,
                    {"error": str(e), "deleted_by": deleted_by})
        raise DeleteError("could not remove the recordings of %s: %s" % (meeting_id, e))
    detail = {"files_removed": files}
    if texts:
        detail["transcripts_removed"] = sorted(os.path.basename(p) for p in texts)
    meeting, created = store.delete_meeting(meeting_id, deleted_by, detail)
    return meeting, created, files
