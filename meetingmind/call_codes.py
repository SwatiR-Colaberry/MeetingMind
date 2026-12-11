"""Which call is it? The meeting code seen in a call app's window title (STORY-L01, REQ-001).

The rule (decision Q8, docs/decisions/STORY-046-manual-record.md; docs/decisions/STORY-L01-call-codes.md):
the microphone decides *when* a call stops, the meeting code decides *which* call it is.

`mmcapture call-codes` reads the window titles and hands back only the call codes in them
(today: Google Meet, `Meet - abc-defg-hij`); a title never leaves the helper. This module checks
each code against its format once more, so nothing else can pass through to the audit trail.

A Meet tab shows its code only while it is the front tab of its window. A code that cannot be
seen is unknown, not changed. Without the screen-capture permission the titles cannot be read
at all: the reading says so (readable=False) and the caller falls back to the time rule.
"""
import json
import re
import subprocess
from dataclasses import dataclass, field
from typing import Callable, Dict, Set

from .adapters import platform_for_bundle

CODE_FORMATS = {"meet": re.compile(r"[a-z]{3}-[a-z]{4}-[a-z]{3}")}


class CallCodeError(Exception):
    """The helper could not be run or answered something other than call codes."""


@dataclass(frozen=True)
class CodeReading:
    readable: bool                                    # False: no permission to read titles
    codes: Dict[str, Set[str]] = field(default_factory=dict)   # platform -> codes seen now


def _run_call_codes(helper: str, timeout_s: float) -> str:
    result = subprocess.run([helper, "call-codes"], capture_output=True, text=True,
                            timeout=timeout_s, check=True)
    return result.stdout


class CallCodeReader:
    def __init__(self, helper: str, runner: Callable[[str, float], str] = _run_call_codes,
                 timeout_s: float = 2.0, retries: int = 1):
        self.helper, self.runner = helper, runner
        self.timeout_s, self.retries = timeout_s, retries

    def read(self) -> CodeReading:
        last_error = None
        for _ in range(1 + self.retries):
            try:
                return self._parse(self.runner(self.helper, self.timeout_s))
            except (subprocess.TimeoutExpired, subprocess.CalledProcessError, OSError,
                    ValueError) as e:
                last_error = e
        raise CallCodeError("could not read call codes after %d attempts: %s"
                            % (1 + self.retries, last_error))

    @staticmethod
    def _parse(text: str) -> CodeReading:
        data = json.loads(text)
        if not isinstance(data, dict) or data.get("titles") not in ("readable", "unreadable") \
                or not isinstance(data.get("codes"), list):
            raise ValueError("not a call-codes answer")
        codes: Dict[str, Set[str]] = {}
        for row in data["codes"]:
            if not isinstance(row, dict):
                raise ValueError("a code entry is not an object")
            fmt = CODE_FORMATS.get(row.get("kind"))
            code = row.get("code")
            if fmt is None or not isinstance(code, str) or not fmt.fullmatch(code):
                raise ValueError("not a call code")    # the value itself is never echoed
            hit = platform_for_bundle(str(row.get("bundle") or ""))
            if hit is not None:
                codes.setdefault(hit[0], set()).add(code)
        readable = data["titles"] == "readable"
        # The helper lists no codes when it cannot read titles; any that came anyway are not used.
        return CodeReading(readable=readable, codes=codes if readable else {})
