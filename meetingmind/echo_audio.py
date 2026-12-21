"""Mark the "You" lines that are only the call audio heard again by your microphone.

    python3 -m meetingmind.echo_audio MEETING-ID [--data-dir DIR] [--dry-run] [--clear]

Without headphones the microphone records the speakers, and the transcribed words of the two
recordings often differ too much for word matching (transcript.likely_echo) to see it. This
compares the sound instead (meetingmind/echo_program.py). Rules:
- Only the `heard_on_call` flag of "You" lines changes. Nothing is removed: the page dims such
  lines, and "Show echo and noise" shows them. --clear takes every flag off again.
- A line with your own voice over the call audio scores low and is left alone.
- If the comparison fails, or anything goes wrong before the save, the transcript is left exactly
  as it was, and the failure is written to the audit trail.
- If the transcript changes while the comparison runs (a correction), nothing is replaced.
- Run twice, the second run writes nothing.
- Needs numpy from the diarizer environment (`python3 -m meetingmind diarizer-setup`). The
  decrypted audio is passed to it in memory and never written to disk; nothing leaves this computer.
"""
import argparse
import hashlib
import json
import os
import subprocess
import sys
from dataclasses import replace
from typing import Callable, Dict, List, Optional, Sequence, Tuple

from . import audio_store, diarizer, live_transcriber, post_meeting, retime, transcript
from .clock import SystemClock
from .store import Store

EVENT = "transcript.echo_marked"
FAILED = "transcript.echo_failed"
THRESHOLD = 0.6              # share of a You line's sound explained by the call audio
BASE_TIMEOUT_S = 60.0
TIMEOUT_PER_AUDIO_S = 0.2
RETRIES = 1
PROGRAM = os.path.join(os.path.dirname(os.path.abspath(__file__)), "echo_program.py")

Spans = Sequence[Tuple[int, int]]
Compare = Callable[[bytes, bytes, Spans], List[Optional[float]]]


class EchoError(Exception):
    pass


def available(data_dir: str) -> bool:
    return os.path.exists(diarizer.program_python(data_dir))


def compare_audio(mic: bytes, call: bytes, spans: Spans, python: str, program: str = PROGRAM,
                  timeout_s: Optional[float] = None, retries: int = RETRIES,
                  log: Optional[Callable[[str], None]] = None) -> List[Optional[float]]:
    """One score per span from echo_program. Raises EchoError."""
    if timeout_s is None:
        timeout_s = BASE_TIMEOUT_S + TIMEOUT_PER_AUDIO_S * len(mic) / audio_store.BYTES_PER_SECOND
    head = {"spans": list(spans), "mic_bytes": len(mic), "call_bytes": len(call)}
    data = (json.dumps(head) + "\n").encode("utf-8") + mic + call
    errors = []
    for attempt in range(1 + retries):
        try:
            done = subprocess.run([python, "-I", program], input=data, capture_output=True,
                                  timeout=timeout_s)
            if done.returncode != 0:
                raise ValueError("exit %d: %s" % (done.returncode,
                                 done.stderr.decode("utf-8", "replace").strip()[-300:]))
            out = json.loads(done.stdout.decode("utf-8"))
            found = out["scores"]
            if out["version"] != 1 or len(found) != len(spans) or not all(
                    s is None or (isinstance(s, (int, float)) and 0 <= s <= 1) for s in found):
                raise ValueError("unexpected answer")
            return found
        except (subprocess.TimeoutExpired, OSError, ValueError, KeyError, TypeError) as e:
            errors.append("try %d: %s: %s" % (attempt + 1, type(e).__name__, e))
            if log:
                log("sound comparison retry: " + errors[-1])
    raise EchoError("the sound comparison failed: %s" % "; ".join(errors))


def mark(data_dir: str, keystore, store, meeting_id: str, compare: Compare,
         dry_run: bool = False, clear: bool = False) -> Dict:
    meeting = store.meeting(meeting_id)
    if meeting is None:
        raise EchoError("no meeting %s" % meeting_id)
    if meeting["ended_at"] is None or os.path.exists(
            live_transcriber.live_path(data_dir, meeting_id)):
        raise EchoError("meeting %s is still being recorded or transcribed" % meeting_id)
    if store.entries(meeting_id, retime.EVENT):
        raise EchoError("meeting %s had its line times moved, so they no longer match its audio"
                        % meeting_id)
    path = transcript.transcript_path(data_dir, meeting_id)
    try:
        raw = transcript.read_bytes(path)
        segments = transcript.from_dict(json.loads(raw.decode("utf-8")))
    except FileNotFoundError:
        raise EchoError("meeting %s has no saved transcript" % meeting_id)
    except (transcript.transcript_crypto.TranscriptCryptoError, ValueError, KeyError,
            transcript.TranscriptError) as e:
        raise EchoError("meeting %s: the transcript cannot be read: %s" % (meeting_id, e))
    sha_now = hashlib.sha256(raw).hexdigest()
    you = [i for i, s in enumerate(segments) if s.source == "microphone"]
    flags = {i: False for i in you}
    if you and not clear:
        try:
            audio, _ = post_meeting.recorded_audio(os.path.join(data_dir, "audio"), keystore,
                                                   meeting_id)
        except (audio_store.KeyStoreError, OSError) as e:
            raise EchoError("meeting %s: the audio cannot be read: %s" % (meeting_id, e))
        mic, call = audio.get("microphone"), audio.get("system_audio")
        if mic and call:
            found = compare(mic, call, [(segments[i].start_ms, segments[i].end_ms) for i in you])
            flags = {i: s is not None and s >= THRESHOLD for i, s in zip(you, found)}
    changed = sum(1 for i in you if segments[i].heard_on_call != flags[i])
    out = {"you_lines": len(you), "marked": sum(flags.values()), "changed": changed}
    if dry_run or not changed:
        return out
    try:
        now = hashlib.sha256(transcript.read_bytes(path)).hexdigest()
    except (OSError, transcript.transcript_crypto.TranscriptCryptoError) as e:
        raise EchoError("meeting %s: the transcript cannot be read again: %s" % (meeting_id, e))
    if now != sha_now:
        raise EchoError("the transcript of meeting %s changed during the comparison; nothing was "
                        "replaced, run it again" % meeting_id)
    updated = [replace(s, heard_on_call=flags[i]) if i in flags else s
               for i, s in enumerate(segments)]
    entry, _ = transcript.save(path, meeting_id, updated, store)
    store.audit(EVENT, "ok", meeting_id,
                dict(out, threshold=THRESHOLD, cleared=clear, sha256_before=sha_now,
                     sha256_after=entry["detail"]["sha256"]),
                event_key="%s:%s:%s" % (EVENT, meeting_id, sha_now[:12]))
    return out


def main(argv=None) -> int:
    from .audio_store import KeyringKeyStore
    from .runner import default_data_dir
    p = argparse.ArgumentParser(prog="python3 -m meetingmind.echo_audio")
    p.add_argument("meeting_id")
    p.add_argument("--data-dir", default=default_data_dir())
    p.add_argument("--dry-run", action="store_true", help="compare and count, save nothing")
    p.add_argument("--clear", action="store_true", help="take every mark off again")
    a = p.parse_args(argv)
    if not a.clear and not available(a.data_dir):
        print("[MeetingMind] NOT MARKED: run `python3 -m meetingmind diarizer-setup` first",
              file=sys.stderr)
        return 1
    transcript.use_key_store_if_unset(KeyringKeyStore())
    store = Store(os.path.join(a.data_dir, "meetingmind.db"), SystemClock())
    log = lambda m: print("[MeetingMind] " + m, file=sys.stderr)  # noqa: E731
    compare = lambda mic, call, spans: compare_audio(              # noqa: E731
        mic, call, spans, diarizer.program_python(a.data_dir), log=log)
    try:
        out = mark(a.data_dir, KeyringKeyStore(), store, a.meeting_id, compare, a.dry_run, a.clear)
    except EchoError as e:
        print("[MeetingMind] NOT MARKED (the transcript is untouched): %s" % e, file=sys.stderr)
        return 1
    finally:
        store.close()
    print("[MeetingMind] %s: %d of %d You lines are the call audio; %d line(s) %s"
          % (a.meeting_id, out["marked"], out["you_lines"], out["changed"],
             "would change" if a.dry_run else "changed"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
