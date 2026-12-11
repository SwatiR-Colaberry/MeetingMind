"""Tests for the /close-story tools. Run with: python3 -m unittest discover -s tests -q

build_notes.py is checked against the real page in docs/build-notes/ and against broken copies
of it; scan_secrets.py against temporary folders with planted fake credentials.
"""
import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

import build_notes  # noqa: E402
import scan_secrets  # noqa: E402

PAGE = ROOT / "docs" / "build-notes"


class BuildNotesTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.page = self.tmp / "page"
        shutil.copytree(PAGE, self.page)

    def tearDown(self):
        shutil.rmtree(self.tmp)

    def test_the_published_page_passes_check(self):
        self.assertEqual(build_notes.check(PAGE), [])

    def test_outline_lists_every_tab_and_the_newest_story(self):
        out = build_notes.outline(PAGE)
        for tab in build_notes.TABS:
            self.assertIn(f"tabs/{tab}.html stories", out)
        # One story is marked newest in each story tab; which one changes at every close-out.
        import re
        self.assertEqual(len(re.findall(r"\bs[A-Z0-9]\d{2}\*", out)), len(build_notes.TABS))

    def test_a_story_missing_from_one_tab_fails_check(self):
        errors = self.page / "tabs" / "errors.html"
        text = errors.read_text()
        start = text.index('<div class="group-head" id="errors-s000">')
        end = text.index('<div class="group-head" id="errors-sup">')
        errors.write_text(text[:start] + text[end:])
        problems = build_notes.check(self.page)
        self.assertTrue(any("stories differ" in p for p in problems), problems)
        self.assertTrue(any("jump to errors-s000 has no story group" in p for p in problems), problems)

    def test_unbalanced_html_fails_check(self):
        files = self.page / "tabs" / "files.html"
        files.write_text(files.read_text().replace("</div>\n    </div>\n", "</div>\n", 1))
        self.assertTrue(any(p.startswith("tabs/files.html") for p in build_notes.check(self.page)))

    def test_a_story_in_no_release_fails_check(self):
        app = self.page / "app.js"
        app.write_text(app.read_text().replace("stories: ['000', '900']", "stories: ['900']"))
        self.assertIn("app.js: STORY-000 is in the tabs but in no release", build_notes.check(self.page))

    def test_replace_once_fails_loudly_on_a_stale_anchor(self):
        self.assertEqual(build_notes.replace_once("a b", "b", "c"), "a c")
        with self.assertRaises(ValueError):
            build_notes.replace_once("a b", "zzz", "c")
        with self.assertRaises(ValueError):
            build_notes.replace_once("b b", "b", "c")

    def test_tiles_counts_only_what_progress_claims(self):
        progress = self.tmp / "progress.json"
        progress.write_text(json.dumps({"stories": [
            {"id": "STORY-000", "criteria": [{"passed": True}, {"passed": True}], "verification": {"state": "verified"}},
            {"id": "STORY-001", "criteria": [{"passed": True}, {"passed": False}, {"passed": False}],
             "verification": {"state": "not_started"}},
            {"id": "STORY-002", "criteria": [{"passed": False}], "verification": {"state": "not_started"}},
        ]}))
        out = build_notes.tiles(progress)
        self.assertIn("3/5 claimed across 2 stories", out)
        self.assertIn("STORY-001  1/3 claimed  portal: not_started", out)
        self.assertNotIn("STORY-002", out)

    def test_main_rejects_an_unknown_command_and_a_missing_folder(self):
        self.assertEqual(build_notes.main(["build_notes.py", "publish", str(PAGE)]), 2)
        self.assertEqual(build_notes.main(["build_notes.py", "check", str(self.tmp / "nope")]), 2)


class ScanSecretsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())

    def tearDown(self):
        shutil.rmtree(self.tmp)

    def test_a_clean_folder_passes(self):
        (self.tmp / "app.py").write_text('API_KEY = os.environ["ANTHROPIC_API_KEY"]\npassword = "${DB_PASSWORD}"\n')
        scanned, findings = scan_secrets.scan(self.tmp)
        self.assertEqual((scanned, findings), (1, []))

    def test_planted_keys_are_found_without_printing_the_value(self):
        fake = "sk-ant-" + "A1b2C3d4" * 4
        (self.tmp / "config.js").write_text(f'const key = "{fake}";\nconst db = "postgres://admin:hunter22@db/x";\n')
        scanned, findings = scan_secrets.scan(self.tmp)
        self.assertEqual(scanned, 1)
        self.assertIn("config.js:1: Anthropic API key", findings)
        self.assertIn("config.js:2: password in URL", findings)
        self.assertFalse(any(fake in f or "hunter22" in f for f in findings))

    def test_a_hard_coded_password_is_found_but_a_placeholder_is_not(self):
        self.assertEqual(scan_secrets.scan_text('db_password = "Tr0ub4dor&3x"'), [(1, "hard-coded secret")])
        self.assertEqual(scan_secrets.scan_text('password = "your-password-here"'), [])

    def test_main_exits_1_on_a_finding_and_2_on_a_bad_folder(self):
        (self.tmp / "k.txt").write_text("-----BEGIN RSA PRIVATE KEY-----\n")
        self.assertEqual(scan_secrets.main(["scan_secrets.py", str(self.tmp)]), 1)
        self.assertEqual(scan_secrets.main(["scan_secrets.py", str(self.tmp / "missing")]), 2)


if __name__ == "__main__":
    unittest.main()
