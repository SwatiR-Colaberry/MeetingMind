"""STORY-L08: sign in to Discord once, keep it in the Keychain, renew without asking."""
import argparse
import contextlib
import io
import json
import os
import shutil
import tempfile
import unittest
from unittest import mock

from meetingmind import discord_auth, runner
from meetingmind.clock import SystemClock
from meetingmind.discord_auth import SecretStore, SignIn
from meetingmind.discord_mute import DiscordMute, Unavailable
from meetingmind.store import Store

from tests.test_discord_mute import FakeDiscord

SECRET = "the-client-secret"
NOW = 1000000.0
WEEK = 7 * 24 * 3600


class Keychain:
    def __init__(self):
        self.items = {}

    def get_password(self, service, account):
        return self.items.get((service, account))

    def set_password(self, service, account, value):
        self.items[(service, account)] = value


class Discord:
    """The token address: hands out numbered tokens, or fails as told."""

    def __init__(self, *failures):
        self.failures, self.forms = list(failures), []

    def __call__(self, form):
        self.forms.append(form)
        if self.failures:
            raise self.failures.pop(0)
        n = len(self.forms)
        return {"access_token": "access%d" % n, "refresh_token": "refresh%d" % n,
                "expires_in": WEEK}


def signed_in(post, expires_in):
    store = SecretStore(Keychain())
    store.save({"client_id": "id", "client_secret": SECRET, "access_token": "old",
                "refresh_token": "r0", "expires_at": NOW + expires_in})
    return SignIn(store, post, now=lambda: NOW, sleep=lambda s: None)


def down():
    return discord_auth._Retryable("could not reach Discord")


class GetTokenTest(unittest.TestCase):
    def test_not_signed_in_is_none_and_nothing_is_sent(self):
        post = Discord()
        self.assertIsNone(SignIn(SecretStore(Keychain()), post).get_token())
        self.assertEqual(post.forms, [])

    def test_a_fresh_token_is_used_without_sending_anything(self):
        post = Discord()
        self.assertEqual(signed_in(post, WEEK).get_token(), "old")
        self.assertEqual(post.forms, [])

    def test_an_old_token_is_renewed_once_and_kept(self):
        post = Discord()
        sign_in = signed_in(post, -1)
        self.assertEqual(sign_in.get_token(), "access1")
        self.assertEqual(sign_in.get_token(), "access1")
        self.assertEqual(len(post.forms), 1)
        self.assertEqual(sign_in.store.load()["refresh_token"], "refresh1")

    def test_renewal_is_retried_and_capped(self):
        post = Discord(down(), down(), down(), down())
        with self.assertRaises(Unavailable):
            signed_in(post, -1).get_token()
        self.assertEqual(len(post.forms), 3)

    def test_a_token_that_still_works_is_used_when_renewal_fails(self):
        self.assertEqual(signed_in(Discord(Unavailable("refused")), 60).get_token(), "old")

    def test_damaged_record_and_keychain_errors_do_not_show_the_value(self):
        keychain = Keychain()
        keychain.items[("MeetingMind", discord_auth.ACCOUNT)] = "not json " + SECRET
        with self.assertRaises(Unavailable) as caught:
            SecretStore(keychain).load()
        self.assertNotIn(SECRET, str(caught.exception))
        keychain.get_password = mock.Mock(side_effect=RuntimeError(SECRET))
        with self.assertRaises(Unavailable) as caught:
            SecretStore(keychain).load()
        self.assertNotIn(SECRET, str(caught.exception))


class SetupCommandTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(dir="/tmp")     # a Unix socket path must be short
        self.addCleanup(shutil.rmtree, self.dir, ignore_errors=True)
        self.discord = FakeDiscord(self.dir)
        self.addCleanup(self.discord.close)
        self.credentials = os.path.join(self.dir, "creds.json")
        with open(self.credentials, "w") as f:
            json.dump({"client_id": "id", "client_secret": SECRET}, f)
        self.post = Discord()
        self.sign_in = SignIn(SecretStore(Keychain()), self.post)

    def run_setup(self):
        def ipc(client_id, get_token):
            return DiscordMute(client_id, get_token, socket_dir=self.dir, io_timeout_s=1.0)
        args = argparse.Namespace(data_dir=self.dir, credentials=self.credentials, again=False)
        out = io.StringIO()
        with mock.patch.object(discord_auth, "DiscordMute", ipc), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            code = runner.cmd_discord_setup(args, self.sign_in)
        self.assertNotIn(SECRET, out.getvalue())
        return code

    def audit_lines(self):
        store = Store(os.path.join(self.dir, "meetingmind.db"), SystemClock())
        try:
            return store.entries(None, "discord.sign_in")
        finally:
            store.close()

    def test_setup_signs_in_once(self):
        # The fake answers AUTHORIZE like any command, so give it a code to answer with.
        send = self.discord.send
        self.discord.send = lambda client, payload, **kw: send(
            client, dict(payload, data=dict(payload.get("data") or {}, code="c1")), **kw)
        self.assertEqual(self.run_setup(), 0)
        self.assertEqual(self.run_setup(), 0)
        self.assertEqual([f["grant_type"] for f in self.post.forms], ["authorization_code"])
        self.assertEqual(self.sign_in.store.load()["access_token"], "access1")
        lines = self.audit_lines()
        self.assertEqual([e["status"] for e in lines], ["ok"])
        self.assertNotIn(SECRET, json.dumps(lines))

    def test_no_code_from_discord_stores_nothing(self):
        self.assertEqual(self.run_setup(), 1)
        self.assertEqual(self.sign_in.store.load(), {})
        self.assertEqual([e["status"] for e in self.audit_lines()], ["error"])


if __name__ == "__main__":
    unittest.main()
