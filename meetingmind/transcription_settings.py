"""Which on-device Whisper model transcribes, and what to fall back to.

    python3 -m meetingmind transcription-setup                 show engine, models, the choice
    python3 -m meetingmind transcription-setup --model small   pin a model ("auto" to unpin)

Transcription runs whisper.cpp (`whisper-cli`) on this computer; audio never leaves it. The
same model files work on macOS, Windows and Linux; only speed differs, so the default "auto"
picks the best model the machine can run in reasonable time:

    large-v3-turbo   needs a GPU (Apple Silicon or NVIDIA) and 8 GB RAM   best accuracy
    small            needs 4 GB RAM                                         CPU-only fallback
    base             anything                                               last resort

A pinned model is used while its file is present. candidates() is the ordered list a
transcriber tries: when a model fails to load (missing, corrupt), it moves to the next one.
Every settings change writes a "settings.changed" audit line with the old and new values.
"""
import json
import os
import platform
import shutil
import subprocess
import sys
from typing import Dict, List, Optional, Tuple

ENGINE = "whisper-cli"
AUTO = "auto"
# Best first. min_ram_gb / needs_gpu decide what "auto" may pick on this machine.
MODELS = [
    {"name": "large-v3-turbo", "file": "ggml-large-v3-turbo.bin", "size_mb": 1620,
     "min_ram_gb": 8, "needs_gpu": True},
    {"name": "small", "file": "ggml-small.bin", "size_mb": 488,
     "min_ram_gb": 4, "needs_gpu": False},
    {"name": "base", "file": "ggml-base.bin", "size_mb": 148,
     "min_ram_gb": 0, "needs_gpu": False},
]
MODEL_NAMES = [m["name"] for m in MODELS]
DOWNLOAD_URL = "https://huggingface.co/ggerganov/whisper.cpp/resolve/main/%s"
PROBE_TIMEOUT_S = 5.0


def models_dir(data_dir: str) -> str:
    return os.path.join(data_dir, "models")


def settings_path(data_dir: str) -> str:
    return os.path.join(data_dir, "settings.json")


# ---- the machine -------------------------------------------------------------------------

def ram_gb() -> float:
    try:
        return os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES") / 2 ** 30
    except (ValueError, OSError, AttributeError):
        return 0.0                                  # unknown (Windows): treated as small


def has_gpu() -> bool:
    if sys.platform == "darwin" and platform.machine() == "arm64":
        return True                                 # Apple Silicon: whisper.cpp uses Metal
    smi = shutil.which("nvidia-smi")
    if smi is None:
        return False
    try:
        return subprocess.run([smi, "-L"], capture_output=True,
                              timeout=PROBE_TIMEOUT_S).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


# Where package managers put whisper-cli. Apps started from the Dock, Finder or at login get
# only /usr/bin:/bin:/usr/sbin:/sbin as PATH, so a Homebrew install is not found by PATH alone
# (seen 2026-12-08: the menu-bar app recorded a meeting with no live transcript).
INSTALL_DIRS = ("/opt/homebrew/bin", "/usr/local/bin", "/opt/local/bin")


def find_engine(configured: Optional[str] = None) -> Optional[str]:
    """whisper-cli: the configured path, else PATH, else the usual install folders."""
    if configured:
        return configured if os.access(configured, os.X_OK) else None
    return shutil.which(ENGINE) or shutil.which(ENGINE, path=os.pathsep.join(INSTALL_DIRS))


# ---- the setting ---------------------------------------------------------------------------

def load(data_dir: str) -> Dict:
    """The transcription settings; defaults when the file is absent. A corrupt file raises:
    silently falling back would hide a setting the user made."""
    path = settings_path(data_dir)
    if not os.path.exists(path):
        return {"model": AUTO, "engine": None}
    with open(path) as f:
        data = json.load(f)
    t = data.get("transcription", {})
    model = t.get("model", AUTO)
    if model != AUTO and model not in MODEL_NAMES:
        raise ValueError("settings.json names an unknown model %r" % model)
    return {"model": model, "engine": t.get("engine")}


def save_model(data_dir: str, model: str, store=None) -> Tuple[Dict, bool]:
    """Set the model ("auto" or a name). Returns (settings, changed). Writing the same value
    again changes nothing and logs nothing."""
    if model != AUTO and model not in MODEL_NAMES:
        raise ValueError("model must be %s or one of %s" % (AUTO, ", ".join(MODEL_NAMES)))
    old = load(data_dir)
    if old["model"] == model:
        return old, False
    path = settings_path(data_dir)
    data = {}
    if os.path.exists(path):
        with open(path) as f:
            data = json.load(f)
    data.setdefault("transcription", {})["model"] = model
    tmp = path + ".tmp"
    with open(tmp, "w") as f:
        json.dump(data, f, indent=2, sort_keys=True)
    os.replace(tmp, path)                           # never a half-written settings file
    if store is not None:
        store.audit("settings.changed", "ok", None,
                    {"setting": "transcription.model", "old": old["model"], "new": model})
    return load(data_dir), True


# ---- the choice ----------------------------------------------------------------------------

def suits(model: Dict, ram: float, gpu: bool) -> bool:
    return ram >= model["min_ram_gb"] and (gpu or not model["needs_gpu"])


def candidates(data_dir: str, preference: str = AUTO, ram: Optional[float] = None,
               gpu: Optional[bool] = None) -> List[Tuple[Dict, str]]:
    """Downloaded models to try, in order, each with why it is on the list. Empty means
    nothing usable is downloaded."""
    ram = ram_gb() if ram is None else ram
    gpu = has_gpu() if gpu is None else gpu
    folder = models_dir(data_dir)
    present = [m for m in MODELS if os.path.isfile(os.path.join(folder, m["file"]))]
    out = []
    if preference != AUTO:
        pinned = [m for m in present if m["name"] == preference]
        out += [(m, "pinned in settings") for m in pinned]
    for m in present:
        if any(m is c for c, _ in out):
            continue
        if suits(m, ram, gpu):
            out.append((m, "best downloaded model this machine can run"
                        if not out else "fallback"))
    for m in present:                               # too heavy for auto, still beats nothing
        if not any(m is c for c, _ in out):
            out.append((m, "fallback (slow on this machine)"))
    return out


def model_path(data_dir: str, model: Dict) -> str:
    return os.path.join(models_dir(data_dir), model["file"])


def report(data_dir: str) -> str:
    s = load(data_dir)
    engine = find_engine(s["engine"])
    ram, gpu = ram_gb(), has_gpu()
    lines = ["engine: %s" % (engine or "NOT FOUND (install whisper.cpp: `brew install "
                                       "whisper-cpp` on macOS)"),
             "machine: %.0f GB RAM, %s" % (ram, "GPU" if gpu else "no GPU"),
             "setting: model = %s" % s["model"],
             "audio is transcribed on this computer; nothing is sent to an outside service"]
    for m in MODELS:
        here = os.path.isfile(model_path(data_dir, m))
        lines.append("  %-15s %s%s" % (m["name"], "downloaded" if here else "not downloaded",
                                       "" if suits(m, ram, gpu) else " (too heavy for auto)"))
    order = candidates(data_dir, s["model"], ram, gpu)
    if order:
        lines.append("will use: " + " -> ".join("%s (%s)" % (m["name"], why) for m, why in order))
    else:
        lines.append("will use: nothing; download a model from %s"
                     % (DOWNLOAD_URL % MODELS[-1]["file"]))
    return "\n".join(lines)
