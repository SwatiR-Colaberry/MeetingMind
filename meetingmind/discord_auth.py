"""Sign MeetingMind in to Discord once and keep the sign-in (STORY-L08).

`discord-setup` asks Discord to show its approval pop-up, once. The client secret and the
tokens are kept in the macOS Keychain, never in a file or a log. `get_token` gives DiscordMute
a token and renews it without asking again.

The only thing here that leaves this computer is the request to TOKEN_URL (sign-in and
renewal): client ID, client secret and a sign-in code or renewal token. See the data
processing list. Nothing about any call is sent.
"""
import json
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Callable, Dict, Optional

from .audio_store import KeyringKeyStore, KeyStoreError
from .discord_mute import DiscordMute, Unavailable

TOKEN_URL = "https://discord.com/api/oauth2/token"
REDIRECT_URI = "http://localhost"
SCOPES = ["rpc", "rpc.voice.read"]
ACCOUNT = "discord-sign-in"
RENEW_BEFORE_S = 24 * 3600          # renew a day before the token runs out
REQUEST_TIMEOUT_S = 10.0
RENEW_DELAYS_S = (1.0, 2.0)         # so three tries in all
APPROVE_TIMEOUT_S = 120.0


class SecretStore:
    """One JSON record in the Keychain: client_id, client_secret and, once approved,
    access_token, refresh_token, expires_at."""

    def __init__(self, backend=None, timeout_s: float = 120.0):
        self._keychain = KeyringKeyStore(account=ACCOUNT, backend=backend, timeout_s=timeout_s)

    def _call(self, name: str, *args):
        k = self._keychain
        try:
            return k._call(getattr(k._keyring(), name), k.service, k.account, *args)
        except KeyStoreError as e:
            raise Unavailable(str(e))
        except Exception as e:          # the type only: a message could carry the value
            raise Unavailable("the Keychain could not be used (%s)" % type(e).__name__)

    def load(self) -> Dict:
        stored = self._call("get_password")
        if stored is None:
            return {}
        try:
            record = json.loads(stored)
        except ValueError:
            record = None
        if not isinstance(record, dict):
            raise Unavailable("the stored Discord sign-in is damaged; run discord-setup --again")
        return record

    def save(self, record: Dict) -> None:
        self._call("set_password", json.dumps(record))


class SignIn:
    def __init__(self, store: Optional[SecretStore] = None, post: Callable = None,
                 now: Callable[[], float] = time.time, sleep: Callable[[float], None] = time.sleep):
        self.store = store or SecretStore()
        self.post = post or _post
        self.now, self.sleep = now, sleep
        self._lock = threading.Lock()       # two renewals at once would spend the token twice

    def get_token(self) -> Optional[str]:
        """A token that works now, or None when not signed in. Raises Unavailable when it has
        run out and cannot be renewed."""
        with self._lock:
            record = self.store.load()
            if not record.get("access_token"):
                return None
            left = record.get("expires_at", 0) - self.now()
            if left > RENEW_BEFORE_S:
                return record["access_token"]
            try:
                return self._renew(record)
            except Unavailable:
                if left > 0:                # still good: try the renewal again next time
                    return record["access_token"]
                raise

    def _renew(self, record: Dict) -> str:
        form = {"grant_type": "refresh_token", "refresh_token": record.get("refresh_token", ""),
                "client_id": record["client_id"], "client_secret": record["client_secret"]}
        for delay in RENEW_DELAYS_S + (None,):
            try:
                answer = self.post(form)
                break
            except _Retryable as e:
                if delay is None:
                    raise Unavailable(str(e))
                self.sleep(delay)
        return self._keep(record, answer)

    def _keep(self, record: Dict, answer: Dict) -> str:
        try:
            record = dict(record, access_token=answer["access_token"],
                          refresh_token=answer["refresh_token"],
                          expires_at=self.now() + float(answer["expires_in"]))
        except (KeyError, TypeError, ValueError):
            raise Unavailable("Discord's sign-in answer was incomplete")
        self.store.save(record)
        return record["access_token"]

    def approve(self, client_id: str, client_secret: str, ipc: Optional[DiscordMute] = None) -> None:
        """Show Discord's approval pop-up, then store the sign-in. Not retried: a person is
        answering, and the code it gives works once."""
        ipc = ipc or DiscordMute(client_id, lambda: None)
        sock = ipc._connect()
        try:
            ipc._handshake(sock)
            code = ipc._ask(sock, "AUTHORIZE", {"client_id": client_id, "scopes": SCOPES},
                            wait_s=APPROVE_TIMEOUT_S).get("code")
            if not code:
                raise Unavailable("Discord did not give a sign-in code")
            try:
                answer = self.post({"grant_type": "authorization_code", "code": code,
                                    "redirect_uri": REDIRECT_URI, "client_id": client_id,
                                    "client_secret": client_secret})
            except _Retryable as e:
                raise Unavailable(str(e))
            token = self._keep({"client_id": client_id, "client_secret": client_secret}, answer)
            ipc._ask(sock, "AUTHENTICATE", {"access_token": token})     # it really works
        finally:
            sock.close()


class _Retryable(Unavailable):
    """No answer, or Discord's side failed: asking again may work."""


def _post(form: Dict) -> Dict:
    request = urllib.request.Request(TOKEN_URL, data=urllib.parse.urlencode(form).encode(),
                                     headers={"User-Agent": "MeetingMind/1.0"})
    try:
        with urllib.request.urlopen(request, timeout=REQUEST_TIMEOUT_S) as response:
            return json.load(response)
    except urllib.error.HTTPError as e:
        kind = _Retryable if e.code >= 500 or e.code == 429 else Unavailable
        raise kind("Discord refused the sign-in (HTTP %d); if this continues, run "
                   "discord-setup --again" % e.code)
    except (OSError, ValueError) as e:
        raise _Retryable("could not reach Discord (%s)" % type(e).__name__)
