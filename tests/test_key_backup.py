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


if __name__ == "__main__":
    unittest.main()
