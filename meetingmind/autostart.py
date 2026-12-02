"""Start MeetingMind at login, if the user turns it on (REQ-025).

    python3 -m meetingmind autostart on|off|status

"on" writes a per-user LaunchAgent, ~/Library/LaunchAgents/com.meetingmind.agent.plist. At the
next login macOS starts the menu-bar app it names, with "--startup automatic" so the app can log
that it was started automatically. "off" deletes the file. Nothing else is registered anywhere,
so deleting that one file always turns auto-start off. Why a LaunchAgent and not SMAppService,
and why "login" and not "boot": docs/decisions/STORY-002-menu-bar.md.

Turning it on when it is already on (same plist), or off when it is already off, changes nothing
and logs nothing. Each real change writes one "settings.changed" audit line.
"""
import os
import plistlib
from typing import Dict, List, Optional, Tuple

LABEL = "com.meetingmind.agent"
APP_EXECUTABLE = os.path.join("Contents", "MacOS", "MeetingMind")


class AutostartError(Exception):
    """Auto-start could not be changed; the message says why, in plain words."""


def repo_root() -> str:
    return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def default_app_path() -> str:
    """Where scripts/build_menubar.sh puts the menu-bar app."""
    return os.path.join(repo_root(), "build", "MeetingMind.app")


def plist_path(home: Optional[str] = None) -> str:
    home = home or os.path.expanduser("~")
    return os.path.join(home, "Library", "LaunchAgents", LABEL + ".plist")


def build_plist(app_path: str, log_dir: str) -> Dict:
    """The LaunchAgent. RunAtLoad starts the app once at login. No KeepAlive: if the user quits
    from the menu bar, it stays quit until the next login."""
    return {
        "Label": LABEL,
        "ProgramArguments": [os.path.join(app_path, APP_EXECUTABLE), "--startup", "automatic"],
        "RunAtLoad": True,
        "WorkingDirectory": repo_root(),
        # If the app cannot start at all, launchd's own error lands here (failure path:
        # "fails to start automatically on boot").
        "StandardOutPath": os.path.join(log_dir, "agent.log"),
        "StandardErrorPath": os.path.join(log_dir, "agent.log"),
        "ProcessType": "Interactive",
    }


def _read(path: str) -> Optional[Dict]:
    try:
        with open(path, "rb") as f:
            return plistlib.load(f)
    except FileNotFoundError:
        return None
    except (OSError, plistlib.InvalidFileException, ValueError) as e:
        raise AutostartError("cannot read %s: %s" % (path, e))


def is_enabled(home: Optional[str] = None) -> bool:
    return os.path.exists(plist_path(home))


def enable(app_path: str, data_dir: str, store=None, home: Optional[str] = None) -> bool:
    """Write the LaunchAgent. Returns True if something changed."""
    path = plist_path(home)
    log_dir = os.path.join(data_dir, "logs")
    wanted = build_plist(app_path, log_dir)
    replaced = None
    try:
        existing = _read(path)
    except AutostartError as e:
        existing = {}                              # unreadable: replace it with a good one,
        replaced = str(e)                          # and say so in the audit line
    if existing == wanted:
        return False
    old = "off" if existing is None else "on"
    tmp = path + ".tmp"
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        os.makedirs(log_dir, mode=0o700, exist_ok=True)
        with open(tmp, "wb") as f:
            plistlib.dump(wanted, f)
        os.replace(tmp, path)                      # never a half-written LaunchAgent
    except OSError as e:
        why = str(e)
        try:
            os.remove(tmp)
        except FileNotFoundError:
            pass                                   # tmp was never created; nothing to tidy
        except OSError as tidy:
            why += "; also could not remove %s: %s" % (tmp, tidy)
        raise AutostartError("could not turn auto-start on: %s" % why)
    if store is not None:
        detail = {"setting": "autostart", "old": old, "new": "on", "app": app_path}
        if replaced:
            detail["replaced"] = "unreadable LaunchAgent (%s)" % replaced
        store.audit("settings.changed", "ok", None, detail)
    return True


def disable(store=None, home: Optional[str] = None) -> bool:
    """Delete the LaunchAgent. Returns True if something changed."""
    path = plist_path(home)
    try:
        os.remove(path)
    except FileNotFoundError:
        return False
    except OSError as e:
        raise AutostartError("could not turn auto-start off: %s" % e)
    if store is not None:
        store.audit("settings.changed", "ok", None,
                    {"setting": "autostart", "old": "on", "new": "off"})
    return True


def status(home: Optional[str] = None) -> Tuple[bool, List[str]]:
    """(enabled, problems). A problem means auto-start is on but would fail at login."""
    data = _read(plist_path(home))
    if data is None:
        return False, []
    problems = []
    args = data.get("ProgramArguments") or []
    exe = args[0] if args else None
    if not exe:
        problems.append("the LaunchAgent names no program")
    elif not os.access(exe, os.X_OK):
        problems.append("the app it starts is missing: %s (build it with "
                        "scripts/build_menubar.sh, then run 'autostart on' again)" % exe)
    return True, problems


def report(home: Optional[str] = None) -> str:
    enabled, problems = status(home)
    lines = ["start at login: %s" % ("on" if enabled else "off"),
             "LaunchAgent: %s" % plist_path(home)]
    lines += ["WARNING: %s" % p for p in problems]
    return "\n".join(lines)
