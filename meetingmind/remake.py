"""Re-make one old transcript from its stored audio (STORY-L04).

    python3 -m meetingmind.remake MEETING-ID [--data-dir DIR] [--dry-run] [--force]

The after-the-meeting pass now sends each source to whisper whole (post_meeting.transcribe_audio),
which keeps sentences together. Transcripts made before that keep their cut sentences until you
ask for one to be made again. Rules:
- The transcript as it is on disk is kept first, byte for byte (still encrypted), as
  <meeting_id>.json.before-remake (-2, -3 ... if that name is taken). It is never overwritten.
- Anything that goes wrong before the new transcript is saved leaves the old one untouched.
- A transcript with lines you corrected is not replaced unless you pass --force: the new one is
  made from the audio and does not carry your corrections (the kept copy does).
- Run twice, it does nothing the second time: the audit line holds the sha256 of what it saved.
- --dry-run transcribes and counts, and saves nothing.
"""
import argparse
import hashlib
import json
import os
import sys
from typing import Callable, Dict, Optional

from . import audio_store, live_transcriber, post_meeting, transcript
from .clock import SystemClock
from .store import Store

EVENT = "transcript.remade"


class RemakeError(Exception):
    pass


def _backup_path(path: str) -> str:
    n, candidate = 1, path + ".before-remake"
    while os.path.exists(candidate):
        n += 1
        candidate = "%s.before-remake-%d" % (path, n)
    return candidate


def remake(data_dir: str, keystore, store, meeting_id: str, transcribe,
           dry_run: bool = False, force: bool = False,
           log: Optional[Callable[[str], None]] = None) -> Dict:
    meeting = store.meeting(meeting_id)
    if meeting is None:
        raise RemakeError("no meeting %s" % meeting_id)
    if meeting["ended_at"] is None or os.path.exists(
            live_transcriber.live_path(data_dir, meeting_id)):
        raise RemakeError("meeting %s is still being recorded or transcribed" % meeting_id)
    path = transcript.transcript_path(data_dir, meeting_id)
    try:
        raw = transcript.read_bytes(path)
    except FileNotFoundError:
        raise RemakeError("meeting %s has no saved transcript" % meeting_id)
    except transcript.transcript_crypto.TranscriptCryptoError as e:
        raise RemakeError("meeting %s: the transcript cannot be decrypted: %s" % (meeting_id, e))
    sha_now = hashlib.sha256(raw).hexdigest()
    done = store.entries(meeting_id, EVENT)
    if done and done[-1]["detail"]["sha256_after"] == sha_now:
        return dict(done[-1]["detail"], result="already made again; nothing to do")

    old = transcript.from_dict(json.loads(raw.decode("utf-8")))
    corrected = sum(1 for s in old if s.original_text is not None)
    if corrected and not force:
        raise RemakeError("%d line(s) were corrected by hand and the new transcript would not "
                          "have them; use --force to replace it anyway (the old one is kept)"
                          % corrected)

    audio, problems = post_meeting.recorded_audio(os.path.join(data_dir, "audio"), keystore,
                                                  meeting_id)
    if not audio:
        raise RemakeError("no readable audio was recorded for meeting %s" % meeting_id)
    try:
        segments, gaps = post_meeting.transcribe_audio(audio, transcribe, one_pass=True, log=log)
        if gaps and not segments:
            raise RemakeError("every window failed: %s" % gaps[0]["error"])
        post_meeting.check_speakers(segments)
    except (live_transcriber.TranscriptionFailed, transcript.TranscriptError,
            audio_store.KeyStoreError, OSError, ValueError) as e:
        raise RemakeError("%s: %s" % (type(e).__name__, e))

    detail = {"old_lines": len(old), "new_lines": len(segments), "gaps": len(gaps),
              "audio_problems": len(problems), "corrected_lines_dropped": corrected,
              "sha256_before": sha_now}
    if dry_run:
        return dict(detail, result="dry run; nothing saved")
    try:
        now = hashlib.sha256(transcript.read_bytes(path)).hexdigest()
    except (OSError, transcript.transcript_crypto.TranscriptCryptoError) as e:
        raise RemakeError("meeting %s: the transcript cannot be read again: %s" % (meeting_id, e))
    if now != sha_now:                           # edited while whisper ran: do not overwrite that
        raise RemakeError("the transcript of meeting %s changed while it was being made again; "
                          "nothing was replaced, run it again" % meeting_id)
    backup = _backup_path(path)
    with open(path, "rb") as src, open(backup + ".tmp", "wb") as f:
        f.write(src.read())                      # the file as it is on disk (still encrypted)
    os.chmod(backup + ".tmp", 0o600)
    os.replace(backup + ".tmp", backup)
    for g in gaps:
        store.audit("transcript.gap", "error", meeting_id, dict(g, during="remake"),
                    event_key="transcript.gap:%s:remake:%s:%s:%d"
                              % (meeting_id, sha_now[:12], g["source"], g["start_ms"]))
    entry, _ = transcript.save(path, meeting_id, segments, store)
    detail.update(sha256_after=entry["detail"]["sha256"], backup=os.path.basename(backup))
    store.audit(EVENT, "ok", meeting_id, detail,
                event_key="%s:%s:%s" % (EVENT, meeting_id, sha_now[:12]))
    return dict(detail, result="made again")


def main(argv=None) -> int:
    from .audio_store import KeyringKeyStore
    from .runner import default_data_dir
    p = argparse.ArgumentParser(prog="python3 -m meetingmind.remake")
    p.add_argument("meeting_id")
    p.add_argument("--data-dir", default=default_data_dir())
    p.add_argument("--dry-run", action="store_true", help="transcribe and count, save nothing")
    p.add_argument("--force", action="store_true",
                   help="replace a transcript that has hand-corrected lines")
    a = p.parse_args(argv)
    transcript.use_key_store_if_unset(KeyringKeyStore())
    store = Store(os.path.join(a.data_dir, "meetingmind.db"), SystemClock())
    log = lambda m: print("[MeetingMind] " + m, file=sys.stderr)  # noqa: E731
    try:
        transcribe = post_meeting.default_transcribe(a.data_dir, log=log)
        out = remake(a.data_dir, KeyringKeyStore(), store, a.meeting_id, transcribe,
                     a.dry_run, a.force, log)
    except (RemakeError, live_transcriber.TranscriptionFailed) as e:
        print("[MeetingMind] NOT MADE AGAIN (the old transcript is untouched): %s" % e,
              file=sys.stderr)
        return 1
    finally:
        store.close()
    print("[MeetingMind] %s: %s; %d lines before, %d after, %d gap(s)"
          % (a.meeting_id, out["result"], out["old_lines"], out["new_lines"], out["gaps"]))
    return 0


if __name__ == "__main__":
    sys.exit(main())
