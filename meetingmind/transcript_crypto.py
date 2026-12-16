"""Encrypt and decrypt a stored transcript (STORY-009, REQ-016).

A transcript is what people said, so it is written as AES-256-GCM, never as plain JSON:

    b"MMT1" | 12-byte random nonce | ciphertext + 16-byte tag

The meeting id is bound in as authenticated data, so a transcript file copied under another
meeting's name is refused, and any change to the bytes makes decryption fail. The key is the
same one the audio uses (audio_store.KeyringKeyStore: the OS secure store); this module never
creates, prints or logs a key. Nothing is ever passed through quietly: plain JSON given to
decrypt() is an error, and a wrong key or damaged file is a TranscriptCryptoError, never an
empty transcript.
"""
import os

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

MAGIC = b"MMT1"
NONCE_BYTES = 12
TAG_BYTES = 16


class TranscriptCryptoError(Exception):
    """The transcript could not be encrypted or decrypted: wrong key, damaged, or not ours."""


def _aad(meeting_id: str) -> bytes:
    return MAGIC + b"|" + meeting_id.encode("utf-8")


def is_encrypted(raw: bytes) -> bool:
    return raw[:len(MAGIC)] == MAGIC


def encrypt(key_store, meeting_id: str, plaintext: bytes) -> bytes:
    key = key_store.get_or_create()
    nonce = os.urandom(NONCE_BYTES)
    return MAGIC + nonce + AESGCM(key).encrypt(nonce, plaintext, _aad(meeting_id))


def decrypt(key_store, meeting_id: str, blob: bytes) -> bytes:
    if not is_encrypted(blob):
        raise TranscriptCryptoError("this transcript is not encrypted (or is not a MeetingMind "
                                    "transcript)")
    if len(blob) < len(MAGIC) + NONCE_BYTES + TAG_BYTES:
        raise TranscriptCryptoError("the encrypted transcript is truncated")
    nonce = blob[len(MAGIC):len(MAGIC) + NONCE_BYTES]
    try:
        return AESGCM(key_store.get_or_create()).decrypt(
            nonce, blob[len(MAGIC) + NONCE_BYTES:], _aad(meeting_id))
    except InvalidTag:
        raise TranscriptCryptoError("the transcript was changed, damaged, belongs to another "
                                    "meeting, or was encrypted with a different key")
