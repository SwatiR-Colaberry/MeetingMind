"""STORY-010: audio recorded but not transcribed when MeetingMind died is filled in after the call."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import os  # noqa: E402

from test_post_meeting import Base, tone  # noqa: E402
from meetingmind import live_session, live_transcriber, post_meeting, transcript  # noqa: E402
from meetingmind.live_transcriber import TranscriptionFailed  # noqa: E402
from meetingmind.transcript import make_segment  # noqa: E402


def line(start, end, text):
    return make_segment("microphone", start, end, text)


class MissingAudio(Base):
    def crashed_and_resumed(self):
        """9 s recorded; lines for 0-3 s before the crash, the resumed pass heard 6-9 s."""
        self.record("microphone", 1, tone(6), end=False)
        self.record("microphone", 2, tone(3))
        self.earlier = [line(0, 3000, "before")]
        self.save(self.earlier + [line(6000, 9000, "after")])
        self.store.audit("transcript.gap", "error", self.mid,
                         {"missing": live_session._missing(self.earlier, {"microphone": 6000})})
        self.end()

    def save(self, segments):
        transcript.save(transcript.transcript_path(self.data_dir, self.mid), self.mid,
                        segments, self.store)

    def test_the_missing_stretch_is_transcribed_and_other_lines_are_kept(self):
        self.crashed_and_resumed()
        self.assertEqual(self.job().process(self.mid)["status"], "ready")
        self.assertEqual([(s.start_ms, s.text) for s in self.saved()],
                         [(0, "before"), (3000, "microphone at 3000"), (6000, "after")])
        [done] = self.events(post_meeting.RECOVERED)
        self.assertEqual(done["detail"]["lines_added"], 1)
        self.assertEqual(done["detail"]["ranges_ms"], {"microphone": [[3000, 6000]]})

    def test_a_second_run_adds_nothing(self):
        self.crashed_and_resumed()
        job = self.job()
        job.process(self.mid)
        before = self.saved()
        path = transcript.transcript_path(self.data_dir, self.mid)
        self.assertEqual(job._recover(self.mid, path, before), before)
        self.assertEqual(len(self.calls), 1)

    def test_whisper_failing_is_retried_then_the_meeting_is_shown_as_it_is(self):
        self.crashed_and_resumed()

        def broken(pcm, source, start_ms):
            raise TranscriptionFailed("no answer")

        job = self.job(transcribe=broken)
        for _ in range(post_meeting.MAX_ATTEMPTS - 1):
            self.assertEqual(job.process(self.mid)["status"], "failed")
            self.assertEqual(self.store.meeting(self.mid)["status"], "processing")
        self.assertEqual(job.process(self.mid)["status"], "ready")
        self.assertEqual([s.text for s in self.saved()], ["before", "after"])
        self.assertEqual(len(self.events(post_meeting.RECOVER_FAILED)), post_meeting.MAX_ATTEMPTS)
        self.assertEqual(self.events(post_meeting.RECOVERED), [])

    def test_quit_then_restart_then_crash_keeps_everything(self):
        self.record("microphone", 1, tone(3))
        self.record("microphone", 2, tone(6), end=False)
        self.save([line(0, 3000, "before the quit")])
        live = live_transcriber.live_path(self.data_dir, self.mid)
        os.makedirs(os.path.dirname(live), exist_ok=True)
        transcript.save(live, self.mid, [line(0, 3000, "before the quit"),
                                         line(3000, 6000, "after the restart")], self.store)
        self.end()
        old = self.clock.now().timestamp() + 3600          # the working copy has gone quiet
        self.assertEqual(self.job(wall_time=lambda: old + 10 ** 9).process(self.mid)["status"],
                         "ready")
        self.assertEqual([s.text for s in self.saved()],
                         ["before the quit", "after the restart", "microphone at 6000"])
        self.assertFalse(os.path.exists(live))


if __name__ == "__main__":
    unittest.main()
