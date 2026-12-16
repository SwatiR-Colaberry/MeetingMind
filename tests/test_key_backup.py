"""STORY-L03 step 2: show the recovery key once, on screen only.
Run with: python3 -m unittest discover -s tests -p test_key_backup.py"""
import base64
import io
import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from meetingmind import audio_store as A  # noqa: E402
from meetingmind import key_backup as B  # noqa: E402
from meetingmind import transcript as T  # noqa: E402
from meetingmind.audio_store import MemoryKeyStore  # noqa: E402
from meetingmind.clock import FakeClock  # noqa: E402
from meetingmind.store import Store  # noqa: E402

KEY = bytes(range(32))


class Screen(io.StringIO):
    """A terminal: a person is looking at it."""
    def isatty(self):
        return True


class Keyboard(io.StringIO):
    def isatty(self):
        return True


class PhraseTests(unittest.TestCase):
    def test_a_key_becomes_a_phrase_and_back(self):
        phrase = B.encode(KEY)
        self.assertTrue(phrase.startswith("MM1-"))
        self.assertEqual(B.decode(phrase), KEY)

    def test_the_phrase_is_easy_to_copy_by_hand(self):
        groups = B.encode(KEY).split("-")
        self.assertEqual(groups[0], "MM1")
        self.assertTrue(all(len(g) == 4 for g in groups[1:]))
        self.assertNotRegex("".join(groups[1:]), "[0189]")   # nothing to mix up with O, I, B or g

    def test_case_and_spacing_do_not_matter_when_typed_back(self):
        phrase = B.encode(KEY)
        self.assertEqual(B.decode(phrase.lower().replace("-", " ")), KEY)

    def test_a_mistyped_character_is_caught_by_the_checksum(self):
        phrase = B.encode(KEY)
        i = len(phrase) - 3
        wrong = phrase[:i] + ("B" if phrase[i] != "B" else "C") + phrase[i + 1:]
        with self.assertRaises(B.KeyBackupError):
            B.decode(wrong)

    def test_a_short_a_long_or_foreign_phrase_is_refused(self):
        phrase = B.encode(KEY)
        for bad in (phrase[:-5], phrase + "-AAAA", "MM2" + phrase[3:], "", "hello world"):
            with self.subTest(bad=bad[:20]):
                with self.assertRaises(B.KeyBackupError):
                    B.decode(bad)


class ShowTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.audio = os.path.join(self.dir, "audio")
        self.store = Store(os.path.join(self.dir, "m.db"), FakeClock())
        self.addCleanup(self.store.close)
        self.keys = MemoryKeyStore(KEY)
        self.addCleanup(T.set_key_store, T._KEY_STORE)
        T.set_key_store(self.keys)
        self.mid = self.store.detect_meeting("zoom", "call-b")[0]["id"]

    def save_files(self):
        T.save(T.transcript_path(self.dir, self.mid), self.mid,
               [T.make_segment("microphone", 0, 1000, "made-up words")], self.store)

    def show(self, keys=None, out=None, inp=None):
        out = out if out is not None else Screen()
        inp = inp if inp is not None else Keyboard("\n")
        code = B.show(self.dir, self.audio, keys or self.keys, self.store, out, inp)
        return code, out

    def test_the_phrase_is_shown_once_with_a_warning_then_the_screen_is_cleared(self):
        self.save_files()
        code, out = self.show()
        text = out.getvalue()
        self.assertEqual(code, 0)
        self.assertIn(B.encode(KEY), text)
        self.assertIn("screen", text.lower())                 # the warning about screen sharing
        self.assertTrue(text.rstrip().endswith("\033[H"))     # cleared after Enter
        self.assertLess(text.index(B.encode(KEY)), text.index("\033[2J"))

    def test_the_screen_is_cleared_even_if_waiting_for_enter_is_interrupted(self):
        """Review finding: Ctrl+C or end-of-input at the wait left the key on screen."""
        self.save_files()

        class Interrupted(Keyboard):
            def readline(self, *a):
                raise KeyboardInterrupt
        out = Screen()
        with self.assertRaises(KeyboardInterrupt):
            B.show(self.dir, self.audio, self.keys, self.store, out, Interrupted())
        self.assertTrue(out.getvalue().rstrip().endswith("\033[H"))

    def test_it_refuses_when_the_output_is_not_a_terminal(self):
        code, out = self.show(out=io.StringIO())              # e.g. redirected into a file
        self.assertEqual(code, 1)
        self.assertNotIn(B.encode(KEY), out.getvalue())

    def test_it_refuses_without_a_person_at_the_keyboard(self):
        code, out = self.show(inp=io.StringIO("\n"))
        self.assertEqual(code, 1)
        self.assertNotIn(B.encode(KEY), out.getvalue())

    def test_there_is_nothing_to_back_up_when_no_key_exists(self):
        empty = MemoryKeyStore()
        code, out = self.show(keys=empty)
        self.assertEqual(code, 1)
        self.assertEqual(empty.creations, 0)
        self.assertEqual(self.store.entries(None, "key.backup_shown"), [])

    def test_it_will_not_back_up_a_key_that_does_not_open_the_saved_files(self):
        self.save_files()
        other = MemoryKeyStore()
        other.get_or_create()                                  # a different, newer key
        code, out = self.show(keys=other)
        self.assertEqual(code, 1)
        self.assertNotIn(B.encode(other.key), out.getvalue())
        self.assertEqual(self.store.entries(None, "key.backup_shown"), [])

    def test_the_audit_trail_records_that_it_was_shown_but_never_the_key(self):
        self.save_files()
        self.show()
        self.show()
        lines = self.store.entries(None, "key.backup_shown")
        self.assertEqual(len(lines), 2)                        # each showing is its own event
        text = json.dumps(self.store.entries())
        for form in (KEY.hex(), base64.b64encode(KEY).decode(), B.encode(KEY),
                     B.encode(KEY).replace("-", "")):
            self.assertNotIn(form, text)

    def test_the_key_is_written_to_no_file_in_the_data_folder(self):
        self.save_files()
        self.show()
        forms = [KEY, base64.b64encode(KEY), B.encode(KEY).encode(),
                 B.encode(KEY).replace("-", "").encode()]
        for root, _, names in os.walk(self.dir):
            for name in names:
                data = open(os.path.join(root, name), "rb").read()
                for form in forms:
                    self.assertNotIn(form, data, name)


class RestoreTests(unittest.TestCase):
    """STORY-L03 step 3: put the key back from the recovery phrase."""
    OTHER = bytes(range(100, 132))

    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.audio = os.path.join(self.dir, "audio")
        self.store = Store(os.path.join(self.dir, "m.db"), FakeClock())
        self.addCleanup(self.store.close)
        self.addCleanup(T.set_key_store, T._KEY_STORE)
        self.mid = self.store.detect_meeting("zoom", "call-r")[0]["id"]

    def save_file(self, key=KEY):
        T.set_key_store(MemoryKeyStore(key))
        T.save(T.transcript_path(self.dir, self.mid), self.mid,
               [T.make_segment("microphone", 0, 1000, "made-up words")], self.store)

    def restore(self, phrase, keys, replace=False, tty=True):
        out = Screen()
        inp = Keyboard() if tty else io.StringIO()
        code = B.restore(self.dir, self.audio, keys, self.store, out, inp,
                         lambda: phrase, replace)
        return code, out.getvalue()

    def test_the_key_comes_back_and_opens_the_saved_file(self):
        self.save_file()
        keys = MemoryKeyStore()                       # a fresh Mac: no key
        code, text = self.restore(B.encode(KEY), keys)
        self.assertEqual(code, 0)
        self.assertEqual(keys.peek(), KEY)
        self.assertIn("opens", text)

    def test_a_phrase_that_does_not_open_the_saved_files_is_refused_and_nothing_is_written(self):
        self.save_file()
        keys = MemoryKeyStore()
        code, _ = self.restore(B.encode(self.OTHER), keys)
        self.assertEqual(code, 1)
        self.assertIsNone(keys.peek())

    def test_a_mistyped_phrase_is_refused(self):
        self.save_file()
        keys = MemoryKeyStore()
        bad = B.encode(KEY)[:-1] + ("A" if B.encode(KEY)[-1] != "A" else "B")
        code, _ = self.restore(bad, keys)
        self.assertEqual(code, 1)
        self.assertIsNone(keys.peek())

    def test_an_existing_different_key_is_not_replaced_unless_told(self):
        self.save_file()
        keys = MemoryKeyStore(self.OTHER)
        code, _ = self.restore(B.encode(KEY), keys)
        self.assertEqual(code, 1)
        self.assertEqual(keys.peek(), self.OTHER)
        code, _ = self.restore(B.encode(KEY), keys, replace=True)
        self.assertEqual(code, 0)
        self.assertEqual(keys.peek(), KEY)

    def test_running_it_twice_is_harmless(self):
        self.save_file()
        keys = MemoryKeyStore()
        self.restore(B.encode(KEY), keys)
        code, text = self.restore(B.encode(KEY), keys)
        self.assertEqual(code, 0)
        self.assertEqual(keys.peek(), KEY)
        self.assertIn("already", text)

    def test_with_no_saved_files_it_restores_and_says_it_could_not_check(self):
        keys = MemoryKeyStore()
        code, text = self.restore(B.encode(KEY), keys)
        self.assertEqual(code, 0)
        self.assertEqual(keys.peek(), KEY)
        self.assertIn("not checked", text)

    def test_the_phrase_is_only_asked_for_at_a_keyboard(self):
        self.save_file()
        keys = MemoryKeyStore()
        code, _ = self.restore(B.encode(KEY), keys, tty=False)
        self.assertEqual(code, 1)
        self.assertIsNone(keys.peek())

    def test_the_phrase_never_reaches_the_audit_trail_or_any_file(self):
        self.save_file()
        keys = MemoryKeyStore()
        self.restore(B.encode(KEY), keys)
        phrase = B.encode(KEY).replace("-", "")[3:]
        for root, _d, files in os.walk(self.dir):
            for f in files:
                blob = open(os.path.join(root, f), "rb").read()
                self.assertNotIn(phrase.encode(), blob)
                self.assertNotIn(KEY, blob)
        n = self.store._conn.execute(
            "select count(*) from audit_entries where event='key.restored'").fetchone()[0]
        self.assertEqual(n, 1)

    def test_a_failed_write_to_the_keychain_is_not_audited_as_restored(self):
        """Review finding: the audit said key.restored ok even when the Keychain refused."""
        self.save_file()

        class Locked(MemoryKeyStore):
            def put(self, key):
                raise A.KeyStoreError("the Keychain is locked")
        with self.assertRaises(A.KeyStoreError):
            self.restore(B.encode(KEY), Locked())
        self.assertEqual(self.store.entries(None, "key.restored"), [])


class PutTests(unittest.TestCase):
    def test_keyring_put_writes_reads_back_and_refuses_a_bad_length(self):
        class Fake:
            def __init__(self): self.v = {}
            def get_password(self, s, a): return self.v.get((s, a))
            def set_password(self, s, a, p): self.v[(s, a)] = p
        ks = A.KeyringKeyStore(backend=Fake())
        ks.put(KEY)
        self.assertEqual(ks.peek(), KEY)
        with self.assertRaises(A.KeyStoreError):
            ks.put(b"short")


class KeychainFailureTests(unittest.TestCase):
    """The Keychain is locked or a prompt is not answered: a clear message, nothing changed."""
    def setUp(self):
        self.dir = tempfile.mkdtemp()

    class Args:
        replace = False

    def broken(self):
        class Broken:
            def peek(self):
                raise A.KeyStoreError("no answer from the secure store within 1s")

            def put(self, key):
                raise A.KeyStoreError("locked")
        return Broken()

    def test_status_backup_and_restore_fail_clearly_when_the_keychain_cannot_be_read(self):
        from contextlib import redirect_stderr
        from meetingmind import runner
        self.Args.data_dir = self.dir
        for call in (lambda: runner.cmd_key_status(self.Args, keystore=self.broken()),
                     lambda: runner.cmd_key_backup(self.Args, keystore=self.broken()),
                     lambda: runner.cmd_key_restore(self.Args, keystore=self.broken(),
                                                    ask=lambda: B.encode(KEY))):
            err = io.StringIO()
            with redirect_stderr(err):
                code = call()
            self.assertEqual(code, 1)
            self.assertIn("[MeetingMind]", err.getvalue())

    def test_keyring_put_that_does_not_stick_is_an_error_and_a_hung_prompt_times_out(self):
        class Forgetful:
            def get_password(self, s, a): return None
            def set_password(self, s, a, p): pass
        with self.assertRaises(A.KeyStoreError):
            A.KeyringKeyStore(backend=Forgetful()).put(KEY)

        import time

        class Hung:
            def get_password(self, s, a):
                time.sleep(5)
        with self.assertRaises(A.KeyStoreError):
            A.KeyringKeyStore(backend=Hung(), timeout_s=0.2).peek()


class NothingLeavesTheComputerTests(unittest.TestCase):
    def test_the_key_modules_import_nothing_that_can_reach_the_network(self):
        import re
        banned = re.compile(r"^\s*(import|from)\s+(socket|http|urllib|requests|ssl|smtplib|ftplib)\b",
                            re.M)
        for name in ("key_status.py", "key_backup.py"):
            path = os.path.join(os.path.dirname(__file__), "..", "meetingmind", name)
            with open(path) as f:
                self.assertIsNone(banned.search(f.read()), name)


if __name__ == "__main__":
    unittest.main()
