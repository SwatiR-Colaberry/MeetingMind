"""STORY-L03: a recovery key for the encryption key, shown once, on screen only.

The key is one random 256-bit value kept in the macOS Keychain, with no other copy. If the Keychain
item is lost, every transcript and recording is unreadable for good. This module turns the key into
a phrase a person can write down or put in a password manager, and back again.

Phrase: "MM1-" then 64 characters in groups of 4 (RFC 4648 base32: A-Z and 2-7, so no 0, 1, 8 or 9
to mix up with O or I) holding the 32-byte key and an 8-byte checksum, so a mistyped phrase is
caught instead of restoring a wrong key. The phrase is never written to a file, the audit trail, a
log or the shell history: it goes to a terminal and nowhere else, and the screen is cleared after.
"""
import base64
import hashlib
import re
from typing import Dict

from . import key_status

PREFIX = "MM1"
_CHECK_BYTES = 8
_SALT = b"MMKEY1"
_BODY = re.compile(r"^[A-Z2-7]{64}$")
CLEAR = "\033[2J\033[3J\033[H"          # the screen and its scrollback, then the cursor home


class KeyBackupError(Exception):
    """The phrase is not a valid MeetingMind recovery key; nothing was changed."""


def _check(key: bytes) -> bytes:
    return hashlib.sha256(_SALT + key).digest()[:_CHECK_BYTES]


def encode(key: bytes) -> str:
    if len(key) != 32:
        raise KeyBackupError("the key is %d bytes, not 32" % len(key))
    body = base64.b32encode(key + _check(key)).decode("ascii")
    return PREFIX + "-" + "-".join(body[i:i + 4] for i in range(0, len(body), 4))


def decode(phrase: str) -> bytes:
    flat = re.sub(r"[\s-]", "", (phrase or "").upper())
    if not flat.startswith(PREFIX):
        raise KeyBackupError("that is not a MeetingMind recovery key (it should start with %s-)"
                             % PREFIX)
    body = flat[len(PREFIX):]
    if not _BODY.match(body):
        raise KeyBackupError("the recovery key has the wrong length or characters; check it "
                             "against what you wrote down")
    raw = base64.b32decode(body)
    key, check = raw[:32], raw[32:]
    if check != _check(key):
        raise KeyBackupError("the recovery key does not check out (a character is wrong); "
                             "nothing was changed")
    return key


WARNING = """\
Your MeetingMind recovery key. Anyone who has it AND your encrypted files can read your meetings.
Keep it in a password manager or on paper, away from this Mac. It is shown once and not saved.
Do not do this while sharing your screen or recording it.
"""


def show(data_dir: str, audio_dir: str, key_store, store, out, inp) -> int:
    """Show the recovery key to a person at a terminal. Returns 0, or 1 when it refused."""
    import sys
    if not (out.isatty() and inp.isatty()):
        print("[MeetingMind] not shown: this needs a person at a terminal, and the output must "
              "not be redirected to a file or another program.", file=sys.stderr)
        return 1
    key = key_store.peek()                  # never creates one
    if key is None:
        print("[MeetingMind] not shown: there is no encryption key to back up.", file=sys.stderr)
        return 1
    status: Dict = key_status.check(data_dir, audio_dir, key_store)
    if not status["ok"]:
        print("[MeetingMind] not shown: this key does not open the files MeetingMind saved, so "
              "backing it up would keep a key that does not work.", file=sys.stderr)
        print("\n".join(key_status.lines(status)), file=sys.stderr)
        return 1
    # recorded before it is shown: a showing is never missing from the trail (the key is not in it)
    store.audit("key.backup_shown", "ok", None, {"format": PREFIX})
    out.write("\n" + WARNING + "\n    " + encode(key) + "\n\nPress Enter when you have stored it; "
              "the screen is then cleared.\n")
    out.flush()
    try:
        inp.readline()
    finally:                                # Ctrl+C or end of input must not leave the key showing
        out.write(CLEAR)
        out.flush()
    return 0


def restore(data_dir: str, audio_dir: str, key_store, store, out, inp, ask,
            replace: bool = False) -> int:
    """Put the key back from a recovery phrase. `ask()` returns the phrase typed by a person
    (hidden, never an argument). The key is proved on the saved files BEFORE it is written."""
    import sys
    from .audio_store import MemoryKeyStore
    if not inp.isatty():
        print("[MeetingMind] not restored: the recovery phrase must be typed by a person at a "
              "terminal, not piped in.", file=sys.stderr)
        return 1
    try:
        key = decode(ask())
    except KeyBackupError as e:
        print("[MeetingMind] not restored: %s" % e, file=sys.stderr)
        return 1
    existing = key_store.peek()
    if existing == key:
        out.write("[MeetingMind] this key is already in place; nothing changed.\n")
        return 0
    if existing is not None and not replace:
        print("[MeetingMind] not restored: this Mac already has a different key. Replacing it "
              "can make what it saved unreadable. Run again with --replace if you are sure.",
              file=sys.stderr)
        return 1
    proof: Dict = key_status.check(data_dir, audio_dir, MemoryKeyStore(key))
    if not proof["ok"]:
        print("[MeetingMind] not restored: this phrase does not open the files MeetingMind "
              "saved. Nothing was changed. Check the phrase and try again.", file=sys.stderr)
        print("\n".join(key_status.lines(proof)), file=sys.stderr)
        return 1
    key_store.put(key)                      # audited only once the Keychain really holds it
    store.audit("key.restored", "ok", None, {"format": PREFIX, "replaced": existing is not None})
    out.write("[MeetingMind] key restored.\n")
    if proof["transcripts"] == key_status.NONE and proof["recordings"] == key_status.NONE:
        out.write("[MeetingMind] not checked: there are no saved files here to prove it on.\n")
    else:
        out.write("\n".join(key_status.lines(proof)) + "\n")
    return 0
