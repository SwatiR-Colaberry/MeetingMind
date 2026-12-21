"""The transcript: who said what, and when (STORY-006; REQ-004, REQ-039, REQ-040, REQ-041).

A transcript is a list of Segments. Each one says who spoke (speaker), which audio stream it
came from (source), when (start_ms/end_ms, measured from the start of that meeting's audio, not
the wall clock) and what was said (text).

Speakers come from the audio source (decision Q41, docs/decisions/STORY-006-transcription.md):
the microphone is "You", the call's system audio is "Remote" (or "Voice 1", "Voice 2" ... once
voices.label_voices has told the people on it apart, STORY-L02; the source stays system_audio,
so echo and every other rule that asks where a line came from read `source`). Each source is transcribed on its
own, so two people talking at once give two segments with overlapping times; merge() keeps both
and puts them in one deterministic chronological order.

save() writes the file aside, writes a "transcript.saved" audit line (segment count, speakers,
sha256 of the file), then moves the file into place. Saving the same content again finds the
same audit key and adds nothing.

Encryption (STORY-009, REQ-016): save() writes AES-256-GCM (transcript_crypto), never plain JSON.
The key store is set once when the app starts (set_key_store); without one, save() refuses and
writes nothing. load() and read_bytes() decrypt, and still read a transcript saved plain before
encryption existed. "sha256 of the transcript" always means the sha256 of the text, not of the
encrypted file, so it does not change when the same text is encrypted again.

correct() (STORY-007, REQ-021) lets a person fix what speech-to-text got wrong. A corrected
segment keeps what was heard as `original_text`, so a human edit and the machine's output stay
distinguishable; every changed line gets a "transcript.corrected" audit entry before the file
changes (decision Q45, docs/decisions/STORY-007-correction.md).
"""
import bisect
import difflib
import hashlib
import json
import os
import re
import statistics
import unicodedata
from dataclasses import asdict, dataclass, replace
from typing import Dict, Iterable, List, Optional, Sequence, Tuple

from . import transcript_crypto

SPEAKERS = {"microphone": "You", "system_audio": "Remote"}    # capture's source names
FORMAT_VERSION = 1
VOICE = re.compile(r"^Voice [1-9][0-9]{0,2}\Z")      # STORY-L02: Voice 1 ... Voice 999


def speaker_ok(source, speaker) -> bool:
    """May this speaker be on a line from this source? The microphone is always "You". The call
    audio is "Remote", or "Voice N" once the voices on it have been told apart (STORY-L02)."""
    if source not in SPEAKERS or not isinstance(speaker, str):
        return False
    if speaker == SPEAKERS[source]:
        return True
    return source == "system_audio" and (VOICE.match(speaker) is not None
                                         or name_problem(speaker) is None)


MAX_NAME = 40


def name_problem(name) -> Optional[str]:
    """Why this cannot be the name of a person on the call audio, or None if it can. A name is
    kept in this meeting's transcript only (STORY-L02)."""
    if not isinstance(name, str) or not name or name != name.strip():
        return "a name cannot be empty or start or end with a space"
    if len(name) > MAX_NAME:
        return "a name can be at most %d characters" % MAX_NAME
    if any(unicodedata.category(c).startswith("C") for c in name):
        return "a name cannot hold control characters"
    if re.match(r"^voice\s*[0-9]+\Z", name, re.IGNORECASE):
        return "a name cannot look like a voice number (Voice 1, Voice 2 ...)"
    if name.casefold() in {x.casefold() for x in SPEAKERS.values()}:
        return "%r is already used by MeetingMind: pick another name" % name
    return None


class TranscriptError(ValueError):
    """A segment or transcript that would mislead: bad times, unknown source, empty text."""


class StaleTranscriptError(TranscriptError):
    """The corrections were made on an older copy of the transcript than the one on disk."""


class CorrectionNotSaved(Exception):
    """The corrected transcript could not be written; the file on disk is unchanged."""


@dataclass(frozen=True)
class Segment:
    start_ms: int
    end_ms: int
    source: str
    speaker: str
    text: str
    original_text: Optional[str] = None     # what speech-to-text heard, kept once corrected
    heard_on_call: bool = False             # a You line that is the call audio (echo_audio.py)


def make_segment(source: str, start_ms: int, end_ms: int, text: str,
                 window: Optional[Tuple[int, int]] = None) -> Segment:
    """Build a checked Segment. `window` is (start_ms, end_ms) of the audio chunk the text was
    heard in; a segment outside it is a timestamp that does not match its audio, and is refused
    rather than silently placed at the wrong moment."""
    if source not in SPEAKERS:
        raise TranscriptError("unknown audio source %r" % source)
    if not isinstance(start_ms, int) or not isinstance(end_ms, int):
        raise TranscriptError("times must be whole milliseconds")
    if start_ms < 0:
        raise TranscriptError("segment starts before the audio (%d ms)" % start_ms)
    if end_ms < start_ms:
        raise TranscriptError("segment ends (%d ms) before it starts (%d ms)" % (end_ms, start_ms))
    if window is not None:
        w_start, w_end = window
        if start_ms < w_start or end_ms > w_end:
            raise TranscriptError("segment %d-%d ms lies outside its audio window %d-%d ms"
                                  % (start_ms, end_ms, w_start, w_end))
    text = (text or "").strip()
    if not text:
        raise TranscriptError("segment has no text")
    return Segment(start_ms, end_ms, source, SPEAKERS[source], text)


def merge(segments: Iterable[Segment]) -> List[Segment]:
    """All sources in one chronological list: by start, then source, then end. The tie-breaks
    make the order the same every time, so the same audio always gives the same file."""
    return sorted(segments, key=lambda s: (s.start_ms, s.source, s.end_ms, s.text))


def overlaps(segments: Sequence[Segment]) -> List[Tuple[Segment, Segment]]:
    """Pairs of segments from different speakers whose times overlap (people talking at once)."""
    ordered = merge(segments)
    found = []
    for i, a in enumerate(ordered):
        for b in ordered[i + 1:]:
            if b.start_ms >= a.end_ms:
                break
            if b.speaker != a.speaker:
                found.append((a, b))
    return found


# Echo (decision Q48, docs/decisions/2026-12-09-real-meeting-findings.md): without headphones the
# microphone hears the other side through the speakers, so a "You" line repeats what "Remote"
# said. The microphone's copy can trail by a lag that differs per meeting (0 to ~11 s was seen),
# so the lag is estimated from confident pairs before lines are compared.
ECHO_SEARCH_MS = 15000      # how far apart an echo and its original may start, at most
ECHO_SLACK_MS = 2500        # how far from the meeting's lag one echo may drift
ECHO_ANCHOR_WORDS = 4       # a confident pair needs a line at least this long ...
ECHO_ANCHOR_RATIO = 0.85    # ... that nearly equals one Remote line
ECHO_COVERAGE = 0.8         # share of a You line's words heard on Remote to call it echo
ECHO_YOU_MS = 3000          # a Remote line repeating You: how far from the You line it may start
ECHO_YOU_RATIO = 0.75       # how alike (0-1) a Remote line and a nearby You line must be
ECHO_SHORT_WORDS = 3        # shorter lines must equal a Remote line exactly
_WORD = re.compile(r"[a-z0-9']+")


def _words(text: str) -> List[str]:
    return _WORD.findall(text.lower())


def _matched(a: Sequence[str], b: Sequence[str]) -> int:
    m = difflib.SequenceMatcher(None, a, b, autojunk=False)
    return sum(block.size for block in m.get_matching_blocks())


def echo_lag(segments: Sequence[Segment]) -> Optional[int]:
    """How long after a Remote line its echo on the microphone starts, in ms, for this meeting
    (the median over confident pairs), or None when no pair is confident."""
    remote = [s for s in merge(segments) if s.source == "system_audio"]   # Remote or Voice N
    starts = [r.start_ms for r in remote]
    lags = []
    for y in segments:
        if y.source != "microphone":
            continue
        words = _words(y.text)
        if len(words) < ECHO_ANCHOR_WORDS:
            continue
        lo = bisect.bisect_left(starts, y.start_ms - ECHO_SEARCH_MS)
        hi = bisect.bisect_right(starts, y.start_ms + ECHO_SEARCH_MS)
        best = None
        for r in remote[lo:hi]:
            other = _words(r.text)
            ratio = 2.0 * _matched(words, other) / (len(words) + len(other))
            lag = y.start_ms - r.start_ms
            if ratio >= ECHO_ANCHOR_RATIO and (best is None or abs(lag) < abs(best)):
                best = lag
        if best is not None:
            lags.append(best)
    return statistics.median_low(lags) if lags else None


def likely_echo(segments: Sequence[Segment]) -> List[bool]:
    """For each segment, in the order given: is it a "You" line that most likely repeats what
    "Remote" said (echo)? Nothing is removed; this only lets a page show such lines dimmed.
    With no confident pair in the meeting no You line is marked, so short coincidences
    ("yes", "okay") are never called echo on their own. Also marked (STORY-L02): a call-audio line
    that is a near copy of a nearby You line, when the call audio carries your own voice.
    A You line already found to be the call audio by its sound (echo_audio.py) is marked too."""
    you = [words or s.heard_on_call for words, s in zip(_you_echo(segments), segments)]
    return _remote_copies_of_you(segments, you)


def _you_echo(segments: Sequence[Segment]) -> List[bool]:
    """The microphone picked up the speakers: You lines that repeat Remote, after the meeting's lag."""
    lag = echo_lag(segments)
    if lag is None:
        return [False] * len(segments)
    remote = [s for s in merge(segments) if s.source == "system_audio"]   # Remote or Voice N
    starts = [r.start_ms for r in remote]
    longest = max((r.end_ms - r.start_ms for r in remote), default=0)
    out = []
    for y in segments:
        words = _words(y.text)
        if y.source != "microphone" or not words:
            out.append(False)
            continue
        lo_ms = y.start_ms - lag - ECHO_SLACK_MS
        hi_ms = y.end_ms - lag + ECHO_SLACK_MS
        near = [r for r in remote[bisect.bisect_left(starts, lo_ms - longest):
                                  bisect.bisect_right(starts, hi_ms)]
                if r.start_ms < hi_ms and r.end_ms > lo_ms]
        if len(words) < ECHO_SHORT_WORDS:
            out.append(any(_words(r.text) == words for r in near))
        else:
            heard = [w for r in near for w in _words(r.text)]
            out.append(_matched(words, heard) >= ECHO_COVERAGE * len(words))
    return out


def _remote_copies_of_you(segments: Sequence[Segment], you_echo: List[bool]) -> List[bool]:
    """The other way round (STORY-L02): the call audio carries your own voice, so a call-audio
    line (Remote or Voice N) of 4 or more words that is a near copy of one nearby "You" line is
    marked too. Compared as the whole line against the single closest You line, so a reply that
    only shares a few words is not a copy. "You" wins: a You line is never marked here, and one
    already marked as echo of Remote does not count as the original, so a pair is never hidden on
    both sides. Nothing is removed; the page only dims it."""
    out = list(you_echo)
    you = sorted((y.start_ms, y.end_ms, " ".join(_words(y.text))) for i, y in enumerate(segments)
                 if y.source == "microphone" and not out[i])
    starts = [y[0] for y in you]
    longest = max((y[1] - y[0] for y in you), default=0)
    for i, r in enumerate(segments):
        words = _words(r.text)
        if r.source != "system_audio" or len(words) < ECHO_ANCHOR_WORDS:
            continue                     # a short line on both sides ("Yes.") is a coincidence
        mine = " ".join(words)
        best = 0.0
        for y in you[bisect.bisect_left(starts, r.start_ms - ECHO_YOU_MS - longest):
                     bisect.bisect_right(starts, r.end_ms + ECHO_YOU_MS)]:
            if y[0] < r.end_ms + ECHO_YOU_MS and y[1] > r.start_ms - ECHO_YOU_MS:
                best = max(best, difflib.SequenceMatcher(None, mine, y[2]).ratio())
        out[i] = best >= ECHO_YOU_RATIO
    return out


def fmt_ms(ms: int) -> str:
    """12345678 -> '03:25:45.678'."""
    s, ms = divmod(ms, 1000)
    m, s = divmod(s, 60)
    h, m = divmod(m, 60)
    return "%02d:%02d:%02d.%03d" % (h, m, s, ms)


def to_dict(meeting_id: str, segments: Sequence[Segment]) -> Dict:
    ordered = merge(segments)
    return {"version": FORMAT_VERSION, "meeting_id": meeting_id,
            "speakers": sorted({s.speaker for s in ordered}),
            "segments": [_seg_dict(s) for s in ordered]}


def _seg_dict(seg: Segment) -> Dict:
    d = asdict(seg)
    if d["original_text"] is None:      # uncorrected transcripts keep their exact old bytes
        del d["original_text"]
    if not d["heard_on_call"]:
        del d["heard_on_call"]
    return d


def from_dict(data: Dict) -> List[Segment]:
    if data.get("version") != FORMAT_VERSION:
        raise TranscriptError("unknown transcript version %r" % data.get("version"))
    out = []
    for d in data.get("segments", []):
        seg = make_segment(d["source"], d["start_ms"], d["end_ms"], d["text"])
        if not speaker_ok(d["source"], d.get("speaker")):
            raise TranscriptError("segment speaker %r does not match its source %r"
                                  % (d.get("speaker"), d["source"]))
        seg = replace(seg, speaker=d["speaker"])
        original = d.get("original_text")
        if original is not None:
            if not isinstance(original, str) or not original.strip():
                raise TranscriptError("segment has an empty original_text")
            seg = replace(seg, original_text=original)
        heard = d.get("heard_on_call", False)
        if not isinstance(heard, bool) or (heard and seg.source != "microphone"):
            raise TranscriptError("only a You line can be marked as heard on the call")
        if heard:
            seg = replace(seg, heard_on_call=True)
        out.append(seg)
    if out != merge(out):
        raise TranscriptError("transcript segments are not in chronological order")
    return out


def render_line(seg: Segment) -> str:
    return "[%s] %s: %s" % (fmt_ms(seg.start_ms), seg.speaker, seg.text)


_KEY_STORE = None


def set_key_store(key_store) -> None:
    """Called once at start-up with the secure-store key (tests pass an in-memory one)."""
    global _KEY_STORE
    _KEY_STORE = key_store


def use_key_store_if_unset(key_store) -> None:
    """The app's start-up call: use the secure-store key unless one was already set (a test)."""
    if _KEY_STORE is None:
        set_key_store(key_store)


def _keys():
    if _KEY_STORE is None:
        raise transcript_crypto.TranscriptCryptoError(
            "no encryption key store is set, so the transcript was not written")
    return _KEY_STORE


def _id_in(path: str) -> str:
    """The meeting id a transcript file belongs to: its file name up to the first dot
    ("<id>.json", "<id>.live.json"). It is part of what the encryption authenticates."""
    return os.path.basename(path).split(".")[0]


def seal_for(path: str, body: bytes) -> bytes:
    """The encrypted form of a transcript's JSON text, bound to the meeting id in `path`."""
    return transcript_crypto.encrypt(_keys(), _id_in(path), body)


def read_bytes(path: str) -> bytes:
    """The transcript's JSON text, decrypted. A transcript saved before encryption existed is
    plain JSON and is returned as it is."""
    with open(path, "rb") as f:
        raw = f.read()
    if transcript_crypto.is_encrypted(raw):
        return transcript_crypto.decrypt(_keys(), _id_in(path), raw)
    return raw


def transcript_path(data_dir: str, meeting_id: str) -> str:
    return os.path.join(data_dir, "transcripts", "%s.json" % meeting_id)


def save(path: str, meeting_id: str, segments: Sequence[Segment], store) -> Tuple[Dict, bool]:
    """Write the transcript and its audit line. Returns (audit entry, created).

    Order: file written aside -> audit line -> file moved into place. If the audit write fails
    the old file (if any) is untouched and the aside file is removed. Same content twice: the
    audit key matches, created=False, and the file is rewritten with identical bytes."""
    body = json.dumps(to_dict(meeting_id, segments), indent=1, sort_keys=True).encode("utf-8")
    digest = hashlib.sha256(body).hexdigest()
    sealed = transcript_crypto.encrypt(_keys(), _id_in(path), body)   # before anything is stored
    if transcript_crypto.decrypt(_keys(), _id_in(path), sealed) != body:
        raise transcript_crypto.TranscriptCryptoError(    # never store what cannot be read back
            "the encrypted transcript did not read back as the original, so it was not written")
    os.makedirs(os.path.dirname(path) or ".", mode=0o700, exist_ok=True)
    tmp = path + ".tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)   # what was said: owner only
    with os.fdopen(fd, "wb") as f:
        os.fchmod(f.fileno(), 0o600)        # also when a stale .tmp was left with wider rights
        f.write(sealed)
    try:
        ordered = merge(segments)
        detail = {"path": os.path.basename(path), "sha256": digest, "segments": len(ordered),
                  "speakers": sorted({s.speaker for s in ordered}),
                  "first_ms": ordered[0].start_ms if ordered else None,
                  "last_ms": max(s.end_ms for s in ordered) if ordered else None}
        entry, created = store.audit("transcript.saved", "ok", meeting_id, detail,
                                     event_key="transcript.saved:%s:%s" % (meeting_id, digest))
    except BaseException:
        os.remove(tmp)
        raise
    os.replace(tmp, path)
    return entry, created


def load(path: str) -> Tuple[str, List[Segment]]:
    data = json.loads(read_bytes(path).decode("utf-8"))
    return data["meeting_id"], from_dict(data)


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def correct(path: str, edits: Dict[int, str], store, base_sha256: str,
            edit_id: str) -> Dict:
    """Apply a person's corrections to the saved transcript at `path`.

    edits: {line number (0-based, in the order of the file) -> corrected text}.
    base_sha256: sha256 of the file the person was looking at; if the file has changed since,
    StaleTranscriptError is raised and nothing is written (line numbers could point elsewhere).
    edit_id: one id per Save; a retry of the same Save reuses it, so its audit lines are not
    written twice.

    Returns {"changed": n, "sha256": sha256 of the file now on disk}. Edits that change nothing
    (also: the same Save sent twice) return changed=0 and write nothing.

    Order: one "transcript.corrected" audit line per changed line -> save() (written aside,
    "transcript.saved", moved into place). If any of that fails (also: the database is busy and
    an audit line cannot be written), "transcript.save_failed" is written if it can be and
    CorrectionNotSaved raised; the file on disk is unchanged."""
    if not edit_id or not isinstance(edit_id, str):
        raise TranscriptError("a correction needs an edit id")
    raw = read_bytes(path)
    current_sha = hashlib.sha256(raw).hexdigest()
    data = json.loads(raw.decode("utf-8"))
    meeting_id, segments = data["meeting_id"], from_dict(data)

    changes = []                       # (line, old segment, new segment)
    for line, new_text in sorted(edits.items()):
        if not isinstance(line, int) or not 0 <= line < len(segments):
            raise TranscriptError("there is no line %r in this transcript" % (line,))
        new_text = (new_text or "").strip() if isinstance(new_text, str) else ""
        if not new_text:
            raise TranscriptError("line %d: a corrected line cannot be empty" % line)
        old = segments[line]
        if new_text == old.text:
            continue
        original = old.original_text or old.text
        changes.append((line, old, replace(
            old, text=new_text, original_text=None if new_text == original else original)))
    if not changes:
        return {"changed": 0, "sha256": current_sha}
    if base_sha256 != current_sha:
        raise StaleTranscriptError("the transcript changed since it was opened; reload it")

    updated = list(segments)
    for line, _, new in changes:
        updated[line] = new
    try:
        for line, old, new in changes:
            store.audit("transcript.corrected", "ok", meeting_id,
                        {"line": line, "source": old.source, "speaker": old.speaker,
                         "start_ms": old.start_ms, "end_ms": old.end_ms,
                         "before_sha256": _sha(old.text), "after_sha256": _sha(new.text),
                         "base_sha256": current_sha, "edit_id": edit_id},
                        event_key="transcript.corrected:%s:%s:%d" % (meeting_id, edit_id, line))
        entry, _ = save(path, meeting_id, updated, store)
    except Exception as e:
        problem = "%s: %s" % (type(e).__name__, e)
        try:
            store.audit("transcript.save_failed", "error", meeting_id,
                        {"error": problem, "during": "correction", "edit_id": edit_id},
                        event_key="transcript.save_failed:%s:%s" % (meeting_id, edit_id))
        except Exception as audit_error:
            problem += "; could not record the failure either: %s" % audit_error
        raise CorrectionNotSaved("corrections not saved: %s" % problem) from e
    return {"changed": len(changes), "sha256": entry["detail"]["sha256"]}


def rename_speaker(path: str, old_name: str, new_name: str, store, base_sha256: str,
                   edit_id: str) -> Dict:
    """Give the person on the call audio marked `old_name` (Voice 2, or a name given earlier) the
    name `new_name`, on every line of this meeting (STORY-L02). Only `speaker` changes; text,
    times and corrections are untouched. "You" and "Remote" cannot be renamed, and the new name
    cannot be one another voice already has (that would merge two people).

    Same rules as correct(): a stale base_sha256 changes nothing; the same edit_id again, or a
    rename that changes nothing, returns changed=0 and writes nothing. The audit line holds
    counts and hashes, never the name."""
    if not edit_id or not isinstance(edit_id, str):
        raise TranscriptError("a rename needs an edit id")
    if (not isinstance(old_name, str) or old_name == SPEAKERS["system_audio"]
            or not speaker_ok("system_audio", old_name)):
        raise TranscriptError("only a voice on the call audio can be renamed")
    new_name = new_name.strip() if isinstance(new_name, str) else new_name
    problem = name_problem(new_name)
    if problem and VOICE.match(new_name or "") is None:
        raise TranscriptError(problem)
    raw = read_bytes(path)
    current_sha = hashlib.sha256(raw).hexdigest()
    data = json.loads(raw.decode("utf-8"))
    meeting_id, segments = data["meeting_id"], from_dict(data)
    if new_name == old_name:
        return {"changed": 0, "sha256": current_sha}
    lines = [i for i, s in enumerate(segments)
             if s.source == "system_audio" and s.speaker == old_name]
    if not lines:
        return {"changed": 0, "sha256": current_sha}
    taken = {s.speaker.casefold() for s in segments
             if s.source == "system_audio" and s.speaker != old_name}
    if new_name.casefold() in taken:
        raise TranscriptError("another voice in this meeting already has that name")
    if base_sha256 != current_sha:
        raise StaleTranscriptError("the transcript changed since it was opened; reload it")
    updated = [replace(s, speaker=new_name) if i in set(lines) else s
               for i, s in enumerate(segments)]
    detail = {"lines": len(lines), "from_sha256": _sha(old_name), "to_sha256": _sha(new_name),
              "base_sha256": current_sha, "edit_id": edit_id}
    try:
        store.audit("transcript.speaker_renamed", "ok", meeting_id, detail,
                    event_key="transcript.speaker_renamed:%s:%s" % (meeting_id, edit_id))
        entry, _ = save(path, meeting_id, updated, store)
    except Exception as e:
        problem = "%s: %s" % (type(e).__name__, e)
        try:
            store.audit("transcript.save_failed", "error", meeting_id,
                        {"error": problem, "during": "rename", "edit_id": edit_id},
                        event_key="transcript.save_failed:%s:%s" % (meeting_id, edit_id))
        except Exception as audit_error:
            problem += "; could not record the failure either: %s" % audit_error
        raise CorrectionNotSaved("rename not saved: %s" % problem) from e
    return {"changed": len(lines), "sha256": entry["detail"]["sha256"]}
