#!/usr/bin/env python3
"""Scan the repo for credentials before a commit. Exit 1 if anything is found, 0 if clean.

    python3 scripts/scan_secrets.py            # scan the repo this script lives in
    python3 scripts/scan_secrets.py <dir>      # scan another folder (used by the tests)

Git-ignored files (the local .env, which is meant to hold real keys) are skipped because they
cannot be committed. Tracked files are always scanned. If git cannot answer, nothing is skipped:
scanning more is the safe failure. Findings print the file, line and pattern name only, never
the matched value, so the scan output itself leaks nothing.
"""
from __future__ import annotations

import os
import re
import subprocess
import sys
from pathlib import Path

SKIP_DIRS = {".git", "node_modules", ".venv", "venv", "__pycache__", ".pytest_cache", "dist", "build"}
SKIP_EXT = {".png", ".jpg", ".jpeg", ".gif", ".ico", ".pdf", ".zip", ".docx", ".woff", ".woff2",
            ".ttf", ".mp3", ".mp4", ".wav", ".m4a", ".mov", ".webm"}
MAX_BYTES = 2 * 1024 * 1024

PATTERNS = [
    ("private key block", re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH |DSA )?PRIVATE KEY-----")),
    ("Anthropic API key", re.compile(r"sk-ant-[A-Za-z0-9_\-]{20,}")),
    ("OpenAI-style key", re.compile(r"\bsk-(?:proj-)?[A-Za-z0-9]{32,}")),
    ("AWS access key id", re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b")),
    ("GitHub token", re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{36,}\b|\bgithub_pat_[A-Za-z0-9_]{40,}")),
    ("Slack token", re.compile(r"\bxox[abposr]-[A-Za-z0-9-]{10,}")),
    ("Google API key", re.compile(r"\bAIza[0-9A-Za-z_\-]{35}\b")),
    ("password in URL", re.compile(r"[a-z][a-z0-9+.\-]*://[^\s:/@'\"]+:[^\s@/'\"]{3,}@", re.I)),
    ("hard-coded secret", re.compile(
        # Letter boundaries, not \b: "_" is a word character, so \b would miss db_password and API_KEY_PROD.
        r"""(?i)(?<![a-z])(?:password|passwd|pwd|secret|api[_-]?key|access[_-]?token|auth[_-]?token|client[_-]?secret)(?![a-z])"""
        r"""[A-Za-z0-9_]*"""
        r"""\s*[:=]\s*['"](?!\s*['"])(?![^'"]*(?:\$\{|<|your|example|changeme|xxx|\*\*\*))[^'"\s]{8,}['"]""")),
]
# Files whose job is to hold fake, credential-shaped values for the detectors' own tests.
FIXTURE_NAMES = re.compile(r"(^test_.*\.py$|_test\.py$|\.test\.m?js$|\.example$)")


def candidate_files(root: Path) -> list[Path]:
    out = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS]
        for name in filenames:
            path = Path(dirpath) / name
            if path.suffix.lower() not in SKIP_EXT:
                out.append(path)
    return out


def git_ignored(root: Path, paths: list[Path]) -> set[str]:
    """Paths git ignores and does not track; empty set when git cannot answer."""
    if not paths:
        return set()
    try:
        result = subprocess.run(["git", "check-ignore", "--stdin", "-z"], cwd=root, capture_output=True,
                                text=True, timeout=30, input="\0".join(str(p) for p in paths) + "\0")
    except (OSError, subprocess.TimeoutExpired) as exc:
        print(f"note: git unavailable ({type(exc).__name__}); scanning ignored files too", file=sys.stderr)
        return set()
    if result.returncode not in (0, 1):  # 0: some ignored, 1: none ignored, else: not a repo / git error
        print("note: git check-ignore failed; scanning ignored files too", file=sys.stderr)
        return set()
    return {p for p in result.stdout.split("\0") if p}


def scan_text(text: str) -> list[tuple[int, str]]:
    found = []
    for lineno, line in enumerate(text.splitlines(), 1):
        for name, pattern in PATTERNS:
            if pattern.search(line):
                found.append((lineno, name))
    return found


def scan(root: Path) -> tuple[int, list[str]]:
    files = candidate_files(root)
    ignored = git_ignored(root, files)
    findings, scanned = [], 0
    for path in files:
        if str(path) in ignored or FIXTURE_NAMES.search(path.name):
            continue
        try:
            data = path.read_bytes()
        except OSError as exc:
            findings.append(f"{path.relative_to(root)}: could not read ({type(exc).__name__})")
            continue
        if len(data) > MAX_BYTES or b"\x00" in data:
            continue
        scanned += 1
        for lineno, name in scan_text(data.decode("utf-8", errors="replace")):
            findings.append(f"{path.relative_to(root)}:{lineno}: {name}")
    return scanned, findings


def main(argv: list[str]) -> int:
    root = Path(argv[1] if len(argv) > 1 else Path(__file__).resolve().parent.parent).resolve()
    if not root.is_dir():
        print(f"not a folder: {root}")
        return 2
    scanned, findings = scan(root)
    for f in findings:
        print(f)
    print(f"scan: {scanned} files, {len(findings)} finding(s)" + ("" if findings else " - clean"))
    return 1 if findings else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
