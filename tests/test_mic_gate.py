"""STORY-L08: capture saves silence in place of microphone audio that must not be kept."""
import io
import os
import tempfile
import unittest

from meetingmind.audio_store import read_audio, segment_path
from meetingmind.mac_capture import MacCapture, _Session

KEY = bytes(range(32))
SPEECH, OTHER = b"\x11\x22" * 1600, b"\x33\x44" * 1600
SILENCE = bytes(len(SPEECH))


class Keys:
    def get_or_create(self):
        return KEY


class MicGateTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.audio = tmp.name
        self.heard = []
        self.log = io.StringIO()

    def capture(self, keep_mic):
        return MacCapture(self.audio, Keys(), keep_mic=keep_mic, log=self.log,
                          on_audio=lambda m, source, pcm: self.heard.append((source, pcm)))

    def run_chunks(self, capture, chunks):
        """Feed (source, pcm) chunks as the helper would; return what reached each file."""
        s = _Session("m1", None, 1)
        for source, pcm in chunks:
            capture._on_audio(s, source, pcm)
        for w in s.writers.values():
            w.close()
        return {source: read_audio(segment_path(self.audio, "m1", source, 1), KEY)[1]
                for source in s.writers}

    def test_allowed_microphone_audio_is_kept(self):
        saved = self.run_chunks(self.capture(lambda m: True), [("microphone", SPEECH)])
        self.assertEqual(saved["microphone"], SPEECH)

    def test_no_check_keeps_the_microphone(self):
        saved = self.run_chunks(self.capture(None), [("microphone", SPEECH)])
        self.assertEqual(saved["microphone"], SPEECH)

    def test_refused_audio_is_silence_and_later_speech_stays_in_place(self):
        answers = iter([False, True])
        saved = self.run_chunks(self.capture(lambda m: next(answers)),
                                [("microphone", SPEECH), ("microphone", SPEECH)])
        self.assertEqual(saved["microphone"], SILENCE + SPEECH)
        self.assertEqual(self.heard, [("microphone", SILENCE), ("microphone", SPEECH)])

    def test_call_audio_is_never_checked_or_changed(self):
        asked = []
        saved = self.run_chunks(self.capture(lambda m: asked.append(m) or False),
                                [("system_audio", OTHER), ("microphone", SPEECH)])
        self.assertEqual(saved, {"system_audio": OTHER, "microphone": SILENCE})
        self.assertEqual(asked, ["m1"])

    def test_an_unclear_answer_is_not_kept(self):
        saved = self.run_chunks(self.capture(lambda m: None), [("microphone", SPEECH)])
        self.assertEqual(saved["microphone"], SILENCE)

    def test_a_failing_check_is_not_kept_and_is_logged_once(self):
        def broken(meeting_id):
            raise RuntimeError("secret detail")
        saved = self.run_chunks(self.capture(broken),
                                [("microphone", SPEECH), ("microphone", SPEECH)])
        self.assertEqual(saved["microphone"], SILENCE + SILENCE)
        self.assertEqual(self.log.getvalue().count("mute check failed"), 1)
        self.assertNotIn("secret detail", self.log.getvalue())


if __name__ == "__main__":
    unittest.main()
