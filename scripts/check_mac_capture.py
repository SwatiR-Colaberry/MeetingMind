#!/usr/bin/env python3
"""Live check of real macOS capture (STORY-001 criteria 1 and 2), for a person to run.

    python3 scripts/check_mac_capture.py [seconds]

Records through build/mmcapture for a few seconds (play some audio and speak), stops, then
decrypts what was written and reports how much audio each source got and how loud it was.
Uses a throwaway folder; the audio key is the real one in the Keychain.
"""
import os
import shutil
import struct
import sys
import tempfile
import time

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

from meetingmind.adapters import CaptureError, GRANTED  # noqa: E402
from meetingmind.audio_store import KeyringKeyStore, read_audio, segment_path  # noqa: E402
from meetingmind.mac_capture import MacCapture  # noqa: E402


def peak(pcm: bytes) -> int:
    samples = struct.unpack("<%dh" % (len(pcm) // 2), pcm[:len(pcm) // 2 * 2])
    return max((abs(x) for x in samples), default=0)


def main() -> int:
    seconds = float(sys.argv[1]) if len(sys.argv) > 1 else 5.0
    folder = tempfile.mkdtemp(prefix="mm-check-")
    try:
        keys = KeyringKeyStore()
        capture = MacCapture(folder, keys)
        perms = capture.permissions()
        print("permissions:", perms)
        sources = [s for s in ("microphone", "system_audio") if perms[s] == GRANTED]
        if not sources:
            print("FAIL: no permission granted; run: python3 -m meetingmind permissions --request")
            return 1
        try:
            capture.start("check", sources)
        except CaptureError as e:
            print("FAIL: capture did not start:", e)
            return 1
        print("recording %s for %.0f s ..." % (", ".join(sources), seconds))
        time.sleep(seconds)
        capture.stop("check")
        ok = capture.state("check") == "stopped" and not capture.active()
        print("stopped:", ok, "| helper error:", capture.last_error("check"))
        for source in sources:
            path = segment_path(folder, "check", source, 1)
            if not os.path.exists(path):
                print("%-12s no audio file (nothing played?)" % source)
                continue
            _, pcm, truncated = read_audio(path, keys.get_or_create())
            print("%-12s %.1f s, peak %d of 32767, encrypted file %d bytes%s"
                  % (source, len(pcm) / 32000.0, peak(pcm), os.path.getsize(path),
                     " (truncated)" if truncated else ""))
        return 0 if ok else 1
    finally:
        shutil.rmtree(folder, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
