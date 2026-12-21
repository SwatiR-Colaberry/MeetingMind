"""Sound-based echo marking: meetingmind/echo_audio.py and echo_program.py."""
import os
import random
import struct
import sys
import tempfile
import unittest

from meetingmind import echo_audio, transcript
from meetingmind.transcript import make_segment

from tests.test_post_meeting import Base, tone

REAL_PY = os.environ.get("MM_DIARIZER_PYTHON")


def noise(seed, seconds, level=4000):
    r = random.Random(seed)
    return [int(r.uniform(-level, level)) for _ in range(int(16000 * seconds))]


def pcm(samples):
    return struct.pack("<%dh" % len(samples), *samples)


class Marking(Base):
    def setUp(self):
        super().setUp()
        previous = transcript._KEY_STORE
        transcript.set_key_store(self.keystore)
        self.addCleanup(transcript.set_key_store, previous)
        self.record("microphone", 1, tone(4))
        self.record("system_audio", 1, tone(4))
        self.end()
        self.path = transcript.transcript_path(self.data_dir, self.mid)
        transcript.save(self.path, self.mid, [
            make_segment("microphone", 0, 2000, "that you mentioned earlier"),
            make_segment("system_audio", 100, 2100, "that you mentioned in the event"),
            make_segment("microphone", 2000, 4000, "my own reply to that")], self.store)

    def mark(self, scores, **kw):
        return echo_audio.mark(self.data_dir, self.keystore, self.store, self.mid,
                               lambda mic, call, spans: scores, **kw)

    def flags(self):
        return [s.heard_on_call for s in self.saved() if s.source == "microphone"]

    def test_marks_only_the_copy_and_the_page_dims_it(self):
        out = self.mark([0.85, 0.05])
        self.assertEqual(out, {"you_lines": 2, "marked": 1, "changed": 1})
        self.assertEqual(self.flags(), [True, False])
        self.assertEqual(transcript.likely_echo(self.saved()), [True, False, False])
        self.assertEqual([s.text for s in self.saved()][2], "my own reply to that")

    def test_twice_writes_once_and_clear_takes_it_off(self):
        self.mark([0.85, 0.05])
        self.assertEqual(self.mark([0.85, 0.05])["changed"], 0)
        self.assertEqual(len(self.events(echo_audio.EVENT)), 1)
        self.mark([], clear=True)
        self.assertEqual(self.flags(), [False, False])

    def test_dry_run_and_a_failed_comparison_leave_the_file_as_it_was(self):
        with open(self.path, "rb") as f:
            before = f.read()
        self.mark([0.9, 0.9], dry_run=True)

        def broken(mic, call, spans):
            raise echo_audio.EchoError("boom")
        with self.assertRaises(echo_audio.EchoError):
            echo_audio.mark(self.data_dir, self.keystore, self.store, self.mid, broken)
        with open(self.path, "rb") as f:
            self.assertEqual(f.read(), before)

    def test_a_correction_made_during_the_comparison_is_not_overwritten(self):
        def compare(mic, call, spans):
            transcript.save(self.path, self.mid,
                            [make_segment("microphone", 0, 2000, "corrected")], self.store)
            return [0.9, 0.9]
        with self.assertRaises(echo_audio.EchoError):
            echo_audio.mark(self.data_dir, self.keystore, self.store, self.mid, compare)
        self.assertEqual([s.text for s in self.saved()], ["corrected"])

    def test_after_the_meeting_it_runs_and_a_failure_still_gives_the_transcript(self):
        self.job(compare=lambda mic, call, spans: [0.9, 0.0]).process(self.mid)
        self.assertEqual(self.flags(), [True, False])
        self.assertEqual(self.store.meeting(self.mid)["status"], "done")

    def test_a_failure_after_the_meeting_is_audited(self):
        def broken(mic, call, spans):
            raise echo_audio.EchoError("boom")
        self.job(compare=broken).process(self.mid)
        self.assertEqual(self.store.meeting(self.mid)["status"], "done")
        self.assertEqual(len(self.events(echo_audio.FAILED)), 1)
        self.assertEqual(self.flags(), [False, False])

    def test_a_call_line_cannot_carry_the_mark(self):
        data = transcript.to_dict(self.mid, self.saved())
        data["segments"][1]["heard_on_call"] = True
        with self.assertRaises(transcript.TranscriptError):
            transcript.from_dict(data)


class Program(unittest.TestCase):
    def program(self, body):
        fd, path = tempfile.mkstemp(suffix=".py")
        os.write(fd, body.encode())
        os.close(fd)
        self.addCleanup(os.remove, path)
        return path

    def run_fake(self, body, **kw):
        return echo_audio.compare_audio(b"\0\0", b"\0\0", [(0, 1)], sys.executable,
                                        self.program(body), **kw)

    def test_a_crash_a_bad_answer_and_a_hang_are_errors_after_a_capped_retry(self):
        for body, kw in (("raise SystemExit(3)", {}),
                         ("print('{\"version\": 1, \"scores\": []}')", {}),
                         ("import time; time.sleep(5)", {"timeout_s": 0.2})):
            seen = []
            with self.assertRaises(echo_audio.EchoError):
                self.run_fake(body, log=seen.append, **kw)
            self.assertEqual(len(seen), 1 + echo_audio.RETRIES)

    @unittest.skipUnless(REAL_PY, "needs the diarizer environment (MM_DIARIZER_PYTHON)")
    def test_real_sound_copy_own_voice_and_talking_over(self):
        call = noise(1, 9)
        delayed = [0] * 1600 + [s // 3 for s in call][:-1600]     # 100 ms later, quieter
        mine = noise(2, 9)
        mic = (delayed[:16000 * 3] + mine[16000 * 3:16000 * 6]
               + [a + b for a, b in zip(delayed[16000 * 6:], mine[16000 * 6:])])
        found = echo_audio.compare_audio(pcm(mic), pcm(call),
                                         [(0, 3000), (3000, 6000), (6000, 9000)], REAL_PY)
        self.assertGreaterEqual(found[0], echo_audio.THRESHOLD)    # only the speakers
        self.assertLess(found[1], 0.2)                             # only you
        self.assertLess(found[2], echo_audio.THRESHOLD)            # you over the speakers


if __name__ == "__main__":
    unittest.main()
