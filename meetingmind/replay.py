"""Play back the audio of one transcript line (STORY-007, REQ-021).

A transcript line says which stream it came from (source) and where in that stream it lies
(start_ms/end_ms, measured from the start of that meeting's audio for that source). Capture
keeps each source as one or more encrypted parts (microphone-001.mma, microphone-002.mma, ...
one per capture run); the transcript's times run on across the parts in that order, the same
way live_session measures them. clip() decrypts the parts in memory, cuts out the line with a
little audio either side, and returns a WAV in memory. Decrypted audio is never written to disk
(decision Q45, docs/decisions/STORY-007-correction.md).

Every way the audio cannot be played raises ReplayError with a reason a person can act on.
"""
import io
import os
import re
import wave
from typing import Callable, Dict, Iterator, List, Optional, Tuple

from . import audio_store, transcript

PAD_MS = 250                       # a little before and after, so the first word is not cut
MAX_CLIP_MS = 5 * 60 * 1000        # one line, not a whole meeting
PART_NAME = re.compile(r"^([a-z_]+)-(\d+)\.mma$")
SOURCE_NAMES = {"microphone": "microphone", "system_audio": "call (system)"}


class ReplayError(Exception):
    """reason: no_audio | unreadable | not_recorded | bad_request."""

    def __init__(self, reason: str, message: str):
        super().__init__(message)
        self.reason = reason


def _parts(audio_dir: str, meeting_id: str, source: str) -> List[str]:
    """That source's encrypted parts, in recording order."""
    folder = os.path.dirname(audio_store.segment_path(audio_dir, meeting_id, source, 1))
    if not os.path.isdir(folder):
        return []
    found = []
    for name in os.listdir(folder):
        m = PART_NAME.match(name)
        if m and m.group(1) == source:
            found.append((int(m.group(2)), os.path.join(folder, name)))
    return [path for _, path in sorted(found)]


def _byte(ms: int) -> int:
    """Milliseconds -> byte offset in 16 kHz mono 16-bit audio, on a whole sample."""
    return ms * audio_store.BYTES_PER_SECOND // 1000 // 2 * 2


def recording(audio_dir: str, keystore, meeting_id: str, source: str) -> Iterator[bytes]:
    """Every kept part of one source, decrypted one at a time, in memory only."""
    key = keystore.get_or_create()
    for path in _parts(audio_dir, meeting_id, source):
        yield audio_store.read_audio(path, key)[1]


def clip(audio_dir: str, keystore, meeting_id: str, source: str, start_ms: int, end_ms: int,
         pad_ms: int = PAD_MS,
         transform: Optional[Callable[[bytes], bytes]] = None) -> Tuple[bytes, Dict]:
    """The WAV for one line, and {"start_ms", "end_ms", "cut_short"} of what it holds.
    cut_short is True when the recording ends before the line's end time."""
    if source not in transcript.SPEAKERS:
        raise ReplayError("bad_request", "unknown audio source %r" % (source,))
    if not isinstance(start_ms, int) or not isinstance(end_ms, int) or not 0 <= start_ms <= end_ms:
        raise ReplayError("bad_request", "bad line times %r-%r" % (start_ms, end_ms))
    if end_ms - start_ms > MAX_CLIP_MS:
        raise ReplayError("bad_request", "a line longer than %d minutes cannot be replayed"
                          % (MAX_CLIP_MS // 60000))
    try:
        parts = _parts(audio_dir, meeting_id, source)
    except ValueError as e:                       # unsafe meeting id or source in a path
        raise ReplayError("bad_request", str(e))
    if not parts:
        raise ReplayError("no_audio", "no %s audio is kept for this meeting"
                          % SOURCE_NAMES[source])

    want_from = _byte(max(0, start_ms - pad_ms))
    want_to = _byte(end_ms + pad_ms)
    pcm = bytearray()
    offset = 0                                   # where the current part starts in the stream
    try:
        key = keystore.get_or_create()
        for path in parts:
            if offset >= want_to:
                break
            _, part, _ = audio_store.read_audio(path, key)
            lo, hi = max(want_from, offset), min(want_to, offset + len(part))
            if lo < hi:
                pcm.extend(part[lo - offset:hi - offset])
            offset += len(part)
    except (audio_store.AudioIntegrityError, audio_store.KeyStoreError, OSError) as e:
        raise ReplayError("unreadable", "the audio cannot be read: %s" % e)

    if _byte(start_ms) >= offset:
        raise ReplayError("not_recorded", "no audio was recorded at %s (the recording ends at %s)"
                          % (transcript.fmt_ms(start_ms), transcript.fmt_ms(
                              offset * 1000 // audio_store.BYTES_PER_SECOND)))
    got_from = want_from * 1000 // audio_store.BYTES_PER_SECOND
    got_to = (want_from + len(pcm)) * 1000 // audio_store.BYTES_PER_SECOND
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(audio_store.SAMPLE_RATE)
        w.writeframes(transform(bytes(pcm)) if transform else bytes(pcm))
    return buf.getvalue(), {"start_ms": got_from, "end_ms": got_to,
                            "cut_short": _byte(end_ms) > offset}
