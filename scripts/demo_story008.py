"""STORY-008 demo, on made-up data in a temp folder (no real meeting, no whisper).

    python3 scripts/demo_story008.py

A synthetic 6 s call is recorded as encrypted audio with no live transcript. The meeting ends and
the post-meeting job makes the transcript, marks it done, sends "transcript ready", and the
history lists it. Then the failure paths: no audio, whisper missing, a line without a speaker.
"""
import math
import os
import shutil
import struct
import sys
import tempfile

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

from meetingmind import post_meeting, transcript  # noqa: E402
from meetingmind.audio_store import EncryptedAudioWriter, MemoryKeyStore, segment_path  # noqa: E402
from meetingmind.clock import FakeClock  # noqa: E402
from meetingmind.live_transcriber import TranscriptionFailed, window_ms  # noqa: E402
from meetingmind.notify import Notifier, outbox_dir  # noqa: E402
from meetingmind.store import Store  # noqa: E402

RATE = 16000


def tone(seconds):
    return b"".join(struct.pack("<h", int(8000 * math.sin(2 * math.pi * 440 * i / RATE)))
                    for i in range(int(RATE * seconds)))


def fake_whisper(pcm, source, start_ms):
    return [transcript.make_segment(source, start_ms, start_ms + window_ms(pcm),
                                    "(made-up words from the %s)" % source)]


def main():
    data = tempfile.mkdtemp()
    try:
        clock, keys = FakeClock(), MemoryKeyStore()
        store = Store(os.path.join(data, "demo.db"), clock)
        quiet = open(os.devnull, "w")

        def job(make=lambda: fake_whisper):
            return post_meeting.PostMeeting(store, data, keys, make_transcribe=make, log=quiet,
                                            notifier=Notifier(store, outbox_dir(data), log=quiet),
                                            window_s=3.0)

        def call(call_id, audio=True):
            m, _ = store.detect_meeting("zoom", call_id)
            if audio:
                for src in ("microphone", "system_audio"):
                    w = EncryptedAudioWriter(segment_path(os.path.join(data, "audio"), m["id"],
                                                          src, 1), keys.get_or_create(),
                                             m["id"], src, 1)
                    w.write(tone(6))
                    w.close()
            clock.advance(60)
            store.end_meeting(m["id"], "call ended")
            return m["id"]

        print("1. A call ends and the live pass left no transcript (whisper was not available).")
        mid = call("demo-1")
        print("   status before:", store.meeting(mid)["status"])
        print("   job:", job().process(mid))
        print("   status after: ", store.meeting(mid)["status"])
        print("   notification: ", [n for n in os.listdir(outbox_dir(data))])

        print("2. The meeting history lists it:")
        print("   " + post_meeting.render_history(post_meeting.history(store, data)).replace(
            "\n", "\n   "))

        print("3. Timestamps and speakers are in the saved file and the audit line:")
        for seg in transcript.load(transcript.transcript_path(data, mid))[1]:
            print("   " + transcript.render_line(seg))
        gen = store.entries(mid, "transcript.generated")[0]["detail"]
        print("   audit: mode=%s speakers=%s sha256=%s..." % (gen["mode"], gen["speakers"],
                                                               gen["sha256"][:12]))

        print("4. Failure: no audio was recorded.")
        bad = call("demo-2", audio=False)
        print("   job:", job().process(bad))
        print("   history:", post_meeting.history(store, data)[0]["note"])

        print("5. Failure: whisper missing is tried %d times, then closed with the reason."
              % post_meeting.MAX_ATTEMPTS)
        miss = call("demo-3")

        def no_whisper():
            raise TranscriptionFailed("whisper-cli not found")
        for _ in range(post_meeting.MAX_ATTEMPTS):
            print("   job:", job(no_whisper).process(miss)["status"])
        print("   history:", post_meeting.history(store, data)[0]["note"])

        print("6. Failure: a line without its speaker is refused, nothing is saved.")
        nospk = call("demo-4")
        r = job(lambda: lambda p, s, t: [transcript.Segment(t, t + 500, s, "", "hi")]
                ).process(nospk)
        print("   job:", r["status"], "-", r["error"])
        print("   transcript file exists:",
              os.path.exists(transcript.transcript_path(data, nospk)))
        store.close()
    finally:
        shutil.rmtree(data)


if __name__ == "__main__":
    main()
