"""Direct unit tests for DownloadTask's controlled public interfaces."""
import json
from pathlib import Path
import tempfile
import unittest

from fetchdock.downloader import DownloadTask


class DownloadTaskPublicApiTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.url = "https://example.test/file.bin"

    def _task(self, **kwargs):
        kwargs.setdefault("filename", "file.bin")
        return DownloadTask(self.url, str(self.root), **kwargs)

    def test_attempt_token_tracks_worker_and_url_changes(self):
        task = self._task()
        self.assertEqual(task.attempt_token(), (None, self.url))
        token = task.attempt_token()
        task.replace_url("https://example.test/pending.bin")
        self.assertEqual(task.attempt_token(), token)
        worker = object()
        task._worker = worker
        self.assertEqual(task.attempt_token(), (worker, self.url))
        self.assertNotEqual(task.attempt_token(), token)
        another = object()
        task._worker = another
        self.assertNotEqual(task.attempt_token(), (worker, self.url))
        task.url = "https://example.test/changed.bin"
        self.assertEqual(task.attempt_token(), (another, task.url))

    def test_has_parts_matches_data_file_and_legacy_parts(self):
        task = self._task()
        self.assertFalse(task.has_parts())
        self.assertEqual(task.has_parts(), task._has_parts())
        task.final_path = str(self.root / "file.bin")
        self.assertFalse(task.has_parts())
        Path(task._data_path()).write_bytes(b"data")
        self.assertTrue(task.has_parts())
        self.assertEqual(task.has_parts(), task._has_parts())
        Path(task._data_path()).unlink()
        Path(task.final_path + ".part.0").write_bytes(b"legacy")
        self.assertTrue(task.has_parts())
        self.assertEqual(task.has_parts(), task._has_parts())
        self.assertFalse(DownloadTask(self.url, str(self.root)).has_parts())

    def test_prepare_for_restart_resets_pause_and_cancel_gates(self):
        task = self._task()
        task._pause_evt.clear()
        task._cancel_evt.set()
        self.assertFalse(task._pause_evt.is_set())
        self.assertTrue(task._cancel_evt.is_set())
        task.prepare_for_restart()
        self.assertTrue(task._pause_evt.is_set())
        self.assertFalse(task._cancel_evt.is_set())
        task.prepare_for_restart()
        self.assertTrue(task._pause_evt.is_set())
        self.assertFalse(task._cancel_evt.is_set())

    def test_persistence_snapshot_copies_fields_and_isolates_mutations(self):
        task = DownloadTask(self.url, str(self.root), threads=3, filename="file.bin",
                            extra_headers={"Cookie": "session=old"},
                            source_url="https://example.test/entry")
        task.total = 100
        task.set_thread_limit(7)
        task.state = "paused"
        task.reject_webpage = True
        task.replace_url("https://example.test/new.bin",
                         browser_headers={"Cookie": "session=fresh"})
        snapshot = task.persistence_snapshot()
        self.assertEqual(snapshot, {
            "state": "paused",
            "url": self.url,
            "output_dir": str(self.root),
            "filename": "file.bin",
            "total": 100,
            "threads": 7,
            "extra_headers": {"Cookie": "session=old"},
            "reject_webpage": True,
            "source_url": "https://example.test/entry",
            "pending_url": "https://example.test/new.bin",
            "pending_browser_headers": {"Cookie": "session=fresh"},
            "pending_mirror_url": None,
        })
        snapshot["extra_headers"]["Cookie"] = "changed"
        snapshot["pending_browser_headers"]["Cookie"] = "changed"
        snapshot["url"] = "changed"
        self.assertEqual(task.extra_headers, {"Cookie": "session=old"})
        self.assertEqual(task._pending_browser_headers, {"Cookie": "session=fresh"})
        self.assertEqual(task.url, self.url)

    def test_persistence_snapshot_defaults_and_mirror_pending_precedence(self):
        task = DownloadTask(self.url, str(self.root))
        snapshot = task.persistence_snapshot()
        self.assertEqual(snapshot, {
            "state": "idle",
            "url": self.url,
            "output_dir": str(self.root),
            "filename": "",
            "total": None,
            "threads": 8,
            "extra_headers": {},
            "reject_webpage": False,
            "source_url": None,
            "pending_url": None,
            "pending_browser_headers": None,
            "pending_mirror_url": None,
        })
        task.state = "error"
        task.switch_source("https://example.test/mirror.bin")
        snapshot = task.persistence_snapshot()
        self.assertIsNone(snapshot["pending_url"])
        self.assertIsNone(snapshot["pending_browser_headers"])
        self.assertEqual(snapshot["pending_mirror_url"],
                         "https://example.test/mirror.bin")
        task.replace_url("https://example.test/replaced.bin")
        snapshot = task.persistence_snapshot()
        self.assertEqual(snapshot["pending_url"], "https://example.test/replaced.bin")
        self.assertIsNone(snapshot["pending_browser_headers"])
        self.assertIsNone(snapshot["pending_mirror_url"])

    def test_restore_transfer_mode_updates_stats_and_metadata(self):
        task = self._task(threads=4)
        task.final_path = str(self.root / "file.bin")
        task.total = 100
        task._segments = [(0, 0, 99)]
        task._segment_downloaded = {0: 10}
        Path(task._data_path()).write_bytes(bytes(100))
        task.restore_transfer_mode(use_range=False, degraded=True)
        self.assertEqual(task.get_stats()["threads"], 1)
        self.assertTrue(task._save_meta())
        meta = json.loads(Path(task._meta_path()).read_text(encoding="utf-8"))
        self.assertEqual(meta["threads"], 1)
        self.assertFalse(meta["use_range"])
        self.assertTrue(meta["degraded"])
        self.assertNotIn("segments", meta)
        self.assertNotIn("downloaded", meta)
        task.restore_transfer_mode(use_range=True, degraded=False)
        self.assertEqual(task.get_stats()["threads"], 4)
        self.assertTrue(task._save_meta())
        meta = json.loads(Path(task._meta_path()).read_text(encoding="utf-8"))
        self.assertEqual(meta["threads"], 4)
        self.assertTrue(meta["use_range"])
        self.assertFalse(meta["degraded"])
        self.assertEqual(meta["segments"], [[0, 0, 99]])
        self.assertEqual(meta["downloaded"], {"0": 10})
        task.restore_transfer_mode(use_range=0, degraded=1)
        self.assertFalse(task._use_range)
        self.assertTrue(task._degraded)


if __name__ == "__main__":
    unittest.main()
