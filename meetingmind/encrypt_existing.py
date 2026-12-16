"""Encrypt the transcripts saved before encryption existed (STORY-009, REQ-016).

`python3 -m meetingmind encrypt-transcripts` shows what it would do; `--apply` does it. For each
plain transcript file it: seals the same text, checks that decrypting the sealed bytes gives back
exactly the original, writes an audit line, then replaces the file in one step. If any step fails
the plain file is left as it was and the failure is reported (never skipped silently). A file
written in the last two minutes (a call being transcribed now) and anything that is not a
transcript for its own meeting is left alone and listed. Running it again converts nothing:
encrypted files are skipped, and the audit line is keyed per file.
"""
import hashlib
import json
import os
from typing import Dict

from . import transcript, transcript_crypto

RECENT_S = 120          # a file touched this recently may be in the middle of being written


def _candidates(folder: str):
    for name in sorted(os.listdir(folder)):
        if name.endswith(".json") or name.endswith(".json.before-retime"):
            yield name


def run(data_dir: str, store, apply: bool, now: float) -> Dict:
    transcript._keys()      # no key store: refuse now, before looking at any file
    folder = os.path.join(data_dir, "transcripts")
    report = {"would_convert": 0, "converted": 0, "already_encrypted": 0, "skipped": [],
              "failed": []}
    if not os.path.isdir(folder):
        return report
    for name in _candidates(folder):
        path = os.path.join(folder, name)
        meeting_id = transcript._id_in(path)
        with open(path, "rb") as f:
            raw = f.read()
        if transcript_crypto.is_encrypted(raw):
            report["already_encrypted"] += 1
            continue
        if now - os.path.getmtime(path) < RECENT_S:
            report["skipped"].append({"file": name, "why": "written in the last 2 minutes"})
            continue
        try:
            data = json.loads(raw.decode("utf-8"))
            if data["meeting_id"] != meeting_id:
                raise ValueError("its meeting id does not match its file name")
        except (ValueError, KeyError, TypeError, UnicodeDecodeError) as e:
            report["skipped"].append({"file": name, "why": "not a transcript: %s" % e})
            continue
        if not apply:
            report["would_convert"] += 1
            continue
        tmp = path + ".enc.tmp"
        try:
            sealed = transcript.seal_for(path, raw)
            if transcript_crypto.decrypt(transcript._keys(), meeting_id, sealed) != raw:
                raise transcript_crypto.TranscriptCryptoError("the check did not match")
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "wb") as f:
                f.write(sealed)
                f.flush()
                os.fsync(f.fileno())
            store.audit("transcript.encrypted", "ok", meeting_id,
                        {"file": name, "sha256": hashlib.sha256(raw).hexdigest()},
                        event_key="transcript.encrypted:%s:%s" % (meeting_id, name))
            os.replace(tmp, path)
            report["converted"] += 1
        except Exception as e:      # reported below, never swallowed; the plain file is intact
            if os.path.exists(tmp):
                os.remove(tmp)
            report["failed"].append({"file": name, "error": "%s: %s" % (type(e).__name__, e)})
    return report
