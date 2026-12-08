"""Choosing the on-device Whisper model, with fallback.

Run with: python3 -m unittest discover -s tests -q"""
import json
import os
import shutil
import sys
import tempfile
import unittest
import unittest.mock
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from meetingmind import transcription_settings as ts  # noqa: E402
from meetingmind.clock import SystemClock  # noqa: E402
from meetingmind.store import Store  # noqa: E402


class TranscriptionSettingsTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="mm-ts-")
        self.addCleanup(shutil.rmtree, self.dir, True)
        os.makedirs(ts.models_dir(self.dir))

    def download(self, *names):
        for m in ts.MODELS:
            if m["name"] in names:
                open(ts.model_path(self.dir, m), "wb").close()

    def order(self, pref=ts.AUTO, ram=16, gpu=True):
        return [m["name"] for m, _ in ts.candidates(self.dir, pref, ram, gpu)]

    def test_auto_prefers_large_on_a_gpu_machine_then_falls_back(self):
        self.download("large-v3-turbo", "small", "base")
        self.assertEqual(self.order(), ["large-v3-turbo", "small", "base"])

    def test_auto_skips_large_without_a_gpu_but_keeps_it_last(self):
        self.download("large-v3-turbo", "small")
        self.assertEqual(self.order(gpu=False), ["small", "large-v3-turbo"])

    def test_low_ram_machine_gets_base_first(self):
        self.download("large-v3-turbo", "small", "base")
        self.assertEqual(self.order(ram=2, gpu=False)[0], "base")

    def test_pinned_model_comes_first_while_downloaded(self):
        self.download("large-v3-turbo", "small")
        self.assertEqual(self.order(pref="small"), ["small", "large-v3-turbo"])
        self.assertEqual(self.order(pref="base"), ["large-v3-turbo", "small"])

    def test_nothing_downloaded_means_no_candidates(self):
        self.assertEqual(self.order(), [])
        self.assertIn("will use: nothing", ts.report(self.dir))

    def test_saving_a_model_is_audited_once(self):
        store = Store(":memory:", SystemClock())
        self.addCleanup(store.close)
        self.assertEqual(ts.load(self.dir)["model"], ts.AUTO)
        _, changed = ts.save_model(self.dir, "small", store)
        self.assertTrue(changed)
        _, changed = ts.save_model(self.dir, "small", store)
        self.assertFalse(changed)
        lines = store.entries(event="settings.changed")
        self.assertEqual(len(lines), 1)
        self.assertEqual(lines[0]["detail"],
                         {"setting": "transcription.model", "old": "auto", "new": "small"})
        self.assertEqual(ts.load(self.dir)["model"], "small")

    def test_unknown_model_is_refused_on_save_and_on_load(self):
        with self.assertRaises(ValueError):
            ts.save_model(self.dir, "huge")
        with open(ts.settings_path(self.dir), "w") as f:
            json.dump({"transcription": {"model": "huge"}}, f)
        with self.assertRaises(ValueError):
            ts.load(self.dir)

    def test_corrupt_settings_file_raises_rather_than_reverting(self):
        with open(ts.settings_path(self.dir), "w") as f:
            f.write("{not json")
        with self.assertRaises(ValueError):
            ts.load(self.dir)


if __name__ == "__main__":
    unittest.main()


class FindEngineTest(unittest.TestCase):
    """whisper-cli must be found when MeetingMind is started by the menu-bar app, whose PATH
    has no Homebrew folder (2026-12-08: a real meeting was recorded with no live transcript)."""

    APP_PATH = "/usr/bin:/bin:/usr/sbin:/sbin"      # what an app started from the Dock gets

    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="mm-engine-")
        self.addCleanup(shutil.rmtree, self.root, True)
        self.brew = self.make_engine("brew")
        self.env = unittest.mock.patch.dict(os.environ, {"PATH": self.APP_PATH})
        self.env.start()
        self.addCleanup(self.env.stop)

    def make_engine(self, folder):
        d = os.path.join(self.root, folder)
        os.makedirs(d)
        path = os.path.join(d, ts.ENGINE)
        with open(path, "w") as f:
            f.write("#!/bin/sh\n")
        os.chmod(path, 0o755)
        return d

    def test_found_in_the_install_folders_when_path_lacks_them(self):
        with unittest.mock.patch.object(ts, "INSTALL_DIRS", ("/nonexistent", self.brew)):
            self.assertEqual(ts.find_engine(), os.path.join(self.brew, ts.ENGINE))

    def test_path_wins_over_the_install_folders(self):
        own = self.make_engine("own")
        os.environ["PATH"] = own + os.pathsep + self.APP_PATH
        with unittest.mock.patch.object(ts, "INSTALL_DIRS", (self.brew,)):
            self.assertEqual(ts.find_engine(), os.path.join(own, ts.ENGINE))

    def test_not_installed_anywhere_is_none(self):
        with unittest.mock.patch.object(ts, "INSTALL_DIRS", ("/nonexistent",)):
            self.assertIsNone(ts.find_engine())

    def test_the_homebrew_folders_are_searched(self):
        self.assertIn("/opt/homebrew/bin", ts.INSTALL_DIRS)   # Apple Silicon
        self.assertIn("/usr/local/bin", ts.INSTALL_DIRS)      # Intel

    def test_the_live_transcript_uses_the_same_lookup(self):
        from meetingmind import live_session
        data = tempfile.mkdtemp(prefix="mm-live-", dir=self.root)
        with unittest.mock.patch.object(ts, "INSTALL_DIRS", ("/nonexistent",)):
            make = live_session.default_factory(data, lambda: None)
            with self.assertRaisesRegex(Exception, "whisper-cli not found"):
                make("m-1")
        with unittest.mock.patch.object(ts, "INSTALL_DIRS", (self.brew,)), \
                unittest.mock.patch.object(live_session.live_transcriber, "live_models",
                                           return_value=["base"]):
            make = live_session.default_factory(data, lambda: None)
            with unittest.mock.patch.object(live_session, "LiveTranscriber") as lt:
                make("m-1")
            self.assertEqual(lt.call_count, 1)
            self.assertEqual(lt.call_args[0][2].keywords["engine"],
                             os.path.join(self.brew, ts.ENGINE))
