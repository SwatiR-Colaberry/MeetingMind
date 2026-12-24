"""Live transcription for every captured meeting (STORY-006).

TranscribingCapture wraps the real capture (MacCapture) and is handed to the Engine and to
manual recording in its place, so neither of them changes. It adds three things:

- start(): makes one LiveTranscriber per meeting (before capture starts, so no audio is
  missed) and feeds it every chunk capture records. A capture restart in the same meeting
  keeps the same transcriber, so timestamps keep counting along the meeting's recorded audio.
- start() after stop() in the same meeting (a pause that would not take), or after MeetingMind
  itself restarted mid-meeting: the new transcriber continues the earlier part (from memory, or
  from the saved / live file on disk) and keeps counting time from the recorded audio, so the
  earlier part is never overwritten. A restart of MeetingMind is a "transcript.gap" line.
- stop(): the meeting's capture is over. The transcriber finishes on a background thread (the
  final whisper runs and the audited save), so stopping never waits on whisper.
- discard(): the user said "not a meeting" and the audio is deleted, so the transcript is too
  (the working copy and the saved file), with a "transcript.discarded" audit line.

When whisper or a model is missing the meeting is still recorded: one "transcript.unavailable"
audit line says why there is no transcript, instead of a gap line every few seconds.

close() waits (with a timeout) for pending saves; the runner calls it before exiting.
"""
import os
import sqlite3
import sys
import threading
from functools import partial
from typing import Callable, Dict, Optional

from . import audio_enhance, audio_store, live_transcriber, transcript, transcription_settings
from .adapters import PAUSED, RECORDING
from .live_transcriber import LiveTranscriber

CLOSE_TIMEOUT_S = 120.0


def json_key(d: Dict[str, int]) -> str:
    return ",".join("%s=%d" % kv for kv in sorted(d.items()))


def _missing(earlier, recorded_ms: Dict[str, int]) -> Dict[str, list]:
    """Per source, [from, to] ms of recorded audio after its last transcribed line."""
    out = {}
    for src, to in recorded_ms.items():
        done = max((s.end_ms for s in earlier if s.source == src), default=0)
        if to > done:
            out[src] = [done, to]
    return out


def default_factory(data_dir: str, store_factory, engine: Optional[str] = None, log=None):
    """The real transcriber maker: whisper-cli and the live model list. Returns a function
    (meeting_id) -> LiveTranscriber, or raises TranscriptionFailed saying what is missing."""
    engine = engine or transcription_settings.find_engine()
    models = live_transcriber.live_models(data_dir)

    def make(meeting_id: str) -> LiveTranscriber:
        if not engine:
            raise live_transcriber.TranscriptionFailed(
                "whisper-cli not found (install whisper.cpp: `brew install whisper-cpp`)")
        if not models:
            raise live_transcriber.TranscriptionFailed(
                "no whisper model downloaded (see `python3 -m meetingmind transcription-setup`)")
        transcribe = partial(live_transcriber.transcribe_window, engine=engine, models=models,
                             log=log)
        return LiveTranscriber(meeting_id, data_dir, transcribe, store_factory, log=log)
    return make


class TranscribingCapture:
    def __init__(self, inner, data_dir: str, store_factory,
                 make_transcriber: Callable[[str], LiveTranscriber], log=None):
        self.inner, self.data_dir = inner, data_dir
        self.store_factory, self.make_transcriber = store_factory, make_transcriber
        self.log = log or sys.stderr
        self._live: Dict[str, LiveTranscriber] = {}
        self._finishing: Dict[str, threading.Thread] = {}
        self._restarts: Dict[str, int] = {}             # meeting -> capture restarts so far
        self._carry: Dict[str, tuple] = {}              # meeting -> (segments, positions) so far
        self._lock = threading.Lock()
        inner.on_audio = self._on_audio

    def __getattr__(self, name):
        # Everything this wrapper does not change (state, active, pause, resume, prepare,
        # permissions, helper, ...) is the inner capture's own.
        return getattr(self.inner, name)

    def _audit(self, event: str, status: str, meeting_id: str, detail: Dict, key: str) -> None:
        store = self.store_factory()
        try:
            store.audit(event, status, meeting_id, detail, event_key=key)
        finally:
            store.close()

    # -- capture -------------------------------------------------------------------------

    def start(self, meeting_id: str, sources) -> None:
        self._start(meeting_id, sources)
        self._log_audio_settings(meeting_id)     # only once capture has really started

    def _log_audio_settings(self, meeting_id: str) -> None:
        """One "audio.settings" line per capture session: the noise reduction and enhancement
        in effect, which are applied when the audio is played (STORY-012). A restart with the
        same settings adds nothing. Never stops a recording: a problem is logged instead."""
        settings, reason = None, None
        try:
            settings = audio_enhance.load_settings(self.data_dir)
            if any(settings.values()) and audio_enhance.find_ffmpeg() is None:
                reason = "ffmpeg is not installed, so audio is used as recorded"
        except (ValueError, OSError) as e:
            reason = "the audio settings cannot be read: %s" % e
        detail = {"settings": settings, "applied_on": "playback", "reason": reason}
        try:
            store = self.store_factory()
            try:
                earlier = store.entries(meeting_id, "audio.settings")
                if earlier and earlier[-1]["detail"] == detail:
                    return                      # compared with the last line only: A, B, A is 3
                store.audit("audio.settings", "error" if reason else "ok", meeting_id, detail,
                            event_key="audio.settings:%s:%d" % (meeting_id, len(earlier)))
            finally:
                store.close()
        except sqlite3.Error as e:
            print("[MeetingMind] audio settings of %s not logged: %s" % (meeting_id, e),
                  file=self.log)

    def _start(self, meeting_id: str, sources) -> None:
        with self._lock:
            lt = self._live.get(meeting_id)
            if lt is not None and self.inner.state(meeting_id) not in (RECORDING, PAUSED):
                # Capture died mid-meeting (device unplugged, audio server reset) and the engine
                # is restarting it. Say in the audit trail where the transcript lost audio.
                at = lt.break_here()
                n = self._restarts[meeting_id] = self._restarts.get(meeting_id, 0) + 1
                print("[MeetingMind] capture restarted for %s; transcript gap after %s"
                      % (meeting_id, at), file=self.log)
                self._audit("transcript.gap", "error", meeting_id,
                            {"reason": "audio capture stopped and was restarted; audio "
                                       "between the two was not recorded",
                             "after_ms": at, "restart": n},
                            "transcript.gap:%s:restart:%d" % (meeting_id, n))
            if meeting_id not in self._live:
                pending = self._finishing.pop(meeting_id, None)
                if pending is not None:
                    # Started again after a stop (a pause that would not take): wait for the
                    # earlier part to be saved, so the two never overwrite each other.
                    pending.join(CLOSE_TIMEOUT_S)
                    if pending.is_alive():
                        self._finishing[meeting_id] = pending
                        print("[MeetingMind] earlier transcript of %s still saving; this part "
                              "is not transcribed" % meeting_id, file=self.log)
                        self._audit("transcript.unavailable", "error", meeting_id,
                                    {"reason": "earlier part still saving after %ss"
                                               % CLOSE_TIMEOUT_S},
                                    "transcript.unavailable:%s:busy" % meeting_id)
                        self.inner.start(meeting_id, sources)
                        return
                try:
                    lt = self.make_transcriber(meeting_id)
                    carry = self._carry.get(meeting_id) or self._earlier_on_disk(meeting_id)
                    if carry is not None:
                        lt.continue_from(*carry)
                    self._live[meeting_id] = lt
                except live_transcriber.TranscriptionFailed as e:
                    print("[MeetingMind] no live transcript for %s: %s" % (meeting_id, e),
                          file=self.log)
                    self._audit("transcript.unavailable", "error", meeting_id,
                                {"reason": str(e)},
                                "transcript.unavailable:%s" % meeting_id)
        self.inner.start(meeting_id, sources)

    def _earlier_on_disk(self, meeting_id: str):
        """MeetingMind restarted while this meeting was open: continue the transcript it left
        (saved or live copy, whichever has more), instead of overwriting it. Returns
        (segments, positions in bytes), ([], positions) when the earlier audio has no
        transcript, or None when nothing was recorded before."""
        found = []
        for path in (transcript.transcript_path(self.data_dir, meeting_id),
                     live_transcriber.live_path(self.data_dir, meeting_id)):
            if os.path.exists(path):
                try:
                    found.append(transcript.load(path)[1])
                except (ValueError, KeyError, OSError) as e:
                    # Not silently replaced: say it, and keep the file's content out of reach
                    # of the overwrite by moving it aside.
                    aside = path + ".unreadable"
                    os.replace(path, aside)
                    print("[MeetingMind] earlier transcript %s unreadable (%s); kept as %s"
                          % (path, e, aside), file=self.log)
        if not found:
            return self._untranscribed_earlier(meeting_id)
        earlier = max(found, key=len)
        positions, how = self._recorded_bytes(meeting_id), "from the recorded audio"
        if positions is None:
            how = "estimated from the earlier transcript (recorded audio not readable)"
            positions = {}
            for seg in earlier:
                b = seg.end_ms * audio_store.BYTES_PER_SECOND // 1000 // 2 * 2
                positions[seg.source] = max(positions.get(seg.source, 0), b)
        after = {src: b * 1000 // audio_store.BYTES_PER_SECOND
                 for src, b in sorted(positions.items())}
        missing = _missing(earlier, after)          # STORY-010: filled in after the call
        print("[MeetingMind] continuing the transcript of %s after a restart of MeetingMind "
              "(%d earlier statements; times %s)" % (meeting_id, len(earlier), how),
              file=self.log)
        self._audit("transcript.gap", "error", meeting_id,
                    {"reason": "MeetingMind restarted while the meeting was open; the "
                               "transcript continues after the earlier part",
                     "after_ms": after, "earlier_segments": len(earlier), "times": how,
                     "missing": missing},
                    "transcript.gap:%s:resumed:%s" % (meeting_id, json_key(after)))
        self._note_resumed(meeting_id, after)
        return earlier, positions

    def _note_resumed(self, meeting_id: str, after: Dict[str, int]) -> None:
        self._audit("recovery.resumed", "ok", meeting_id,
                    {"step": "live_transcription", "after_ms": after},
                    "recovery.resumed:%s:live:%s" % (meeting_id, json_key(after)))

    def _untranscribed_earlier(self, meeting_id: str):
        """MeetingMind restarted during a meeting whose earlier audio has no transcript (e.g.
        whisper-cli was not found then). The transcript must still count time from the start
        of the meeting's recorded audio, or every line points at the wrong audio (2026-12-08:
        52.8 min off). Returns ([], positions) or None when nothing was recorded before."""
        positions = self._recorded_bytes(meeting_id)
        if positions is None and self._has_recorded_parts(meeting_id):
            # Earlier audio exists but cannot be measured: the times will start at 0 and may
            # not match the audio. Say so in the audit trail, not only in the log.
            self._audit("transcript.gap", "error", meeting_id,
                        {"reason": "the meeting's earlier audio could not be measured; the "
                                   "transcript's times start at 0 and may not match the audio",
                         "after_ms": None, "earlier_segments": 0, "times": "unknown"},
                        "transcript.gap:%s:unmeasured" % meeting_id)
            return None
        if not positions or not any(positions.values()):
            return None
        after = {src: b * 1000 // audio_store.BYTES_PER_SECOND
                 for src, b in sorted(positions.items())}
        print("[MeetingMind] the earlier audio of %s has no transcript; the transcript starts "
              "after it (times %s ms)" % (meeting_id, after), file=self.log)
        self._audit("transcript.gap", "error", meeting_id,
                    {"reason": "the meeting's earlier audio was recorded but not transcribed; "
                               "the live transcript starts after it",
                     "after_ms": after, "earlier_segments": 0, "missing": _missing([], after),
                     "times": "from the recorded audio"},
                    "transcript.gap:%s:resumed:%s" % (meeting_id, json_key(after)))
        self._note_resumed(meeting_id, after)
        return [], positions

    def _has_recorded_parts(self, meeting_id: str) -> bool:
        audio_dir = getattr(self.inner, "audio_dir", None)
        folder = os.path.join(audio_dir, meeting_id) if isinstance(audio_dir, str) else None
        return bool(folder and os.path.isdir(folder)
                    and any(n.endswith(".mma") for n in os.listdir(folder)))

    def _recorded_bytes(self, meeting_id: str) -> Optional[Dict[str, int]]:
        """Audio already recorded for this meeting, per source, from capture's encrypted files.
        None when the capture keeps no files here or they cannot be read."""
        audio_dir = getattr(self.inner, "audio_dir", None)
        keystore = getattr(self.inner, "keystore", None)
        if not isinstance(audio_dir, str) or keystore is None:
            return None
        folder = os.path.join(audio_dir, meeting_id)
        if not os.path.isdir(folder):
            return None
        try:
            key = keystore.get_or_create()
            out: Dict[str, int] = {}
            for name in sorted(os.listdir(folder)):
                source = name.rsplit("-", 1)[0]
                if name.endswith(".mma") and source in transcript.SPEAKERS:
                    _, pcm, _ = audio_store.read_audio(os.path.join(folder, name), key)
                    out[source] = out.get(source, 0) + len(pcm)
            return out
        except Exception as e:
            print("[MeetingMind] could not measure the recorded audio of %s: %s: %s"
                  % (meeting_id, type(e).__name__, e), file=self.log)
            return None

    def _on_audio(self, meeting_id: str, source: str, pcm: bytes) -> None:
        lt = self._live.get(meeting_id)
        if lt is not None:
            lt.feed(source, pcm)

    def stop(self, meeting_id: str) -> None:
        try:
            self.inner.stop(meeting_id)
        finally:
            with self._lock:
                lt = self._live.pop(meeting_id, None)
                if lt is not None:
                    t = threading.Thread(target=self._finish, args=(meeting_id, lt),
                                         daemon=True, name="mm-finish-%s" % meeting_id)
                    self._finishing[meeting_id] = t
                    t.start()

    def _finish(self, meeting_id: str, lt: LiveTranscriber) -> None:
        try:
            entry, _ = lt.finish()
            self._carry[meeting_id] = (lt.segments(), lt.positions())
            print("[MeetingMind] transcript saved for %s: %d segments"
                  % (meeting_id, entry["detail"]["segments"]), file=self.log)
        except Exception as e:
            print("[MeetingMind] transcript for %s NOT saved: %s: %s"
                  % (meeting_id, type(e).__name__, e), file=self.log)
            try:
                self._audit("transcript.save_failed", "error", meeting_id,
                            {"error": "%s: %s" % (type(e).__name__, e)},
                            "transcript.save_failed:%s" % meeting_id)
            except Exception as audit_error:
                print("[MeetingMind] could not record that either: %s" % audit_error,
                      file=self.log)

    def busy(self, meeting_id: str) -> bool:
        """The live pass still has this meeting: open, or its final save still running. The
        post-meeting job (STORY-008) waits for it rather than transcribe the meeting twice."""
        with self._lock:
            if meeting_id in self._live:
                return True
            t = self._finishing.get(meeting_id)
            return t is not None and t.is_alive()

    def discard(self, meeting_id: str) -> None:
        self.inner.discard(meeting_id)
        with self._lock:
            lt = self._live.pop(meeting_id, None)
        if lt is not None:
            self._finish(meeting_id, lt)          # stop its worker cleanly before deleting
        pending = self._finishing.pop(meeting_id, None)
        if pending is not None:
            pending.join(CLOSE_TIMEOUT_S)
        self._carry.pop(meeting_id, None)
        removed = []
        for path in (live_transcriber.live_path(self.data_dir, meeting_id),
                     transcript.transcript_path(self.data_dir, meeting_id)):
            try:
                os.remove(path)
                removed.append(os.path.basename(path))
            except FileNotFoundError:
                pass                              # nothing was heard, so nothing was written
        self._audit("transcript.discarded", "ok", meeting_id,
                    {"reason": "not a meeting", "removed": removed},
                    "transcript.discarded:%s" % meeting_id)

    def close(self, timeout_s: float = CLOSE_TIMEOUT_S) -> None:
        """Finish every transcript still open and wait for the saves (the app is quitting)."""
        with self._lock:
            open_ids = list(self._live)
        for meeting_id in open_ids:
            self.stop(meeting_id)
        for meeting_id, t in list(self._finishing.items()):
            t.join(timeout_s)
            if t.is_alive():
                print("[MeetingMind] transcript for %s still saving after %ss; quitting anyway"
                      % (meeting_id, timeout_s), file=self.log)
