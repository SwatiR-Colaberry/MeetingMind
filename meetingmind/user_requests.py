"""Requests from the menu-bar app to the watcher (STORY-046, decision Q3).

The app writes one JSON file per request into <data dir>/requests/ (written to a temp name, then
renamed, so a half-written file is never read):

    {"id": "<uuid>", "action": "stop", "requested_at": "2026-12-09T13:09:05.175Z"}

action is "stop" (Q3), "pause" or "resume" (Q7).

The watcher takes them at every tick. Each file is removed once read, so a request is acted on
at most once; its id is also the audit event key, so acting on it twice writes one line.

- A request older than MAX_AGE_S is dropped with an audit line: a click made while the watcher
  was down must not stop a call that starts later.
- An unreadable or unknown request is moved to requests/bad/ (so it cannot loop) and logged.
"""
import json
import os
import sys
import uuid
from datetime import datetime, timezone
from typing import Dict, List, Optional

ACTIONS = ("stop", "pause", "resume")
MAX_AGE_S = 30.0
# A little ahead is allowed (clocks of two processes on one Mac agree; rounding does not).
MAX_AHEAD_S = 5.0


def requests_dir(data_dir: str) -> str:
    return os.path.join(data_dir, "requests")


def _stamp(t: datetime) -> str:
    return t.strftime("%Y-%m-%dT%H:%M:%S.") + "%03dZ" % (t.microsecond // 1000)


def _parse(text: str) -> datetime:
    return datetime.strptime(text, "%Y-%m-%dT%H:%M:%S.%fZ").replace(tzinfo=timezone.utc)


def write_request(data_dir: str, action: str, now: Optional[datetime] = None) -> Dict:
    """What the app does (in Swift); here for tests and the command line."""
    if action not in ACTIONS:
        raise ValueError("unknown request %r; one of %s" % (action, ", ".join(ACTIONS)))
    folder = requests_dir(data_dir)
    os.makedirs(folder, mode=0o700, exist_ok=True)
    body = {"id": str(uuid.uuid4()), "action": action,
            "requested_at": _stamp(now or datetime.now(timezone.utc))}
    tmp = os.path.join(folder, ".%s.tmp" % body["id"])
    with open(tmp, "w") as f:
        json.dump(body, f)
    os.replace(tmp, os.path.join(folder, body["id"] + ".json"))
    return body


def _set_aside(folder: str, name: str, why: str, store, log) -> None:
    bad = os.path.join(folder, "bad")
    os.makedirs(bad, mode=0o700, exist_ok=True)
    os.replace(os.path.join(folder, name), os.path.join(bad, name))
    print("[MeetingMind] request %s set aside (%s): moved to requests/bad/" % (name, why),
          file=log)
    store.audit("user.request_rejected", "error", detail={"file": name, "error": why},
                event_key="request:%s:rejected" % name)


def take_requests(data_dir: str, store, now: Optional[datetime] = None,
                  log=sys.stderr) -> List[Dict]:
    """The valid, fresh requests waiting, oldest first; every file read is removed."""
    folder = requests_dir(data_dir)
    try:
        names = sorted(n for n in os.listdir(folder)
                       if n.endswith(".json") and not n.startswith("."))
    except FileNotFoundError:
        return []
    now = now or datetime.now(timezone.utc)
    taken = []
    for name in names:
        path = os.path.join(folder, name)
        try:
            with open(path) as f:
                body = json.load(f)
            if not isinstance(body, dict):
                raise ValueError("not a JSON object")
            if body.get("action") not in ACTIONS:
                raise ValueError("unknown action %r" % (body.get("action"),))
            if not isinstance(body.get("id"), str) or not body["id"]:
                raise ValueError("no id")
            at = _parse(str(body.get("requested_at")))
        except FileNotFoundError:
            continue                          # taken by another reader between list and open
        except (OSError, ValueError) as e:    # json.JSONDecodeError is a ValueError
            _set_aside(folder, name, "%s: %s" % (type(e).__name__, e), store, log)
            continue
        age = (now - at).total_seconds()
        os.remove(path)
        if age > MAX_AGE_S or age < -MAX_AHEAD_S:
            print("[MeetingMind] %s request dropped: made %.0f s ago, before the watcher could"
                  " act on it" % (body["action"], age), file=log)
            store.audit("user.request_expired", "error",
                        detail={"id": body["id"], "action": body["action"],
                                "requested_at": body["requested_at"], "age_s": round(age, 1)},
                        event_key="request:%s" % body["id"])
            continue
        body["requested_at_dt"] = at
        taken.append(body)
    return sorted(taken, key=lambda b: b["requested_at_dt"])
