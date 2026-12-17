"""Is the diarizer installed, and is it the one we tested? (STORY-L02)

    python3 -m meetingmind diarizer-setup        show what is there and what is missing

MeetingMind never downloads anything (docs/DATA_PROCESSING.md says so, and the whisper models
work the same way). This only looks, and checks each file against the SHA-256 and package
versions pinned below. The one command that downloads is scripts/install_diarizer.sh, which
the person runs themselves; it is idempotent and checks the same pins.
"""
import hashlib
import os
import subprocess
from typing import Dict, List

from . import diarizer

PACKAGES = {"sherpa-onnx": "2.0.4", "numpy": "2.0.2"}
MODELS = {
    "segmentation.onnx": {
        "sha256": "220ad67ca923bef2fa91f2390c786097bf305bceb5e261d4af67b38e938e1079",
        "url": "https://github.com/k2-fsa/sherpa-onnx/releases/download/"
               "speaker-segmentation-models/sherpa-onnx-pyannote-segmentation-3-0.tar.bz2",
        "note": "pyannote segmentation 3.0 (model.onnx inside that archive)"},
    "embedding.onnx": {
        "sha256": "ad4a1802485d8b34c722d2a9d04249662f2ece5d28a7a039063ca22f515a789e",
        "url": "https://github.com/k2-fsa/sherpa-onnx/releases/download/"
               "speaker-recongition-models/nemo_en_titanet_small.onnx",
        "note": "NeMo TitaNet small, English"},
}
PROBE_TIMEOUT_S = 20.0
PROBE = ("import importlib.metadata as m;"
         "print(m.version('sherpa-onnx'), m.version('numpy'))")


def file_sha256(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def check_models(data_dir: str) -> Dict[str, str]:
    """For each model: "ok", "missing" or "wrong" (present, but not the pinned file)."""
    out = {}
    for name, pin in MODELS.items():
        path = os.path.join(diarizer.models_dir(data_dir), name)
        try:
            out[name] = "ok" if file_sha256(path) == pin["sha256"] else "wrong"
        except FileNotFoundError:
            out[name] = "missing"
        except OSError:
            out[name] = "wrong"
    return out


def check_packages(data_dir: str) -> str:
    """"ok", "missing" (no environment), or a short reason the installed packages are wrong."""
    py = diarizer.program_python(data_dir)
    if not os.path.exists(py):
        return "missing"
    try:
        p = subprocess.run([py, "-c", PROBE], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                           timeout=PROBE_TIMEOUT_S)
    except (subprocess.TimeoutExpired, OSError) as e:
        return "cannot run the environment's Python: %s" % e
    if p.returncode != 0:
        return "sherpa-onnx or numpy is not installed in it"
    found = p.stdout.decode().split()
    want = [PACKAGES["sherpa-onnx"], PACKAGES["numpy"]]
    if found != want:
        return "versions are %s, tested with %s" % (" ".join(found), " ".join(want))
    return "ok"


def status(data_dir: str) -> Dict:
    models = check_models(data_dir)
    packages = check_packages(data_dir)
    script = os.path.exists(diarizer.REPO_SCRIPT)
    return {"packages": packages, "models": models, "program": script,
            "ready": packages == "ok" and script and all(v == "ok" for v in models.values())}


def report(data_dir: str) -> str:
    s = status(data_dir)
    lines = ["Speaker diarizer (tells the voices on a call apart; runs on this computer only)",
             "  folder: %s" % diarizer.folder(data_dir),
             "  program:  %s" % ("found" if s["program"] else "MISSING (tools/diarizer/diarize.py)"),
             "  packages: %s   (sherpa-onnx %s, numpy %s)"
             % (s["packages"], PACKAGES["sherpa-onnx"], PACKAGES["numpy"])]
    for name, state in s["models"].items():
        lines.append("  %-17s %s" % (name + ":", state))
    if s["ready"]:
        lines.append("Ready.")
    else:
        lines += ["Not ready: Remote lines stay marked \"Remote\" until it is.",
                  "MeetingMind never downloads anything. To install, run this yourself:",
                  "    scripts/install_diarizer.sh \"%s\"" % data_dir,
                  "It downloads, from these addresses only:"]
        lines += ["    %s  (%s)" % (m["url"], m["note"]) for m in MODELS.values()]
        lines.append("and installs the two packages above from PyPI into %s."
                     % os.path.join(diarizer.folder(data_dir), "venv"))
    return "\n".join(lines)
