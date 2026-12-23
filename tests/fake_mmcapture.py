#!/usr/bin/env python3
"""A stand-in for build/mmcapture that speaks the same protocol (see mmcapture.swift).

FAKE_MMCAPTURE_MODE picks the behaviour:
  normal     records until told to stop
  silent     starts but never reports audio
  crash      records, then dies with an error after a moment
  hang_stop  ignores "stop" (and stdin closing): must be killed
  denied     refuses: permission missing
  die_on_pause  exits as soon as it is told to pause (like a helper hit by Ctrl+C)
  stuck_paused  pauses, but never confirms a resume
FAKE_MMCAPTURE_PERMS is the JSON printed by "permissions" (default: both granted).
FAKE_MMCAPTURE_LOG, if set, gets one line per process start and per command received.
"""
import json
import os
import struct
import sys
import threading
import time

MODE = os.environ.get("FAKE_MMCAPTURE_MODE", "normal")
LOG = os.environ.get("FAKE_MMCAPTURE_LOG")
out = sys.stdout.buffer
lock = threading.Lock()


def log(line):
    if LOG:
        with open(LOG, "a") as f:
            f.write(line + "\n")


def frame(kind, payload):
    with lock:
        out.write(kind + struct.pack(">I", len(payload)) + payload)
        out.flush()


def event(name, **extra):
    extra["event"] = name
    frame(b"E", json.dumps(extra).encode())


def main():
    args = sys.argv[1:]
    if args[:1] == ["devices"]:
        print(os.environ.get("FAKE_MMCAPTURE_DEVICES", '{"inputs": [], "outputs": []}'))
        return 0
    if args[:1] == ["permissions"] or args[:1] == ["request-permissions"]:
        print(os.environ.get("FAKE_MMCAPTURE_PERMS",
                             '{"microphone": "granted", "system_audio": "granted"}'))
        return 0
    if args[:2] != ["record", "--sources"]:
        return 2
    sources = args[2].split(",")
    log("start " + ",".join(sources))
    if MODE == "denied":
        event("error", message="permission missing: system_audio")
        return 2

    state = {"paused": False, "stop": False}

    def commands():
        for line in sys.stdin:
            cmd = line.strip()
            log("cmd " + cmd)
            if cmd == "pause" and MODE == "die_on_pause":
                os._exit(3)
            if cmd == "pause":
                state["paused"] = True
                event("paused")
            elif cmd == "resume" and MODE == "stuck_paused":
                pass                                  # never answers
            elif cmd == "resume":
                state["paused"] = False
                event("resumed", sources=sources)
            elif cmd == "stop" and MODE != "hang_stop":
                state["stop"] = True
                return
        if MODE != "hang_stop":
            state["stop"] = True

    threading.Thread(target=commands, daemon=True).start()
    if MODE != "silent":
        event("recording", sources=sources)
    started = time.monotonic()
    tone = struct.pack("<h", 1000) * 160            # 10 ms at 16 kHz
    while not state["stop"]:
        if MODE == "crash" and time.monotonic() - started > 0.3:
            event("error", message="system audio stopped: device lost")
            return 3
        if MODE != "silent" and not state["paused"]:
            if "microphone" in sources:
                frame(b"M", tone)
            if "system_audio" in sources:
                frame(b"S", tone)
        time.sleep(0.01)
    event("stopped")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except BrokenPipeError:
        sys.exit(4)
