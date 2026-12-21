"""How much of each stretch of the microphone audio is the call audio played back (speakers).

Run by meetingmind/echo_audio.py with the diarizer environment's Python, which has numpy; it
imports nothing from MeetingMind. Audio comes in on stdin and is never written to disk.

stdin:  one JSON line {"spans": [[start_ms, end_ms], ...], "mic_bytes": n, "call_bytes": m},
        then the two recordings as 16 kHz mono signed 16-bit samples.
stdout: {"version": 1, "scores": [...]}, one per span, 0 to 1 (or null if it is too short to
        judge): the share of the microphone's sound that the call audio explains
        (power-weighted coherence, 200-4000 Hz).
"""
import json
import sys

import numpy as np

RATE = 16000
N = 1024                     # coherence frame
MAX_LAG = RATE // 2          # how far apart the two recordings of one sound may be
CLEAR = 0.6                  # a score this high is used to learn the delay for its neighbours
NEAR_MS = 60000


def delay(mic, call):
    """Samples the microphone trails the call audio by (GCC-PHAT), within MAX_LAG."""
    size = 1 << int(np.ceil(np.log2(len(mic) + len(call))))
    cross = np.fft.rfft(mic, size) * np.conj(np.fft.rfft(call, size))
    cross /= np.abs(cross) + 1e-9
    r = np.fft.irfft(cross, size)
    return int(np.argmax(np.concatenate([r[-MAX_LAG:], r[:MAX_LAG]]))) - MAX_LAG


def coherence(mic, call):
    window = np.hanning(N)
    sxy, sxx, syy = 0, 0, 0
    for i in range(0, len(mic) - N + 1, N // 4):
        x = np.fft.rfft(mic[i:i + N] * window)
        y = np.fft.rfft(call[i:i + N] * window)
        sxy = sxy + x * np.conj(y)
        sxx = sxx + np.abs(x) ** 2
        syy = syy + np.abs(y) ** 2
    band = slice(200 * N // RATE, 4000 * N // RATE)
    c = np.abs(sxy[band]) ** 2 / (sxx[band] * syy[band] + 1e-9)
    return float(np.sum(c * sxx[band]) / (np.sum(sxx[band]) + 1e-9))


def scores(mic, call, spans):
    end_of_both = min(len(mic), len(call))

    def at(i, j, d):
        lo, hi = max(0, i - d), max(0, min(j - d, len(call)))
        heard = np.pad(call[lo:hi], (lo - (i - d), (j - d) - max(lo, hi)))   # silence past an end
        return coherence(mic[i:j], heard)

    rows = []
    for start_ms, end_ms in spans:
        i = start_ms * RATE // 1000
        j = min(end_ms * RATE // 1000, end_of_both)
        if j - i < RATE:                                   # judge at least one second
            j = min(i + RATE, end_of_both)
        if j - i < 4 * N:          # one frame would score 1.0 against anything
            rows.append(None)
            continue
        d = delay(mic[i:j], call[i:j])
        rows.append((start_ms, i, j, at(i, j, d), d))
    clear = [(r[0], r[4]) for r in rows if r and r[3] >= CLEAR]
    out = []
    for r in rows:
        if r is None:
            out.append(None)
            continue
        start_ms, i, j, score, _ = r
        near = [d for t, d in clear if abs(t - start_ms) <= NEAR_MS]
        if near:                   # the line's own delay estimate can miss; try its neighbours'
            score = max(score, at(i, j, int(np.median(near))))
        out.append(round(min(1.0, score), 3))
    return out


def main():
    head = json.loads(sys.stdin.buffer.readline())
    mic, call = (np.frombuffer(sys.stdin.buffer.read(head[k]), "<i2").astype(float)
                 for k in ("mic_bytes", "call_bytes"))
    json.dump({"version": 1, "scores": scores(mic, call, head["spans"])}, sys.stdout)


if __name__ == "__main__":
    main()
