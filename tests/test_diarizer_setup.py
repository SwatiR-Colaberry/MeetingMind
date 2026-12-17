"""STORY-L02: say whether the diarizer is installed and is the one we tested. Never downloads."""
import hashlib
import os
import re
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from meetingmind import diarizer, diarizer_setup  # noqa: E402

CONTENT = {"segmentation.onnx": b"seg model", "embedding.onnx": b"emb model"}


def sha(b):
    return hashlib.sha256(b).hexdigest()


class Base(unittest.TestCase):
    def setUp(self):
        self._t = tempfile.TemporaryDirectory()
        self.addCleanup(self._t.cleanup)
        self.data = self._t.name
        pins = {n: dict(diarizer_setup.MODELS[n], sha256=sha(CONTENT[n])) for n in CONTENT}
        p = mock.patch.object(diarizer_setup, "MODELS", pins)
        p.start()
        self.addCleanup(p.stop)

    def put_models(self, **override):
        os.makedirs(diarizer.models_dir(self.data), exist_ok=True)
        for n, b in CONTENT.items():
            Path(diarizer.models_dir(self.data), n).write_bytes(override.get(n, b))

    def put_python(self, prints, code=0):
        py = diarizer.program_python(self.data)
        os.makedirs(os.path.dirname(py), exist_ok=True)
        Path(py).write_text("#!/bin/sh\necho '%s'\nexit %d\n" % (prints, code))
        os.chmod(py, 0o755)


class Models(Base):
    def test_ok_missing_and_wrong_are_told_apart(self):
        self.put_models(**{"embedding.onnx": b"changed"})
        os.remove(os.path.join(diarizer.models_dir(self.data), "segmentation.onnx"))
        self.assertEqual(diarizer_setup.check_models(self.data),
                         {"segmentation.onnx": "missing", "embedding.onnx": "wrong"})
        self.put_models()
        self.assertEqual(set(diarizer_setup.check_models(self.data).values()), {"ok"})

    def test_a_folder_where_a_model_should_be_is_wrong_not_a_crash(self):
        os.makedirs(os.path.join(diarizer.models_dir(self.data), "embedding.onnx"))
        self.assertEqual(diarizer_setup.check_models(self.data)["embedding.onnx"], "wrong")


class Packages(Base):
    def test_no_environment_is_missing(self):
        self.assertEqual(diarizer_setup.check_packages(self.data), "missing")

    def test_the_tested_versions_are_ok(self):
        self.put_python("2.0.4 2.0.2")
        self.assertEqual(diarizer_setup.check_packages(self.data), "ok")

    def test_other_versions_are_named(self):
        self.put_python("2.1.0 2.0.2")
        self.assertIn("2.1.0", diarizer_setup.check_packages(self.data))

    def test_packages_not_installed_is_said(self):
        self.put_python("", code=1)
        self.assertIn("not installed", diarizer_setup.check_packages(self.data))


class Report(Base):
    def make_ready(self):
        self.put_models()
        self.put_python("2.0.4 2.0.2")

    def test_ready_when_everything_matches(self):
        self.make_ready()
        s = diarizer_setup.status(self.data)
        self.assertTrue(s["ready"])
        self.assertIn("Ready.", diarizer_setup.report(self.data))

    def test_not_ready_when_one_thing_is_wrong(self):
        self.make_ready()
        self.put_models(**{"segmentation.onnx": b"x"})
        self.assertFalse(diarizer_setup.status(self.data)["ready"])
        self.assertNotIn("Ready.", diarizer_setup.report(self.data))

    def test_the_report_says_nothing_is_downloaded_and_shows_where_from(self):
        text = diarizer_setup.report(self.data)
        self.assertIn("never downloads anything", text)
        self.assertIn("scripts/install_diarizer.sh", text)
        for m in diarizer_setup.MODELS.values():
            self.assertIn(m["url"], text)
        self.assertIn("stay marked \"Remote\"", text)

    def test_looking_makes_no_network_call_and_changes_no_file(self):
        self.put_models()
        before = sorted(os.listdir(diarizer.models_dir(self.data)))
        with mock.patch("socket.socket", side_effect=AssertionError("network used")):
            diarizer_setup.report(self.data)
        self.assertEqual(sorted(os.listdir(diarizer.models_dir(self.data))), before)

    def test_the_command_exits_1_when_not_ready_and_prints_the_report(self):
        p = subprocess.run([sys.executable, "-m", "meetingmind", "--data-dir", self.data,
                            "diarizer-setup"], cwd=str(ROOT), stdout=subprocess.PIPE,
                           stderr=subprocess.PIPE, timeout=60)
        self.assertEqual(p.returncode, 1, p.stderr.decode()[-300:])
        self.assertIn("Not ready", p.stdout.decode())


class Pins(unittest.TestCase):
    """The install script and this module must pin the same things."""
    def setUp(self):
        self.script = (ROOT / "scripts" / "install_diarizer.sh").read_text()

    def test_script_pins_match_the_module(self):
        hashes = dict(re.findall(r'^(SEG|EMB)_SHA="([0-9a-f]{64})"', self.script, re.M))
        self.assertEqual(hashes["SEG"], self._pin("segmentation.onnx"))
        self.assertEqual(hashes["EMB"], self._pin("embedding.onnx"))
        urls = dict(re.findall(r'^(SEG|EMB)_URL="([^"]+)"', self.script, re.M))
        self.assertEqual(urls["SEG"], self._real("segmentation.onnx")["url"])
        self.assertEqual(urls["EMB"], self._real("embedding.onnx")["url"])
        for pkg, ver in diarizer_setup.PACKAGES.items():
            self.assertIn("%s==%s" % (pkg, ver), self.script)

    def _real(self, name):
        return diarizer_setup.MODELS[name]

    def _pin(self, name):
        return self._real(name)["sha256"]

    def test_script_is_valid_and_safe_to_run_twice(self):
        subprocess.run(["bash", "-n", str(ROOT / "scripts" / "install_diarizer.sh")], check=True)
        self.assertTrue(os.stat(ROOT / "scripts" / "install_diarizer.sh").st_mode & stat.S_IXUSR)
        self.assertIn("set -euo pipefail", self.script)
        self.assertIn("not installed", self.script)       # refuses a file that fails its pin


if __name__ == "__main__":
    unittest.main()
