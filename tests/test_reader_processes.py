"""No display, user storage or external services required."""
from concurrent.futures import CancelledError, ThreadPoolExecutor
import os
import signal
import threading
import time
import unittest
from unittest.mock import patch

from open_law_lens import reader_processes as cpu
from open_law_lens.citation_context import CitationContext
from open_law_lens.reader_jobs import Annotation, Extraction


class Lanes(unittest.TestCase):
    def setUp(self):
        self.pool = cpu.ReaderProcesses()
        self.extract = Extraction.select(dict(html_with_citations='<p>Unicode é Ω</p>' * 1500,
                                              plain_text='ignored', token='ignored'))
        self.notes = Annotation('See In re L.G. (Mar. 6, 2026, A173218) ___ Cal.App.5th ___.',
                                CitationContext(california=True), ())
        self.current = lambda: True
        self.addCleanup(self.shutdown)

    def shutdown(self):
        self.pool.close()
        for lane in (self.pool.extraction, self.pool.annotations):
            if lane.thread:
                lane.thread.join(3)
                self.assertFalse(lane.thread.is_alive())
                self.assertIsNone(lane.process)

    def wait_for(self, condition):
        until = time.monotonic() + 3
        while not condition():
            self.assertLess(time.monotonic(), until)
            time.sleep(.002)

    def test_short_disabled_and_stale(self):
        self.pool.run(Extraction.select({'plain_text': 'text'}), self.current)
        self.pool.run(Annotation('text', self.notes.context, ()), self.current)
        with self.assertRaises(CancelledError):
            self.pool.run(self.extract, lambda: False)
        self.pool.enabled = False
        self.assertEqual(self.pool.run(self.notes, self.current), self.notes.run())
        self.assertIsNone(self.pool.extraction.thread)
        self.assertIsNone(self.pool.annotations.thread)

    def test_private_reuse_and_closed_children(self):
        self.assertNotIn('ignored', repr(self.extract))
        children = []
        for job, lane in ((self.extract, self.pool.extraction), (self.notes, self.pool.annotations)):
            self.assertEqual(self.pool.run(job, self.current), job.run())
            child = lane.process
            children.append(child)
            self.assertEqual(child.args[1:5], ['-I', '-B', '-m', 'open_law_lens.reader_worker'])
            self.assertEqual(self.pool.run(job, self.current), job.run())
            self.assertIs(lane.process, child)
        self.assertNotEqual(children[0].pid, children[1].pid)
        self.shutdown()
        self.assertTrue(all(child.poll() is not None for child in children))
        with self.assertRaises(CancelledError):
            self.pool.run(self.notes, self.current)

    def test_failures_disable_only_broken_lane(self):
        with patch.object(self.pool.annotations, '_launch', side_effect=OSError) as launch:
            for _ in range(3):
                self.assertEqual(self.pool.run(self.notes, self.current), self.notes.run())
            self.assertEqual(launch.call_count, 2)
        self.pool.run(self.extract, self.current)
        self.assertIsNotNone(self.pool.extraction.process)

    def test_stalled_start_falls_back_once_and_reaps(self):
        lane = self.pool.annotations
        children = []
        launch = lane._launch

        def stopped():
            launch()
            children.append(lane.process)
            lane.process.send_signal(signal.SIGSTOP)

        with patch.object(lane, '_launch', side_effect=stopped), patch.object(cpu, 'START_TIMEOUT', .06):
            self.assertEqual(self.pool.run(self.notes, self.current), self.notes.run())
        self.assertEqual(lane.failures, 1)
        self.assertIsNotNone(children[0].poll())

    def test_reject_out_of_bounds_decorations(self):
        from open_law_lens.citation_links import CitationStyleSpan
        from open_law_lens.reader_jobs import Decorations
        bad = Decorations((), (CitationStyleSpan(0, len(self.notes.text) + 1),))
        with patch.object(self.pool.annotations, 'submit', return_value=bad):
            with self.assertRaises(ValueError):
                self.pool.run(self.notes, self.current)

    def test_dead_child_fallback_and_hung_job_no_retry(self):
        self.pool.run(self.notes, self.current)
        lane = self.pool.annotations
        lane.process.kill()
        lane.process.wait(2)
        self.assertEqual(self.pool.run(self.notes, self.current), self.notes.run())
        self.assertEqual(lane.failures, 1)
        self.pool.run(self.notes, self.current)
        child = lane.process
        child.send_signal(signal.SIGSTOP)
        with patch.object(cpu, 'JOB_TIMEOUT', .08), patch.object(Annotation, 'run', side_effect=AssertionError):
            with self.assertRaises(TimeoutError):
                self.pool.run(self.notes, self.current)
        self.assertIsNotNone(child.poll())

    def test_blocked_annotation_never_queues_extraction_or_all_clicks(self):
        self.pool.run(self.notes, self.current)
        lane = self.pool.annotations
        child = lane.process
        child.send_signal(signal.SIGSTOP)
        old = threading.Event()
        serial = lane.serial
        with ThreadPoolExecutor(3) as threads, patch.object(cpu, 'SUPERSEDED_GRACE', .35):
            a = threads.submit(self.pool.run, self.notes, lambda: not old.is_set())
            self.wait_for(lambda: lane.serial != serial)
            self.pool.run(self.extract, self.current)
            self.assertFalse(a.done())
            old.set()
            b = threads.submit(self.pool.run, self.notes, self.current)
            self.wait_for(lambda: lane.pending is not None)
            c = threads.submit(self.pool.run, self.notes, self.current)
            with self.assertRaises(CancelledError):
                b.result(1)
            with self.assertRaises(CancelledError):
                a.result(2)
            self.assertEqual(c.result(3), self.notes.run())
            self.assertIsNotNone(child.poll())
            self.assertEqual(lane.serial, serial + 2)

    def test_close_reaps_stopped_worker(self):
        self.pool.run(self.extract, self.current)
        lane = self.pool.extraction
        serial = lane.serial
        child = lane.process
        os.kill(child.pid, signal.SIGSTOP)
        with ThreadPoolExecutor(1) as threads:
            work = threads.submit(self.pool.run, self.extract, self.current)
            self.wait_for(lambda: lane.serial != serial)
            self.pool.close()
            with self.assertRaises(CancelledError):
                work.result(2)
            self.assertIsNotNone(child.poll())
