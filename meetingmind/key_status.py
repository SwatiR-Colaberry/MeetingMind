"""STORY-L03: say whether the encryption key is there and really opens saved files. Read-only.

It never creates a key (a key made now could not open anything saved before), never prints the
key, and never changes a file. It tries the oldest and the newest saved transcript and recording
(the oldest is the one most likely written with the original key, the newest shows a key that
was replaced part way), and reports each as opens / does_not_open / unreadable / none_to_check.
"""
import os
from typing import Dict, List

from . import audio_store
from . import transcript_crypto

NONE = "none_to_check"


class _Fixed:
    def __init__(self, key: bytes):
        self._key = key

    def get_or_create(self) -> bytes:
        return self._key


def _ends(paths: List[str]) -> List[str]:
    paths = sorted(paths, key=lambda p: (os.path.getmtime(p), p))
    return paths if len(paths) < 2 else [paths[0], paths[-1]]


def _worst(states: List[str]) -> str:
    for bad in ("does_not_open", "unreadable"):
        if bad in states:
            return bad
    return "opens" if states else NONE


def _transcripts(data_dir: str, key: bytes) -> str:
    folder = os.path.join(data_dir, "transcripts")
    found = []
    if os.path.isdir(folder):
        for name in os.listdir(folder):
            if name.endswith(".json") and name.count(".") == 1:
                path = os.path.join(folder, name)
                try:
                    with open(path, "rb") as f:
                        raw = f.read()
                except OSError:
                    found.append(path)          # tried below, reported as unreadable
                    continue
                if transcript_crypto.is_encrypted(raw):
                    found.append(path)
    states = []
    for path in _ends(found):
        try:
            with open(path, "rb") as f:
                raw = f.read()
            transcript_crypto.decrypt(_Fixed(key), os.path.basename(path).split(".")[0], raw)
            states.append("opens")
        except transcript_crypto.TranscriptCryptoError:
            states.append("does_not_open")
        except OSError:
            states.append("unreadable")
    return _worst(states)


def _recordings(audio_dir: str, key: bytes) -> str:
    found = []
    if os.path.isdir(audio_dir):
        for meeting in os.listdir(audio_dir):
            folder = os.path.join(audio_dir, meeting)
            if os.path.isdir(folder):
                found += [os.path.join(folder, n) for n in os.listdir(folder) if n.endswith(".mma")]
    states = []
    for path in _ends(found):
        try:
            audio_store.read_audio(path, key)
            states.append("opens")
        except audio_store.AudioIntegrityError:
            states.append("does_not_open")
        except OSError:
            states.append("unreadable")
    return _worst(states)


def check(data_dir: str, audio_dir: str, key_store) -> Dict:
    key = key_store.peek()                  # never creates one
    if key is None:
        return {"key": "missing", "transcripts": "unknown", "recordings": "unknown", "ok": False}
    t, r = _transcripts(data_dir, key), _recordings(audio_dir, key)
    return {"key": "present", "transcripts": t, "recordings": r,
            "ok": t in ("opens", NONE) and r in ("opens", NONE)}


_WORDS = {"opens": "opens", "does_not_open": "does not open",
          "unreadable": "could not be read", NONE: "none saved yet to check", "unknown": "not checked"}


def lines(result: Dict) -> List[str]:
    out = ["[MeetingMind] encryption key: %s in the Keychain" % result["key"]]
    out.append("  saved transcripts: %s" % _WORDS[result["transcripts"]])
    out.append("  saved recordings:  %s" % _WORDS[result["recordings"]])
    if result["key"] == "missing":
        out.append("  There is no key. Saved transcripts and recordings cannot be opened, and "
                   "the next recording would make a new key that cannot open them either.")
    elif not result["ok"]:
        out.append("  This key does not open files MeetingMind saved. It may be a new key made "
                   "after the original was lost.")
    return out
