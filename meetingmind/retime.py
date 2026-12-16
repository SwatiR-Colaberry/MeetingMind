"""Repair a transcript whose times start after untranscribed audio (STORY-006 fix, 2026-12-09).

    python3 -m meetingmind.retime MEETING-ID --after-part N [--data-dir DIR] [--dry-run]

Until live_session._untranscribed_earlier existed, a transcript started after a restart that
followed untranscribed audio (whisper-cli not found) counted time from 0 instead of from the
end of the audio already recorded. Every line then points at the wrong audio and Meeting
Details replays the wrong words. This moves every line later by the length of recording parts
1..N of its own source, which is exactly what the fixed code would have written.

Safe to run again: the "transcript.retimed" audit line is written before the file changes and
carries the file's sha256 before and after. A second run finds the file already moved and does
nothing; a run that stopped between the audit line and the save finishes the same move. The
file as it was is kept next to it as <meeting_id>.json.before-retime.
"""
import argparse
import dataclasses
import hashlib
import json
import os
import re
import sys
from typing import Dict, List

from . import audio_store, live_transcriber, transcript
from .clock import SystemClock
from .store import Store

EVENT = "transcript.retimed"
PART = re.compile(r"^(microphone|system_audio)-(\d+)\.mma$")
TOLERANCE_MS = 1000          # whisper's last word may end a little past the audio it heard


class RetimeError(Exception):
    pass


def _body(meeting_id: str, segments) -> bytes:
    """The bytes transcript.save() writes for these segments (same encoding)."""
    return json.dumps(transcript.to_dict(meeting_id, segments), indent=1,
                      sort_keys=True).encode("utf-8")


def recorded_ms(audio_dir: str, keystore, meeting_id: str) -> Dict[str, List[int]]:
    """Length in ms of each recording part, per source, in part order."""
    folder = os.path.join(audio_dir, meeting_id)
    if not os.path.isdir(folder):
        raise RetimeError("no recorded audio for meeting %s" % meeting_id)
    key = keystore.get_or_create()
    found: Dict[str, Dict[int, int]] = {}
    for name in os.listdir(folder):
        m = PART.match(name)
        if m:
            _, pcm, _ = audio_store.read_audio(os.path.join(folder, name), key)
            found.setdefault(m.group(1), {})[int(m.group(2))] = (
                len(pcm) * 1000 // audio_store.BYTES_PER_SECOND)
    return {src: [parts[n] for n in sorted(parts)] for src, parts in found.items()}


def plan(segments, parts: Dict[str, List[int]], after_part: int) -> Dict[str, int]:
    """The shift per source, checked against the recorded audio."""
    if after_part < 1:
        raise RetimeError("--after-part must be 1 or more")
    shift = {}
    for src in sorted({s.source for s in segments}):
        lengths = parts.get(src, [])
        if len(lengths) <= after_part:
            raise RetimeError("%s has %d recording part(s); the transcript cannot start after "
                              "part %d" % (src, len(lengths), after_part))
        shift[src] = sum(lengths[:after_part])
        last = max(s.end_ms for s in segments if s.source == src)
        if last + shift[src] > sum(lengths) + TOLERANCE_MS:
            raise RetimeError("%s: moved by %d ms its last line would end at %d ms, after the "
                              "recorded audio (%d ms); wrong --after-part?"
                              % (src, shift[src], last + shift[src], sum(lengths)))
    return shift


def retime(data_dir: str, audio_dir: str, keystore, store, meeting_id: str, after_part: int,
           dry_run: bool = False) -> Dict:
    meeting = store.meeting(meeting_id)
    if meeting is None:
        raise RetimeError("no meeting %s" % meeting_id)
    if meeting["ended_at"] is None or os.path.exists(
            live_transcriber.live_path(data_dir, meeting_id)):
        raise RetimeError("meeting %s is still being recorded or transcribed" % meeting_id)
    path = transcript.transcript_path(data_dir, meeting_id)
    try:
        raw = transcript.read_bytes(path)       # the text; the file on disk may be encrypted
    except FileNotFoundError:
        raise RetimeError("meeting %s has no saved transcript" % meeting_id)
    except transcript.transcript_crypto.TranscriptCryptoError as e:
        raise RetimeError("meeting %s: the transcript cannot be decrypted: %s" % (meeting_id, e))
    sha_now = hashlib.sha256(raw).hexdigest()
    segments = transcript.from_dict(json.loads(raw.decode("utf-8")))

    done = store.entries(meeting_id, EVENT)
    if done:
        d = done[-1]["detail"]
        if sha_now == d["sha256_after"]:
            return dict(d, result="already retimed; nothing to do")
        if sha_now != d["sha256_before"]:
            raise RetimeError("the transcript changed since it was retimed; not moving it again")
        shift = d["shift_ms"]                        # finish the move the audit line promised
    else:
        shift = plan(segments, recorded_ms(audio_dir, keystore, meeting_id), after_part)

    moved = [dataclasses.replace(s, start_ms=s.start_ms + shift[s.source],
                                 end_ms=s.end_ms + shift[s.source]) for s in segments]
    detail = {"after_part": done[-1]["detail"]["after_part"] if done else after_part,
              "shift_ms": shift, "segments": len(moved), "sha256_before": sha_now,
              "sha256_after": hashlib.sha256(_body(meeting_id, moved)).hexdigest(),
              "backup": os.path.basename(path) + ".before-retime"}
    if dry_run:
        return dict(detail, result="dry run; nothing changed")
    backup = path + ".before-retime"
    if not os.path.exists(backup):
        with open(path, "rb") as src, open(backup + ".tmp", "wb") as f:
            f.write(src.read())                 # the file as it is on disk (still encrypted)
        os.chmod(backup + ".tmp", 0o600)
        os.replace(backup + ".tmp", backup)
    if not done:
        store.audit(EVENT, "ok", meeting_id, detail, event_key="%s:%s" % (EVENT, meeting_id))
    transcript.save(path, meeting_id, moved, store)
    return dict(detail, result="retimed")


def main(argv=None) -> int:
    from .audio_store import KeyringKeyStore
    from .runner import default_data_dir
    p = argparse.ArgumentParser(prog="python3 -m meetingmind.retime")
    p.add_argument("meeting_id")
    p.add_argument("--after-part", type=int, required=True,
                   help="the transcript begins after recording part N")
    p.add_argument("--data-dir", default=default_data_dir())
    p.add_argument("--dry-run", action="store_true", help="show the move, change nothing")
    a = p.parse_args(argv)
    transcript.use_key_store_if_unset(KeyringKeyStore())
    store = Store(os.path.join(a.data_dir, "meetingmind.db"), SystemClock())
    try:
        out = retime(a.data_dir, os.path.join(a.data_dir, "audio"), KeyringKeyStore(), store,
                     a.meeting_id, a.after_part, a.dry_run)
    except RetimeError as e:
        print("[MeetingMind] NOT RETIMED: %s" % e, file=sys.stderr)
        return 1
    finally:
        store.close()
    print("[MeetingMind] %s: %s; moved by %s ms (%d lines)"
          % (a.meeting_id, out["result"], out["shift_ms"], out["segments"]))
    return 0


if __name__ == "__main__":
    sys.exit(main())
