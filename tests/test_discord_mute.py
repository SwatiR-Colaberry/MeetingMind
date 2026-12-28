"""STORY-L08: reading mute and deafen from a fake Discord."""
import io
import json
import os
import shutil
import socket
import struct
import tempfile
import threading
import time
import unittest

from meetingmind.discord_mute import CLOSE, FRAME, DiscordMute

TOKEN = "secret-token-value"


class FakeDiscord:
    def __init__(self, folder):
        self.mute, self.deaf = False, False
        self.refuse_sign_in = self.silent = False
        self.connections = 0
        self.clients = []
        self.path = os.path.join(folder, "discord-ipc-0")
        self.server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.server.bind(self.path)
        self.server.listen(5)
        self.lock = threading.Lock()
        threading.Thread(target=self._accept, daemon=True).start()

    def _accept(self):
        while True:
            try:
                client, _ = self.server.accept()
            except OSError:
                return      # closed by the test
            self.connections += 1
            self.clients.append(client)
            threading.Thread(target=self._serve, args=(client,), daemon=True).start()

    def send(self, client, payload, op=FRAME):
        body = json.dumps(payload).encode()
        with self.lock:
            client.sendall(struct.pack("<II", op, len(body)) + body)

    def _serve(self, client):
        try:
            while True:
                head = client.recv(8, socket.MSG_WAITALL)
                if len(head) < 8:
                    return
                op, size = struct.unpack("<II", head)
                message = json.loads(client.recv(size, socket.MSG_WAITALL))
                if self.silent:
                    continue
                if op != FRAME:
                    self.send(client, {"evt": "READY"})
                    continue
                reply = {"nonce": message["nonce"],
                         "data": {"mute": self.mute, "deaf": self.deaf}}
                if message["cmd"] == "AUTHENTICATE" and self.refuse_sign_in:
                    reply.update(evt="ERROR", data={"code": 4009})
                self.send(client, reply)
        except OSError:
            return          # the test or the client closed the connection

    def notify(self, mute, deaf):
        self.mute, self.deaf = mute, deaf
        self.send(self.clients[-1], {"evt": "VOICE_SETTINGS_UPDATE",
                                     "data": {"mute": mute, "deaf": deaf}})

    def close(self):
        self.server.close()
        for client in self.clients:
            client.close()
        if os.path.exists(self.path):
            os.remove(self.path)


def wait_for(check, seconds=3.0):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if check():
            return True
        time.sleep(0.01)
    return False


class DiscordMuteTests(unittest.TestCase):
    def setUp(self):
        # A short path: a Unix socket's path may be at most 104 characters on macOS.
        self.folder = tempfile.mkdtemp(dir="/tmp")
        self.addCleanup(shutil.rmtree, self.folder, True)
        self.log = io.StringIO()
        self.discord = FakeDiscord(self.folder)
        self.addCleanup(self.discord.close)

    def reader(self, **kw):
        kw.setdefault("get_token", lambda: TOKEN)
        kw.setdefault("ask_every_s", 0.05)
        mute = DiscordMute("1", socket_dir=self.folder, io_timeout_s=0.5,
                           retry_delays_s=(0.05,), log=self.log, **kw)
        self.addCleanup(mute.stop)
        mute.start()
        return mute

    def test_keeps_the_mic_only_while_neither_muted_nor_deafened(self):
        mute = self.reader(ask_every_s=60, stale_after_s=60)    # notices alone
        self.assertTrue(wait_for(mute.keep_mic))
        for muted, deafened, keep in ((True, False, False), (False, False, True),
                                      (False, True, False), (True, True, False),
                                      (False, False, True)):
            self.discord.notify(muted, deafened)
            self.assertTrue(wait_for(lambda: mute.keep_mic() == keep), (muted, deafened))

    def test_already_muted_at_start_is_never_kept(self):
        self.discord.mute = True
        mute = self.reader()
        self.assertFalse(mute.keep_mic())
        self.assertTrue(wait_for(lambda: mute.state()[1] == "muted or deafened in Discord"))
        self.assertFalse(mute.keep_mic())

    def test_not_kept_when_discord_closes_and_kept_again_when_it_returns(self):
        mute = self.reader()
        self.assertTrue(wait_for(mute.keep_mic))
        self.discord.close()
        self.assertTrue(wait_for(lambda: not mute.keep_mic()))
        self.assertTrue(wait_for(lambda: mute.state()[1] == "Discord is not running"))
        self.discord = FakeDiscord(self.folder)
        self.addCleanup(self.discord.close)
        self.assertTrue(wait_for(mute.keep_mic))

    def test_refused_sign_in_is_not_kept_logged_once_without_the_token(self):
        self.discord.refuse_sign_in = True
        mute = self.reader()
        self.assertTrue(wait_for(lambda: self.discord.connections >= 3))
        self.assertFalse(mute.keep_mic())
        self.assertEqual(self.log.getvalue().count("code 4009"), 1)
        self.assertNotIn(TOKEN, self.log.getvalue())

    def test_no_token_is_not_kept(self):
        mute = self.reader(get_token=lambda: None)
        self.assertTrue(wait_for(lambda: mute.state() == (False, "not signed in to Discord")))

    def test_a_silent_discord_is_not_kept(self):
        mute = self.reader(stale_after_s=0.2)
        self.assertTrue(wait_for(mute.keep_mic))
        self.discord.silent = True
        self.assertTrue(wait_for(lambda: not mute.keep_mic(), 1.0))

    def test_a_closing_message_and_an_answer_without_flags_are_not_kept(self):
        mute = self.reader()
        self.assertTrue(wait_for(mute.keep_mic))
        self.discord.mute = None
        self.assertTrue(wait_for(lambda: not mute.keep_mic()))
        self.discord.mute = False
        self.assertTrue(wait_for(mute.keep_mic))
        self.discord.silent = True
        self.discord.send(self.discord.clients[-1], {"code": 4000}, op=CLOSE)
        self.assertTrue(wait_for(lambda: "code 4000" in self.log.getvalue()))
        self.assertFalse(mute.keep_mic())

    def test_stopped_is_not_kept(self):
        mute = self.reader()
        self.assertTrue(wait_for(mute.keep_mic))
        mute.stop()
        self.assertEqual(mute.state(), (False, "stopped"))


if __name__ == "__main__":
    unittest.main()
