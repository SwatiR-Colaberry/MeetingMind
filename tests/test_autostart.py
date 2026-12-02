"""Start at login (REQ-025): the LaunchAgent the 'autostart' command writes and removes.

Every test uses a temporary home folder, so the real ~/Library/LaunchAgents is never touched.
Run with: python3 -m unittest discover -s tests -q"""
import contextlib
import io
import os
import plistlib
import shutil
import stat
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from meetingmind import autostart  # noqa: E402
from meetingmind.clock import SystemClock  # noqa: E402
from meetingmind.runner import cmd_autostart  # noqa: E402
from meetingmind.store import Store  # noqa: E402


class _TempHome(unittest.TestCase):
    """A temp home with a fake built app and an audit store."""

    def setUp(self):
        self.home = tempfile.mkdtemp(prefix="mm-home-")
        self.addCleanup(shutil.rmtree, self.home, True)
        self.data = os.path.join(self.home, "data")
        os.makedirs(self.data)
        self.app = os.path.join(self.home, "MeetingMind.app")
        exe = os.path.join(self.app, autostart.APP_EXECUTABLE)
        os.makedirs(os.path.dirname(exe))
        with open(exe, "w") as f:
            f.write("#!/bin/sh\n")
        os.chmod(exe, 0o755)
        self.store = Store(os.path.join(self.data, "meetingmind.db"), SystemClock())
        self.addCleanup(self.store.close)

    def lines(self):
        return self.store.entries(event="settings.changed")


class AutostartTest(_TempHome):
    def test_on_writes_a_launchagent_that_starts_the_app_in_automatic_mode(self):
        self.assertTrue(autostart.enable(self.app, self.data, self.store, self.home))
        with open(autostart.plist_path(self.home), "rb") as f:
            plist = plistlib.load(f)
        self.assertEqual(plist["Label"], "com.meetingmind.agent")
        self.assertEqual(plist["ProgramArguments"],
                         [os.path.join(self.app, "Contents/MacOS/MeetingMind"),
                          "--startup", "automatic"])
        self.assertTrue(plist["RunAtLoad"])
        self.assertNotIn("KeepAlive", plist)        # quitting from the menu bar must stick
        self.assertEqual(autostart.status(self.home), (True, []))
        self.assertEqual(len(self.lines()), 1)
        self.assertEqual(self.lines()[0]["detail"],
                         {"setting": "autostart", "old": "off", "new": "on", "app": self.app})

    def test_on_twice_is_one_file_and_one_audit_line(self):
        autostart.enable(self.app, self.data, self.store, self.home)
        self.assertFalse(autostart.enable(self.app, self.data, self.store, self.home))
        self.assertEqual(os.listdir(os.path.dirname(autostart.plist_path(self.home))),
                         ["com.meetingmind.agent.plist"])     # no leftover .tmp
        self.assertEqual(len(self.lines()), 1)

    def test_off_removes_it_and_off_again_changes_nothing(self):
        autostart.enable(self.app, self.data, self.store, self.home)
        self.assertTrue(autostart.disable(self.store, self.home))
        self.assertFalse(os.path.exists(autostart.plist_path(self.home)))
        self.assertEqual(autostart.status(self.home), (False, []))
        self.assertFalse(autostart.disable(self.store, self.home))
        self.assertEqual([l["detail"]["new"] for l in self.lines()], ["on", "off"])

    def test_status_warns_when_the_app_it_starts_is_missing(self):
        autostart.enable(self.app, self.data, self.store, self.home)
        shutil.rmtree(self.app)
        enabled, problems = autostart.status(self.home)
        self.assertTrue(enabled)
        self.assertEqual(len(problems), 1)
        self.assertIn("missing", problems[0])

    def test_a_corrupt_launchagent_is_replaced_by_on(self):
        path = autostart.plist_path(self.home)
        os.makedirs(os.path.dirname(path))
        with open(path, "w") as f:
            f.write("not a plist")
        self.assertTrue(autostart.enable(self.app, self.data, self.store, self.home))
        self.assertEqual(autostart.status(self.home), (True, []))
        self.assertEqual(self.lines()[0]["detail"]["old"], "on")
        self.assertIn("replaced", self.lines()[0]["detail"])  # the repair is on record

    def test_a_leftover_temp_file_that_cannot_be_removed_is_reported(self):
        """The tidy-up after a failed write must not swallow its own error."""
        from unittest import mock
        with mock.patch("meetingmind.autostart.os.replace", side_effect=OSError("disk full")), \
                mock.patch("meetingmind.autostart.os.remove",
                           side_effect=PermissionError("tmp is locked")):
            with self.assertRaises(autostart.AutostartError) as e:
                autostart.enable(self.app, self.data, self.store, self.home)
        self.assertIn("disk full", str(e.exception))
        self.assertIn("tmp is locked", str(e.exception))

    @unittest.skipIf(os.geteuid() == 0, "root ignores folder permissions")
    def test_unwritable_launchagents_folder_fails_loudly_and_logs_nothing(self):
        folder = os.path.dirname(autostart.plist_path(self.home))
        os.makedirs(folder)
        os.chmod(folder, stat.S_IRUSR | stat.S_IXUSR)
        self.addCleanup(os.chmod, folder, 0o755)
        with self.assertRaises(autostart.AutostartError):
            autostart.enable(self.app, self.data, self.store, self.home)
        self.assertFalse(autostart.is_enabled(self.home))
        self.assertEqual(self.lines(), [])

    @unittest.skipIf(os.geteuid() == 0, "root ignores folder permissions")
    def test_off_that_cannot_delete_fails_loudly(self):
        autostart.enable(self.app, self.data, self.store, self.home)
        folder = os.path.dirname(autostart.plist_path(self.home))
        os.chmod(folder, stat.S_IRUSR | stat.S_IXUSR)
        self.addCleanup(os.chmod, folder, 0o755)
        with self.assertRaises(autostart.AutostartError):
            autostart.disable(self.store, self.home)
        self.assertTrue(autostart.is_enabled(self.home))
        self.assertEqual(len(self.lines()), 1)       # only the "on"


class AutostartCommandTest(_TempHome):
    """The CLI wrapper: exit codes and messages."""

    def run_cmd(self, action, app=None):
        a = SimpleNamespace(action=action, app=app or self.app, data_dir=self.data)
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = cmd_autostart(a, home=self.home)
        return code, out.getvalue(), err.getvalue()

    def test_on_off_status_through_the_command(self):
        code, out, _ = self.run_cmd("on")
        self.assertEqual(code, 0)
        self.assertIn("auto-start turned on", out)
        self.assertIn("start at login: on", out)
        self.assertIn("already on", self.run_cmd("on")[1])
        code, out, _ = self.run_cmd("off")
        self.assertEqual(code, 0)
        self.assertIn("start at login: off", out)

    def test_status_of_a_corrupt_launchagent_is_an_error_not_a_crash(self):
        path = autostart.plist_path(self.home)
        os.makedirs(os.path.dirname(path))
        with open(path, "w") as f:
            f.write("not a plist")
        code, out, err = self.run_cmd("status")
        self.assertEqual(code, 1)
        self.assertIn("cannot read", err)
        self.assertIn("autostart on", err)                # says how to repair it

    def test_command_exits_nonzero_when_the_app_is_missing(self):
        code, out, _ = self.run_cmd("on", app=os.path.join(self.home, "nowhere.app"))
        self.assertEqual(code, 1)
        self.assertIn("WARNING", out)

    @unittest.skipIf(os.geteuid() == 0, "root ignores folder permissions")
    def test_command_reports_a_failure_instead_of_success(self):
        folder = os.path.dirname(autostart.plist_path(self.home))
        os.makedirs(folder)
        os.chmod(folder, stat.S_IRUSR | stat.S_IXUSR)
        self.addCleanup(os.chmod, folder, 0o755)
        code, out, err = self.run_cmd("on")
        self.assertEqual(code, 1)
        self.assertIn("could not turn auto-start on", err)
        self.assertNotIn("turned on", out)


if __name__ == "__main__":
    unittest.main()
