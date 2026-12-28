"""The data processing list (REQ-067): local versus external, and never misleading.

Run with: python3 -m unittest discover -s tests -q"""
import copy
import io
import json
import os
import re
import shutil
import sys
import tempfile
import unittest
from unittest import mock
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from meetingmind import data_processing as dp  # noqa: E402
from meetingmind import runner  # noqa: E402
from meetingmind import transcription_settings as ts  # noqa: E402
from meetingmind.clock import SystemClock  # noqa: E402
from meetingmind.store import Store  # noqa: E402

REPO = Path(__file__).resolve().parent.parent


class FlowListTest(unittest.TestCase):
    def test_transcripts_are_described_as_encrypted_because_they_are(self):
        """STORY-009: REQ-067, the list must not say 'not encrypted' about stored transcripts."""
        row = [f for f in dp.check() if f["id"] == "transcription"][0]
        self.assertIn("AES-256-GCM", row["protection"])
        self.assertNotIn("Not encrypted", row["protection"])

    def test_the_shipped_list_follows_the_rules(self):
        flows = dp.check()
        self.assertTrue({f["where"] for f in flows} <= {dp.LOCAL, dp.EXTERNAL})

    def test_only_the_discord_sign_in_sends_anything_off_this_computer(self):
        # If this fails, a built external flow was added: decide whether it is cloud processing.
        self.assertEqual([f["id"] for f in dp.FLOWS
                          if f["where"] == dp.EXTERNAL and f["status"] == dp.BUILT],
                         ["discord-sign-in"])
        self.assertTrue(dp.sends_anything())
        self.assertFalse(dp.cloud_available())      # signing in does not unlock allow-cloud

    NETWORK = re.compile(r"^\s*(import|from)\s+(urllib|requests|http|httpx|aiohttp|socket|"
                         r"ftplib|smtplib|websocket|websockets|grpc|boto3|openai|anthropic)\b",
                         re.M)

    # The one exception (decision Q46, docs/decisions/STORY-007-correction.md): the Meeting
    # Details page's server, which listens on 127.0.0.1 only and makes no outbound call. Only
    # these exact imports in this one file are allowed (urllib.parse only splits URL strings);
    # any client import there, e.g. http.client or urllib.request, still fails.
    LOCAL_SERVER = {"review_server.py": ("from http.server import BaseHTTPRequestHandler, "
                                         "HTTPServer",
                                         "from urllib.parse import parse_qs, urlsplit"),
                    # STORY-L08: talks to the Discord app on this computer over a Unix socket.
                    "discord_mute.py": ("import socket",),
                    # STORY-L08: the Discord sign-in, listed as "discord-sign-in".
                    "discord_auth.py": ("import urllib.error", "import urllib.parse",
                                        "import urllib.request")}

    def test_no_built_flow_claims_a_network_call_the_code_does_not_make(self):
        # The code has no network client. A built external flow would need one; this keeps
        # the list honest in the other direction too: "none leaves this computer" stays true.
        for path in (REPO / "meetingmind").glob("*.py"):
            text = path.read_text()
            for allowed in self.LOCAL_SERVER.get(path.name, ()):
                self.assertIn(allowed, text)
                text = text.replace(allowed, "")
            found = self.NETWORK.search(text)
            self.assertIsNone(found, "%s: %s" % (path.name, found and found.group(0)))

    def test_the_local_server_is_listed_and_binds_to_this_computer_only(self):
        flow = [f for f in dp.FLOWS if f["id"] == "transcript-review"]
        self.assertEqual([(f["where"], f["status"]) for f in flow], [(dp.LOCAL, dp.BUILT)])
        source = (REPO / "meetingmind" / "review_server.py").read_text()
        self.assertEqual(re.findall(r"super\(\).__init__\(\((.*?),", source), ['"127.0.0.1"'])

    def test_the_discord_reader_only_opens_local_sockets(self):
        source = (REPO / "meetingmind" / "discord_mute.py").read_text()
        self.assertEqual(re.findall(r"socket\.socket\((.*?)\)", source),
                         ["socket.AF_UNIX, socket.SOCK_STREAM"])
        self.assertNotRegex(source, r"AF_INET|create_connection|create_server")

    def test_the_discord_sign_in_has_one_destination(self):
        source = (REPO / "meetingmind" / "discord_auth.py").read_text()
        self.assertEqual(sorted(set(re.findall(r"https?://[^\s\"']+", source))),
                         ["http://localhost", "https://discord.com/api/oauth2/token"])

    def test_the_network_check_catches_every_import_form(self):
        for line in ("import urllib.request", "from urllib import request",
                     "from http.client import HTTPSConnection", "    import requests",
                     "import socket"):
            self.assertIsNotNone(self.NETWORK.search(line), line)
        self.assertIsNone(self.NETWORK.search("import subprocess"))

    def test_a_flow_without_a_destination_cannot_be_external(self):
        bad = copy.deepcopy(dp.FLOWS)
        bad[0].update(where=dp.EXTERNAL, destination=None)
        with self.assertRaisesRegex(dp.FlowError, "must name where the data goes"):
            dp.check(bad)

    def test_a_local_flow_cannot_name_a_destination(self):
        bad = copy.deepcopy(dp.FLOWS)
        bad[0]["destination"] = "somewhere"
        with self.assertRaisesRegex(dp.FlowError, "cannot have a destination"):
            dp.check(bad)

    def test_an_empty_protection_is_refused(self):
        bad = copy.deepcopy(dp.FLOWS)
        bad[0]["protection"] = "  "
        with self.assertRaisesRegex(dp.FlowError, "protection is empty"):
            dp.check(bad)

    def test_unknown_where_status_duplicates_and_missing_fields_are_refused(self):
        for change, msg in ((lambda f: f[0].update(where="cloud"), "where must be"),
                            (lambda f: f[0].update(status="maybe"), "status must be"),
                            (lambda f: f.append(dict(f[0])), "listed twice"),
                            (lambda f: f[0].pop("stored"), "missing stored")):
            bad = copy.deepcopy(dp.FLOWS)
            change(bad)
            with self.assertRaisesRegex(dp.FlowError, msg):
                dp.check(bad)


class ReportTest(unittest.TestCase):
    def test_report_separates_local_from_external_and_marks_planned(self):
        text = dp.report("/data")
        local = text.index("== Processed on this computer ==")
        external = text.index("== Sent to external services ==")
        self.assertLess(local, external)
        self.assertIn("Data leaving this computer today: YES", text)
        self.assertIn("Call audio", text[local:external])
        self.assertIn("cloud AI", text[external:])
        self.assertIn("[planned, not built]", text[external:])
        self.assertIn("<data dir> is /data\n", text)        # the folder, once
        self.assertEqual(text.count("/data"), 1)
        self.assertIn("stored:     <data dir>/audio/<meeting_id>/", text)

    def test_a_built_external_flow_is_announced_at_the_top(self):
        flows = copy.deepcopy(dp.FLOWS)
        flows[-1]["status"] = dp.BUILT
        self.assertIn("Data leaving this computer today: YES", dp.report("/d", flows))

    def test_the_report_fits_the_menu_bar_apps_pipe(self):
        # menubar.swift waits for the command, then reads: output must stay far under 64 KB.
        self.assertLess(len(dp.report("/" + "x" * 200).encode()), 32 * 1024)

    def test_json_carries_every_flow(self):
        out = json.loads(dp.as_json("/data"))
        self.assertTrue(out["sends_anything"])
        self.assertEqual([f["id"] for f in out["flows"]], [f["id"] for f in dp.FLOWS])


class CommandTest(unittest.TestCase):
    def run_cli(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = runner.main(["--data-dir", "/data", "data-processing", *args])
        return code, out.getvalue(), err.getvalue()

    def test_command_prints_the_report(self):
        code, out, _ = self.run_cli()
        self.assertEqual(code, 0)
        self.assertIn("== Sent to external services ==", out)

    def test_command_json(self):
        code, out, _ = self.run_cli("--json")
        self.assertEqual(code, 0)
        self.assertIn("flows", json.loads(out))

    def test_a_broken_list_is_an_error_not_a_blank_answer(self):
        bad = copy.deepcopy(dp.FLOWS)
        bad[0]["where"] = "cloud"
        original = dp.FLOWS
        dp.FLOWS = bad
        try:
            code, out, err = self.run_cli()
        finally:
            dp.FLOWS = original
        self.assertEqual(code, 1)
        self.assertEqual(out, "")
        self.assertIn("data processing information is unavailable", err)


class DocumentTest(unittest.TestCase):
    """Criterion 2: the documentation accurately reflects what the app does."""

    def test_the_committed_document_matches_the_list(self):
        on_disk = (REPO / dp.DOC_PATH).read_text()
        self.assertEqual(on_disk, dp.markdown(),
                         "docs/DATA_PROCESSING.md is out of date; regenerate it with "
                         "python3 -m meetingmind data-processing --markdown > "
                         "docs/DATA_PROCESSING.md")

    def test_a_changed_list_makes_the_document_stale(self):
        # The failure path: someone changes what the app does but not the document.
        flows = copy.deepcopy(dp.FLOWS)
        flows[0]["protection"] = "Not encrypted."
        self.assertNotEqual((REPO / dp.DOC_PATH).read_text(), dp.markdown(flows))

    def test_every_flow_appears_under_its_own_heading(self):
        doc = dp.markdown()
        external = doc.index("## Sent to external services")
        for f in dp.FLOWS:
            at = doc.index(f["data"])
            self.assertEqual(at > external, f["where"] == dp.EXTERNAL, f["id"])

    def test_paths_in_the_list_are_the_paths_the_code_uses(self):
        from meetingmind.audio_store import segment_path
        from meetingmind.indicator import indicator_path
        from meetingmind.notify import outbox_dir
        from meetingmind.transcription_settings import settings_path
        stored = {f["id"]: f["stored"] for f in dp.FLOWS}
        d = "<data dir>"
        self.assertIn(settings_path(d), stored["settings"])
        self.assertIn(indicator_path(d), stored["status"])
        self.assertTrue(outbox_dir(d).startswith(d + "/notifications/"))
        self.assertIn("meetingmind.db", stored["meeting-records"])
        self.assertIn('"meetingmind.db"', (REPO / "meetingmind" / "runner.py").read_text())
        for flow, source in (("call-audio", "system_audio"), ("mic-audio", "microphone")):
            real = segment_path(d + "/audio", "m1", source, 1)
            pattern = stored[flow].replace("<meeting_id>", "m1").replace("*", "001")
            self.assertEqual(real, pattern, flow)


class SettingTest(unittest.TestCase):
    """Criterion 3: a change to the data processing setting is logged with what changed and when."""

    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="mm-dp-")
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.store = Store(os.path.join(self.dir, "meetingmind.db"), SystemClock())
        self.addCleanup(self.store.close)
        self.with_cloud = copy.deepcopy(dp.FLOWS)       # as if a cloud engine were built
        self.with_cloud[-1]["status"] = dp.BUILT

    def test_default_is_local_only(self):
        self.assertEqual(dp.current_mode(self.dir), dp.LOCAL_ONLY)

    def test_a_change_is_logged_with_old_new_and_time(self):
        mode, changed = dp.set_mode(self.dir, dp.ALLOW_CLOUD, self.store, self.with_cloud)
        self.assertEqual((mode, changed), (dp.ALLOW_CLOUD, True))
        self.assertEqual(dp.current_mode(self.dir), dp.ALLOW_CLOUD)
        [e] = dp.history(self.store)
        self.assertEqual(e["status"], "ok")
        self.assertEqual(e["detail"], {"setting": dp.SETTING, "old": dp.LOCAL_ONLY,
                                       "new": dp.ALLOW_CLOUD})
        self.assertRegex(e["recorded_at"], r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d.*Z$")

    def test_setting_the_same_value_again_logs_nothing(self):
        dp.set_mode(self.dir, dp.ALLOW_CLOUD, self.store, self.with_cloud)
        self.assertEqual(dp.set_mode(self.dir, dp.ALLOW_CLOUD, self.store, self.with_cloud),
                         (dp.ALLOW_CLOUD, False))
        self.assertEqual(len(dp.history(self.store)), 1)

    def test_allow_cloud_is_refused_and_logged_while_no_cloud_is_built(self):
        with self.assertRaisesRegex(dp.SettingRefused, "no cloud processing is built"):
            dp.set_mode(self.dir, dp.ALLOW_CLOUD, self.store)
        self.assertEqual(dp.current_mode(self.dir), dp.LOCAL_ONLY)
        self.assertFalse(os.path.exists(os.path.join(self.dir, "settings.json")))
        [e] = dp.history(self.store)
        self.assertEqual(e["status"], "blocked")
        self.assertEqual(e["detail"]["new"], dp.ALLOW_CLOUD)

    def test_a_change_that_cannot_be_logged_is_not_made(self):
        with mock.patch.object(self.store, "audit", side_effect=RuntimeError("db is gone")):
            with self.assertRaises(RuntimeError):
                dp.set_mode(self.dir, dp.ALLOW_CLOUD, self.store, self.with_cloud)
        self.assertEqual(dp.current_mode(self.dir), dp.LOCAL_ONLY)
        self.assertEqual(os.listdir(self.dir), ["meetingmind.db"])   # no stray temp file

    def test_a_change_logged_but_not_saved_is_logged_as_an_error(self):
        with mock.patch("os.replace", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                dp.set_mode(self.dir, dp.ALLOW_CLOUD, self.store, self.with_cloud)
        self.assertEqual([e["status"] for e in dp.history(self.store)], ["ok", "error"])
        self.assertIn("disk full", dp.history(self.store)[1]["detail"]["reason"])

    def test_other_settings_are_kept(self):
        ts.save_model(self.dir, "small", self.store)
        dp.set_mode(self.dir, dp.ALLOW_CLOUD, self.store, self.with_cloud)
        self.assertEqual(ts.load(self.dir)["model"], "small")
        self.assertEqual(len(dp.history(self.store)), 1)     # the model change is not ours

    def test_an_unknown_value_in_the_file_is_an_error_not_a_guess(self):
        with open(os.path.join(self.dir, "settings.json"), "w") as f:
            json.dump({"data_processing": {"mode": "cloud-ish"}}, f)
        with self.assertRaisesRegex(ValueError, "unknown"):
            dp.current_mode(self.dir)
        self.assertIn("Your setting (data_processing.mode): unreadable", dp.report(self.dir))

    def test_a_settings_file_of_the_wrong_shape_is_an_error_and_the_report_still_shows(self):
        for content in ({"data_processing": "local-only"}, ["local-only"]):
            with open(os.path.join(self.dir, "settings.json"), "w") as f:
                json.dump(content, f)
            with self.assertRaises(ValueError):
                dp.current_mode(self.dir)
            text = dp.report(self.dir)
            self.assertIn("Your setting (data_processing.mode): unreadable", text)
            self.assertIn("== Sent to external services ==", text)

    def test_cli_set_refused_then_history(self):
        def cli(*args):
            out, err = io.StringIO(), io.StringIO()
            with redirect_stdout(out), redirect_stderr(err):
                code = runner.main(["--data-dir", self.dir, "data-processing", *args])
            return code, out.getvalue(), err.getvalue()
        self.assertEqual(cli("--set", "local-only")[:2], (0, "data_processing.mode already local-only\n"))
        code, _, err = cli("--set", "allow-cloud")
        self.assertEqual(code, 1)
        self.assertIn("stays local-only", err)
        code, out, _ = cli("--history")
        self.assertEqual(code, 0)
        self.assertRegex(out, r"Z  blocked  local-only -> allow-cloud  \(no cloud processing")
        self.assertIn("Your setting (data_processing.mode): local-only", cli()[1])


if __name__ == "__main__":
    unittest.main()
