"""STORY-L08: which recordings keep the microphone."""
import contextlib
import io
import unittest
from unittest import mock

from meetingmind import discord_auth, runner
from meetingmind.discord_mute import Unavailable


class MuteRuleTest(unittest.TestCase):
    def rule(self, platform, mic_only=False):
        with contextlib.redirect_stderr(io.StringIO()):
            return runner._mute_rule(platform, mic_only)

    def test_only_my_voice_is_not_checked(self):
        self.assertEqual(self.rule("other", mic_only=True), (None, None))

    def test_an_app_that_cannot_be_read_keeps_nothing(self):
        for platform in ("zoom", "meet", "other"):
            keep, follower = self.rule(platform)
            self.assertFalse(keep("m1"), platform)
            self.assertIsNone(follower)

    def test_detected_calls_keep_nothing(self):
        with mock.patch.object(runner.sys, "platform", "darwin"):
            self.assertFalse(runner._capture("/nowhere", "mmcapture").keep_mic("m1"))

    def test_a_discord_call_follows_discord(self):
        keep, follower = self.rule("discord")
        self.assertFalse(keep("m1"))            # nothing heard from Discord yet
        follower._heard({"mute": False, "deaf": False})
        self.assertTrue(keep("m1"))
        follower._heard({"mute": True, "deaf": False})
        self.assertFalse(keep("m1"))

    def test_the_client_id_comes_from_the_sign_in(self):
        sign_in = mock.Mock()
        sign_in.get_token.return_value = "token"
        sign_in.store.load.return_value = {"client_id": "abc"}
        with mock.patch.object(discord_auth, "SignIn", lambda: sign_in):
            _, follower = self.rule("discord")
        self.assertEqual(follower.get_token(), "token")
        self.assertEqual(follower.client_id, "abc")
        sign_in.get_token.side_effect = Unavailable("the Keychain could not be used")
        with self.assertRaises(Unavailable):     # the reader turns this into "not kept"
            follower.get_token()


if __name__ == "__main__":
    unittest.main()
