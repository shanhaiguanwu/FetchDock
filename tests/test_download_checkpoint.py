"""Direct unit tests for fetchdock.download.checkpoint."""
import json
import os
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch

from fetchdock.download import checkpoint


class FakeTask:
    def __init__(self, output_dir=".", final_path=True):
        self.output_dir = output_dir
        self.final_path = os.path.join(output_dir, "file.bin") if final_path else None
        self.url = "https://example.test/file.bin"
        self.source_url = None
        self.filename = "file.bin"
        self.total = 100
        self.threads = 4
        self.thread_limit = 4
        self._use_range = True
        self._degraded = False
        self._etag = '"etag"'
        self._resume_bytes = 0
        self._downloaded = 0
        self._segments = []
        self._segment_downloaded = {}
        self._lock = threading.Lock()
        self.logs = []

    def _log(self, message):
        self.logs.append(message)

    def _data_path(self):
        return checkpoint.data_path(self)

    def _meta_path(self):
        return checkpoint.meta_path(self)

    def _legacy_parts(self):
        return checkpoint.legacy_parts(self)

    def _has_parts(self):
        return checkpoint.has_parts(self)

    def _restore_segment_layout(self, layout):
        return checkpoint.restore_segment_layout(self, layout)

    def _default_layout(self, threads=None):
        return checkpoint.default_layout(self, threads)

    def _restore_progress(self, downloaded):
        return checkpoint.restore_progress(self, downloaded)


class CheckpointTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)

    def test_suffix_constants(self):
        self.assertEqual(checkpoint.META_SUFFIX, ".tdm.json")
        self.assertEqual(checkpoint.PART_SUFFIX, ".part")
        self.assertEqual(checkpoint.DATA_SUFFIX, ".tdm.part")
        self.assertEqual(checkpoint.META_VERSION, 3)

    def test_checkpoint_bytes_uses_largest_known_progress(self):
        task = FakeTask()
        self.assertEqual(checkpoint.checkpoint_bytes(task), 0)
        task._resume_bytes = 10
        task._downloaded = 20
        self.assertEqual(checkpoint.checkpoint_bytes(task), 30)
        task._segment_downloaded = {0: 25, 1: 20}
        self.assertEqual(checkpoint.checkpoint_bytes(task), 45)

    def test_paths_append_suffixes(self):
        task = FakeTask("D:/downloads")
        self.assertEqual(checkpoint.data_path(task), task.final_path + checkpoint.DATA_SUFFIX)
        self.assertEqual(checkpoint.meta_path(task), task.final_path + checkpoint.META_SUFFIX)

    def test_legacy_parts_sorted_numerically_and_ignores_unrelated_names(self):
        task = FakeTask(str(self.root))
        for name in ("file.bin.part.10", "file.bin.part.2", "file.bin.part.0",
                     "file.bin.part.x", "file.bin.part.-1", "other.bin.part.1"):
            (self.root / name).write_bytes(b"x")
        expected = [str(self.root / ("file.bin.part.%d" % index)) for index in (0, 2, 10)]
        self.assertEqual(checkpoint.legacy_parts(task), expected)
        self.assertEqual(checkpoint.legacy_parts(FakeTask(str(self.root), final_path=False)), [])
        self.assertEqual(checkpoint.legacy_parts(FakeTask(str(self.root / "missing"))), [])

    def test_has_parts_detects_data_file_and_legacy_parts(self):
        self.assertFalse(checkpoint.has_parts(FakeTask(str(self.root), final_path=False)))
        task = FakeTask(str(self.root))
        self.assertFalse(checkpoint.has_parts(task))
        Path(task._data_path()).write_bytes(b"data")
        self.assertTrue(checkpoint.has_parts(task))
        Path(task._data_path()).unlink()
        (self.root / "file.bin.part.0").write_bytes(b"legacy")
        self.assertTrue(checkpoint.has_parts(task))
        self.assertFalse(checkpoint.has_parts(FakeTask(str(self.root / "missing"))))

    def test_save_meta_and_load_meta_round_trip(self):
        task = FakeTask(str(self.root))
        task._segments = [(0, 0, 49), (1, 50, 99)]
        task._segment_downloaded = {0: 10, 1: 20}
        task.source_url = "https://example.test/entry"
        Path(task._data_path()).write_bytes(bytes(task.total))
        self.assertTrue(checkpoint.save_meta(task))
        meta_path = Path(task._meta_path())
        self.assertTrue(meta_path.is_file())
        self.assertFalse(Path(str(meta_path) + ".tmp").exists())
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
        self.assertEqual(meta["url"], task.url)
        self.assertEqual(meta["filename"], "file.bin")
        self.assertEqual(meta["total"], 100)
        self.assertEqual(meta["threads"], 4)
        self.assertTrue(meta["use_range"])
        self.assertFalse(meta["degraded"])
        self.assertEqual(meta["etag"], '"etag"')
        self.assertEqual(meta["source_url"], "https://example.test/entry")
        self.assertEqual(meta["segments"], [[0, 0, 49], [1, 50, 99]])
        self.assertEqual(meta["downloaded"], {"0": 10, "1": 20})
        self.assertEqual(meta["format"], checkpoint.META_VERSION)
        self.assertIsInstance(meta["created"], float)
        loaded = checkpoint.load_meta(task)
        self.assertEqual(loaded, meta)
        task.filename = "different.bin"
        self.assertIsNone(checkpoint.load_meta(task))

    def test_load_meta_rejects_missing_corrupt_and_non_dict_metadata(self):
        task = FakeTask(str(self.root))
        self.assertIsNone(checkpoint.load_meta(task))
        meta_path = Path(task._meta_path())
        for payload in ("{broken", "[]", "null", '"text"'):
            meta_path.write_text(payload, encoding="utf-8")
            with self.subTest(payload=payload):
                self.assertIsNone(checkpoint.load_meta(task))

    def test_save_meta_without_final_path_is_noop(self):
        task = FakeTask(str(self.root), final_path=False)
        self.assertFalse(checkpoint.save_meta(task))
        self.assertEqual(list(self.root.iterdir()), [])

    def test_save_meta_with_zero_progress_needs_no_data_file(self):
        task = FakeTask(str(self.root))
        task._segments = [(0, 0, 99)]
        task._segment_downloaded = {0: 0}
        self.assertTrue(checkpoint.save_meta(task))
        self.assertTrue(Path(task._meta_path()).is_file())
        self.assertFalse(Path(task._data_path()).exists())

    def test_save_meta_honors_segment_override_and_non_range_metadata(self):
        task = FakeTask(str(self.root))
        task._segments = [(0, 0, 49), (1, 50, 99)]
        task._segment_downloaded = {0: 7, 1: 8}
        Path(task._data_path()).write_bytes(bytes(task.total))
        self.assertTrue(checkpoint.save_meta(task, segments=[(0, 0, 99)]))
        meta = json.loads(Path(task._meta_path()).read_text(encoding="utf-8"))
        self.assertEqual(meta["segments"], [[0, 0, 99]])
        self.assertEqual(meta["downloaded"], {"0": 7})
        other = FakeTask(str(self.root))
        other.filename = "whole.bin"
        other._use_range = False
        other._degraded = True
        other._segments = [(0, None, None)]
        self.assertTrue(checkpoint.save_meta(other))
        whole = json.loads(Path(other._meta_path()).read_text(encoding="utf-8"))
        self.assertFalse(whole["use_range"])
        self.assertTrue(whole["degraded"])
        self.assertEqual(whole["threads"], 1)
        self.assertNotIn("segments", whole)
        self.assertNotIn("downloaded", whole)
        self.assertNotIn("format", whole)

    def test_save_meta_reports_fsync_failure_only_for_normal_saves(self):
        task = FakeTask(str(self.root))
        task._segments = [(0, 0, 99)]
        task._segment_downloaded = {0: 5}
        self.assertFalse(checkpoint.save_meta(task))
        self.assertTrue(task.logs)
        self.assertFalse(Path(task._meta_path()).exists())
        task.logs.clear()
        self.assertFalse(checkpoint.save_meta(task, segments=[(0, 0, 99)]))
        self.assertEqual(task.logs, [])

    def test_restore_resume_identity_requires_metadata_and_parts(self):
        task = FakeTask(str(self.root))
        task.total = None
        checkpoint.restore_resume_identity(task, None, 1, 64)
        self.assertIsNone(task.total)
        checkpoint.restore_resume_identity(task, {"total": 100}, 1, 64)
        self.assertIsNone(task.total)

    def test_restore_resume_identity_restores_layout_progress_and_source(self):
        task = FakeTask(str(self.root))
        Path(task._data_path()).write_bytes(bytes(60))
        meta = {
            "total": 100,
            "etag": '"restored"',
            "threads": 999,
            "use_range": True,
            "source_url": "https://huggingface.co/owner/repo/blob/main/file.bin",
            "segments": [[0, 0, 49], [1, 50, 99]],
            "downloaded": {"0": 55, "1": 99},
            "format": checkpoint.META_VERSION,
        }
        checkpoint.restore_resume_identity(task, meta, 1, 64)
        self.assertEqual(task.total, 100)
        self.assertEqual(task._etag, '"restored"')
        self.assertEqual(task.threads, 64)
        self.assertTrue(task._use_range)
        self.assertEqual(task._segments, [(0, 0, 49), (1, 50, 99)])
        self.assertEqual(task._segment_downloaded, {0: 50, 1: 10})
        self.assertTrue(task.source_url.endswith("/resolve/main/file.bin?download=true"))
        original_source = task.source_url
        checkpoint.restore_resume_identity(
            task, dict(meta, source_url="https://entry.example/file"), 1, 64)
        self.assertEqual(task.source_url, original_source)

    def test_restore_resume_identity_sets_non_hf_and_ignores_invalid_source(self):
        task = FakeTask(str(self.root))
        Path(task._data_path()).write_bytes(bytes(10))
        checkpoint.restore_resume_identity(task, {
            "total": 10, "threads": 1, "source_url": "https://entry.example/file",
            "segments": [[0, 0, 9]], "downloaded": {"0": 1},
            "format": checkpoint.META_VERSION,
        }, 1, 64)
        self.assertEqual(task.source_url, "https://entry.example/file")
        other = FakeTask(str(self.root))
        Path(other._data_path()).write_bytes(bytes(10))
        checkpoint.restore_resume_identity(other, {
            "total": 10, "threads": 1, "url": "https://example.test/file.bin",
            "segments": [[0, 0, 9]], "downloaded": {"0": 1},
            "format": checkpoint.META_VERSION,
        }, 1, 64)
        self.assertIsNone(other.source_url)

    def test_restore_resume_identity_rebuilds_default_layout_when_missing(self):
        task = FakeTask(str(self.root))
        Path(task._data_path()).write_bytes(bytes(10))
        meta = {"total": 10, "threads": 2, "use_range": True,
                "downloaded": {"0": 5}, "format": checkpoint.META_VERSION}
        checkpoint.restore_resume_identity(task, meta, 1, 64)
        self.assertEqual(task.threads, 2)
        self.assertEqual(task._segments, [(0, 0, 4), (1, 5, 9)])
        self.assertEqual(task._segment_downloaded, {0: 5, 1: 0})

    def test_restore_resume_identity_falls_back_to_single_unknown_segment(self):
        task = FakeTask(str(self.root))
        Path(task._data_path()).write_bytes(b"abc")
        meta = {"total": None, "threads": 2, "use_range": False,
                "format": checkpoint.META_VERSION}
        checkpoint.restore_resume_identity(task, meta, 1, 64)
        self.assertFalse(task._use_range)
        self.assertEqual(task._segments, [(0, None, None)])
        self.assertEqual(task._segment_downloaded, {0: 0})

    def test_restore_resume_identity_discards_unverified_legacy_progress(self):
        task = FakeTask(str(self.root))
        Path(task._data_path()).write_bytes(bytes(100))
        meta = {"total": 100, "threads": 1, "use_range": True,
                "segments": [[0, 0, 99]], "downloaded": {"0": 40}}
        checkpoint.restore_resume_identity(task, meta, 1, 64)
        self.assertEqual(task._segment_downloaded, {0: 0})

    def test_default_layout_covers_total_with_clamped_threads(self):
        task = FakeTask()
        task.total = 10
        task.thread_limit = 3
        self.assertEqual(checkpoint.default_layout(task),
                         [(0, 0, 3), (1, 4, 7), (2, 8, 9)])
        task.thread_limit = 4
        self.assertEqual(checkpoint.default_layout(task),
                         [(0, 0, 2), (1, 3, 5), (2, 6, 8), (3, 9, 9)])
        task.total = 4
        task.thread_limit = 8
        self.assertEqual(checkpoint.default_layout(task),
                         [(index, index, index) for index in range(4)])
        task.total = 10
        self.assertEqual(checkpoint.default_layout(task, threads=2),
                         [(0, 0, 4), (1, 5, 9)])

    def test_restore_progress_clamps_and_sanitizes_values(self):
        task = FakeTask()
        task._segments = [(0, 0, 9), (1, 10, None), (2, 20, 24)]
        task._segment_downloaded = {99: 123}
        checkpoint.restore_progress(task, {
            "0": "7", "1": 50, "2": "not-a-number"})
        self.assertEqual(task._segment_downloaded, {0: 7, 1: 50, 2: 0})
        checkpoint.restore_progress(task, {"0": 999, "1": -5, "2": float("inf")})
        self.assertEqual(task._segment_downloaded, {0: 10, 1: 0, 2: 0})
        checkpoint.restore_progress(task, {"0": None, "1": 3, "2": None})
        self.assertEqual(task._segment_downloaded, {0: 0, 1: 3, 2: 0})
        checkpoint.restore_progress(task, ["ignored"])
        self.assertEqual(task._segment_downloaded, {0: 0, 1: 0, 2: 0})

    def test_restore_segment_layout_accepts_contiguous_layout(self):
        task = FakeTask()
        task.total = 10
        task._segments = [(0, 0, 99)]
        checkpoint.restore_segment_layout(task, [[0, 0, 4], [2, 5, 9]])
        self.assertEqual(task._segments, [(0, 0, 4), (2, 5, 9)])

    def test_restore_segment_layout_rejects_invalid_layouts_without_mutation(self):
        invalid_layouts = [
            None, (), {}, [], [[0, 0, 8]],
            [[0, 0, 10]],
            [[0, 0, 4], [1, 6, 9]],
            [[0, 1, 9]],
            [[0, 5, 4]],
            [[0, 0, 4], [2, 5, 8]],
            [[-1, 0, 9]],
            [[0, 0, 4], [0, 5, 9]],
            [[0, 0]],
            [[0, 0, 4, 5]],
            [[0, 0, 4.0]],
            [[False, 0, 9]],
            [(0, 0, 9)],
        ]
        for layout in invalid_layouts:
            with self.subTest(layout=layout):
                task = FakeTask()
                task._segments = [(0, 0, 99)]
                with self.assertRaisesRegex(IOError, "断点分片布局无效"):
                    checkpoint.restore_segment_layout(task, layout)
                self.assertEqual(task._segments, [(0, 0, 99)])

    def test_restore_segment_layout_requires_range_mode_and_integer_total(self):
        for use_range, total in ((False, 10), (True, None), (True, 10.0), (True, "10")):
            with self.subTest(use_range=use_range, total=total):
                task = FakeTask()
                task._use_range = use_range
                task.total = total
                task._segments = [(0, 0, 9)]
                with self.assertRaises(IOError):
                    checkpoint.restore_segment_layout(task, [[0, 0, 9]])
                self.assertEqual(task._segments, [(0, 0, 9)])

    def test_cleanup_removes_checkpoint_files_but_keeps_final_and_unrelated_files(self):
        task = FakeTask(str(self.root))
        checkpoint.restore_progress(task, None)
        task._segments = [(0, 0, 49), (1, 50, 99)]
        Path(task._data_path()).write_bytes(b"data")
        Path(task._meta_path()).write_bytes(b"{}")
        Path(task._meta_path() + ".tmp").write_bytes(b"{}")
        Path(task.final_path + ".tdm.tmp").write_bytes(b"merge")
        legacy = self.root / "file.bin.part.0"
        legacy.write_bytes(b"legacy")
        final = Path(task.final_path)
        final.write_bytes(b"final")
        unrelated = self.root / "keep.txt"
        unrelated.write_text("keep", encoding="utf-8")
        checkpoint.cleanup(task)
        for path in (task._data_path(), task._meta_path(), task._meta_path() + ".tmp",
                     task.final_path + ".tdm.tmp", str(legacy)):
            self.assertFalse(os.path.exists(path), path)
        self.assertEqual(final.read_bytes(), b"final")
        self.assertTrue(unrelated.exists())
        checkpoint.cleanup(task)
        checkpoint.cleanup(FakeTask(str(self.root), final_path=False))

    def test_cleanup_strict_mode_raises_while_default_ignores_os_errors(self):
        task = FakeTask(str(self.root))
        Path(task._data_path()).write_bytes(b"data")
        with patch.object(checkpoint.os, "remove", side_effect=PermissionError("denied")):
            checkpoint.cleanup(task)
            with self.assertRaises(PermissionError):
                checkpoint.cleanup(task, strict=True)


if __name__ == "__main__":
    unittest.main()
