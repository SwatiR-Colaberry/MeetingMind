"""Noise reduction and enhancement: meetingmind/audio_enhance.py (STORY-012)."""
import audioop
import contextlib
import io
import json
import math
import shutil
import struct
import subprocess
import tempfile
import unittest

from meetingmind import audio_enhance, runner, transcription_settings
from meetingmind.clock import SystemClock
from meetingmind.store import Store

from tests.test_echo_audio import noise, pcm

FFMPEG = audio_enhance.find_ffmpeg()
RATE = 16000


def voice(seconds, level):
    """A speech-like stand-in: a 300 Hz tone, on for half of every second."""
    return [int(level * math.sin(2 * math.pi * 300 * i / RATE)) if i % RATE < RATE // 2 else 0
            for i in range(int(RATE * seconds))]


def mix(a, b):
    return pcm([max(-32768, min(32767, x + y)) for x, y in zip(a, b)])


def rms(audio, start_s, end_s):
    return audioop.rms(audio[int(start_s * RATE) * 2:int(end_s * RATE) * 2], 2)


def fake(returncode=0, stdout=b"", stderr=b"", raises=None):
    def run(argv, **kw):
        if raises is not None:
            raise raises
        return subprocess.CompletedProcess(argv, returncode, stdout, stderr)
    return run


@unittest.skipUnless(FFMPEG, "ffmpeg is not installed")
class RealFfmpeg(unittest.TestCase):
    def test_noise_is_reduced_and_the_voice_is_kept_at_several_noise_levels(self):
        for level in (100, 500, 1500, 4000):
            with self.subTest(noise=level):
                audio = mix(voice(6, 8000), noise(1, 6, level))
                got = audio_enhance.process(audio, True, False)
                self.assertIsNone(got.failure)
                self.assertEqual(len(got.pcm), len(audio))
                # seconds 4.5 to 5 hold only noise, 4.0 to 4.5 the voice
                self.assertLess(rms(got.pcm, 4.6, 4.95), 0.4 * rms(audio, 4.6, 4.95))
                self.assertGreater(rms(got.pcm, 4.1, 4.4), 0.8 * rms(audio, 4.1, 4.4))

    def test_enhancement_makes_a_quiet_voice_louder(self):
        audio = pcm(voice(6, 1500))
        got = audio_enhance.process(audio, False, True)
        self.assertIsNone(got.failure)
        self.assertEqual(got.applied, audio_enhance.ENHANCE_FILTERS)
        self.assertGreater(rms(got.pcm, 4.1, 4.4), 1.5 * rms(audio, 4.1, 4.4))

    def test_enhancement_does_not_boost_quiet_background_like_speech(self):
        audio = mix([0] * RATE * 8 + voice(4, 3000), noise(1, 12, 200))   # -45 dB room
        got = audio_enhance.process(audio, False, True)
        self.assertIsNone(got.failure)
        self.assertLess(rms(got.pcm, 1, 3), 2 * rms(audio, 1, 3))

    def test_the_sound_is_not_shifted_in_time(self):
        audio = pcm([0] * RATE * 2 + voice(2, 8000))
        got = audio_enhance.process(audio, True, True)
        self.assertIsNone(got.failure)
        self.assertLess(rms(got.pcm, 1.9, 1.99), 200)
        self.assertGreater(rms(got.pcm, 2.01, 2.1), 2000)

    def test_loud_audio_is_not_clipped(self):
        audio = pcm(voice(6, 30000))
        got = audio_enhance.process(audio, True, True)
        self.assertIsNone(got.failure)
        self.assertEqual(audio_enhance.clipped_share(got.pcm), 0.0)


class Settings(unittest.TestCase):
    def test_each_setting_chooses_its_own_filters(self):
        self.assertEqual(audio_enhance.filters_for(False, False, -40), [])
        self.assertEqual(audio_enhance.filters_for(True, False, -40),
                         ["highpass=f=80", "afftdn=nr=12:nf=-37"])
        self.assertEqual(audio_enhance.filters_for(False, True, -40),
                         list(audio_enhance.ENHANCE_FILTERS))

    def test_the_noise_floor_follows_the_room_and_ignores_written_silence(self):
        room = pcm(noise(1, 2, 500))
        floor = audio_enhance.noise_floor_db(room)
        self.assertAlmostEqual(floor, -41, delta=2)
        self.assertEqual(audio_enhance.noise_floor_db(bytes(RATE * 2) + room), floor)
        self.assertEqual(audio_enhance.noise_floor_db(bytes(RATE * 2)), -80)

    def test_both_off_runs_nothing(self):
        audio = pcm(voice(1, 8000))
        got = audio_enhance.process(audio, False, False, run=fake(raises=AssertionError("ran")))
        self.assertEqual(got, (audio, (), None))


class SavedSettings(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="mm-ae-")
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.path = transcription_settings.settings_path(self.dir)
        self.store = Store(self.dir + "/meetingmind.db", SystemClock())
        self.addCleanup(self.store.close)

    def write(self, text):
        with open(self.path, "w") as f:
            f.write(text)

    def test_noise_reduction_is_on_and_enhancement_off_by_default(self):
        self.assertEqual(audio_enhance.load_settings(self.dir),
                         {"noise_reduction": True, "enhancement": False})

    def test_a_change_is_kept_logged_once_and_leaves_other_settings(self):
        self.write('{"transcription": {"model": "small"}}')
        save = lambda: audio_enhance.save_settings(self.dir, {"enhancement": True}, self.store)
        self.assertEqual(save(), ["enhancement"])
        self.assertEqual(save(), [])                    # again: nothing written or logged
        self.assertTrue(audio_enhance.load_settings(self.dir)["enhancement"])
        self.assertEqual(transcription_settings.load(self.dir)["model"], "small")
        lines = self.store.entries(event="settings.changed")
        self.assertEqual(len(lines), 1)

    def test_a_damaged_file_or_value_is_refused_and_not_overwritten(self):
        for text in ("{", "[]", '{"audio": {"enhancement": "yes"}}'):
            with self.subTest(text=text):
                self.write(text)
                with self.assertRaises(ValueError):
                    audio_enhance.save_settings(self.dir, {"enhancement": True}, self.store)
                with open(self.path) as f:
                    self.assertEqual(f.read(), text)

    def test_the_command_sets_and_shows_the_settings(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            runner.cmd_audio_settings(type("A", (), {"data_dir": self.dir,
                                                     "noise_reduction": "off",
                                                     "enhancement": None})())
        self.assertIn("noise reduction: off", out.getvalue())
        self.assertIn("enhancement: off", out.getvalue())
        self.assertFalse(audio_enhance.load_settings(self.dir)["noise_reduction"])


class Failures(unittest.TestCase):
    audio = pcm(voice(1, 8000))

    def failure(self, run):
        got = audio_enhance.process(self.audio, True, True, ffmpeg="ffmpeg", run=run)
        self.assertEqual((got.pcm, got.applied), (self.audio, ()))   # the original, unharmed
        return got.failure

    def test_ffmpeg_missing(self):
        previous = audio_enhance.find_ffmpeg
        audio_enhance.find_ffmpeg = lambda: None
        self.addCleanup(setattr, audio_enhance, "find_ffmpeg", previous)
        got = audio_enhance.process(self.audio, True, False)
        self.assertEqual(got, (self.audio, (), "ffmpeg is not installed"))

    def test_ffmpeg_fails(self):
        why = self.failure(fake(returncode=1, stderr=b"No such filter: 'afftdn'\n"))
        self.assertIn("exited 1: No such filter", why)

    def test_ffmpeg_hangs(self):
        why = self.failure(fake(raises=subprocess.TimeoutExpired("ffmpeg", 30)))
        self.assertIn("did not finish", why)

    def test_ffmpeg_cannot_start(self):
        self.assertIn("could not be started", self.failure(fake(raises=OSError("denied"))))

    def test_shorter_audio_is_refused(self):
        self.assertIn("different length", self.failure(fake(stdout=self.audio[:-2])))

    def test_clipped_audio_is_refused(self):
        loud = struct.pack("<h", 32767) * (len(self.audio) // 2)
        self.assertIn("clipped", self.failure(fake(stdout=loud)))


if __name__ == "__main__":
    unittest.main()
