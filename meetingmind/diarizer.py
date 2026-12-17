"""Run the diarizer program on one source's audio (STORY-L02; REQ-004).

The diarizer is a separate program in its own Python environment, the way whisper-cli is
(decision with the user, 2026-12-17): the app's Python keeps to the standard library, and a
diarizer that is missing, crashes or hangs cannot take the app down. This module gives it the
audio, waits a bounded time, checks what came back, and returns turns for voices.label_voices().

    diarize(pcm, data_dir) -> [(start_ms, end_ms, voice), ...]     or raises DiarizerFailed

The decrypted audio exists only in a private temporary folder (mode 700) for the length of the
run and is deleted after it, on success and on failure alike. Nothing here uses the network.
"""
import json
import os
import subprocess
import tempfile
from typing import Callable, Dict, List, Optional, Sequence, Tuple

from . import audio_store

THRESHOLD = 0.8               # clustering strictness; measured on three real calls (2026-12-17)
RETRIES = 1                   # two tries in all
BASE_TIMEOUT_S = 60.0
TIMEOUT_PER_AUDIO_S = 0.5     # measured: about 0.15 s of work per second of audio
MAX_TURNS = 100000
SLACK_MS = 1000               # a turn may end a moment past the audio's end
REPO_SCRIPT = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                           "tools", "diarizer", "diarize.py")

Turn = Tuple[int, int, str]
Runner = Callable[[Sequence[str], float], Dict]


class DiarizerFailed(RuntimeError):
    """No usable answer. The caller keeps the lines as "Remote" and logs this."""


class DiarizerNotSetUp(DiarizerFailed):
    pass


def folder(data_dir: str) -> str:
    return os.path.join(data_dir, "diarizer")


def program_python(data_dir: str) -> str:
    return os.path.join(folder(data_dir), "venv", "bin", "python")


def models_dir(data_dir: str) -> str:
    return os.path.join(folder(data_dir), "models")


def run_program(argv: Sequence[str], timeout_s: float) -> Dict:
    """Run the program; it prints one JSON object on standard output."""
    try:
        proc = subprocess.run(list(argv), stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                              timeout=timeout_s)
    except subprocess.TimeoutExpired:
        raise RuntimeError("timed out after %g s" % timeout_s)
    if proc.returncode != 0:
        tail = proc.stderr.decode("utf-8", "replace").strip().splitlines()[-1:] or [""]
        raise RuntimeError("the diarizer exited %d: %s" % (proc.returncode, tail[0]))
    return json.loads(proc.stdout.decode("utf-8"))


def parse(result, length_ms: int) -> List[Turn]:
    """The turns in the program's answer, or ValueError saying what is wrong with it."""
    if not isinstance(result, dict) or result.get("version") != 1:
        raise ValueError("the diarizer's answer is not version 1")
    raw = result.get("turns")
    if not isinstance(raw, list):
        raise ValueError("the diarizer's answer has no list of turns")
    if len(raw) > MAX_TURNS:
        raise ValueError("the diarizer returned %d turns, more than %d" % (len(raw), MAX_TURNS))
    turns = []
    for i, t in enumerate(raw):
        if not isinstance(t, (list, tuple)) or len(t) != 3:
            raise ValueError("turn %d is not [start_ms, end_ms, voice]" % i)
        a, b, v = t
        if not all(isinstance(x, int) and not isinstance(x, bool) for x in (a, b)):
            raise ValueError("turn %d has times that are not whole numbers" % i)
        if not (0 <= a < b <= length_ms + SLACK_MS):
            raise ValueError("turn %d has times outside the audio (%d to %d)" % (i, a, b))
        if not isinstance(v, (str, int)) or isinstance(v, bool) or not str(v) or len(str(v)) > 64:
            raise ValueError("turn %d has no usable voice name" % i)
        turns.append((a, b, str(v)))
    return turns


def diarize(pcm: bytes, data_dir: str, runner: Runner = run_program,
            timeout_s: Optional[float] = None, retries: int = RETRIES,
            threshold: float = THRESHOLD, python: Optional[str] = None,
            script: Optional[str] = None,
            log: Optional[Callable[[str], None]] = None) -> List[Turn]:
    if len(pcm) < 2:
        return []
    python = python or program_python(data_dir)
    script = script or REPO_SCRIPT
    if not os.path.exists(python) or not os.path.exists(script):
        raise DiarizerNotSetUp("the diarizer is not set up; run "
                               "`python3 -m meetingmind diarizer-setup`")
    length_ms = len(pcm) * 1000 // audio_store.BYTES_PER_SECOND
    if timeout_s is None:
        timeout_s = BASE_TIMEOUT_S + TIMEOUT_PER_AUDIO_S * (length_ms / 1000.0)
    errors = []
    with tempfile.TemporaryDirectory(prefix="mm-dz-") as tmp:     # created with mode 700
        wav = os.path.join(tmp, "audio.wav")
        audio_store.write_wav(pcm, wav)
        argv = [python, script, "--wav", wav, "--models", models_dir(data_dir),
                "--threshold", "%g" % threshold]
        for attempt in range(1 + retries):
            try:
                return parse(runner(argv, timeout_s), length_ms)
            except (subprocess.TimeoutExpired, RuntimeError, OSError, ValueError) as e:
                msg = "try %d: %s" % (attempt + 1, e)
                errors.append(msg)
                if log:
                    log("diarizer retry: " + msg)
    raise DiarizerFailed("the diarizer failed: %s" % "; ".join(errors))
