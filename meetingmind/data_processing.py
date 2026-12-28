"""What MeetingMind does with your data: where each kind is processed, stored, and sent (REQ-067).

    python3 -m meetingmind data-processing            the list, grouped local / external
    python3 -m meetingmind data-processing --json     the same, as JSON (for the menu-bar app)

FLOWS is the one place this is written down. The CLI, the menu-bar item and
docs/DATA_PROCESSING.md all come from it, and a test checks the document against it, so the
three cannot drift apart.

Rules for an entry, which check() enforces:
- "where" is LOCAL (processed on this computer) or EXTERNAL (sent to a service off it).
- An EXTERNAL entry must name its "destination". A LOCAL one must not have one.
- "status" is BUILT (the app does this today) or PLANNED (not built; the app does not do it).
  A planned flow is listed so you can see what is coming, never presented as happening.
- Every entry says what is stored and how it is protected, even when the answer is "nothing"
  or "not encrypted". Leaving it out would be the misleading case REQ-067 forbids.
"""
import json
import os
import re
from typing import Dict, List, Tuple

from .transcription_settings import settings_path

LOCAL, EXTERNAL = "local", "external"
BUILT, PLANNED = "built", "planned"
FIELDS = ("id", "data", "where", "destination", "status", "purpose", "stored", "protection")

FLOWS: List[Dict] = [
    {"id": "call-audio", "data": "Call audio (what the other people on the call say)",
     "where": LOCAL, "destination": None, "status": BUILT,
     "purpose": "Captured from what your Mac plays (every app's sound except MeetingMind's "
                "own) by the mmcapture helper, through a Core Audio tap: audio only, never "
                "the screen. Only once macOS permissions are granted and a consent record is "
                "written for the meeting.",
     "stored": "<data dir>/audio/<meeting_id>/system_audio-*.mma",
     "protection": "Encrypted (AES-256-GCM). The key is kept in the macOS Keychain."},
    {"id": "mic-audio", "data": "Your microphone audio",
     "where": LOCAL, "destination": None, "status": BUILT,
     "purpose": "Captured alongside the call audio so your side of the call is included. When "
                "a line of either recording is replayed, ffmpeg on this computer reduces noise "
                "(and evens out volume if you turn that on) in a copy held in memory; the "
                "stored recording is not changed.",
     "stored": "<data dir>/audio/<meeting_id>/microphone-*.mma",
     "protection": "Encrypted (AES-256-GCM). The key is kept in the macOS Keychain."},
    {"id": "detection", "data": "Which call apps are running and whether call audio is flowing",
     "where": LOCAL, "destination": None, "status": BUILT,
     "purpose": "Read every few seconds to notice that a call started or ended.",
     "stored": "Not stored. Only the platform name (e.g. zoom) is kept with the meeting record.",
     "protection": "Held in memory only."},
    {"id": "meeting-records", "data": "Meeting records, consent answers, capture gaps, audit trail",
     "where": LOCAL, "destination": None, "status": BUILT,
     "purpose": "Shows what was recorded, when, and with whose consent.",
     "stored": "<data dir>/meetingmind.db (SQLite)",
     "protection": "Not encrypted. Holds times, platform names, audio device names and events; no audio or words."},
    {"id": "settings", "data": "Your settings (transcription model, data processing choice, noise reduction)",
     "where": LOCAL, "destination": None, "status": BUILT,
     "purpose": "Remembers your choices. Every change is written to the audit trail.",
     "stored": "<data dir>/settings.json",
     "protection": "Not encrypted. Holds no audio or words."},
    {"id": "status", "data": "Activity indicator state and notifications",
     "where": LOCAL, "destination": None, "status": BUILT,
     "purpose": "Shows the menu-bar indicator and macOS notifications.",
     "stored": "<data dir>/indicator.json and <data dir>/notifications/",
     "protection": "Not encrypted. Holds states and short messages; no audio or words."},
    {"id": "logs", "data": "App logs",
     "where": LOCAL, "destination": None, "status": BUILT,
     "purpose": "Helps diagnose problems. Never sent anywhere.",
     "stored": "<data dir>/logs/",
     "protection": "Not encrypted. Holds events and errors; no audio or words."},
    {"id": "transcription", "data": "Transcripts (the words spoken on the call, who said them, when)",
     "where": LOCAL, "destination": None, "status": BUILT,
     "purpose": "Made live while a meeting is recorded, by whisper-cli (whisper.cpp) running on "
                "this computer with the 'small' model (STORY-006). Speakers are told apart by "
                "audio source: your microphone is 'You', the call audio is 'Remote'. If the "
                "speaker-separation program is installed, the two recordings are compared on "
                "this computer after the call, and 'You' lines that are only the call audio "
                "from your speakers are marked so the page dims them. Deleted "
                "with the meeting by `delete`, and when you say a call was not a meeting.",
     "stored": "<data dir>/transcripts/<meeting_id>.json (and <meeting_id>.live.json while "
               "the meeting is being transcribed)",
     "protection": "Encrypted (AES-256-GCM). The key is kept in the macOS Keychain. While "
                   "speech-to-text runs, the words and audio of that moment are briefly in a "
                   "private temporary folder on this computer, deleted afterwards."},
    {"id": "voices", "data": "Which voice on the call said which line (Voice 1, Voice 2, then a "
                             "name you give)",
     "where": LOCAL, "destination": None, "status": BUILT,
     "purpose": "Found after a call by a speaker-separation program (sherpa-onnx with two model "
                "files) running on this computer, when the transcript is made, if the program is "
                "installed (and again when you run `python3 -m meetingmind.tell_voices`). It reads the call audio and writes nothing: only the "
                "speaker name on each 'Remote' line changes, in that meeting's transcript. No "
                "voiceprint is kept, so a voice is never recognised in another call. You can "
                "rename a voice in Meeting Details. The old transcript is kept as "
                "<meeting_id>.json.before-voices and goes with the meeting when it is deleted.",
     "stored": "<data dir>/transcripts/<meeting_id>.json (names), "
               "<data dir>/transcripts/<meeting_id>.json.before-voices (the file before); the "
               "program and its models in <data dir>/diarizer/",
     "protection": "The transcript and its backup are encrypted (AES-256-GCM, key in the macOS "
                   "Keychain). While the program runs, the decrypted call audio is in a private "
                   "temporary folder on this computer, deleted afterwards. The program and model "
                   "files hold no call data."},
    {"id": "transcript-review", "data": "Transcript and the audio of one line, shown in your "
                                         "browser (Meeting Details)",
     "where": LOCAL, "destination": None, "status": BUILT,
     "purpose": "Lets you replay a line and correct its words (STORY-007). Served by "
                "`python3 -m meetingmind review` on 127.0.0.1 only (this computer's private "
                "address; nothing on the network can reach it), behind a one-time token. "
                "Each correction is written to the audit trail.",
     "stored": "Nothing new: corrections go into <data dir>/transcripts/<meeting_id>.json, "
               "keeping what speech-to-text heard next to your correction.",
     "protection": "The audio of the one line played is decrypted in memory and never written "
                   "to disk."},
    {"id": "discord-sign-in",
     "data": "Your Discord app's client ID and secret, and Discord's sign-in codes",
     "where": EXTERNAL, "destination": "Discord (discord.com)", "status": BUILT,
     "purpose": "Only if you run `python3 -m meetingmind discord-setup`, so MeetingMind can "
                "read whether you are muted (STORY-L08): sent when you sign in and when the "
                "sign-in is renewed. No audio, transcript or meeting details are sent.",
     "stored": "The client secret and sign-in, in the macOS Keychain.",
     "protection": "Sent over HTTPS. Kept only in the Keychain, never in a file or a log."},
    {"id": "cloud-ai", "data": "Audio or transcripts sent to a cloud AI service",
     "where": EXTERNAL, "destination": "A cloud AI provider (none chosen yet)", "status": PLANNED,
     "purpose": "Not built. MeetingMind sends no audio or transcript off this computer. If a "
                "cloud option is added it will be off unless you turn it on.",
     "stored": "Nothing is sent.",
     "protection": "Not applicable: no audio or transcript leaves this computer."},
]


class FlowError(ValueError):
    """An entry in FLOWS breaks one of the rules in this module's docstring."""


def check(flows: List[Dict] = None) -> List[Dict]:
    """Returns the flows when every entry follows the rules; raises FlowError naming the first
    entry that does not."""
    flows = FLOWS if flows is None else flows
    seen = set()
    for f in flows:
        name = f.get("id", "?")
        missing = [k for k in FIELDS if k not in f]
        if missing:
            raise FlowError("%s: missing %s" % (name, ", ".join(missing)))
        if name in seen:
            raise FlowError("%s: listed twice" % name)
        seen.add(name)
        if f["where"] not in (LOCAL, EXTERNAL):
            raise FlowError("%s: where must be local or external, not %r" % (name, f["where"]))
        if f["status"] not in (BUILT, PLANNED):
            raise FlowError("%s: status must be built or planned, not %r" % (name, f["status"]))
        if f["where"] == EXTERNAL and not f["destination"]:
            raise FlowError("%s: an external flow must name where the data goes" % name)
        if f["where"] == LOCAL and f["destination"]:
            raise FlowError("%s: a local flow cannot have a destination" % name)
        for k in ("data", "purpose", "stored", "protection"):
            if not str(f[k]).strip():
                raise FlowError("%s: %s is empty" % (name, k))
    return flows


def sends_anything(flows: List[Dict] = None) -> bool:
    """True when a built flow sends data off this computer."""
    return any(f["where"] == EXTERNAL and f["status"] == BUILT for f in check(flows))


def report(data_dir: str, flows: List[Dict] = None) -> str:
    flows = check(flows)
    # The folder once, here; below, paths start at <data dir> so they stay short and readable.
    lines = ["MeetingMind data processing", "<data dir> is %s" % data_dir, ""]
    lines.append("Data leaving this computer today: %s"
                 % ("YES, see 'Sent to external services'" if sends_anything(flows) else "none"))
    try:
        mode = current_mode(data_dir)
    except (ValueError, OSError) as e:              # still show the list; say what is wrong
        mode = "unreadable (%s)" % e
    lines.append("Your setting (%s): %s%s"
                 % (SETTING, mode, "" if cloud_available(flows)
                    else "; cloud processing is not built, so local-only is the only choice"))
    for where, title in ((LOCAL, "Processed on this computer"),
                         (EXTERNAL, "Sent to external services")):
        lines += ["", "== %s ==" % title]
        group = [f for f in flows if f["where"] == where]
        if not group:
            lines.append("  (nothing)")
        for f in group:
            tag = "" if f["status"] == BUILT else " [planned, not built]"
            lines.append("- %s%s" % (f["data"], tag))
            if f["destination"]:
                lines.append("    sent to:    %s" % f["destination"])
            lines.append("    why:        %s" % f["purpose"])
            lines.append("    stored:     %s" % f["stored"])
            lines.append("    protection: %s" % f["protection"])
    return "\n".join(lines)


def as_json(data_dir: str, flows: List[Dict] = None) -> str:
    flows = check(flows)
    return json.dumps({"data_dir": data_dir, "sends_anything": sends_anything(flows),
                       "flows": flows}, sort_keys=True)


DOC_PATH = "docs/DATA_PROCESSING.md"
DOC_DATA_DIR = "~/Library/Application Support/MeetingMind"


def markdown(flows: List[Dict] = None) -> str:
    """The policy document, docs/DATA_PROCESSING.md. Regenerate it with
    `python3 -m meetingmind data-processing --markdown > docs/DATA_PROCESSING.md`;
    a test fails while the file and this list disagree."""
    flows = check(flows)
    out = ["# MeetingMind data processing", "",
           "<!-- Generated from meetingmind/data_processing.py. Do not edit by hand: change the",
           "     list there, then run: python3 -m meetingmind data-processing --markdown"
           " > %s -->" % DOC_PATH, "",
           "This page says what MeetingMind does with your data: what it processes on your",
           "computer, what it sends to outside services, where it keeps it, and how it is",
           "protected. The app shows the same list from the menu bar (Data processing…) and",
           "with `python3 -m meetingmind data-processing`.", "",
           "**Data leaving your computer today: %s.**"
           % ("yes, see below" if sends_anything(flows) else "none"), "",
           "Paths start at the data folder, `%s` (`<data dir>` below)." % DOC_DATA_DIR,
           "\"Planned\" means the app does not do this yet; it is listed so you can see what",
           "is coming.", ""]
    for where, title in ((LOCAL, "Processed on your computer"),
                         (EXTERNAL, "Sent to external services")):
        out += ["## %s" % title, ""]
        group = [f for f in flows if f["where"] == where]
        if not group:
            out += ["Nothing.", ""]
            continue
        out += ["| Data | Status | Why | Stored | Protection |",
                "|---|---|---|---|---|"]
        for f in group:
            why = f["purpose"]
            if f["destination"]:
                why = "Sent to: %s. %s" % (f["destination"], why)
            # Backticks, or Markdown reads <data dir> and <meeting_id> as HTML tags and hides them.
            stored = re.sub(r"(<data dir>/\S*)", r"`\1`", f["stored"])
            cells = [f["data"], "built" if f["status"] == BUILT else "**planned, not built**",
                     why, stored, f["protection"]]
            out.append("| %s |" % " | ".join(c.replace("|", "\\|") for c in cells))
        out.append("")
    out += ["Speaker-separation files: MeetingMind never downloads these either. `python3 -m "
            "meetingmind diarizer-setup` only checks them; `scripts/install_diarizer.sh`, "
            "which you run yourself, downloads them from GitHub and checks each against a "
            "fixed fingerprint.", ""]
    out += ["Whisper model files: MeetingMind never downloads anything. "
            "`python3 -m meetingmind transcription-setup`",
            "shows a Hugging Face address where you can download a model yourself; "
            "what that site",
            "sees is between you and it.", ""]
    out += ["## Your setting and its history", "",
            "`%s` is `%s` (the default) or `%s`. See it, change it, and see every change:"
            % (SETTING, LOCAL_ONLY, ALLOW_CLOUD), "",
            "    python3 -m meetingmind data-processing",
            "    python3 -m meetingmind data-processing --set local-only",
            "    python3 -m meetingmind data-processing --history", "",
            "Every change is written to the audit trail in `<data dir>/meetingmind.db` with the",
            "old value, the new value and the time (UTC), before it takes effect: a change that",
            "cannot be logged is not made. `%s` is refused, and the refusal logged, while no"
            % ALLOW_CLOUD,
            "cloud processing is built. Changes to the transcription model are logged the same",
            "way.", ""]
    return "\n".join(out)


# ---- the data processing setting (criterion 3) ---------------------------------------------
#
# settings.json key "data_processing.mode": LOCAL_ONLY (the default) or ALLOW_CLOUD.
# ALLOW_CLOUD is refused while FLOWS has no built external flow: the setting must never claim
# a cloud path the app does not have. Every change and every refusal is an audit line in
# meetingmind.db, with the old and new value; the store stamps the time (UTC).
# Order matters: the new file is written aside, then the audit line, then the file is swapped
# in. A change that could not be logged therefore never takes effect.

LOCAL_ONLY, ALLOW_CLOUD = "local-only", "allow-cloud"
MODES = (LOCAL_ONLY, ALLOW_CLOUD)
SETTING = "data_processing.mode"


class SettingRefused(Exception):
    """The change was not made; the reason is in the message and in the audit trail."""


def _read_settings(data_dir: str) -> Dict:
    """settings.json as a dict; {} when absent. Corrupt or the wrong shape raises ValueError:
    never guess (and never AttributeError, which the report would not catch)."""
    path = settings_path(data_dir)
    if not os.path.exists(path):
        return {}
    with open(path) as f:
        data = json.load(f)
    if not isinstance(data, dict):
        raise ValueError("settings.json is not a JSON object")
    if not isinstance(data.get("data_processing", {}), dict):
        raise ValueError("settings.json: data_processing is not a JSON object")
    return data


# Built external flows that are not processing your meeting data somewhere else.
SIGN_IN_ONLY = ("discord-sign-in",)


def cloud_available(flows: List[Dict] = None) -> bool:
    return any(f["where"] == EXTERNAL and f["status"] == BUILT and f["id"] not in SIGN_IN_ONLY
               for f in check(flows))


def current_mode(data_dir: str) -> str:
    """The setting; LOCAL_ONLY when never set. An unknown value raises ValueError: a setting
    that cannot be read is not silently treated as either answer."""
    mode = _read_settings(data_dir).get("data_processing", {}).get("mode", LOCAL_ONLY)
    if mode not in MODES:
        raise ValueError("settings.json has an unknown %s %r" % (SETTING, mode))
    return mode


def set_mode(data_dir: str, mode: str, store, flows: List[Dict] = None) -> Tuple[str, bool]:
    """Change the setting. Returns (mode, changed). The same value again changes and logs
    nothing. Raises SettingRefused (logged as "blocked") for allow-cloud with no cloud engine."""
    if mode not in MODES:
        raise ValueError("mode must be one of %s" % ", ".join(MODES))
    old = current_mode(data_dir)
    if old == mode:
        return old, False
    if mode == ALLOW_CLOUD and not cloud_available(flows):
        why = "no cloud processing is built; MeetingMind can only process on this computer"
        store.audit("settings.changed", "blocked", None,
                    {"setting": SETTING, "old": old, "new": mode, "reason": why})
        raise SettingRefused("%s stays %s: %s" % (SETTING, old, why))
    data = _read_settings(data_dir)
    data.setdefault("data_processing", {})["mode"] = mode
    path = settings_path(data_dir)
    tmp = path + ".dp.tmp"
    with open(tmp, "w") as f:
        json.dump(data, f, indent=2, sort_keys=True)
    try:
        store.audit("settings.changed", "ok", None, {"setting": SETTING, "old": old, "new": mode})
    except Exception:
        os.remove(tmp)                              # not logged, so not changed
        raise
    try:
        os.replace(tmp, path)
    except OSError as e:
        store.audit("settings.changed", "error", None,
                    {"setting": SETTING, "old": old, "new": mode,
                     "reason": "logged but not saved: %s" % e})
        raise
    return mode, True


def history(store) -> List[Dict]:
    """Every logged change or refused change of this setting, oldest first."""
    return [e for e in store.entries(event="settings.changed")
            if e["detail"].get("setting") == SETTING]
