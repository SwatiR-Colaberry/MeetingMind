"""Transcribe one window of one audio source with on-device whisper (STORY-006, REQ-003).

The live loop (later step) cuts each source's audio into short windows and calls
transcribe_window() on each. This module only knows how to turn one window into checked
Segments:

    pcm (16 kHz mono s16le) --> temp WAV --> whisper-cli -oj --> offsets + text --> Segments

Timestamps: whisper's offsets are relative to the window, so each segment's time in the meeting
is window_start_ms + offset. A segment whisper places past the end of the window by more than
END_SLACK_MS is a timestamp that does not match its audio and is refused (TranscriptError);
a small overshoot (whisper pads the last token) is clamped to the window end.

Failures: each whisper run has an explicit timeout; a failed run is retried at most RETRIES
times, then the next model from transcription_settings.candidates() is tried. When every model
fails, TranscriptionFailed is raised: never an empty result that looks like silence.

A window that is quiet (RMS below SILENCE_RMS) is a pause, not an error: it returns [] without
running whisper, which also avoids whisper inventing words for silence.
"""
import audioop
import json
import os
import queue
import subprocess
import sys
import tempfile
import threading
from typing import Callable, Dict, List, Optional, Sequence, Tuple

from . import audio_store, indicator, transcript, transcription_settings
from .transcript import Segment, TranscriptError, make_segment

TIMEOUT_S = 30.0
RETRIES = 2
END_SLACK_MS = 500
SILENCE_RMS = 200                  # of 32767; quieter than this is treated as a pause
NON_SPEECH = ("[BLANK_AUDIO]", "[ Silence ]", "[silence]", "(silence)", "[MUSIC]", "(music)")


class TranscriptionFailed(RuntimeError):
    """Every try with every model failed for this window."""


# A runner takes (argv, timeout_s) and returns the parsed whisper JSON, or raises.
Runner = Callable[[Sequence[str], float], Dict]


def run_whisper_cli(argv: Sequence[str], timeout_s: float) -> Dict:
    """Run whisper-cli; argv ends with -of <base>. Returns the JSON it wrote to <base>.json."""
    base = argv[list(argv).index("-of") + 1]
    proc = subprocess.run(list(argv), stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                          timeout=timeout_s)
    if proc.returncode != 0:
        tail = proc.stderr.decode("utf-8", "replace").strip().splitlines()[-1:] or [""]
        raise RuntimeError("whisper-cli exited %d: %s" % (proc.returncode, tail[0]))
    with open(base + ".json", "r", encoding="utf-8") as f:
        return json.load(f)


def is_silent(pcm: bytes) -> bool:
    """Quiet in every second of it. Not the window's average: a few seconds of soft speech in a
    long quiet window (STORY-008 uses 30 s) would average below SILENCE_RMS and be skipped."""
    if len(pcm) < 2:
        return True
    step = audio_store.BYTES_PER_SECOND
    return all(audioop.rms(pcm[i:i + step], 2) < SILENCE_RMS for i in range(0, len(pcm), step)
               if len(pcm[i:i + step]) >= 2)


def window_ms(pcm: bytes) -> int:
    return len(pcm) * 1000 // audio_store.BYTES_PER_SECOND


def parse(result: Dict, source: str, window_start_ms: int, length_ms: int) -> List[Segment]:
    window = (window_start_ms, window_start_ms + length_ms)
    out = []
    for item in result.get("transcription", []):
        text = (item.get("text") or "").strip()
        if not text or text in NON_SPEECH:
            continue
        off = item["offsets"]
        start, end = int(off["from"]), int(off["to"])
        if length_ms < end <= length_ms + END_SLACK_MS:
            end = length_ms                                 # whisper padding, not a real drift
        start = min(start, end)
        out.append(make_segment(source, window_start_ms + start, window_start_ms + end, text,
                                window=window))
    return out


def transcribe_window(pcm: bytes, source: str, window_start_ms: int, engine: str,
                      models: Sequence[str], runner: Runner = run_whisper_cli,
                      timeout_s: float = TIMEOUT_S, retries: int = RETRIES,
                      log: Optional[Callable[[str], None]] = None) -> List[Segment]:
    """Segments heard in this window, in meeting time. `models` are model file paths, best
    first (from transcription_settings.candidates()). Raises TranscriptionFailed."""
    if is_silent(pcm):
        return []
    if not models:
        raise TranscriptionFailed("no whisper model is downloaded")
    length = window_ms(pcm)
    errors = []
    with tempfile.TemporaryDirectory(prefix="mm-tx-") as tmp:
        wav = os.path.join(tmp, "window.wav")
        audio_store.write_wav(pcm, wav)
        base = os.path.join(tmp, "out")
        for model in models:
            for attempt in range(1 + retries):
                argv = [engine, "-m", model, "-f", wav, "-oj", "-of", base, "-np", "-nt"]
                try:
                    result = runner(argv, timeout_s)
                except (subprocess.TimeoutExpired, RuntimeError, OSError, ValueError) as e:
                    msg = "%s try %d: %s" % (os.path.basename(model), attempt + 1, e)
                    errors.append(msg)
                    if log:
                        log("transcription retry: " + msg)
                    continue
                return parse(result, source, window_start_ms, length)
    raise TranscriptionFailed("whisper failed on %s window at %d ms: %s"
                              % (source, window_start_ms, "; ".join(errors)))


# ---- the live loop ---------------------------------------------------------------------------

WINDOW_S = 3.0                         # worst-case delay ~ window + ~1 s whisper + queue wait
LIVE_PREFERENCE = ("small", "base")     # fast enough to keep up (decision Q42)
CUT_SEARCH_S = 1.0                     # look for the quietest moment in the window's last second
CUT_STEP_BYTES = audio_store.BYTES_PER_SECOND // 10        # 100 ms
FINISH_TIMEOUT_S = 600.0


def choose_cut(buf: bytes, window_bytes: int) -> int:
    """Where to end this window: the middle of the quietest 100 ms in the last second before
    window_bytes, so a word is not cut in half. Always a whole sample (even byte count)."""
    best, best_rms = window_bytes, None
    start = max(0, window_bytes - int(CUT_SEARCH_S * audio_store.BYTES_PER_SECOND))
    for pos in range(start, window_bytes - CUT_STEP_BYTES + 1, CUT_STEP_BYTES):
        rms = audioop.rms(buf[pos:pos + CUT_STEP_BYTES], 2)
        if best_rms is None or rms < best_rms:
            best, best_rms = pos + CUT_STEP_BYTES // 2, rms
    return best - best % 2


def live_models(data_dir: str) -> List[str]:
    """Model files for the live pass, best first: the fast models (Q42) ahead of whatever
    transcription_settings would pick, so large-v3-turbo is only a last resort live."""
    found = [m for m, _ in transcription_settings.candidates(data_dir)]
    fast = [m for name in LIVE_PREFERENCE for m in found if m["name"] == name]
    rest = [m for m in found if m not in fast]
    return [transcription_settings.model_path(data_dir, m) for m in fast + rest]


def live_path(data_dir: str, meeting_id: str) -> str:
    """The working copy rewritten after every window; removed once the final save is audited."""
    return os.path.join(data_dir, "transcripts", "%s.live.json" % meeting_id)


class LiveTranscriber:
    """Feed it audio as capture delivers it; it transcribes in the background.

    feed() is cheap and safe from the capture thread. One worker thread does all whisper runs
    and all database writes (sqlite connections belong to one thread, so the store is created
    inside the worker by store_factory). Timestamps are positions in each source's audio
    stream, so they line up with the recorded audio files.

    transcribe(pcm, source, start_ms) -> [Segment] is usually transcribe_window with the engine
    and models bound. A window it cannot transcribe becomes a "transcript.gap" audit line with
    its time range; the meeting's transcript carries on past it.
    """

    def __init__(self, meeting_id: str, data_dir: str, transcribe, store_factory,
                 on_segment=None, on_gap=None, window_s: float = WINDOW_S, log=None,
                 show_indicator: bool = True):
        self.meeting_id, self.data_dir = meeting_id, data_dir
        self.transcribe, self.store_factory = transcribe, store_factory
        self.on_segment, self.on_gap = on_segment, on_gap
        self.window_bytes = int(window_s * audio_store.BYTES_PER_SECOND) // 2 * 2
        self.log = log or sys.stderr
        self.show_indicator = show_indicator
        self._buf: Dict[str, bytes] = {}
        self._pos: Dict[str, int] = {}            # bytes already queued, per source
        self._lock = threading.Lock()
        self._queue: "queue.Queue" = queue.Queue()
        self._segments: List[Segment] = []
        self._gaps: List[Dict] = []
        self._result = None
        self._error: Optional[BaseException] = None
        self._finished = False
        self._thread = threading.Thread(target=self._run, daemon=True,
                                        name="mm-transcribe-%s" % meeting_id)
        self._thread.start()

    # -- capture side --------------------------------------------------------------------

    def feed(self, source: str, pcm: bytes) -> None:
        if source not in transcript.SPEAKERS:
            raise TranscriptError("unknown audio source %r" % source)
        with self._lock:
            if self._finished:
                raise RuntimeError("transcriber for %s is finished" % self.meeting_id)
            buf = self._buf.get(source, b"") + pcm
            while len(buf) >= self.window_bytes:
                cut = choose_cut(buf, self.window_bytes)
                self._enqueue(source, buf[:cut])
                buf = buf[cut:]
            self._buf[source] = buf

    def _enqueue(self, source: str, pcm: bytes) -> None:
        start = self._pos.get(source, 0)
        self._pos[source] = start + len(pcm)
        self._queue.put((source, start * 1000 // audio_store.BYTES_PER_SECOND, pcm))

    def continue_from(self, earlier: Sequence[Segment], positions: Dict[str, int]) -> None:
        """Carry on a meeting whose capture was stopped and started again: keep the earlier
        part's segments and go on counting time from where each source left off (bytes), so
        the next save holds the whole meeting. Only before any audio is fed."""
        with self._lock:
            if self._pos or self._buf or self._segments:
                raise RuntimeError("continue_from() must come before any audio")
            self._segments = list(earlier)
            self._pos = dict(positions)
        if self._segments:
            # STORY-010: a working copy from the start, so a crash before the first new window
            # still tells the post-call job that this later part needs its audio read.
            try:
                self._write_live(list(self._segments))
            except Exception as e:          # said, and capture still starts
                print("[MeetingMind] could not save the working copy of %s: %s: %s"
                      % (self.meeting_id, type(e).__name__, e), file=self.log)

    def positions(self) -> Dict[str, int]:
        """Bytes of audio taken in per source (after finish(): everything heard)."""
        with self._lock:
            return dict(self._pos)

    def break_here(self) -> Dict[str, int]:
        """Capture broke and is restarting: transcribe what each source has buffered on its
        own, so words from before and after the break are never glued into one window.
        Returns each source's position (ms of audio heard) at the break."""
        with self._lock:
            for source in sorted(self._buf):
                if self._buf[source]:
                    self._enqueue(source, self._buf[source])
            self._buf.clear()
            return {src: pos * 1000 // audio_store.BYTES_PER_SECOND
                    for src, pos in sorted(self._pos.items())}

    def finish(self, timeout_s: float = FINISH_TIMEOUT_S):
        """Transcribe what is left, save the transcript with its audit line, stop the worker.
        Returns (audit entry, created). Calling it again returns the same result."""
        with self._lock:
            if not self._finished:
                self._finished = True
                for source in sorted(self._buf):
                    if self._buf[source]:
                        self._enqueue(source, self._buf[source])
                self._buf.clear()
                self._queue.put(None)
        self._thread.join(timeout_s)
        if self._thread.is_alive():
            raise TimeoutError("transcription of %s did not finish within %ss"
                               % (self.meeting_id, timeout_s))
        if self._error is not None:
            raise self._error
        return self._result

    def segments(self) -> List[Segment]:
        with self._lock:
            return list(self._segments)

    def gaps(self) -> List[Dict]:
        with self._lock:
            return list(self._gaps)

    # -- worker side ---------------------------------------------------------------------

    def _run(self) -> None:
        try:
            if self.show_indicator:
                with indicator.transcribing(self.data_dir, log=self.log):
                    self._work()
            else:
                self._work()
        except BaseException as e:            # kept and re-raised by finish(), never dropped
            self._error = e
            print("[MeetingMind] transcription of %s stopped: %s: %s"
                  % (self.meeting_id, type(e).__name__, e), file=self.log)

    def _work(self) -> None:
        store = self.store_factory()
        try:
            while True:
                item = self._queue.get()
                if item is None:
                    break
                self._one_window(store, *item)
            path = transcript.transcript_path(self.data_dir, self.meeting_id)
            self._result = transcript.save(path, self.meeting_id, self.segments(), store)
            try:
                os.remove(live_path(self.data_dir, self.meeting_id))
            except FileNotFoundError:
                pass                          # nothing was heard, so no working copy exists
        finally:
            store.close()

    def _one_window(self, store, source: str, start_ms: int, pcm: bytes) -> None:
        end_ms = start_ms + window_ms(pcm)
        try:
            new = self.transcribe(pcm, source, start_ms)
        except (TranscriptionFailed, TranscriptError) as e:
            gap = {"source": source, "start_ms": start_ms, "end_ms": end_ms, "error": str(e)}
            store.audit("transcript.gap", "error", self.meeting_id, gap,
                        event_key="transcript.gap:%s:%s:%d" % (self.meeting_id, source, start_ms))
            with self._lock:
                self._gaps.append(gap)
            print("[MeetingMind] transcript gap %s %s-%s: %s"
                  % (source, transcript.fmt_ms(start_ms), transcript.fmt_ms(end_ms), e),
                  file=self.log)
            if self.on_gap:
                self.on_gap(gap)
            return
        if not new:
            return
        with self._lock:
            self._segments.extend(new)
            snapshot = list(self._segments)
        self._write_live(snapshot)
        if self.on_segment:
            for seg in new:
                self.on_segment(seg)

    def _write_live(self, segments: List[Segment]) -> None:
        path = live_path(self.data_dir, self.meeting_id)
        os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
        tmp = path + ".tmp"
        body = json.dumps(transcript.to_dict(self.meeting_id, segments), indent=1,
                          sort_keys=True).encode("utf-8")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)   # words: owner only
        with os.fdopen(fd, "wb") as f:
            f.write(transcript.seal_for(path, body))      # encrypted, like the final transcript
        os.replace(tmp, path)
