"""After the call: make sure every ended meeting has a transcript (STORY-008, REQ-085).

The live pass (STORY-006) usually saves the transcript when capture stops. When it could not
(whisper or a model missing, the save failed, MeetingMind crashed mid-meeting), the meeting's
encrypted audio is still on disk, and this job transcribes it as soon as the meeting has ended.

process(meeting) runs on a meeting that has ended and is still "processing":

- A saved transcript exists (the live pass worked): check it (every line has its time and its
  speaker), mark the meeting "done" and send "transcript ready".
- None exists: claim an attempt in the audit trail ("transcript.post_started", unique per
  meeting and attempt number, so two processes never transcribe the same meeting at once),
  decrypt each source's parts in memory, cut them into windows, run whisper on each, check
  the speakers, save the transcript with its audit line ("transcript.saved", then
  "transcript.generated"), mark the meeting "done", send "transcript ready".

Failures, never silent:
- No readable audio at all: nothing to transcribe, ever. "transcript.post_failed" says why,
  and the meeting is closed as "done" with "meeting.no_transcript", so it is not retried and
  the history says why there is no transcript.
- A part that cannot be read (damaged, wrong key): the source is transcribed up to that part
  and the rest is a "transcript.gap" line (later parts' times cannot be placed without it).
- whisper missing or failing on every window: "transcript.post_failed"; tried again on the next
  pass, at most MAX_ATTEMPTS times, then closed with "meeting.no_transcript".
- A line without its speaker, or with one that does not match its audio source: refused
  (TranscriptError), nothing saved; it counts as a failed attempt.

"Transcript ready" is sent only for meetings that ended within NOTIFY_WITHIN_S, so catching up
on old meetings does not fill Notification Centre. Decisions: docs/decisions/STORY-008-post-
meeting.md.
"""
import fcntl
import os
import sys
import threading
import time
import traceback
from functools import partial
from typing import Callable, Dict, List, Optional, Sequence, Tuple

from . import audio_store, live_transcriber, notify, replay, transcript, transcription_settings
from .live_transcriber import TranscriptionFailed, choose_cut, window_ms
from .store import parse_ts
from .transcript import Segment, TranscriptError

MAX_ATTEMPTS = 3
RESUMED = "recovery.resumed"                 # STORY-010: work a crash or quit cut off is taken up again
RECOVERED = "transcript.recovered"           # STORY-010: audio missed by a crash, transcribed after
RECOVER_FAILED = "transcript.recover_failed"
ENRICH_PENDING = "meeting.enrich_pending"    # STORY-L06: ready is shown first, voices and echo follow
ENRICH_DONE = "meeting.enriched"
ENRICH_FAILED = "meeting.enrich_failed"      # an unexpected error in the step; tried MAX_ATTEMPTS times
NOTIFY_WITHIN_S = 3600.0
WINDOW_S = 30.0                    # whisper's own window: best accuracy, fewest runs
WINDOW_TIMEOUT_S = 120.0           # one whisper run on 30 s of audio, larger model
LIVE_QUIET_S = 120.0               # a working copy touched this recently: live pass still busy
SWEEP_S = 5.0

Transcribe = Callable[[bytes, str, int], List[Segment]]


class NoAudio(Exception):
    """Nothing readable was recorded for this meeting: there is nothing to transcribe."""


# ---- reading the recorded audio ---------------------------------------------------------------

def recorded_audio(audio_dir: str, keystore, meeting_id: str) -> Tuple[Dict[str, bytes], List[Dict]]:
    """Each source's audio, its parts joined in recording order (the times the live pass and
    replay use). Returns (pcm by source, problems). A part that cannot be read ends that source
    there: the parts after it cannot be placed in time without its length."""
    key = keystore.get_or_create()
    audio: Dict[str, bytes] = {}
    problems: List[Dict] = []
    for source in sorted(transcript.SPEAKERS):
        pcm = bytearray()
        for path in replay._parts(audio_dir, meeting_id, source):
            try:
                _, part, truncated = audio_store.read_audio(path, key)
            except (audio_store.AudioIntegrityError, OSError) as e:
                problems.append({"source": source, "part": os.path.basename(path),
                                 "after_ms": window_ms(bytes(pcm)),
                                 "error": "%s: %s" % (type(e).__name__, e)})
                break
            if truncated:   # a crash: every complete record is still good audio
                problems.append({"source": source, "part": os.path.basename(path),
                                 "after_ms": window_ms(bytes(pcm)) + window_ms(part),
                                 "error": "recording cut off (no end record); kept what was "
                                          "complete", "truncated": True})
            pcm.extend(part)
        if pcm:
            audio[source] = bytes(pcm)
    return audio, problems


def windows(pcm: bytes, window_s: float = WINDOW_S):
    """(start_ms, chunk) pieces of about window_s, each cut at a quiet moment (choose_cut)."""
    size = int(window_s * audio_store.BYTES_PER_SECOND) // 2 * 2
    pos = 0
    while pos < len(pcm):
        rest = pcm[pos:]
        cut = choose_cut(rest, size) if len(rest) > size else len(rest)
        cut = cut or len(rest)
        yield pos * 1000 // audio_store.BYTES_PER_SECOND, rest[:cut]
        pos += cut


def transcribe_audio(audio: Dict[str, bytes], transcribe: Transcribe,
                     window_s: float = WINDOW_S, one_pass: bool = False,
                     log: Optional[Callable[[str], None]] = None) -> Tuple[List[Segment], List[Dict]]:
    """All sources, window by window. With one_pass (STORY-L04, off by default) each source goes
    to whisper whole, falling back to windows if that run fails. It is off because on a real
    meeting it lost most of the call audio's words (574 to 263) while reporting no gap.
    A window whisper cannot do is a gap, not an empty one."""
    segments: List[Segment] = []
    gaps: List[Dict] = []
    for source in sorted(audio):
        if one_pass and audio[source]:
            try:
                segments.extend(transcribe(audio[source], source, 0))
                continue
            except (TranscriptionFailed, TranscriptError) as e:
                if log:
                    log("whole-recording transcription of %s failed, using %d s windows: %s"
                        % (source, int(window_s), e))
        for start_ms, chunk in windows(audio[source], window_s):
            try:
                segments.extend(transcribe(chunk, source, start_ms))
            except (TranscriptionFailed, TranscriptError) as e:
                gaps.append({"source": source, "start_ms": start_ms,
                             "end_ms": start_ms + window_ms(chunk), "error": str(e)})
    return transcript.merge(segments), gaps


def _union(spans: List[List[int]]) -> List[List[int]]:
    """Overlapping [from, to] ranges joined, so no stretch is transcribed twice."""
    out: List[List[int]] = []
    for start, end in sorted(spans):
        if out and start <= out[-1][1]:
            out[-1][1] = max(out[-1][1], end)
        else:
            out.append([start, end])
    return out


def check_speakers(segments: Sequence[Segment]) -> None:
    """Every line says who spoke, and it is the speaker of the audio it came from (Q41)."""
    for i, seg in enumerate(segments):
        if not transcript.speaker_ok(seg.source, seg.speaker):
            raise TranscriptError("line %d has no valid speaker (source %r, speaker %r)"
                                  % (i, seg.source, seg.speaker))
        if not isinstance(seg.start_ms, int) or not isinstance(seg.end_ms, int):
            raise TranscriptError("line %d has no timestamp" % i)


def default_transcribe(data_dir: str, log=None) -> Transcribe:
    """whisper-cli with the best downloaded model first (accuracy matters more than speed
    after the call). Raises TranscriptionFailed saying what is missing."""
    settings = transcription_settings.load(data_dir)
    engine = transcription_settings.find_engine(settings["engine"])
    if not engine:
        raise TranscriptionFailed(
            "whisper-cli not found (install whisper.cpp: `brew install whisper-cpp`)")
    models = [transcription_settings.model_path(data_dir, m)
              for m, _ in transcription_settings.candidates(data_dir, settings["model"])]
    if not models:
        raise TranscriptionFailed(
            "no whisper model downloaded (see `python3 -m meetingmind transcription-setup`)")
    def run(pcm: bytes, source: str, start_ms: int):
        # A whole recording gets time in proportion to its length (whisper on this Mac runs
        # far faster than real time); a 30 s window keeps the fixed limit.
        timeout = max(WINDOW_TIMEOUT_S, len(pcm) / audio_store.BYTES_PER_SECOND)
        return live_transcriber.transcribe_window(
            pcm, source, start_ms, engine=engine, models=models, timeout_s=timeout, log=log)
    return run


# ---- the job ------------------------------------------------------------------------------------

def pending(store) -> List[Dict]:
    """Meetings that ended and are waiting for their transcript, oldest first."""
    return [m for m in store.meetings() if m["ended_at"] is not None
            and m["status"] == "processing"]


def live_busy(data_dir: str, meeting_id: str, now: float) -> bool:
    """The live pass is probably still finishing: its working copy changed moments ago."""
    try:
        return now - os.path.getmtime(live_transcriber.live_path(data_dir, meeting_id)) < LIVE_QUIET_S
    except FileNotFoundError:
        return False


def why_no_live(store, meeting_id: str) -> str:
    for event in ("transcript.unavailable", "transcript.save_failed"):
        found = store.entries(meeting_id, event)
        if found:
            d = found[-1]["detail"]
            return "%s: %s" % (event, d.get("reason") or d.get("error") or "")
    return "no live transcript was saved"


class PostMeeting:
    def __init__(self, store, data_dir: str, keystore, notifier=None,
                 make_transcribe: Optional[Callable[[], Transcribe]] = None,
                 is_busy: Optional[Callable[[str], bool]] = None, log=None,
                 window_s: float = WINDOW_S, wall_time: Callable[[], float] = None, tz=None,
                 one_pass: bool = False,
                 diarize: Optional[Callable[[bytes], Sequence]] = None,
                 compare: Optional[Callable] = None):
        self.store, self.data_dir, self.keystore = store, data_dir, keystore
        self.diarize = diarize        # None: the real diarizer, only if it is installed
        self.compare = compare        # None: the real sound comparison, only if numpy is installed
        self.notifier = notifier
        self.log = log or sys.stderr
        self.make_transcribe = make_transcribe or (
            lambda: default_transcribe(data_dir, log=lambda m: print(m, file=self.log)))
        self.window_s = window_s
        self.one_pass = one_pass
        self._reported: Dict[str, str] = {}
        self.wall_time = wall_time or time.time
        # Inside the app the live pass says itself whether it is busy (capture.busy). From
        # another process the only sign is its working copy being written to.
        self.is_busy = is_busy or (lambda mid: live_busy(data_dir, mid, self.wall_time()))
        self.tz = tz

    @property
    def audio_dir(self) -> str:
        return os.path.join(self.data_dir, "audio")

    def run_pending(self) -> List[Dict]:
        """One meeting at a time, the list read again after each, so a call that ends while an
        old meeting is being caught up is next: meetings whose live transcript is saved first
        (no whisper, a moment each), then the most recently ended."""
        results, seen = [], set()
        while True:
            todo = [m for m in pending(self.store) if m["id"] not in seen]
            if not todo:
                self.finish_enrichment()
                return results
            m = min(todo, key=lambda m: (
                not os.path.exists(transcript.transcript_path(self.data_dir, m["id"])),
                -parse_ts(m["ended_at"]).timestamp()))
            seen.add(m["id"])
            try:
                results.append(self.process(m["id"]))
            except Exception as e:      # one meeting must not stop the others being done
                results.append(self._unexpected(m["id"], e))

    def _unexpected(self, mid: str, e: Exception) -> Dict:
        """Something no handler above expected. Said once per distinct error (not every sweep);
        written to the audit trail on the attempt in progress, and the attempt cap still ends
        it (the claim comes first), so it cannot go round for ever."""
        error = "%s: %s" % (type(e).__name__, e)
        if self._reported.get(mid) != error:
            self._reported[mid] = error
            print("[MeetingMind] %s: post-meeting transcription failed unexpectedly: %s"
                  % (mid, error), file=self.log)
            traceback.print_exc(file=self.log)
        self._failed(mid, max(1, len(self.store.entries(mid, "transcript.post_started"))), error)
        return {"status": "error", "error": error}

    def lock_dir(self) -> str:
        return os.path.join(self.data_dir, "post-meeting-locks")

    def lock_path(self, meeting_id: str) -> str:
        return os.path.join(self.lock_dir(), "%s.lock" % meeting_id)

    def process(self, meeting_id: str) -> Dict:
        """Returns {"status": "skipped" | "busy" | "ready" | "generated" | "failed" |
        "gave_up", ...}. Safe to call again, and from two processes."""
        m = self.store.meeting(meeting_id)
        if m is None or m["ended_at"] is None or m["status"] != "processing":
            return {"status": "skipped"}
        if self.is_busy(meeting_id):
            return {"status": "busy"}
        path = transcript.transcript_path(self.data_dir, meeting_id)
        if os.path.exists(path):
            return self._ready_from_live(m, path)
        # One process at a time per meeting, whichever one it is (the app, `transcribe`): an
        # advisory lock the system drops when the process dies, so a crash never blocks a retry.
        os.makedirs(self.lock_dir(), mode=0o700, exist_ok=True)
        with open(self.lock_path(meeting_id), "a") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError:
                return {"status": "busy"}
            m = self.store.meeting(meeting_id)       # the other process may just have finished
            if m["status"] != "processing":
                return {"status": "skipped"}
            if os.path.exists(path):
                return self._ready_from_live(m, path)
            return self._generate(m, path)

    def _ready_from_live(self, m: Dict, path: str) -> Dict:
        try:
            _, segments = transcript.load(path)
            check_speakers(segments)
        except (TranscriptError, ValueError, KeyError, OSError) as e:
            # A saved transcript that does not pass its check is not shown as ready. It is kept
            # (never overwritten): the user's corrections may be in it.
            reason = "%s: %s" % (type(e).__name__, e)
            self.store.audit("transcript.check_failed", "error", m["id"], {"error": reason},
                             event_key="transcript.check_failed:%s" % m["id"])
            self._no_transcript(m, "the saved transcript did not pass its check: " + reason)
            return {"status": "failed", "error": reason}
        try:
            segments = self._recover(m["id"], path, segments)
        except (TranscriptionFailed, TranscriptError, audio_store.KeyStoreError, OSError,
                ValueError, KeyError) as e:
            error = "%s: %s" % (type(e).__name__, e)
            attempt = len(self.store.entries(m["id"], RECOVER_FAILED)) + 1
            print("[MeetingMind] %s: missing audio not transcribed (attempt %d of %d): %s"
                  % (m["id"], attempt, MAX_ATTEMPTS, error), file=self.log)
            self.store.audit(RECOVER_FAILED, "error", m["id"],
                             {"error": error, "attempt": attempt},
                             event_key="%s:%s:%d" % (RECOVER_FAILED, m["id"], attempt))
            if attempt < MAX_ATTEMPTS:
                return {"status": "failed", "error": error, "attempt": attempt}
            # Given up: show what there is. The audit trail says what is missing.
        self._done(m, "live", segments)
        return {"status": "ready", "segments": len(segments)}

    def _recover(self, mid: str, path: str, segments: Sequence[Segment]) -> Sequence[Segment]:
        """STORY-010: MeetingMind died during this call, so audio it had recorded may have no
        lines. Transcribe just those stretches and add them; existing lines are never changed,
        and a line overlapping one of the same source is not added, so a rerun adds nothing."""
        if self.store.entries(mid, RECOVERED):
            return segments
        ranges: Dict[str, List[List[int]]] = {}
        for e in self.store.entries(mid, "transcript.gap"):
            for source, span in (e["detail"].get("missing") or {}).items():
                ranges.setdefault(source, []).append(span)
        live = live_transcriber.live_path(self.data_dir, mid)
        # A working copy beside a saved transcript: a later live pass died before saving.
        left = transcript.load(live)[1] if os.path.exists(live) else None
        if not ranges and left is None:
            return segments
        audio, problems = recorded_audio(self.audio_dir, self.keystore, mid)
        for bad in problems:
            self.store.audit("transcript.gap", "error", mid, dict(bad, during="recovery"),
                             event_key="transcript.gap:%s:recovery:%s:%s"
                                       % (mid, bad["source"], bad["part"]))
        per_ms = audio_store.BYTES_PER_SECOND // 1000
        found: List[Segment] = list(left or [])
        if left is not None:
            known = list(segments) + left
            for source, pcm in audio.items():
                done = max((s.end_ms for s in known if s.source == source), default=0)
                ranges.setdefault(source, []).append([done, len(pcm) // per_ms])
        transcribe, failed, heard = None, [], 0
        for source, spans in sorted(ranges.items()):
            for start, end in _union(spans):
                pcm = audio.get(source, b"")[start * per_ms:end * per_ms]
                for offset, chunk in windows(pcm, self.window_s):
                    transcribe = transcribe or self.make_transcribe()
                    at = start + offset
                    try:
                        found.extend(transcribe(chunk, source, at))
                        heard += 1
                    except (TranscriptionFailed, TranscriptError) as e:
                        failed.append({"source": source, "start_ms": at,
                                       "end_ms": at + window_ms(chunk), "error": str(e)})
        if failed and not heard:
            raise TranscriptionFailed("every window failed: %s" % failed[0]["error"])
        for g in failed:
            self.store.audit("transcript.gap", "error", mid, dict(g, during="recovery"),
                             event_key="transcript.gap:%s:recovery:%s:%d"
                                       % (mid, g["source"], g["start_ms"]))
        kept = list(transcript.load(path)[1])      # read again: keep any correction made meanwhile
        before, saved = len(kept), tuple(kept)
        for s in transcript.merge(found):
            # Compared with what was saved only: recovered lines may touch one another.
            if not any(s.source == k.source and s.start_ms < k.end_ms and k.start_ms < s.end_ms
                       for k in saved):
                kept.append(s)
        check_speakers(kept)
        kept = transcript.merge(kept)
        if len(kept) > before:
            transcript.save(path, mid, kept, self.store)
        self.store.audit(RECOVERED, "ok", mid,
                         {"lines_added": len(kept) - before, "windows_failed": len(failed),
                          "ranges_ms": {s: _union(v) for s, v in ranges.items()}},
                         event_key="%s:%s" % (RECOVERED, mid))
        if left is not None:
            os.remove(live)
        return kept

    def _attempt(self, meeting_id: str) -> int:
        return len(self.store.entries(meeting_id, "transcript.post_started")) + 1

    def _generate(self, m: Dict, path: str) -> Dict:
        mid = m["id"]
        attempt = self._attempt(mid)
        if attempt > MAX_ATTEMPTS:
            return self._give_up(m, "%d attempts failed" % MAX_ATTEMPTS)
        reason = why_no_live(self.store, mid)
        _, claimed = self.store.audit("transcript.post_started", "ok", mid,
                                      {"attempt": attempt, "why": reason},
                                      event_key="transcript.post_started:%s:%d" % (mid, attempt))
        if not claimed:
            return {"status": "busy"}          # another process took this attempt
        if attempt > 1 and self.store.entry_by_key(
                "transcript.post_failed:%s:%d" % (mid, attempt - 1)) is None:
            # An earlier attempt neither finished nor failed: the app stopped during it.
            self.store.audit(RESUMED, "ok", mid, {"step": "transcription", "attempt": attempt},
                             event_key="%s:%s:transcription:%d" % (RESUMED, mid, attempt))
        print("[MeetingMind] %s: transcribing after the call (attempt %d; %s)"
              % (mid, attempt, reason), file=self.log)
        try:
            audio, problems = recorded_audio(self.audio_dir, self.keystore, mid)
            if not audio:
                raise NoAudio("no readable audio was recorded"
                              + ("" if not problems else " (%s)" % problems[0]["error"]))
            transcribe = self.make_transcribe()
            segments, gaps = transcribe_audio(
                audio, transcribe, self.window_s, self.one_pass,
                log=lambda m: print(m, file=self.log))
            if gaps and not segments:
                raise TranscriptionFailed("every window failed: %s" % gaps[0]["error"])
            check_speakers(segments)
        except NoAudio as e:
            self._failed(mid, attempt, str(e))
            return self._give_up(m, str(e))
        except (TranscriptionFailed, TranscriptError, audio_store.KeyStoreError, OSError,
                ValueError) as e:
            error = "%s: %s" % (type(e).__name__, e)
            self._failed(mid, attempt, error)
            if attempt >= MAX_ATTEMPTS:
                return self._give_up(m, error)
            return {"status": "failed", "error": error, "attempt": attempt}

        for g in gaps:
            self.store.audit("transcript.gap", "error", mid, dict(g, during="post_meeting"),
                             event_key="transcript.gap:%s:post:%s:%d"
                                       % (mid, g["source"], g["start_ms"]))
        for p in problems:
            self.store.audit("transcript.gap", "error", mid, dict(p, during="post_meeting"),
                             event_key="transcript.gap:%s:post:%s:%s"
                                       % (mid, p["source"], p["part"]))
        entry, _ = transcript.save(path, mid, segments, self.store)
        self.store.audit("transcript.generated", "ok", mid,
                         {"mode": "post_meeting", "attempt": attempt, "why": reason,
                          "segments": len(segments),
                          "speakers": sorted({s.speaker for s in segments}),
                          "sha256": entry["detail"]["sha256"], "gaps": len(gaps),
                          "audio_problems": len(problems)},
                         event_key="transcript.generated:%s" % mid)
        try:
            os.remove(live_transcriber.live_path(self.data_dir, mid))   # a stale partial copy
        except FileNotFoundError:
            pass
        self._done(m, "post_meeting", segments)
        return {"status": "generated", "segments": len(segments), "gaps": len(gaps)}

    def _failed(self, mid: str, attempt: int, error: str) -> None:
        print("[MeetingMind] %s: transcript after the call failed (attempt %d): %s"
              % (mid, attempt, error), file=self.log)
        self.store.audit("transcript.post_failed", "error", mid,
                         {"attempt": attempt, "error": error},
                         event_key="transcript.post_failed:%s:%d" % (mid, attempt))

    def _give_up(self, m: Dict, reason: str) -> Dict:
        self._no_transcript(m, reason)
        return {"status": "gave_up", "error": reason}

    def _no_transcript(self, m: Dict, reason: str) -> None:
        self.store.set_status(m["id"], "done", "meeting.no_transcript", {"reason": reason},
                              audit_status="error",
                              event_key="meeting.no_transcript:%s" % m["id"])

    def _add_voices(self, m: Dict, segments: Sequence[Segment]) -> Sequence[Segment]:
        """STORY-L02: mark the Remote lines Voice 1, Voice 2 ... once the transcript is saved and
        before the meeting is shown as ready. Never fatal: when the diarizer is missing, fails or
        the transcript changed, every Remote line stays as it is and the reason is logged and
        audited ("transcript.voices_failed"). Runs once, because only a meeting still
        "processing" gets here, and a labelled line is no longer Remote."""
        from . import diarizer, tell_voices            # tell_voices imports this module
        mid = m["id"]
        if not any(s.source == "system_audio" and s.speaker == transcript.SPEAKERS["system_audio"]
                   for s in segments):
            return segments
        diarize = self.diarize
        if diarize is None:
            if not os.path.exists(diarizer.program_python(self.data_dir)):
                print("[MeetingMind] %s: voices not added: the diarizer is not installed "
                      "(python3 -m meetingmind diarizer-setup)" % mid, file=self.log)
                return segments
            diarize = lambda pcm: diarizer.diarize(                    # noqa: E731
                pcm, self.data_dir, log=lambda t: print("[MeetingMind] " + t, file=self.log))
        try:
            out = tell_voices.tell_voices(
                self.data_dir, self.keystore, self.store, mid, diarize,
                log=lambda t: print("[MeetingMind] " + t, file=self.log))
        except (tell_voices.VoicesError, OSError, ValueError, KeyError, TranscriptError) as e:
            error = "%s: %s" % (type(e).__name__, e)
            print("[MeetingMind] %s: voices not added, every Remote line stays Remote: %s"
                  % (mid, error), file=self.log)
            self.store.audit(tell_voices.FAILED, "error", mid, {"error": error, "during": "post_meeting"},
                             event_key="%s:%s:post" % (tell_voices.FAILED, mid))
            return segments
        if not out.get("voices"):
            return segments
        try:
            return transcript.load(transcript.transcript_path(self.data_dir, mid))[1]
        except (TranscriptError, OSError, ValueError, KeyError):
            return segments

    def _mark_echo(self, m: Dict) -> None:
        """Mark the You lines that are the call audio heard by the microphone, before the meeting
        is shown as ready (echo_audio.py). Never fatal: on any failure the transcript stays as
        it is and the reason is logged and audited ("transcript.echo_failed")."""
        from . import diarizer, echo_audio             # echo_audio imports this module
        mid, say = m["id"], lambda t: print("[MeetingMind] " + t, file=self.log)
        compare = self.compare
        if compare is None:
            if not echo_audio.available(self.data_dir):
                say("%s: echo not checked by sound: the diarizer is not installed" % mid)
                return
            compare = lambda mic, call, spans: echo_audio.compare_audio(          # noqa: E731
                mic, call, spans, diarizer.program_python(self.data_dir), log=say)
        try:
            out = echo_audio.mark(self.data_dir, self.keystore, self.store, mid, compare)
            say("%s: %d of %d You lines are the call audio" % (mid, out["marked"], out["you_lines"]))
        except Exception as e:           # a display aid must not hold the transcript back
            error = "%s: %s" % (type(e).__name__, e)
            say("%s: echo not checked by sound: %s" % (mid, error))
            self.store.audit(echo_audio.FAILED, "error", mid, {"error": error},
                             event_key="%s:%s" % (echo_audio.FAILED, mid))

    def _done(self, m: Dict, how: str, segments: Sequence[Segment]) -> None:
        """STORY-L06: the meeting is ready as soon as its transcript is saved. The voices and the
        echo marks follow (they can take minutes on a long call). "enrich_pending" is written
        first, so a crash before "enriched" is found and finished by the next sweep."""
        self.store.audit(ENRICH_PENDING, "ok", m["id"], {"how": how},
                         event_key="%s:%s" % (ENRICH_PENDING, m["id"]))
        self.store.set_status(m["id"], "done", "meeting.transcript_ready",
                              {"how": how, "segments": len(segments)},
                              event_key="meeting.transcript_ready:%s" % m["id"])
        ended_s = (self.store.clock.now() - parse_ts(m["ended_at"])).total_seconds()
        if self.notifier is not None and ended_s <= NOTIFY_WITHIN_S:
            notify.transcript_ready(self.notifier, m, self.tz)
        self._enrich_safely(m)

    def _enrich_safely(self, m: Dict) -> bool:
        """_enrich, but an unexpected error is the step's, not the transcript's: it is said, audited
        ("meeting.enrich_failed", one line per attempt) and the meeting stays ready. After
        MAX_ATTEMPTS the step is closed ("enriched", gave_up) so it is not retried for ever."""
        mid = m["id"]
        try:
            self._enrich(m)
            return True
        except Exception as e:
            error = "%s: %s" % (type(e).__name__, e)
            attempt = len(self.store.entries(mid, ENRICH_FAILED)) + 1
            print("[MeetingMind] %s: voices/echo step failed unexpectedly (attempt %d of %d): %s"
                  % (mid, attempt, MAX_ATTEMPTS, error), file=self.log)
            traceback.print_exc(file=self.log)
            self.store.audit(ENRICH_FAILED, "error", mid, {"error": error, "attempt": attempt},
                             event_key="%s:%s:%d" % (ENRICH_FAILED, mid, attempt))
            if attempt >= MAX_ATTEMPTS:
                self.store.audit(ENRICH_DONE, "error", mid, {"gave_up": True, "error": error},
                                 event_key="%s:%s" % (ENRICH_DONE, mid))
            return False

    def _enrich(self, m: Dict) -> None:
        """Add the voices and the echo marks to a meeting that is already ready. Both are never
        fatal and guard against the transcript having been corrected meanwhile. Idempotent: a
        labelled line is no longer Remote, and a mark already set changes nothing."""
        mid = m["id"]
        try:
            segments = transcript.load(transcript.transcript_path(self.data_dir, mid))[1]
            self._add_voices(m, segments)
        except (TranscriptError, OSError, ValueError, KeyError) as e:
            print("[MeetingMind] %s: voices not added: the transcript cannot be read: %s: %s"
                  % (mid, type(e).__name__, e), file=self.log)
        self._mark_echo(m)
        self.store.audit(ENRICH_DONE, "ok", mid, {}, event_key="%s:%s" % (ENRICH_DONE, mid))

    def enrichment_pending(self) -> List[Dict]:
        """Ready meetings whose voices/echo step was started and never finished (a crash, the app
        quit): oldest first."""
        started = {e["meeting_id"] for e in self.store.entries(event=ENRICH_PENDING)}
        finished = {e["meeting_id"] for e in self.store.entries(event=ENRICH_DONE)}
        return [m for m in self.store.meetings()
                if m["id"] in started - finished and m["status"] == "done"]

    def finish_enrichment(self) -> List[str]:
        """Finish what enrichment_pending() lists, one meeting at a time, under the same
        per-meeting lock as process() (another process doing it means: skip)."""
        done = []
        for m in self.enrichment_pending():
            if self.is_busy(m["id"]):
                continue
            os.makedirs(self.lock_dir(), mode=0o700, exist_ok=True)
            with open(self.lock_path(m["id"]), "a") as lock:
                try:
                    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except OSError:
                    continue
                if self.store.entry_by_key("%s:%s" % (ENRICH_DONE, m["id"])) is not None:
                    continue
                if not self.store.entries(m["id"], ENRICH_FAILED):   # not a retry after an error
                    self.store.audit(RESUMED, "ok", m["id"], {"step": "voices"},
                                     event_key="%s:%s:voices" % (RESUMED, m["id"]))
                if self._enrich_safely(m):
                    done.append(m["id"])
        return done


class Worker:
    """Runs PostMeeting.run_pending() on its own thread every SWEEP_S, so whisper never holds up
    call detection. The store is made on that thread (sqlite connections belong to one)."""

    def __init__(self, make_job: Callable[[], Tuple["PostMeeting", Callable[[], None]]],
                 sweep_s: float = SWEEP_S, log=None):
        self.make_job, self.sweep_s = make_job, sweep_s
        self.log = log or sys.stderr
        self.stop_event = threading.Event()
        self.error: Optional[str] = None      # why it is not running, until it is
        self._thread = threading.Thread(target=self._run, daemon=True, name="mm-post-meeting")

    def start(self) -> "Worker":
        self._thread.start()
        return self

    def _start_job(self):
        """The job's own store is opened on this thread. If that fails (disk, permissions) it is
        said once and tried again every sweep, never a silently dead thread."""
        while not self.stop_event.is_set():
            try:
                job = self.make_job()
                self.error = None
                return job
            except Exception as e:
                message = "%s: %s" % (type(e).__name__, e)
                if message != self.error:
                    self.error = message
                    print("[MeetingMind] post-meeting transcription cannot start: %s (trying "
                          "again every %ss)" % (message, self.sweep_s), file=self.log)
                self.stop_event.wait(self.sweep_s)
        return None

    def _run(self) -> None:
        started = self._start_job()
        if started is None:
            return
        job, close = started
        last_error = None
        try:
            while not self.stop_event.is_set():
                try:
                    job.run_pending()
                    last_error = None
                except Exception as e:
                    message = "%s: %s" % (type(e).__name__, e)
                    if message != last_error:     # once per distinct error, not every sweep
                        last_error = message
                        print("[MeetingMind] post-meeting transcription failed: %s" % message,
                              file=self.log)
                        try:
                            job.store.audit("transcript.post_job_failed", "error",
                                            detail={"error": message})
                        except Exception as audit_error:
                            print("[MeetingMind] could not record that either: %s"
                                  % audit_error, file=self.log)
                self.stop_event.wait(self.sweep_s)
        finally:
            close()

    def stop(self, timeout_s: float = 10.0) -> None:
        """A whisper run in progress is not waited for beyond timeout_s: the claimed attempt
        stays in the audit trail, and the next start tries again (up to MAX_ATTEMPTS)."""
        self.stop_event.set()
        self._thread.join(timeout_s)


# ---- meeting history (criterion 2) -----------------------------------------------------------

def history(store, data_dir: str) -> List[Dict]:
    """Every meeting not deleted, newest first, with where its transcript stands."""
    rows = []
    enriching = ({e["meeting_id"] for e in store.entries(event=ENRICH_PENDING)}
                 - {e["meeting_id"] for e in store.entries(event=ENRICH_DONE)})
    for m in reversed(store.meetings()):
        if m["status"] == "deleted":
            continue
        path = transcript.transcript_path(data_dir, m["id"])
        if os.path.exists(path):
            how = "made after the call" if store.entry_by_key(
                "transcript.generated:%s" % m["id"]) else "made live"
            state, note = "ready", how
            if m["id"] in enriching:
                note += "; voices still being added"
            try:
                if not transcript.load(path)[1]:
                    note += "; no speech heard"
            except (TranscriptError, ValueError, KeyError, OSError) as e:
                state, note = "unreadable", "%s: %s" % (type(e).__name__, e)
        elif m["ended_at"] is None:
            state, note = "recording", ""
        elif m["status"] == "processing":
            failed = store.entries(m["id"], "transcript.post_failed")
            state = "being made"
            note = "last try failed: %s" % failed[-1]["detail"]["error"] if failed else ""
        else:
            why = store.entry_by_key("meeting.no_transcript:%s" % m["id"])
            state = "none"
            note = why["detail"].get("reason", "") if why else "not a meeting / not recorded"
        # A browser call whose window title showed a Google Meet code is a Meet call.
        codes = store.entries(m["id"], "meeting.call_code")
        app = "meet" if m["platform"] == "other" and codes else m["platform"]
        rows.append({"id": m["id"], "platform": m["platform"], "app": app,
                     "code": codes[-1]["detail"]["code"] if codes else None,
                     "started_at": m["started_at"],
                     "ended_at": m["ended_at"], "duration_s": m["duration_s"],
                     "status": m["status"], "transcript": state, "note": note,
                     "path": path if state == "ready" else None,
                     "merged_into": store.merged_into(m["id"])})
    # STORY-L01: a merged meeting is one meeting; its parts follow it, oldest first.
    parts: Dict[str, List[Dict]] = {}
    for r in rows:
        if r["merged_into"]:
            parts.setdefault(r["merged_into"], []).insert(0, r)
    out = []
    for r in rows:
        if r["merged_into"]:
            continue
        r["parts"] = [p["id"] for p in parts.get(r["id"], [])]
        out.append(r)
        previous_end = r["ended_at"]
        for p in parts.get(r["id"], []):
            p["parts"] = []
            p["away_s"] = int((parse_ts(p["started_at"]) - parse_ts(previous_end))
                              .total_seconds()) if previous_end else None
            previous_end = p["ended_at"]
            out.append(p)
    return out


def render_history(rows: Sequence[Dict], tz=None) -> str:
    lines = []
    for r in rows:
        local = parse_ts(r["started_at"]).astimezone(tz)
        mins = "%d min" % round((r["duration_s"] or 0) / 60) if r["duration_s"] is not None else "-"
        shown = r.get("app", r["platform"])
        platform = notify.PLATFORM_NAMES.get(shown, shown)
        if r.get("code") and shown == "meet":
            platform = "%s %s" % (platform, r["code"])
        if r.get("merged_into"):
            away = r.get("away_s")
            platform = "+ rejoined" + (" %d min later" % round(away / 60) if away is not None
                                       else "")
            lines.append("    %s  %s  %s  transcript: %s%s  [%s]"
                         % (local.strftime("%H:%M"), platform, mins, r["transcript"],
                            " (%s)" % r["note"] if r["note"] else "", r["id"]))
            continue
        lines.append("%s  %-12s %6s  transcript: %s%s  [%s]"
                     % (local.strftime("%Y-%m-%d %H:%M"), platform, mins, r["transcript"],
                        " (%s)" % r["note"] if r["note"] else "", r["id"]))
    return "\n".join(lines) if lines else "No meetings yet."
