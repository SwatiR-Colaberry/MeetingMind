"""Mark the Remote lines as Voice 1, Voice 2 ... (STORY-L02; REQ-004).

A diarizer says who spoke when, as turns (start_ms, end_ms, voice). label_voices() puts those
voices onto the transcript's Remote lines. It is a pure function: the same input gives the same
output, and it changes only the `speaker` of Remote lines.

Rules (decisions with the user, 2026-12-16 and 2026-12-17):
- Labels live inside one meeting. Nothing here remembers a voice, and no name is stored.
- Voices are numbered in the order they first speak.
- A voice with less than MIN_VOICE_MS of speech is folded into the nearest voice, so a stray
  second of speech does not become Voice 7.
- A line gets the voice heard alone for most of it; where two voices overlap, the overlap does
  not decide (measured on a made-up call with people talking at once: 68 of 95 lines right
  instead of 64). If no voice is heard alone in it, the voice it overlaps most; a line in a
  gap gets the nearest voice.
- Never drop, merge or reorder a line. With no usable turns every line stays "Remote".
"""
from dataclasses import replace
from typing import Dict, List, Optional, Sequence, Tuple

from . import transcript

MIN_VOICE_MS = 5000
Turn = Tuple[int, int, str]


def _valid(turns) -> List[Turn]:
    good = []
    for t in turns or []:
        try:
            a, b, v = t
        except (TypeError, ValueError):
            continue
        if isinstance(a, int) and isinstance(b, int) and not isinstance(a, bool) \
                and not isinstance(b, bool) and 0 <= a < b:
            good.append((a, b, str(v)))
    return sorted(good)


def _distance(a: int, b: int, turn: Turn) -> int:
    """0 when [a, b] touches the turn, else the gap between them."""
    return max(0, turn[0] - b, a - turn[1])


def _nearest(a: int, b: int, turns: Sequence[Turn], among) -> Optional[str]:
    best = None
    for t in turns:
        if t[2] in among:
            key = (_distance(a, b, t), t[0])
            if best is None or key < best[0]:
                best = (key, t[2])
    return best[1] if best else None


def label_voices(segments: Sequence[transcript.Segment], turns,
                 min_voice_ms: int = MIN_VOICE_MS) -> List[transcript.Segment]:
    good = _valid(turns)
    if not good:
        return list(segments)
    total: Dict[str, int] = {}
    for a, b, v in good:
        total[v] = total.get(v, 0) + (b - a)
    kept = {v for v, ms in total.items() if ms >= min_voice_ms}
    if not kept:
        kept = {max(sorted(total), key=lambda v: total[v])}
    final = [(a, b, v if v in kept else _nearest(a, b, [t for t in good if t[2] in kept], kept))
             for a, b, v in good]
    order = {}
    for a, b, v in final:                       # numbered by first speech, after folding
        order.setdefault(v, len(order) + 1)

    cuts = sorted({x for a, b, _ in final for x in (a, b)})
    alone = []                                  # stretches where exactly one voice is talking
    for x, y in zip(cuts, cuts[1:]):
        talking = {v for a, b, v in final if a <= x and y <= b}
        if len(talking) == 1:
            alone.append((x, y, next(iter(talking))))

    remote = transcript.SPEAKERS["system_audio"]
    out = []
    for seg in segments:
        if seg.speaker != remote or seg.source != "system_audio":
            out.append(seg)
            continue
        overlap: Dict[str, int] = {}
        for pieces in (alone, final):           # heard alone first; any overlap if none
            for a, b, v in pieces:
                o = min(b, seg.end_ms) - max(a, seg.start_ms)
                if o > 0:
                    overlap[v] = overlap.get(v, 0) + o
            if overlap:
                break
        if overlap:
            voice = min(overlap, key=lambda v: (-overlap[v], order[v]))
        else:
            voice = _nearest(seg.start_ms, seg.end_ms, final, set(order))
        out.append(replace(seg, speaker="Voice %d" % order[voice]))
    return out
