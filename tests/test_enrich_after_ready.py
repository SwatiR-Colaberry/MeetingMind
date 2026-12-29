"""STORY-L06: a meeting is ready as soon as its transcript is saved; voices and echo marks follow,
and a crash before they finish is picked up again, once."""
import fcntl
import os
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from test_post_meeting import Base, tone  # noqa: E402
from meetingmind import diarizer, post_meeting, transcript  # noqa: E402


class Killed(BaseException):
    """The app dying mid-step: not an Exception, so no handler may swallow it."""


class Enrich(Base):
    def prepare(self):
        self.record("microphone", 1, tone(4))
        self.record("system_audio", 1, tone(4))
        self.end()

    def enrich_job(self, diarize):
        return self.job(diarize=diarize, compare=lambda mic, call, spans: [None] * len(spans))

    def remote_lines(self):
        return [s for s in self.saved() if s.source == "system_audio"]

    def test_ready_and_notified_before_the_voices_step_runs(self):
        self.prepare()
        seen = {}

        def diarize(pcm):
            seen["status"] = self.store.meeting(self.mid)["status"]
            seen["notes"] = [n["type"] for n in self.notes()]
            return [(0, 4000, "A")]

        self.assertEqual(self.enrich_job(diarize).process(self.mid)["status"], "generated")
        self.assertEqual(seen, {"status": "done", "notes": ["transcript_ready"]})
        self.assertEqual({s.speaker for s in self.remote_lines()}, {"Voice 1"})
        self.assertEqual(len(self.events(post_meeting.ENRICH_DONE)), 1)
        self.assertEqual(len(self.notes()), 1)            # one notification, not two

    def test_a_crash_in_the_voices_step_is_finished_once_by_the_next_sweep(self):
        self.prepare()

        def crash(pcm):
            raise Killed()

        with self.assertRaises(Killed):
            self.enrich_job(crash).process(self.mid)
        self.assertEqual(self.store.meeting(self.mid)["status"], "done")   # still ready
        self.assertEqual(self.events(post_meeting.ENRICH_DONE), [])
        self.assertEqual({s.speaker for s in self.remote_lines()}, {"Remote"})
        calls = []

        def diarize(pcm):
            calls.append(1)
            return [(0, 4000, "A")]

        job = self.enrich_job(diarize)
        self.assertEqual(job.finish_enrichment(), [self.mid])
        self.assertEqual({s.speaker for s in self.remote_lines()}, {"Voice 1"})
        self.assertEqual(job.finish_enrichment(), [])         # nothing left to do
        job.run_pending()
        self.assertEqual(len(calls), 1)                      # the diarizer ran once
        self.assertEqual(len(self.events(post_meeting.ENRICH_DONE)), 1)
        self.assertEqual(len(self.notes()), 1)                # no second "ready"

    def test_a_diarizer_failure_leaves_the_meeting_ready_and_is_not_retried_for_ever(self):
        self.prepare()
        calls = []

        def broken(pcm):
            calls.append(1)
            raise diarizer.DiarizerFailed("no answer")

        job = self.enrich_job(broken)
        self.assertEqual(job.process(self.mid)["status"], "generated")
        self.assertEqual(self.store.meeting(self.mid)["status"], "done")
        self.assertEqual({s.speaker for s in self.remote_lines()}, {"Remote"})
        self.assertIn("no answer", self.log.getvalue())
        self.assertEqual(len(self.events("transcript.voices_failed")), 1)
        job.run_pending()
        self.assertEqual(len(calls), 1)

    def test_history_says_voices_are_still_being_added_until_the_step_finishes(self):
        self.prepare()
        with self.assertRaises(Killed):
            self.enrich_job(lambda pcm: (_ for _ in ()).throw(Killed())).process(self.mid)
        row = [r for r in post_meeting.history(self.store, self.data_dir) if r["id"] == self.mid][0]
        self.assertEqual(row["transcript"], "ready")
        self.assertIn("voices still being added", row["note"])
        self.enrich_job(lambda pcm: [(0, 4000, "A")]).finish_enrichment()
        row = [r for r in post_meeting.history(self.store, self.data_dir) if r["id"] == self.mid][0]
        self.assertNotIn("voices still being added", row["note"])

    def test_an_unexpected_error_in_the_step_is_not_a_failed_transcript_and_is_capped(self):
        self.prepare()
        calls = []

        def odd(pcm):
            calls.append(1)
            raise RuntimeError("something nobody expected")

        job = self.enrich_job(odd)
        result = job.run_pending()                     # the transcript itself is fine
        self.assertEqual([r["status"] for r in result], ["generated"])
        self.assertEqual(self.events("transcript.post_failed"), [])
        self.assertEqual(self.store.meeting(self.mid)["status"], "done")
        self.assertGreaterEqual(len(self.events(post_meeting.ENRICH_FAILED)), 1)
        self.assertIn("something nobody expected", self.log.getvalue())
        for _ in range(6):                             # the sweeps that follow
            job.run_pending()
        self.assertEqual(len(calls), post_meeting.MAX_ATTEMPTS)    # capped, then given up
        self.assertEqual(len(self.events(post_meeting.ENRICH_FAILED)), post_meeting.MAX_ATTEMPTS)
        done = self.events(post_meeting.ENRICH_DONE)
        self.assertEqual(len(done), 1)
        self.assertTrue(done[0]["detail"]["gave_up"])
        self.assertEqual(len(self.notes()), 1)


class TwoProcesses(Base):
    """The record command and the app's worker both finish a meeting whose transcript was made
    live: only one may do it."""

    def prepare(self):
        self.record("microphone", 1, tone(4))
        self.record("system_audio", 1, tone(4))
        self.end()
        transcript.save(transcript.transcript_path(self.data_dir, self.mid), self.mid,
                        [transcript.make_segment("microphone", 0, 2000, "hello"),
                         transcript.make_segment("system_audio", 2000, 4000, "hi")], self.store)

    def test_a_second_process_leaves_the_voices_and_echo_step_to_the_first(self):
        self.prepare()
        compared, second = [], []

        def compare(mic, call, spans):
            compared.append(1)
            if len(compared) == 1:          # the other process sweeps while this one is busy
                second.append(other.finish_enrichment())
            return [1.0] * len(spans)

        def job():
            return self.job(diarize=lambda pcm: [(0, 4000, "A")], compare=compare)

        other = job()
        self.assertEqual(job().process(self.mid)["status"], "ready")
        self.assertEqual(second, [[]])
        self.assertEqual(len(compared), 1)
        self.assertEqual(self.events("transcript.echo_failed"), [])
        self.assertEqual(self.events("transcript.voices_failed"), [])
        self.assertEqual(len(self.events(post_meeting.ENRICH_DONE)), 1)

    def test_a_live_transcript_another_process_is_finishing_is_busy(self):
        self.prepare()
        job = self.job()
        os.makedirs(job.lock_dir(), exist_ok=True)
        with open(job.lock_path(self.mid), "a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            self.assertEqual(job.process(self.mid), {"status": "busy"})
        self.assertEqual(self.store.meeting(self.mid)["status"], "processing")
        self.assertEqual(self.events("meeting.transcript_ready"), [])


if __name__ == "__main__":
    unittest.main()
