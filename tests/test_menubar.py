"""STORY-002: the menu-bar app (native/macos/menubar.swift).

Builds MeetingMind.app into a temp folder and starts it with a fake watcher (a shell script in
place of python3), so nothing records. Checks the app shows its icon, passes the startup mode
to the watcher, runs only one copy, and stops the watcher when it quits.
Needs macOS with swiftc and a logged-in session (the menu bar); skipped otherwise.
Run with: python3 -m unittest discover -s tests -q"""
import json
import os
import plistlib
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent

# Stands in for python3. "-m meetingmind --data-dir D permissions ..." answers from the file
# $MM_TEST_PERMS (both granted if it does not exist), or fails if MM_TEST_PERMS_FAIL is set;
# with --request and MM_TEST_REQUEST_GRANTS set, it grants both (the user said yes).
# "data-processing" runs the real command, fails if MM_TEST_DP_FAIL is set, or prints nothing
# if MM_TEST_DP_EMPTY is set. "record" (Start recording in the menu) appends its arguments to
# $MM_TEST_ARGS.record and runs until SIGTERM ("TERM" appended; SIGUSR1/2 append "USR1"/"USR2"), or fails at once if
# MM_TEST_RECORD_FAIL is set. Anything else is the watcher.
GRANTED_JSON = '{"microphone": "granted", "system_audio": "granted"}'
FAKE_WATCHER = """#!/bin/sh
if [ "$5" = data-processing ]; then
  if [ -n "$MM_TEST_DP_FAIL" ]; then echo "data processing information is unavailable: test" >&2; exit 1; fi
  if [ -n "$MM_TEST_DP_EMPTY" ]; then exit 0; fi
  exec "%(python)s" "$@"
fi
if [ "$5" = permissions ]; then
  echo "$*" >> "$MM_TEST_ARGS.perms"
  case "$*" in
    *--request*) if [ -n "$MM_TEST_REQUEST_GRANTS" ]; then
                   echo '%(granted)s' > "$MM_TEST_PERMS"; fi ;;
  esac
  if [ -n "$MM_TEST_PERMS_FAIL" ]; then echo "cannot check permissions: test" >&2; exit 1; fi
  if [ -f "$MM_TEST_PERMS" ]; then cat "$MM_TEST_PERMS"; else echo '%(granted)s'; fi
  exit 0
fi
if [ "$5" = record ]; then
  echo "$*" >> "$MM_TEST_ARGS.record"
  if [ -n "$MM_TEST_RECORD_FAIL" ]; then echo "NOT RECORDING: permission missing: test" >&2; exit 1; fi
  trap 'echo TERM >> "$MM_TEST_ARGS.record"; exit 0' TERM
  trap 'echo USR1 >> "$MM_TEST_ARGS.record"' USR1
  trap 'echo USR2 >> "$MM_TEST_ARGS.record"' USR2
  while true; do sleep 0.1; done
fi
trap 'echo TERM >> "$MM_TEST_ARGS"; exit 0' TERM
echo "$@" > "$MM_TEST_ARGS"
while true; do sleep 0.1; done
""" % {"granted": GRANTED_JSON, "python": sys.executable}

# Stands in for "python3 -m meetingmind ... run --parent-pid N": the real run_loop and
# parent_check, with an engine and capture that do nothing.
LOOP_WATCHER = """#!%(python)s
import os, sys, threading
if "permissions" in sys.argv:
    print(%(granted)r)
    sys.exit(0)
sys.path.insert(0, %(repo)r)
from meetingmind.adapters import FakeCapture
from meetingmind.clock import FakeClock
from meetingmind.runner import parent_check, run_loop
from meetingmind.store import Store

class Idle:
    def tick(self): pass
    def shutdown(self): return []

out = os.environ["MM_TEST_ARGS"]
parent = int(sys.argv[sys.argv.index("--parent-pid") + 1])
with open(out, "w") as f:
    f.write("looping\\n")
run_loop(Idle(), FakeCapture(), Store(":memory:", FakeClock()), 0.1, threading.Event(),
         parent_alive=parent_check(parent))
with open(out, "a") as f:
    f.write("loop ended\\n")
"""


def wait_for(check, timeout=15.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if check():
            return True
        time.sleep(0.1)
    return False


@unittest.skipUnless(sys.platform == "darwin" and shutil.which("swiftc"), "needs macOS + swiftc")
class MenuBarAppTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.build = tempfile.mkdtemp(prefix="mm-menubar-build-")
        r = subprocess.run([str(REPO / "scripts" / "build_menubar.sh"), cls.build],
                           capture_output=True, text=True, timeout=300)
        if r.returncode != 0:
            raise AssertionError("build failed:\n" + r.stderr[-2000:])
        cls.app = os.path.join(cls.build, "MeetingMind.app")
        cls.exe = os.path.join(cls.app, "Contents", "MacOS", "MeetingMind")

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.build, True)

    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="mm-menubar-")
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.data = os.path.join(self.dir, "data")
        self.args_file = os.path.join(self.dir, "watcher-args")
        fake = os.path.join(self.dir, "fake-python")
        with open(fake, "w") as f:
            f.write(FAKE_WATCHER)
        os.chmod(fake, 0o755)
        self.env = dict(os.environ, MM_PYTHON=fake, MM_DATA_DIR=self.data,
                        MM_REPO=str(REPO), MM_TEST_ARGS=self.args_file,
                        MM_TEST_PERMS=os.path.join(self.dir, "perms.json"),
                        MM_NO_ALERTS="1")                   # never pop a window during tests
        self.log = os.path.join(self.data, "logs", "meetingmind.log")

    def start(self, *args):
        p = subprocess.Popen([self.exe] + list(args), env=self.env,
                             stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
        self.addCleanup(self.stop, p)
        return p

    @staticmethod
    def stop(p):
        if p.poll() is None:
            p.terminate()                                   # quit properly: stops the watcher
            try:
                p.wait(10)
            except subprocess.TimeoutExpired:
                p.kill()
                p.wait(5)
        if p.stderr:
            p.stderr.close()

    def log_text(self):
        try:
            with open(self.log) as f:
                return f.read()
        except FileNotFoundError:
            return ""

    def watcher_args(self):
        try:
            with open(self.args_file) as f:
                return f.read()
        except FileNotFoundError:
            return ""

    def test_bundle_is_a_menu_bar_app(self):
        with open(os.path.join(self.app, "Contents", "Info.plist"), "rb") as f:
            info = plistlib.load(f)
        self.assertTrue(info["LSUIElement"])                 # no Dock icon
        self.assertEqual(info["CFBundleIdentifier"], "com.meetingmind.app")
        self.assertEqual(info["MMRepoRoot"], str(REPO))
        self.assertIn("NSMicrophoneUsageDescription", info)
        self.assertIn("NSAudioCaptureUsageDescription", info)   # system audio, Q47
        self.assertEqual(info["LSMinimumSystemVersion"], "14.2")  # process taps

    def test_shows_icon_and_starts_the_watcher_in_automatic_mode(self):
        app = self.start("--startup", "automatic")
        self.assertTrue(wait_for(lambda: "menu bar icon shown (startup automatic)"
                                 in self.log_text()), self.log_text())
        self.assertTrue(wait_for(lambda: self.watcher_args()), self.log_text())
        self.assertEqual(self.watcher_args().split(),
                         ["-m", "meetingmind", "--data-dir", self.data,
                          "run", "--startup", "automatic", "--parent-pid", str(app.pid)])
        self.assertIsNone(app.poll())

    def test_opened_by_hand_is_manual(self):
        self.start()
        self.assertTrue(wait_for(lambda: self.watcher_args()), self.log_text())
        self.assertIn("--startup manual", self.watcher_args())

    def test_a_second_copy_exits_and_starts_no_second_watcher(self):
        first = self.start("--startup", "automatic")
        self.assertTrue(wait_for(lambda: "watcher started" in self.log_text()), self.log_text())
        second = self.start()
        self.assertEqual(second.wait(10), 0)
        self.assertIn("already running", self.log_text())
        # The running copy hears about it, so a double-click is never met with nothing.
        self.assertTrue(wait_for(lambda: "another launch was asked for" in self.log_text()),
                        self.log_text())
        self.assertEqual(self.log_text().count("watcher started"), 1)
        self.assertIsNone(first.poll())

    def test_quit_stops_the_watcher_first(self):
        app = self.start("--startup", "automatic")
        self.assertTrue(wait_for(lambda: self.watcher_args()), self.log_text())  # trap is set
        app.send_signal(signal.SIGTERM)                     # what launchd sends at logout
        self.assertEqual(app.wait(10), 0)
        self.assertIn("TERM", self.watcher_args())          # the watcher got to clean up
        self.assertIn("quit", self.log_text())

    def test_a_macos_quit_request_stops_the_watcher_first(self):
        """At logout macOS sends a quit Apple event, not SIGTERM. Sent here by process id
        (NSRunningApplication.terminate), so it reaches only this test build."""
        app = self.start("--startup", "automatic")
        self.assertTrue(wait_for(lambda: self.watcher_args()), self.log_text())
        self.assertTrue(wait_for(lambda: "icon" in self.log_text()), self.log_text())
        script = ('use framework "AppKit"\n'
                  'set a to current application\'s NSRunningApplication\'s '
                  'runningApplicationWithProcessIdentifier:%d\n'
                  'return a\'s terminate() as boolean' % app.pid)
        r = subprocess.run(["osascript", "-e", script], capture_output=True, text=True,
                           timeout=15)
        self.assertEqual(r.stdout.strip(), "true", r.stderr)  # the request was delivered
        self.assertEqual(app.wait(10), 0)
        self.assertIn("TERM", self.watcher_args())          # the watcher got to clean up
        self.assertIn("macOS asked MeetingMind to quit", self.log_text())
        self.assertIn("quit", self.log_text())

    # ---- permissions and the one-time message (step 6a) ------------------------------------

    def set_perms(self, microphone="granted", system_audio="granted"):
        with open(self.env["MM_TEST_PERMS"], "w") as f:
            f.write('{"microphone": "%s", "system_audio": "%s"}' % (microphone, system_audio))

    def test_missing_permissions_are_shown_not_hidden(self):
        self.set_perms(microphone="denied", system_audio="denied")
        self.start("--startup", "automatic")
        want = "status: Not recording: permissions missing (microphone, system audio)"
        self.assertTrue(wait_for(lambda: want in self.log_text()), self.log_text())
        self.assertNotIn("status: Watching for calls\n", self.log_text())  # not even briefly
        self.assertIn("status: Watching for calls; checking permissions", self.log_text())
        self.assertIn("permissions --json", open(self.args_file + ".perms").read())
        self.assertIn("run --startup automatic", self.watcher_args())  # still watching

    def test_all_granted_says_watching(self):
        self.start()
        self.assertTrue(wait_for(lambda: "permissions: all granted" in self.log_text()),
                        self.log_text())
        self.assertIn("status: Watching for calls", self.log_text())
        self.assertNotIn("Not recording", self.log_text())

    def test_a_permission_granted_later_is_noticed(self):
        self.set_perms(system_audio="denied")
        self.env["MM_PERMS_RECHECK_S"] = "0.3"
        self.start()
        self.assertTrue(wait_for(lambda: "missing (system audio)" in self.log_text()),
                        self.log_text())
        self.set_perms()                                    # allowed in System Settings
        self.assertTrue(wait_for(lambda: "permissions: all granted" in self.log_text()),
                        self.log_text())
        self.assertTrue(self.log_text().rstrip().endswith("status: Watching for calls")
                        or "status: Watching for calls" in
                        self.log_text().split("permissions: all granted")[1], self.log_text())

    def test_grant_permissions_asks_macos_and_updates_the_menu(self):
        self.set_perms(microphone="denied")
        self.env.update(MM_TEST_HOOKS="1", MM_TEST_REQUEST_GRANTS="1")
        app = self.start()
        self.assertTrue(wait_for(lambda: "missing (microphone)" in self.log_text()),
                        self.log_text())
        app.send_signal(signal.SIGUSR1)                     # "Grant permissions…"
        self.assertTrue(wait_for(lambda: "Grant permissions: all granted" in self.log_text()),
                        self.log_text())
        self.assertIn("permissions --request --json", open(self.args_file + ".perms").read())
        tail = self.log_text().split("Grant permissions chosen by the user")[1]
        self.assertIn("status: Watching for calls", tail)

    def test_grant_permissions_opens_settings_for_what_macos_will_not_ask_again(self):
        self.set_perms(microphone="denied")                 # the user said no before
        self.env["MM_TEST_HOOKS"] = "1"
        app = self.start()
        self.assertTrue(wait_for(lambda: "missing (microphone)" in self.log_text()),
                        self.log_text())
        app.send_signal(signal.SIGUSR1)
        self.assertTrue(wait_for(lambda: "System Settings not opened" in self.log_text()),
                        self.log_text())
        self.assertIn("still missing microphone; opening System Settings at microphone",
                      self.log_text())
        self.assertIn("Privacy_Microphone", self.log_text())

    # ---- Data processing… (STORY-005, REQ-067) ------------------------------------------------

    def choose_data_processing(self):
        self.env["MM_TEST_HOOKS"] = "1"
        app = self.start()
        self.assertTrue(wait_for(lambda: "watcher started" in self.log_text()), self.log_text())
        app.send_signal(signal.SIGUSR2)                     # "Data processing…"
        return app

    def test_data_processing_shows_the_local_and_external_list(self):
        self.choose_data_processing()
        self.assertTrue(wait_for(lambda: "data processing shown: MeetingMind data processing"
                                 in self.log_text()), self.log_text())
        self.assertIn("Data processing chosen by the user", self.log_text())
        self.assertNotIn("data processing unavailable", self.log_text())

    def test_data_processing_that_fails_says_so_and_is_not_blank(self):
        self.env["MM_TEST_DP_FAIL"] = "1"
        app = self.choose_data_processing()
        self.assertTrue(wait_for(lambda: "data processing unavailable: exit 1"
                                 in self.log_text()), self.log_text())
        self.assertIn("data processing information is unavailable: test", self.log_text())
        self.assertNotIn("data processing shown", self.log_text())
        self.assertIsNone(app.poll())                       # the app keeps working

    def test_an_empty_answer_counts_as_unavailable(self):
        self.env["MM_TEST_DP_EMPTY"] = "1"
        self.choose_data_processing()
        self.assertTrue(wait_for(lambda: "data processing unavailable: empty answer"
                                 in self.log_text()), self.log_text())

    def test_the_menu_has_a_data_processing_item(self):
        src = (REPO / "native" / "macos" / "menubar.swift").read_text()
        self.assertIn('menu.addItem(withTitle: "Data processing…", action: #selector('
                      'showDataProcessing)', src)

    def test_the_menu_has_a_back_up_my_key_item_that_only_opens_a_terminal(self):
        """STORY-L05: the phrase is shown by key-backup in Terminal; this app never handles it."""
        src = (REPO / "native" / "macos" / "menubar.swift").read_text()
        self.assertIn("Back up my key\u2026\", action: #selector(backUpKey)", src)
        body = src.split("@objc func backUpKey()", 1)[1].split("@objc func showDataProcessing", 1)[0]
        self.assertIn("key-backup", body)
        self.assertIn("/usr/bin/osascript", body)
        self.assertIn("could not open Terminal", body)          # a failure is said, not swallowed
        self.assertNotIn("MM1-", body)                           # the app never holds the phrase
        self.assertNotIn("standardInput", body)
        self.assertNotIn("Pipe()", body)                         # nothing reads key-backup's output

    def test_a_failed_check_is_logged_and_never_reported_as_granted(self):
        self.env["MM_TEST_PERMS_FAIL"] = "1"
        self.start()
        self.assertTrue(wait_for(lambda: "could not check permissions (exit 1)"
                                 in self.log_text()), self.log_text())
        self.assertNotIn("permissions: all granted", self.log_text())
        self.assertIn("status: Watching for calls; permissions unknown (see log)",
                      self.log_text())

    def test_the_menu_bar_message_is_shown_once(self):
        marker = os.path.join(self.data, "menubar-intro-shown")
        app = self.start()
        self.assertTrue(wait_for(lambda: "menu bar icon placement" in self.log_text()),
                        self.log_text())
        if "menu bar icon is visible" not in self.log_text():
            self.skipTest("the menu bar is too full here to show the icon")
        self.assertTrue(wait_for(lambda: "one-time menu bar message" in self.log_text()),
                        self.log_text())
        self.assertTrue(os.path.exists(marker))
        self.stop(app)
        first = self.log_text()
        app = self.start()
        self.assertTrue(wait_for(lambda: self.log_text().count("menu bar icon placement") == 2),
                        self.log_text())
        self.assertNotIn("one-time menu bar message", self.log_text()[len(first):])

    def test_the_app_still_works_while_the_menu_bar_message_is_open(self):
        """Found live: the message window blocked the main queue, so the permission answer
        (and a quit) waited until the user clicked OK. Shows a real window for about 1 s."""
        del self.env["MM_NO_ALERTS"]
        self.set_perms(microphone="denied")
        app = self.start()
        self.assertTrue(wait_for(lambda: "menu bar icon placement" in self.log_text()),
                        self.log_text())
        if "menu bar icon is visible" not in self.log_text():
            self.skipTest("the menu bar is too full here to show the icon")
        self.assertTrue(wait_for(lambda: "showing the one-time menu bar message"
                                 in self.log_text()), self.log_text())
        self.assertTrue(wait_for(lambda: "missing (microphone)" in self.log_text(), timeout=5),
                        self.log_text())                    # answered with the window open
        app.send_signal(signal.SIGTERM)
        self.assertEqual(app.wait(5), 0)                    # quits with the window open
        self.assertIn("TERM", self.watcher_args())

    def test_a_hidden_icon_does_not_use_up_the_menu_bar_message(self):
        self.env["MM_FORCE_ICON_HIDDEN"] = "1"
        self.start()
        self.assertTrue(wait_for(lambda: "icon is hidden" in self.log_text()), self.log_text())
        self.assertNotIn("one-time menu bar message", self.log_text())
        self.assertFalse(os.path.exists(os.path.join(self.data, "menubar-intro-shown")))

    def test_watcher_stops_by_itself_when_the_app_is_killed(self):
        """Guardrail: no icon, no watching. Uses the real run_loop and parent_check with a
        fake engine and capture, so nothing records."""
        fake = os.path.join(self.dir, "loop-python")
        with open(fake, "w") as f:
            f.write(LOOP_WATCHER % {"python": sys.executable, "repo": str(REPO),
                                   "granted": GRANTED_JSON})
        os.chmod(fake, 0o755)
        self.env["MM_PYTHON"] = fake
        app = self.start("--startup", "automatic")
        self.assertTrue(wait_for(lambda: "looping" in self.watcher_args()), self.log_text())
        app.kill()                                          # a crash: no chance to clean up
        app.wait(5)
        self.assertTrue(wait_for(lambda: "loop ended" in self.watcher_args(), timeout=10),
                        self.watcher_args() + self.log_text())
        self.assertIn("parent gone", self.log_text())

    def test_reports_whether_the_icon_is_visible(self):
        self.env["MM_NO_ALERTS"] = "1"
        self.start()
        self.assertTrue(wait_for(lambda: "menu bar icon is" in self.log_text()), self.log_text())
        # On a real logged-in Mac with room in the menu bar this is "visible"; either way the
        # app must say which, never stay silent.
        self.assertRegex(self.log_text(), r"menu bar icon is (visible|hidden)")
        self.assertRegex(self.log_text(), r"placement: frame x=-?\d+ .*image loaded")

    def test_a_hidden_icon_is_reported(self):
        self.env.update(MM_FORCE_ICON_HIDDEN="1", MM_NO_ALERTS="1")
        app = self.start()
        self.assertTrue(wait_for(lambda: "WARNING: menu bar icon is hidden" in self.log_text()),
                        self.log_text())
        self.assertIn("hidden-icon window not shown (MM_NO_ALERTS)", self.log_text())
        self.assertIsNone(app.poll())

    def test_unknown_startup_mode_is_refused(self):
        app = self.start("--startup", "boot")
        self.assertEqual(app.wait(10), 2)
        self.assertIn("manual or automatic", app.stderr.read().decode())
        self.assertEqual(self.watcher_args(), "")

    def test_a_watcher_that_cannot_start_is_reported_not_hidden(self):
        self.env["MM_PYTHON"] = os.path.join(self.dir, "no-such-python")
        app = self.start()
        self.assertTrue(wait_for(lambda: "could not start the watcher" in self.log_text()),
                        self.log_text())
        self.assertTrue(wait_for(lambda: "icon shows a warning" in self.log_text()))
        self.assertNotIn("restarting", self.log_text())    # retrying cannot help here
        self.assertIsNone(app.poll())                       # icon stays, saying it is not watching

    def write_fake(self, body):
        fake = os.path.join(self.dir, "fake-python")
        with open(fake, "w") as f:
            f.write("#!/bin/sh\n"                         # permission checks: all granted
                    "[ \"$5\" = permissions ] && { echo '%s'; exit 0; }\n" % GRANTED_JSON + body)
        os.chmod(fake, 0o755)

    def test_a_watcher_that_keeps_stopping_is_restarted_three_times_then_flagged(self):
        self.write_fake('echo started >> "$MM_TEST_ARGS"\nexit 1\n')
        self.env["MM_RESTART_DELAYS"] = "0.1,0.1,0.1"
        app = self.start()
        self.assertTrue(wait_for(lambda: "giving up after 3 restarts" in self.log_text()),
                        self.log_text())
        self.assertEqual(self.watcher_args().count("started"), 4)    # first run + 3 restarts
        self.assertIn("try 3 of 3", self.log_text())
        self.assertIn("icon shows a warning", self.log_text())
        time.sleep(0.5)
        self.assertEqual(self.watcher_args().count("started"), 4)    # and no more after that
        self.assertIsNone(app.poll())

    def test_a_watcher_that_stops_once_is_restarted_and_watching_again(self):
        flag = os.path.join(self.dir, "died-once")
        self.write_fake('if [ ! -e "%s" ]; then touch "%s"; exit 1; fi\n' % (flag, flag)
                        + FAKE_WATCHER.split("\n", 1)[1])
        self.env["MM_RESTART_DELAYS"] = "0.1,0.1,0.1"
        app = self.start()
        self.assertTrue(wait_for(lambda: self.watcher_args()), self.log_text())
        self.assertIn("try 1 of 3", self.log_text())
        self.assertEqual(self.log_text().count("watcher started"), 2)
        self.assertNotIn("giving up", self.log_text())
        self.assertIsNone(app.poll())

    # ---- STORY-003: notifications from the outbox ----------------------------------------

    def queue(self, kind, message, meeting_id=None):
        """Queues a notification exactly as the watcher does (meetingmind/notify.py)."""
        sys.path.insert(0, str(REPO))
        from meetingmind.clock import SystemClock
        from meetingmind.notify import Notifier, outbox_dir
        from meetingmind.store import Store
        store = Store(":memory:", SystemClock())
        try:
            result = Notifier(store, outbox_dir(self.data), log=open(os.devnull, "w")).show(
                meeting_id, kind, message)
        finally:
            store.close()
        self.assertEqual(result["status"], "sent")
        return os.path.join(outbox_dir(self.data), result["file"] + ".json")

    def test_a_queued_notification_is_shown_once_and_removed(self):
        self.start()
        self.assertTrue(wait_for(lambda: "watcher started" in self.log_text()), self.log_text())
        path = self.queue("detected", "MeetingMind detected a zoom call.")
        self.assertTrue(wait_for(lambda: not os.path.exists(path)), self.log_text())
        time.sleep(1.5)                                     # more polls: still shown only once
        self.assertEqual(self.log_text().count("notification shown: detected via private alert"),
                         1, self.log_text())

    def test_a_notification_queued_before_the_app_started_is_shown(self):
        path = self.queue("capture_lost", "Capture stopped.")
        self.start()
        self.assertTrue(wait_for(lambda: not os.path.exists(path)), self.log_text())
        self.assertIn("notification shown: capture_lost via private alert", self.log_text())

    def test_an_old_notification_is_expired_not_shown(self):
        path = self.queue("detected", "old")
        with open(path) as f:
            note = json.load(f)
        note["created_at"] = "2026-01-01T09:00:00.000Z"
        with open(path, "w") as f:
            json.dump(note, f)
        self.start()
        self.assertTrue(wait_for(lambda: not os.path.exists(path)), self.log_text())
        self.assertIn("notification expired, not shown: detected", self.log_text())
        self.assertNotIn("notification shown", self.log_text())

    def test_an_unreadable_notification_is_set_aside_not_looped(self):
        outbox = os.path.join(self.data, "notifications", "outbox")
        os.makedirs(outbox)
        bad = os.path.join(outbox, "broken.json")
        with open(bad, "w") as f:
            f.write("{not json")
        self.start()
        self.assertTrue(wait_for(lambda: not os.path.exists(bad)), self.log_text())
        self.assertTrue(os.path.exists(os.path.join(self.data, "notifications", "bad",
                                                    "broken.json")))
        time.sleep(1.5)
        self.assertEqual(self.log_text().count("notification file unreadable"), 1, self.log_text())

    def test_the_private_alert_is_drawn_and_the_app_keeps_working(self):
        del self.env["MM_NO_ALERTS"]
        self.env["MM_ALERT_SHOW_S"] = "0.5"                 # a brief banner on screen
        app = self.start()
        self.assertTrue(wait_for(lambda: "watcher started" in self.log_text()), self.log_text())
        first = self.queue("detected", "MeetingMind detected a zoom call. (test)")
        second = self.queue("capture_lost", "Capture stopped. (test)")
        self.assertTrue(wait_for(lambda: not os.path.exists(first) and not os.path.exists(second)),
                        self.log_text())
        self.assertIn("notification shown: detected via private alert\n", self.log_text())
        self.assertIn("notification shown: capture_lost via private alert\n", self.log_text())
        time.sleep(1.5)                                     # both banners shown in turn, then gone
        self.assertIsNone(app.poll())
        app.terminate()
        self.assertEqual(app.wait(10), 0)
        self.assertIn("quit", self.log_text())


    def test_transcript_ready_goes_to_a_macos_notification(self):
        self.start()
        path = self.queue("transcript_ready", "Your Zoom call transcript (2:00 PM) is ready.",
                          meeting_id="m-1")
        self.assertTrue(wait_for(lambda: not os.path.exists(path)), self.log_text())
        self.assertIn("notification shown: transcript_ready via macOS notification",
                      self.log_text())
        self.assertNotIn("via private alert", self.log_text())

    def test_notifications_turned_off_fall_back_to_the_private_alert(self):
        # Failure path: the transcript-ready notification fails to appear.
        self.env["MM_TEST_NOTIFY"] = "deny"
        self.start()
        path = self.queue("transcript_ready", "ready", meeting_id="m-1")
        self.assertTrue(wait_for(lambda: not os.path.exists(path)), self.log_text())
        text = self.log_text()
        self.assertIn("macOS notification failed (notifications turned off for MeetingMind "
                      "(test)); shown via private alert: transcript_ready", text)
        self.assertIn("notification shown: transcript_ready via private alert", text)
        self.assertEqual(text.count("notification shown: transcript_ready"), 1, text)

    def test_a_failing_macos_notification_falls_back_to_the_private_alert(self):
        self.env["MM_TEST_NOTIFY"] = "fail"
        self.start()
        path = self.queue("gap_reminder", "Not recorded: 2:38 PM\u20132:41 PM (paused)",
                          meeting_id="m-1")
        self.assertTrue(wait_for(lambda: not os.path.exists(path)), self.log_text())
        self.assertIn("macOS notification failed (test failure); shown via private alert: "
                      "gap_reminder", self.log_text())

    def test_the_first_notification_asks_without_waiting_and_is_not_a_failure(self):
        self.env["MM_TEST_NOTIFY"] = "notasked"
        self.start()
        path = self.queue("transcript_ready", "ready", meeting_id="m-1")
        self.assertTrue(wait_for(lambda: not os.path.exists(path)), self.log_text())
        text = self.log_text()
        self.assertIn("asked macOS for notification permission; shown via private alert this "
                      "time: transcript_ready", text)
        self.assertIn("notification shown: transcript_ready via private alert", text)
        self.assertNotIn("failed", text)
        self.assertEqual(text.count("notification shown: transcript_ready"), 1, text)

    def test_in_call_alerts_never_use_macos_notifications(self):
        self.env["MM_TEST_NOTIFY"] = "fail"                 # would show if they were tried
        self.start()
        path = self.queue("detected", "MeetingMind detected a zoom call.", meeting_id="m-1")
        self.assertTrue(wait_for(lambda: not os.path.exists(path)), self.log_text())
        self.assertIn("notification shown: detected via private alert", self.log_text())
        self.assertNotIn("macOS notification", self.log_text())


if __name__ == "__main__":
    unittest.main()
