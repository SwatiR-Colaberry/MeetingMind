"""Should the microphone be kept right now? Ask Discord (STORY-L08).

`DiscordMute.keep_mic()` is True only when Discord has just said we are neither muted nor
deafened. Muted, deafened, not yet known, Discord closed, sign-in refused: all False.

This talks to Discord's local interface and only reads. It never asks for approval (that
opens a pop-up in Discord; discord_auth does it, once): it needs a sign-in token from `get_token`, and without one the
answer stays False. Tokens and names are never logged.
"""
import json
import os
import socket
import struct
import sys
import tempfile
import threading
import time
import uuid
from typing import Callable, Optional

HANDSHAKE, FRAME, CLOSE, PING, PONG = range(5)
MAX_MESSAGE = 1 << 20
MUTED = "muted or deafened in Discord"       # a normal state, not a failure to read
NOT_READ = "not read yet"                     # just started: the real reason follows


class Unavailable(Exception):
    """The mute state cannot be read; the message says why."""


class DiscordMute:
    def __init__(self, client_id: str, get_token: Callable[[], Optional[str]],
                 socket_dir: Optional[str] = None, io_timeout_s: float = 3.0,
                 ask_every_s: float = 1.0, stale_after_s: float = 4.0,
                 retry_delays_s=(1.0, 2.0, 4.0, 8.0, 16.0, 30.0), log=None):
        self.client_id = client_id
        self.get_token = get_token
        self.socket_dir = socket_dir or tempfile.gettempdir()
        self.io_timeout_s = io_timeout_s
        self.ask_every_s = ask_every_s
        self.stale_after_s = stale_after_s
        self.retry_delays_s = tuple(retry_delays_s)   # the last one is the cap between tries
        self.log = log or sys.stderr
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread = None
        self._muted = None            # True / False, or None for "cannot tell"
        self._heard_at = 0.0
        self._reason = NOT_READ

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop = threading.Event()
        self._unknown(NOT_READ)
        self._thread = threading.Thread(target=self._run, args=(self._stop,), daemon=True,
                                        name="mm-discord-mute")
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(self.io_timeout_s * 2 + 1)
        self._unknown("stopped")

    def keep_mic(self) -> bool:
        return self.state()[0]

    def state(self):
        """(keep the mic?, why) — "why" is safe to show and to log."""
        with self._lock:
            if self._muted is None:
                return False, self._reason
            if time.monotonic() - self._heard_at > self.stale_after_s:
                return False, "Discord has stopped answering"
            if self._muted:
                return False, MUTED
            return True, "not muted in Discord"

    def _unknown(self, reason: str) -> None:
        with self._lock:
            self._muted, self._reason = None, reason

    def _heard(self, data) -> bool:
        mute, deaf = data.get("mute"), data.get("deaf")
        if not isinstance(mute, bool) or not isinstance(deaf, bool):
            return False
        with self._lock:
            self._muted, self._heard_at = mute or deaf, time.monotonic()
        return True

    def _run(self, stop) -> None:
        failures, last_logged = 0, None
        while not stop.is_set():
            sock = None
            try:
                sock = self._connect()
                self._sign_in(sock)
                failures, last_logged = 0, None
                self._watch(sock, stop)
            except Exception as e:      # anything unexpected must also mean "do not keep"
                reason = str(e) if isinstance(e, Unavailable) else \
                    "reading Discord failed (%s)" % type(e).__name__
                self._unknown(reason)
                if reason != last_logged:       # once per problem, not once per retry
                    print("[MeetingMind] microphone not kept: %s" % reason, file=self.log)
                    last_logged = reason
            finally:
                if sock is not None:
                    sock.close()
            stop.wait(self.retry_delays_s[min(failures, len(self.retry_delays_s) - 1)])
            failures += 1

    def _connect(self):
        for n in range(10):
            sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            sock.settimeout(self.io_timeout_s)
            try:
                sock.connect(os.path.join(self.socket_dir, "discord-ipc-%d" % n))
                return sock
            except OSError:
                sock.close()        # try the next number; none at all is reported below
        raise Unavailable("Discord is not running")

    def _sign_in(self, sock) -> None:
        token = self.get_token()
        if not token:
            raise Unavailable("not signed in to Discord")
        self._handshake(sock)
        self._ask(sock, "AUTHENTICATE", {"access_token": token})
        self._ask(sock, "SUBSCRIBE", evt="VOICE_SETTINGS_UPDATE")

    def _handshake(self, sock) -> None:
        self._send(sock, HANDSHAKE, {"v": 1, "client_id": self.client_id})
        ready = self._receive(sock, self.io_timeout_s)
        if not ready or ready.get("evt") != "READY":
            raise Unavailable("Discord did not accept the connection")

    def _watch(self, sock, stop) -> None:
        next_ask = 0.0
        while not stop.is_set():
            if time.monotonic() >= next_ask:
                if not self._heard(self._ask(sock, "GET_VOICE_SETTINGS")):
                    raise Unavailable("Discord did not say whether you are muted")
                next_ask = time.monotonic() + self.ask_every_s
            message = self._receive(sock, 0.1)
            if message and not self._notice(message):
                next_ask = 0.0          # a notice without the two flags: ask at once

    def _notice(self, message) -> bool:
        """Take in a change notice. False if it is one but did not carry the state."""
        if message.get("evt") != "VOICE_SETTINGS_UPDATE":
            return True
        return self._heard(message.get("data") or {})

    def _ask(self, sock, cmd: str, args=None, evt: Optional[str] = None,
             wait_s: Optional[float] = None) -> dict:
        nonce = str(uuid.uuid4())
        message = {"cmd": cmd, "args": args or {}, "nonce": nonce}
        if evt:
            message["evt"] = evt
        self._send(sock, FRAME, message)
        deadline = time.monotonic() + (wait_s or self.io_timeout_s)
        while time.monotonic() < deadline:
            reply = self._receive(sock, max(0.01, deadline - time.monotonic()))
            if reply is None:
                continue
            if reply.get("nonce") != nonce:
                self._notice(reply)     # the next answer corrects anything this one missed
                continue
            if reply.get("evt") == "ERROR":
                code = (reply.get("data") or {}).get("code")
                raise Unavailable("Discord refused %s (code %s)" % (cmd, code))
            return reply.get("data") or {}
        raise Unavailable("Discord did not answer %s" % cmd)

    def _send(self, sock, op: int, payload) -> None:
        body = json.dumps(payload).encode()
        sock.settimeout(self.io_timeout_s)
        sock.sendall(struct.pack("<II", op, len(body)) + body)

    def _receive(self, sock, wait: float):
        """The next message, or None if none starts within `wait` seconds."""
        sock.settimeout(wait)
        try:
            first = sock.recv(1)
        except socket.timeout:
            return None
        if not first:
            raise Unavailable("Discord closed the connection")
        sock.settimeout(self.io_timeout_s)
        op, size = struct.unpack("<II", first + self._read(sock, 7))
        if size > MAX_MESSAGE:
            raise Unavailable("Discord sent a message too large to read")
        payload = json.loads(self._read(sock, size))
        if op == CLOSE:
            raise Unavailable("Discord refused the connection (code %s)" % payload.get("code"))
        if op == PING:
            self._send(sock, PONG, payload)
            return None
        return payload

    def _read(self, sock, size: int) -> bytes:
        data = b""
        while len(data) < size:
            part = sock.recv(size - len(data))
            if not part:
                raise Unavailable("Discord closed the connection")
            data += part
        return data
