"""Put Voice 1, Voice 2 ... on the Remote lines of a saved transcript (STORY-L02; REQ-004).

    python3 -m meetingmind.tell_voices MEETING-ID [--data-dir DIR] [--dry-run] [--relabel]

Works on a saved transcript however it was made (live, after the call, or re-made). Rules:
- Only the `speaker` of lines still marked "Remote" changes. Text, times, order and hand
  corrections are untouched, so nothing a person corrected is lost.
- The transcript as it is on disk is kept first, byte for byte (still encrypted), as
  <meeting_id>.json.before-voices (-2, -3 ... if taken). It is never overwritten.
- If the diarizer fails, finds no voices, or anything goes wrong before the save, the transcript
  is left exactly as it was; a failure is written to the audit trail.
- If the transcript changes while the diarizer runs (a correction), nothing is replaced.
- Run twice, it does nothing the second time: no line is left marked "Remote" to change.
- Nothing is sent outside this computer; the decrypted call audio is in a private temporary
  folder only while the diarizer runs (meetingmind/diarizer.py).
"""
import argparse
import hashlib
import json
import os
import sys
from dataclasses import replace
from typing import Callable, Dict, Optional, Sequence

from . import audio_store, diarizer, live_transcriber, post_meeting, transcript, voices
from .clock import SystemClock
from .store import Store

EVENT = "transcript.voices"
FAILED = "transcript.voices_failed"


class VoicesError(Exception):
    pass


def _backup_path(path: str) -> str:
    n, candidate = 1, path + ".before-voices"
    while os.path.exists(candidate):
        n += 1
        candidate = "%s.before-voices-%d" % (path, n)
    return candidate


def _is_remote(seg) -> bool:
    return seg.source == "system_audio" and seg.speaker == transcript.SPEAKERS["system_audio"]


def _reset(segments, relabel: bool):
    """With relabel, call-audio lines already marked Voice N are decided again (as if Remote).
    A line with a name a person gave it is never touched."""
    if not relabel:
        return list(segments)
    return [replace(s, speaker=transcript.SPEAKERS["system_audio"])
            if s.source == "system_audio" and transcript.VOICE.match(s.speaker) else s
            for s in segments]


def tell_voices(data_dir: str, keystore, store, meeting_id: str,
                diarize: Callable[[bytes], Sequence], dry_run: bool = False,
                log: Optional[Callable[[str], None]] = None, relabel: bool = False) -> Dict:
    meeting = store.meeting(meeting_id)
    if meeting is None:
        raise VoicesError("no meeting %s" % meeting_id)
    if meeting["ended_at"] is None or os.path.exists(
            live_transcriber.live_path(data_dir, meeting_id)):
        raise VoicesError("meeting %s is still being recorded or transcribed" % meeting_id)
    path = transcript.transcript_path(data_dir, meeting_id)
    try:
        raw = transcript.read_bytes(path)
    except FileNotFoundError:
        raise VoicesError("meeting %s has no saved transcript" % meeting_id)
    except transcript.transcript_crypto.TranscriptCryptoError as e:
        raise VoicesError("meeting %s: the transcript cannot be decrypted: %s" % (meeting_id, e))
    sha_now = hashlib.sha256(raw).hexdigest()
    try:
        segments = transcript.from_dict(json.loads(raw.decode("utf-8")))
    except (ValueError, KeyError, transcript.TranscriptError) as e:
        raise VoicesError("meeting %s: the transcript does not pass its check: %s" % (meeting_id, e))

    work = _reset(segments, relabel)
    remote = sum(1 for s in work if _is_remote(s))
    if remote == 0:
        return {"result": "nothing to do: no line is marked Remote", "voices": 0,
                "lines_labelled": 0}

    try:
        audio, problems = post_meeting.recorded_audio(os.path.join(data_dir, "audio"), keystore,
                                                      meeting_id)
    except (audio_store.KeyStoreError, OSError) as e:
        raise VoicesError("meeting %s: the audio cannot be read: %s" % (meeting_id, e))
    pcm = audio.get("system_audio")
    if not pcm:
        raise VoicesError("meeting %s has no readable call audio (system audio)" % meeting_id)

    try:
        turns = diarize(pcm)
    except diarizer.DiarizerFailed as e:
        store.audit(FAILED, "error", meeting_id, {"error": str(e), "remote_lines": remote},
                    event_key="%s:%s:%s" % (FAILED, meeting_id, sha_now[:12]))
        if log:
            log("voices not added to %s: %s" % (meeting_id, e))
        return {"result": "not labelled; every Remote line stays Remote", "reason": str(e),
                "voices": 0, "lines_labelled": 0}

    labelled = voices.label_voices(work, turns)
    count = sum(1 for a, b in zip(segments, labelled) if a.speaker != b.speaker)
    found = len({s.speaker for s in labelled if transcript.VOICE.match(s.speaker)})
    if count == 0 and relabel and found:
        return {"result": "nothing to do: the voices are already as they would be set now",
                "voices": found, "lines_labelled": 0}
    if count == 0:
        return {"result": "no voices were found; every Remote line stays Remote", "voices": 0,
                "lines_labelled": 0}
    detail = {"voices": found, "lines_labelled": count, "remote_lines": remote,
              "audio_problems": len(problems), "sha256_before": sha_now,
              "relabel": relabel, "threshold": diarizer.THRESHOLD, "min_voice_ms": voices.MIN_VOICE_MS}
    if dry_run:
        return dict(detail, result="dry run; nothing saved")

    try:
        now = hashlib.sha256(transcript.read_bytes(path)).hexdigest()
    except (OSError, transcript.transcript_crypto.TranscriptCryptoError) as e:
        raise VoicesError("meeting %s: the transcript cannot be read again: %s" % (meeting_id, e))
    if now != sha_now:                       # corrected while the diarizer ran: do not overwrite
        raise VoicesError("the transcript of meeting %s changed while the voices were being "
                          "found; nothing was replaced, run it again" % meeting_id)
    backup = _backup_path(path)
    with open(path, "rb") as src, open(backup + ".tmp", "wb") as f:
        f.write(src.read())                  # the file as it is on disk (still encrypted)
    os.chmod(backup + ".tmp", 0o600)
    os.replace(backup + ".tmp", backup)
    entry, _ = transcript.save(path, meeting_id, labelled, store)
    detail.update(sha256_after=entry["detail"]["sha256"], backup=os.path.basename(backup))
    store.audit(EVENT, "ok", meeting_id, detail,
                event_key="%s:%s:%s" % (EVENT, meeting_id, sha_now[:12]))
    return dict(detail, result="voices added")


def main(argv=None) -> int:
    from .audio_store import KeyringKeyStore
    from .runner import default_data_dir
    p = argparse.ArgumentParser(prog="python3 -m meetingmind.tell_voices")
    p.add_argument("meeting_id")
    p.add_argument("--data-dir", default=default_data_dir())
    p.add_argument("--relabel", action="store_true",
                   help="decide the Voice N lines again (after the rules improved); only the "
                        "speaker name changes, corrections and given names stay")
    p.add_argument("--dry-run", action="store_true", help="find the voices and count, save nothing")
    a = p.parse_args(argv)
    transcript.use_key_store_if_unset(KeyringKeyStore())
    store = Store(os.path.join(a.data_dir, "meetingmind.db"), SystemClock())
    log = lambda m: print("[MeetingMind] " + m, file=sys.stderr)  # noqa: E731
    try:
        out = tell_voices(a.data_dir, KeyringKeyStore(), store, a.meeting_id,
                          lambda pcm: diarizer.diarize(pcm, a.data_dir, log=log), a.dry_run, log, a.relabel)
    except VoicesError as e:
        print("[MeetingMind] VOICES NOT ADDED (the transcript is untouched): %s" % e,
              file=sys.stderr)
        return 1
    finally:
        store.close()
    print("[MeetingMind] %s: %s%s" % (a.meeting_id, out["result"],
          "; %d voice(s), %d line(s)" % (out["voices"], out["lines_labelled"])
          if out["voices"] else ""))
    if "reason" in out:
        print("[MeetingMind] why: %s" % out["reason"], file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
