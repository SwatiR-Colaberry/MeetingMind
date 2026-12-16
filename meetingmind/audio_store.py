"""Encrypted audio files, shared by every operating system's capture adapter (REQ-016, REQ-501).

The capture helpers only stream PCM; this module is the one place audio reaches the disk.
Why it is built this way: docs/decisions/STORY-001-mac-capture.md (Q3, Q4).

File format (.mma), crash-safe:
    b"MMAUD1\\n"
    4-byte big-endian header length, then the header as JSON (meeting, source, segment,
    sample rate, key id)
    records: 4-byte big-endian length, then 12-byte nonce + AES-256-GCM ciphertext and tag

Each record is about one second of audio, written and flushed as it fills, so a crash loses at
most the last second. Every record is authenticated together with the header and its own index,
so records cannot be edited, reordered, or moved between files without the read failing. A
closed file ends with an authenticated, empty end record; a file without one is reported as
truncated, so cutting whole seconds off the end is never read as a complete recording.

The key is 32 random bytes kept in the operating system's secure store (keyring: macOS
Keychain, Windows Credential Manager, Linux Secret Service), created on first use.
"""
import base64
import json
import os
import re
import struct
import threading
from datetime import datetime, timezone
from typing import Dict, Optional, Tuple

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

MAGIC = b"MMAUD1\n"
KEY_ID = "audio-key-v1"
SAMPLE_RATE = 16000
BYTES_PER_SECOND = SAMPLE_RATE * 2          # mono signed 16-bit
END_TAG = b"end"                            # in the AAD of the closing record only
MAX_RECORD = 1 << 24                        # refuse absurd lengths when reading
SAFE_NAME = re.compile(r"^[A-Za-z0-9_.-]{1,128}$")


class KeyStoreError(Exception):
    pass


class AudioIntegrityError(Exception):
    """The file was changed, damaged, or encrypted with a different key."""


# ---- keys ----------------------------------------------------------------------------------

class MemoryKeyStore:
    """For tests: never touches the real secure store."""

    def __init__(self, key: Optional[bytes] = None):
        self.key = key
        self.creations = 0

    def peek(self) -> Optional[bytes]:
        """The key if there is one. Never creates it."""
        return self.key

    def put(self, key: bytes) -> None:
        if len(key) != 32:
            raise KeyStoreError("a key must be 32 bytes")
        self.key = key

    def get_or_create(self) -> bytes:
        if self.key is None:
            self.key = AESGCM.generate_key(bit_length=256)
            self.creations += 1
        return self.key


class KeyringKeyStore:
    """The audio key in the OS secure store. Idempotent: an existing key is always reused, so
    running it twice never makes a second key that would orphan earlier recordings."""

    def __init__(self, service: str = "MeetingMind", account: str = KEY_ID, backend=None,
                 timeout_s: float = 120.0):
        self.service = service
        self.account = account
        self._backend = backend
        self.timeout_s = timeout_s    # long enough for a person to answer a Keychain prompt
        self._lock = threading.Lock()
        self._cached: Optional[bytes] = None

    def _keyring(self):
        if self._backend is None:
            import keyring
            self._backend = keyring
        return self._backend

    def _call(self, fn, *args):
        """Runs one secure-store call with a timeout: a Keychain prompt nobody answers must
        not hang MeetingMind. Not retried: a refusal or a prompt is not a passing glitch."""
        box = {}

        def work():
            try:
                box["value"] = fn(*args)
            except Exception as e:
                box["error"] = e
        worker = threading.Thread(target=work, daemon=True, name="keyring")
        worker.start()
        worker.join(self.timeout_s)
        if worker.is_alive():
            raise KeyStoreError("no answer from the secure store within %ss (a Keychain prompt "
                                "may be waiting)" % self.timeout_s)
        if "error" in box:
            raise box["error"]
        return box.get("value")

    def _read(self) -> Optional[bytes]:
        stored = self._call(self._keyring().get_password, self.service, self.account)
        if stored is None:
            return None
        key = base64.b64decode(stored)
        if len(key) != 32:
            raise KeyStoreError("the stored audio key is damaged (%d bytes)" % len(key))
        return key

    def peek(self) -> Optional[bytes]:
        """The key if the secure store has one. Never creates it, so asking is harmless."""
        with self._lock:
            if self._cached is not None:
                return self._cached
            try:
                key = self._read()
            except KeyStoreError:
                raise
            except Exception as e:
                raise KeyStoreError("cannot use the secure store for the audio key: %s" % e)
            self._cached = key
            return key

    def put(self, key: bytes) -> None:
        """Store this exact key (restoring from a recovery phrase). Written, then read back:
        whatever the secure store holds afterwards must be this key. Same key twice is a no-op."""
        if len(key) != 32:
            raise KeyStoreError("a key must be 32 bytes")
        with self._lock:
            try:
                if self._read() != key:
                    self._call(self._keyring().set_password, self.service, self.account,
                               base64.b64encode(key).decode("ascii"))
                    if self._read() != key:
                        raise KeyStoreError("the secure store did not keep the restored key")
            except KeyStoreError:
                raise
            except Exception as e:
                raise KeyStoreError("cannot use the secure store for the audio key: %s" % e)
            self._cached = key

    def get_or_create(self) -> bytes:
        with self._lock:
            if self._cached is not None:
                return self._cached
            try:
                key = self._read()
                if key is None:
                    self._call(
                        self._keyring().set_password, self.service, self.account,
                        base64.b64encode(AESGCM.generate_key(bit_length=256)).decode("ascii"))
                    key = self._read()   # read back: whatever is stored is the key
                if key is None:
                    raise KeyStoreError("the secure store did not keep the audio key")
            except KeyStoreError:
                raise
            except Exception as e:      # keyring backends raise their own error types
                raise KeyStoreError("cannot use the secure store for the audio key: %s" % e)
            self._cached = key
            return key


# ---- writing -------------------------------------------------------------------------------

def segment_path(audio_dir: str, meeting_id: str, source: str, segment: int) -> str:
    for name in (meeting_id, source):
        if not SAFE_NAME.match(name):
            raise ValueError("unsafe name for an audio path: %r" % name)
    return os.path.join(audio_dir, meeting_id, "%s-%03d.mma" % (source, segment))


def next_segment(audio_dir: str, meeting_id: str) -> int:
    """One number for all sources of one capture run; a restart after a crash gets a new one,
    so earlier audio is never overwritten."""
    folder = os.path.join(audio_dir, meeting_id)
    highest = 0
    if os.path.isdir(folder):
        for name in os.listdir(folder):
            m = re.match(r"^[a-z_]+-(\d+)\.mma$", name)
            if m:
                highest = max(highest, int(m.group(1)))
    return highest + 1


class EncryptedAudioWriter:
    def __init__(self, path: str, key: bytes, meeting_id: str, source: str, segment: int,
                 record_bytes: int = BYTES_PER_SECOND, clock=None):
        os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
        os.chmod(os.path.dirname(path), 0o700)
        # O_EXCL: a second writer for the same file fails instead of overwriting audio.
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        self._file = os.fdopen(fd, "wb")
        self.path = path
        self._aes = AESGCM(key)
        self._record_bytes = record_bytes
        self._pending = bytearray()
        self._index = 0
        self.bytes_written = 0
        now = clock.now() if clock else datetime.now(timezone.utc)
        header = {"version": 1, "meeting_id": meeting_id, "source": source,
                  "segment": segment, "sample_rate": SAMPLE_RATE, "channels": 1,
                  "format": "s16le", "key_id": KEY_ID, "created_at": now.isoformat()}
        self._header = json.dumps(header, sort_keys=True).encode("utf-8")
        self._file.write(MAGIC + struct.pack(">I", len(self._header)) + self._header)
        self._file.flush()
        self.closed = False

    def write(self, pcm: bytes) -> None:
        if self.closed:
            raise ValueError("write to a closed audio file")
        self._pending.extend(pcm)
        while len(self._pending) >= self._record_bytes:
            chunk = bytes(self._pending[:self._record_bytes])
            del self._pending[:self._record_bytes]
            self._seal(chunk)

    def _seal(self, chunk: bytes, end: bool = False) -> None:
        nonce = os.urandom(12)
        aad = self._header + struct.pack(">Q", self._index) + (END_TAG if end else b"")
        record = nonce + self._aes.encrypt(nonce, chunk, aad)
        self._file.write(struct.pack(">I", len(record)) + record)
        self._file.flush()
        os.fsync(self._file.fileno())
        self._index += 1
        self.bytes_written += len(chunk)

    def close(self) -> None:
        if self.closed:
            return
        try:
            if self._pending:
                self._seal(bytes(self._pending))
                self._pending.clear()
            self._seal(b"", end=True)
        finally:
            self._file.close()
            self.closed = True


# ---- reading -------------------------------------------------------------------------------

def read_audio(path: str, key: bytes) -> Tuple[Dict, bytes, bool]:
    """Returns (header, pcm, truncated). truncated is True when the file has no end record:
    a crash, or records cut off the end. Every complete record is still returned. Anything
    else wrong raises AudioIntegrityError."""
    aes = AESGCM(key)
    with open(path, "rb") as f:
        data = f.read()
    if not data.startswith(MAGIC) or len(data) < len(MAGIC) + 4:
        raise AudioIntegrityError("not a MeetingMind audio file: %s" % path)
    pos = len(MAGIC)
    (hlen,) = struct.unpack(">I", data[pos:pos + 4])
    pos += 4
    header_bytes = data[pos:pos + hlen]
    if len(header_bytes) != hlen:
        raise AudioIntegrityError("audio file header is cut off: %s" % path)
    try:
        header = json.loads(header_bytes.decode("utf-8"))
    except ValueError:
        raise AudioIntegrityError("audio file header is damaged: %s" % path)
    pos += hlen
    pcm = bytearray()
    index = 0
    ended = False
    while pos < len(data):
        if ended:
            raise AudioIntegrityError("data after the end record")
        if pos + 4 > len(data):
            break
        (rlen,) = struct.unpack(">I", data[pos:pos + 4])
        if rlen < 12 + 16 or rlen > MAX_RECORD:
            raise AudioIntegrityError("audio record %d has a bad length" % index)
        if pos + 4 + rlen > len(data):
            break
        record = data[pos + 4:pos + 4 + rlen]
        aad = header_bytes + struct.pack(">Q", index)
        try:
            pcm.extend(aes.decrypt(record[:12], record[12:], aad))
        except InvalidTag:
            try:
                if aes.decrypt(record[:12], record[12:], aad + END_TAG) != b"":
                    raise InvalidTag()
                ended = True
            except InvalidTag:
                raise AudioIntegrityError(
                    "audio record %d failed its check: changed, reordered or wrong key" % index)
        pos += 4 + rlen
        index += 1
    return header, bytes(pcm), not ended


def write_wav(pcm: bytes, out_path: str, sample_rate: int = SAMPLE_RATE) -> None:
    """Plain audio for a person to listen to. The output is NOT encrypted."""
    import wave
    with wave.open(out_path, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(sample_rate)
        w.writeframes(pcm)
