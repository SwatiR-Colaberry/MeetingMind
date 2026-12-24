#!/usr/bin/env python3
"""STORY-012 demo: the same noisy line with noise reduction off and on, and with enhancement,
fetched from the real review server, plus the log lines and one failure.

    python3 scripts/demo_story012.py          # prints the results and keeps the WAV files
    python3 scripts/demo_story012.py --play   # also plays them

The audio is made here with the macOS `say` voice and generated noise. No meeting is read, and
everything is in a new temporary folder with its own in-memory key.
"""
import argparse
import audioop
import http.client
import io
import os
import subprocess
import sys
import tempfile
import threading
import unittest.mock
import wave

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from meetingmind import (audio_enhance, audio_store, live_session, review_server,  # noqa: E402
                         transcript)
from meetingmind.clock import SystemClock  # noqa: E402
from meetingmind.store import Store  # noqa: E402

SENTENCE = "Let us move the product launch to the second week of March."
RATE = audio_store.SAMPLE_RATE
QUIET_S = 2                      # noise alone before and after the sentence


class NoCapture:
    """Stands in for the capture helper: the demo records nothing."""

    def start(self, meeting_id, sources):
        pass

    def state(self, meeting_id):
        return None


def ffmpeg(*args):
    return subprocess.run(
        [audio_enhance.find_ffmpeg(), "-loglevel", "error", *args,
         "-f", "s16le", "-ar", str(RATE), "-ac", "1", "pipe:1"],
        capture_output=True, check=True, timeout=60).stdout


def noisy_sentence(folder):
    aiff = os.path.join(folder, "say.aiff")
    subprocess.run(["say", "-o", aiff, SENTENCE], check=True, timeout=60)
    pause = bytes(QUIET_S * audio_store.BYTES_PER_SECOND)
    clean = pause + audioop.mul(ffmpeg("-i", aiff), 2, 0.5) + pause
    seconds = len(clean) // audio_store.BYTES_PER_SECOND + 1
    hiss = ffmpeg("-f", "lavfi", "-i", "anoisesrc=color=white:sample_rate=%d:seed=7:"
                  "amplitude=0.04:duration=%d" % (RATE, seconds))[:len(clean)]
    return audioop.add(clean, hiss, 2)


def samples(wav):
    with wave.open(io.BytesIO(wav)) as w:
        return w.readframes(w.getnframes())


def fetch(server):
    conn = http.client.HTTPConnection("127.0.0.1", server.server_address[1], timeout=60)
    try:
        conn.request("GET", "/api/audio?line=0", headers={"X-MeetingMind-Token": server.token})
        reply = conn.getresponse()
        body = reply.read()
        if reply.status != 200:
            raise RuntimeError("the review server said %d: %s" % (reply.status, body[:200]))
        return body
    finally:
        conn.close()


def main():
    ap = argparse.ArgumentParser(description="STORY-012 demo")
    ap.add_argument("--play", action="store_true", help="play each version with afplay")
    a = ap.parse_args()
    if audio_enhance.find_ffmpeg() is None:
        print("ffmpeg is not installed: there is nothing to demonstrate")
        return 1

    folder = tempfile.mkdtemp(prefix="mm-demo012-")
    db = os.path.join(folder, "meetingmind.db")
    keys = audio_store.MemoryKeyStore()
    transcript.set_key_store(keys)
    audio = noisy_sentence(folder)
    length_ms = len(audio) * 1000 // audio_store.BYTES_PER_SECOND

    store = Store(db, SystemClock())
    mid = store.detect_meeting("zoom", "demo-012")[0]["id"]
    store.end_meeting(mid, "demo")
    transcript.save(transcript.transcript_path(folder, mid), mid,
                    [transcript.make_segment("microphone", 0, length_ms, SENTENCE)], store)
    store.close()
    path = audio_store.segment_path(os.path.join(folder, "audio"), mid, "microphone", 1)
    writer = audio_store.EncryptedAudioWriter(path, keys.get_or_create(), mid, "microphone", 1)
    writer.write(audio)
    writer.close()
    with open(path, "rb") as f:
        stored = f.read()

    def store_factory():
        return Store(db, SystemClock())

    live_session.TranscribingCapture(NoCapture(), folder, store_factory,
                                     lambda m: None)._log_audio_settings(mid)

    server = review_server.ReviewServer(folder, os.path.join(folder, "audio"), mid,
                                        store_factory, keys, page=b"demo", log=io.StringIO())
    threading.Thread(target=server.serve_forever, daemon=True).start()

    def play(name, noise_reduction, enhancement):
        audio_enhance.save_settings(folder, {"noise_reduction": noise_reduction,
                                             "enhancement": enhancement})
        wav = fetch(server)
        out = os.path.join(folder, name + ".wav")
        with open(out, "wb") as f:
            f.write(wav)
        heard = samples(wav)
        quiet = audioop.rms(heard[RATE:3 * RATE], 2)                    # noise alone
        voice = audioop.rms(heard[QUIET_S * 2 * RATE:-QUIET_S * 2 * RATE], 2)
        print("%-26s noise %5d   voice %5d   %s" % (name, quiet, voice, out))
        if a.play:
            subprocess.run(["afplay", out], check=True, timeout=60)

    try:
        print("Levels of each version (higher is louder):\n")
        play("1-as-recorded", False, False)
        play("2-noise-reduction", True, False)
        play("3-with-enhancement", True, True)
        with unittest.mock.patch.object(audio_enhance, "find_ffmpeg", lambda: None):
            play("4-ffmpeg-missing", True, False)
    finally:
        server.shutdown()
        server.server_close()

    with open(path, "rb") as f:
        print("\nStored recording unchanged: %s" % (f.read() == stored))
    print("\nAudit log:")
    store = store_factory()
    for e in store.entries(mid):
        if e["event"] in ("audio.settings", "audio.enhanced"):
            d = e["detail"]
            print("  %-15s %-5s noise_reduction=%-5s enhancement=%-5s %s"
                  % (e["event"], e["status"], d["settings"]["noise_reduction"],
                     d["settings"]["enhancement"], d["reason"] or ""))
    store.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
