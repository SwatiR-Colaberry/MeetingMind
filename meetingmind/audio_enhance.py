"""Noise reduction and audio enhancement on a copy of recorded audio (STORY-012, REQ-011).

    pcm (16 kHz mono s16le) --> ffmpeg filters, pipe to pipe --> checks --> cleaned pcm

The stored recording is never changed, and nothing is written to disk or sent anywhere: ffmpeg
runs on this computer and reads and writes pipes.

process() always returns audio that can be used. When ffmpeg is missing, fails, times out or
returns audio that fails a check, the result is the original audio with `failure` saying why, so
the caller can log it. The checks are:

- same length: transcript timestamps point into the audio, so it must not get shorter or longer;
- no new clipping: a filter that pushes samples to full scale is distorting the sound.

ffmpeg is not retried: the same input through the same filters gives the same answer.

The two settings are in settings.json under "audio": noise reduction is on and enhancement is
off until the user says otherwise. Every change writes a "settings.changed" audit line.
"""
import array
import audioop
import json
import math
import os
import shutil
import subprocess
import sys
from typing import Dict, List, NamedTuple, Optional, Tuple

from . import audio_store, transcription_settings

HIGHPASS = "highpass=f=80"          # rumble and hum below speech
NOISE_REDUCTION_DB = 12             # how far afftdn pushes steady background noise down
FLOOR_ABOVE_DB = 3                  # afftdn treats sound this far above the measured floor as noise
FLOOR_RANGE_DB = (-80, -20)         # the noise floors afftdn accepts and we trust
FLOOR_WINDOW_BYTES = audio_store.BYTES_PER_SECOND // 10
ENHANCE_FILTERS = (
    # Evens out quiet and loud voices, at most 6x gain. Stretches quieter than t (-40 dB) are
    # not counted as speech, so pauses are boosted less: without it, background noise on a real
    # recording rose 9 dB; with it, 4 dB (measured 2026-12-24).
    "dynaudnorm=f=250:g=15:p=0.9:m=6:t=0.01",
)
MIN_TIMEOUT_S = 30.0
TIMEOUT_PER_AUDIO_S = 0.1           # a long recording gets longer than the minimum
DEFAULTS = {"noise_reduction": True, "enhancement": False}
CLIP_LEVEL = 32700                  # of 32767
MAX_NEW_CLIPPED = 0.001             # share of samples that may newly reach full scale


class Result(NamedTuple):
    pcm: bytes                      # cleaned audio, or the original
    applied: Tuple[str, ...]        # ffmpeg filters that are in `pcm`
    failure: Optional[str]          # why the requested filters are not in `pcm`


def _read_file(data_dir: str) -> Dict:
    """settings.json as a dict; {} when absent. A damaged file raises: falling back to the
    defaults would silently undo a setting the user made."""
    path = transcription_settings.settings_path(data_dir)
    if not os.path.exists(path):
        return {}
    with open(path) as f:
        data = json.load(f)
    if not isinstance(data, dict) or not isinstance(data.get("audio", {}), dict):
        raise ValueError("settings.json is not in the expected shape")
    return data


def load_settings(data_dir: str) -> Dict[str, bool]:
    stored = _read_file(data_dir).get("audio", {})
    settings = {name: stored.get(name, default) for name, default in DEFAULTS.items()}
    for name, value in settings.items():
        if not isinstance(value, bool):
            raise ValueError("settings.json: audio.%s must be true or false" % name)
    return settings


def save_settings(data_dir: str, changes: Dict[str, bool], store=None) -> List[str]:
    """Set the named settings. Returns the names that changed. Saving the same value again
    writes nothing and logs nothing."""
    for name, value in changes.items():
        if name not in DEFAULTS or not isinstance(value, bool):
            raise ValueError("unknown audio setting or value: %s=%r" % (name, value))
    old = load_settings(data_dir)
    changed = [name for name in DEFAULTS if name in changes and changes[name] != old[name]]
    if not changed:
        return []
    data = _read_file(data_dir)
    data.setdefault("audio", {}).update({name: changes[name] for name in changed})
    path = transcription_settings.settings_path(data_dir)
    with open(path + ".tmp", "w") as f:
        json.dump(data, f, indent=2, sort_keys=True)
    os.replace(path + ".tmp", path)                 # never a half-written settings file
    if store is not None:
        for name in changed:
            store.audit("settings.changed", "ok", None,
                        {"setting": "audio." + name, "old": old[name], "new": changes[name]})
    return changed


def find_ffmpeg() -> Optional[str]:
    """PATH, else the usual install folders: the menu-bar app starts with a short PATH."""
    return shutil.which("ffmpeg") or shutil.which(
        "ffmpeg", path=os.pathsep.join(transcription_settings.INSTALL_DIRS))


def noise_floor_db(*parts: bytes) -> float:
    """The level of the quietest tenth of the recording, in dB below full scale. A fixed floor
    only works for one noise level (measured: -40 dB barely touched noise at -32 dB).
    All-zero windows are left out: they are silence written for a device change, not the room."""
    levels = sorted(level for level in (
        audioop.rms(pcm[i:i + FLOOR_WINDOW_BYTES], 2) for pcm in parts
        for i in range(0, len(pcm) - FLOOR_WINDOW_BYTES + 1, FLOOR_WINDOW_BYTES)) if level > 0)
    low, high = FLOOR_RANGE_DB
    if not levels:
        return low
    return max(low, min(high, 20 * math.log10(levels[len(levels) // 10] / 32768)))


def filters_for(noise_reduction: bool, enhancement: bool, floor_db: float) -> List[str]:
    noise = [HIGHPASS, "afftdn=nr=%d:nf=%.0f" % (
        NOISE_REDUCTION_DB,
        max(FLOOR_RANGE_DB[0], min(FLOOR_RANGE_DB[1], floor_db + FLOOR_ABOVE_DB)))]
    return (noise if noise_reduction else []) + (list(ENHANCE_FILTERS) if enhancement else [])


def clipped_share(pcm: bytes) -> float:
    samples = array.array("h", pcm)
    if sys.byteorder == "big":
        samples.byteswap()
    if not samples:
        return 0.0
    return sum(1 for s in samples if abs(s) >= CLIP_LEVEL) / len(samples)


def process(pcm: bytes, noise_reduction: bool, enhancement: bool,
            ffmpeg: Optional[str] = None, run=subprocess.run,
            floor_db: Optional[float] = None) -> Result:
    """floor_db: the noise floor of the whole recording, when `pcm` is only a piece of it."""
    if floor_db is None:
        floor_db = noise_floor_db(pcm) if noise_reduction else 0.0
    filters = filters_for(noise_reduction, enhancement, floor_db)
    if not filters or not pcm:
        return Result(pcm, (), None)

    def original(why: str) -> Result:
        return Result(pcm, (), why)

    program = ffmpeg or find_ffmpeg()
    if program is None:
        return original("ffmpeg is not installed")
    raw = ["-f", "s16le", "-ar", str(audio_store.SAMPLE_RATE), "-ac", "1"]
    argv = ([program, "-hide_banner", "-loglevel", "error", "-nostdin"] + raw + ["-i", "pipe:0",
            "-af", ",".join(filters)] + raw + ["pipe:1"])
    timeout_s = max(MIN_TIMEOUT_S, len(pcm) / audio_store.BYTES_PER_SECOND * TIMEOUT_PER_AUDIO_S)
    try:
        done = run(argv, input=pcm, capture_output=True, timeout=timeout_s)
    except subprocess.TimeoutExpired:
        return original("ffmpeg did not finish in %.0f s" % timeout_s)
    except OSError as e:
        return original("ffmpeg could not be started: %s" % e)
    if done.returncode != 0:
        tail = done.stderr.decode("utf-8", "replace").strip().splitlines()[-1:] or [""]
        return original("ffmpeg exited %d: %s" % (done.returncode, tail[0]))
    out = done.stdout
    if len(out) != len(pcm):
        return original("the cleaned audio has a different length (%d bytes, not %d)"
                        % (len(out), len(pcm)))
    if clipped_share(out) - clipped_share(pcm) > MAX_NEW_CLIPPED:
        return original("the cleaned audio is clipped")
    return Result(out, tuple(filters), None)
