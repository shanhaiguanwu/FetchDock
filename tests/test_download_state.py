"""DownloadTask state transitions while a probe is still in flight."""
import tempfile
import threading
import unittest

from fetchdock.downloader import DownloadTask


class ProbePauseRaceTests(unittest.TestCase):
    def _task_with_gated_probe(self, directory):
        task = DownloadTask("https://example.test/file.bin", directory, threads=1, filename="file.bin")
        entered, release = threading.Event(), threading.Event()
        segments_started = threading.Event()

        def probe():
            entered.set()
            release.wait(2)
            return 4, True, None, "file.bin", "application/octet-stream", task.url

        def segments():
            segments_started.set()
            return "ok"

        task._probe = probe
        task._plan = lambda: None
        task._run_segments = segments
        task._finalize = lambda: None
        return task, entered, release, segments_started

    def test_pause_during_probe_is_not_overwritten_when_probe_finishes(self):
        with tempfile.TemporaryDirectory() as directory:
            task, entered, release, segments_started = self._task_with_gated_probe(directory)
            task.start()
            self.assertTrue(entered.wait(2))
            task.pause()
            self.assertEqual(task.state, "paused")
            release.set()
            self.assertFalse(segments_started.wait(0.2))
            self.assertEqual(task.state, "paused")
            task.resume()
            self.assertTrue(segments_started.wait(2))
            task._worker.join(timeout=2)
            self.assertEqual(task.state, "done")

    def test_cancel_during_probe_wakes_the_paused_worker(self):
        with tempfile.TemporaryDirectory() as directory:
            task, entered, release, segments_started = self._task_with_gated_probe(directory)
            task.start()
            self.assertTrue(entered.wait(2))
            task.pause()
            task.cancel(keep_parts=True)
            release.set()
            self.assertFalse(segments_started.wait(0.2))
            task._worker.join(timeout=2)
            self.assertFalse(task._worker.is_alive())
            self.assertEqual(task.state, "cancelled")


if __name__ == "__main__":
    unittest.main()
