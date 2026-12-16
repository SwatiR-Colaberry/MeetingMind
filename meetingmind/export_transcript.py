"""STORY-009: write one meeting's transcript out as a plain, readable file, on request.

Stored transcripts are encrypted, so other tools cannot read them. This is the deliberate way
out: the user names the meeting and the place, and gets an UNENCRYPTED copy there. The command
never overwrites a file without --force, never writes inside MeetingMind's own data folder (a
plain copy there would undo the encryption), and makes the copy readable by the owner only.
The audit trail records that an export happened (meeting, format, hash) but never the path.
"""
import hashlib
import json
import os
import re
import tempfile
from typing import Dict

from . import transcript
from . import transcript_crypto

FORMATS = ("text", "json")
_SAFE_ID = re.compile(r"^[A-Za-z0-9_-]+$")


class ExportError(Exception):
    """Said to the user as it is; nothing was written."""


def _inside(folder: str, path: str) -> bool:
    folder = os.path.realpath(folder)
    path = os.path.realpath(path)
    return path == folder or path.startswith(folder + os.sep)


def run(data_dir: str, store, meeting_id: str, out: str, fmt: str = "text",
        force: bool = False) -> Dict:
    if fmt not in FORMATS:
        raise ExportError("unknown format %r (use one of: %s)" % (fmt, ", ".join(FORMATS)))
    if not _SAFE_ID.match(meeting_id or ""):
        raise ExportError("that is not a meeting id")
    path = transcript.transcript_path(data_dir, meeting_id)
    if not os.path.isfile(path):
        raise ExportError("no transcript for meeting %s" % meeting_id)
    if _inside(data_dir, out):
        raise ExportError("choose a place outside MeetingMind's data folder; a plain copy "
                          "there would undo the encryption")
    if os.path.exists(out) and not force:
        raise ExportError("%s already exists; nothing was written (use --force to replace it)"
                          % out)
    transcript._keys()      # refuses when no key store is set, before any file is touched
    try:
        plain = transcript.read_bytes(path)
        _, segments = transcript.load(path)
    except transcript_crypto.TranscriptCryptoError as e:
        raise ExportError("cannot decrypt this transcript with the key on this Mac: %s" % e)
    if fmt == "json":
        body = plain
    else:
        body = ("\n".join(transcript.render_line(s) for s in segments) + "\n").encode("utf-8")
    sha = hashlib.sha256(body).hexdigest()
    try:
        # a private, uniquely named file beside the target: never a name the user might own
        fd, tmp = tempfile.mkstemp(prefix=".mm-export-", dir=os.path.dirname(os.path.abspath(out)))
    except OSError as e:
        raise ExportError("cannot write there: %s" % e.strerror)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(body)
            f.flush()
            os.fsync(f.fileno())
        # the audit line comes before the file appears, so a copy never exists unrecorded;
        # the key holds the content hash, so repeating the same export adds no second line
        store.audit("transcript.exported", "ok", meeting_id, {"format": fmt, "sha256": sha},
                    event_key="transcript.exported:%s:%s:%s" % (meeting_id, fmt, sha[:16]))
        os.replace(tmp, out)
    except Exception:
        if os.path.exists(tmp):
            os.remove(tmp)
        raise
    return {"format": fmt, "segments": len(segments), "bytes": len(body)}
