"""STORY-L05: a new user is told once to back up the key.
Run with: python3 -m unittest discover -s tests -p test_key_reminder.py"""
import glob
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from meetingmind import key_backup as B  # noqa: E402
from meetingmind import key_reminder as R  # noqa: E402
from meetingmind.audio_store import MemoryKeyStore  # noqa: E402
from meetingmind.clock import FakeClock  # noqa: E402
from meetingmind.notify import Notifier  # noqa: E402
from meetingmind.store import Store  # noqa: E402

KEY = bytes(range(32))


class ReminderTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.store = Store(os.path.join(self.dir, "m.db"), FakeClock())
        self.outbox = os.path.join(self.dir, "outbox")
        self.keys = MemoryKeyStore(KEY)

    def notifier(self):
        return Notifier(self.store, self.outbox, log=open(os.devnull, "w"))

    def files(self):
        return glob.glob(os.path.join(self.outbox, "*.json"))

    def test_a_new_install_is_told_once(self):
        r = R.remind_if_needed(self.store, self.notifier(), self.keys)
        self.assertEqual(r["status"], "sent")
        self.assertEqual(len(self.files()), 1)

    def test_a_restart_does_not_repeat_it(self):
        R.remind_if_needed(self.store, self.notifier(), self.keys)
        for f in self.files():
            os.remove(f)                      # the app showed and removed it
        r = R.remind_if_needed(self.store, self.notifier(), self.keys)   # new process
        self.assertEqual(r["status"], "duplicate")
        self.assertEqual(self.files(), [])

    def test_no_reminder_once_a_phrase_has_been_shown(self):
        self.store.audit("key.backup_shown", "ok", None, {"format": B.PREFIX})
        r = R.remind_if_needed(self.store, self.notifier(), self.keys)
        self.assertEqual(r["status"], "backed_up")
        self.assertEqual(self.files(), [])

    def test_no_reminder_and_no_key_made_when_there_is_no_key(self):
        empty = MemoryKeyStore()
        r = R.remind_if_needed(self.store, self.notifier(), empty)
        self.assertEqual(r["status"], "no_key")
        self.assertEqual(empty.creations, 0)
        self.assertEqual(self.files(), [])

    def test_an_unreadable_key_store_is_reported_not_swallowed(self):
        class Broken:
            def peek(self):
                raise RuntimeError("keychain locked")
        import io
        log = io.StringIO()
        r = R.remind_if_needed(self.store, self.notifier(), Broken(), log=log)
        self.assertEqual(r["status"], "no_key")
        self.assertIn("keychain locked", log.getvalue())

    def test_the_notice_and_trail_never_hold_the_key_or_phrase(self):
        R.remind_if_needed(self.store, self.notifier(), self.keys)
        text = open(self.files()[0]).read() + repr(self.store.entries(None, None))
        self.assertNotIn(B.encode(KEY), text)
        self.assertNotIn("MM1-", text)

    def test_it_is_one_audit_line_marked_sent(self):
        R.remind_if_needed(self.store, self.notifier(), self.keys)
        lines = self.store.entries(None, "notification.sent")
        self.assertEqual([l["detail"]["type"] for l in lines], ["key_backup"])


class WatcherWiringTests(unittest.TestCase):
    def test_the_watcher_asks_after_the_key_exists_and_before_it_waits_for_calls(self):
        """Found in the close-out review: nothing proved the watcher calls the reminder, or when."""
        src = open(os.path.join(os.path.dirname(__file__), "..", "meetingmind", "runner.py")).read()
        a, b = src.index("capture.prepare()"), src.index("key_reminder.remind_if_needed(")
        c = src.index("open_calls = {m[\"platform\"]")
        self.assertTrue(a < b < c, "the reminder must run after prepare() (the key) and before the loop")
        self.assertIn("capture.keystore)", src[b:b + 200])      # peek-only: never makes a key


if __name__ == "__main__":
    unittest.main()
