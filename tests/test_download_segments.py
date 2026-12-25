"""Direct unit tests for fetchdock.download.segments."""
import io
import os
from pathlib import Path
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from fetchdock.download import checkpoint, segments


class FakePlanTask:
    def __init__(self, total=100, use_range=True, existing_segments=None,
                 save_ok=True, migrated=None):
        self.total = total
        self._use_range = use_range
        self.thread_limit = 4
        self._segments = list(existing_segments or [])
        self._segment_downloaded = {0: 5}
        self.save_ok = save_ok
        self.migrated = list(migrated or [])
        self.calls = []
        self.restored = []

    def _default_layout(self):
        self.calls.append("default_layout")
        return [(0, 0, 49), (1, 50, 99)]

    def _restore_progress(self, downloaded):
        self.calls.append("restore_progress")
        self.restored.append(downloaded)

    def _preallocate(self):
        self.calls.append("preallocate")

    def _migrate_legacy_parts(self):
        self.calls.append("migrate")
        return list(self.migrated)

    def _save_meta(self):
        self.calls.append("save_meta")
        return self.save_ok


class FakeMoveTask:
    def __init__(self, output_dir, total=100):
        self.output_dir = output_dir
        self.final_path = os.path.join(output_dir, "file.bin")
        self.total = total
        self._use_range = True
        self._segments = []
        self._segment_downloaded = {}
        self.logs = []

    def _data_path(self):
        return checkpoint.data_path(self)

    def _legacy_parts(self):
        return checkpoint.legacy_parts(self)

    def _log(self, message):
        self.logs.append(message)


class PreallocateTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)

    def _task(self, total, name="file.bin"):
        path = str(self.root / name)
        return SimpleNamespace(total=total, output_dir=str(self.root), _data_path=lambda: path), Path(path)

    def test_no_total_skips_allocation(self):
        task, path = self._task(None)
        segments.preallocate(task, open)
        self.assertFalse(path.exists())
        task, path = self._task(0)
        segments.preallocate(task, open)
        self.assertFalse(path.exists())

    def test_creates_and_extends_sparse_data_file(self):
        task, path = self._task(100)
        segments.preallocate(task, open)
        self.assertEqual(path.stat().st_size, 100)
        path.write_bytes(b"x" * 20)
        segments.preallocate(task, open)
        self.assertEqual(path.stat().st_size, 100)
        self.assertEqual(path.read_bytes()[:20], b"x" * 20)
        self.assertEqual(path.read_bytes()[20:], bytes(80))

    def test_leaves_larger_existing_file_unchanged(self):
        task, path = self._task(100)
        path.write_bytes(b"y" * 150)
        segments.preallocate(task, open)
        self.assertEqual(path.stat().st_size, 150)
        self.assertEqual(path.read_bytes(), b"y" * 150)

    def test_insufficient_disk_space_raises_before_creating_file(self):
        task, path = self._task(100)
        with patch("fetchdock.download.segments.shutil.disk_usage",
                   return_value=SimpleNamespace(free=50)):
            with self.assertRaisesRegex(IOError, "磁盘空间不足"):
                segments.preallocate(task, open)
        self.assertFalse(path.exists())

    def test_disk_usage_error_still_allocates(self):
        task, path = self._task(64)
        with patch("fetchdock.download.segments.shutil.disk_usage",
                   side_effect=OSError("unavailable")):
            segments.preallocate(task, open)
        self.assertEqual(path.stat().st_size, 64)


class PlanTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)

    def test_non_range_task_gets_single_unknown_segment(self):
        task = FakePlanTask(total=100, use_range=False, existing_segments=[(0, 0, 99)])
        segments.plan(task)
        self.assertEqual(task._segments, [(0, None, None)])
        self.assertEqual(task.calls, ["restore_progress", "preallocate", "save_meta"])
        self.assertEqual(task.restored, [{"0": 5}])

    def test_zero_total_uses_single_unknown_segment(self):
        task = FakePlanTask(total=0, use_range=True)
        segments.plan(task)
        self.assertEqual(task._segments, [(0, None, None)])
        self.assertIn("migrate", task.calls)

    def test_existing_layout_is_preserved(self):
        existing = [(0, 0, 49), (1, 50, 99)]
        task = FakePlanTask(existing_segments=existing)
        segments.plan(task)
        self.assertEqual(task._segments, existing)
        self.assertNotIn("default_layout", task.calls)

    def test_missing_layout_uses_default_layout(self):
        task = FakePlanTask()
        segments.plan(task)
        self.assertEqual(task._segments, [(0, 0, 49), (1, 50, 99)])
        self.assertEqual(task.calls[0], "default_layout")

    def test_save_failure_raises_and_keeps_migrated_files(self):
        kept = self.root / "file.bin.part.0"
        kept.write_bytes(b"legacy")
        task = FakePlanTask(use_range=True, existing_segments=[(0, 0, 99)],
                            save_ok=False, migrated=[str(kept)])
        with self.assertRaisesRegex(IOError, "无法保存分片布局，已保留现有分片"):
            segments.plan(task)
        self.assertTrue(kept.exists())

    def test_successful_plan_removes_migrated_files_and_ignores_remove_errors(self):
        removable = self.root / "file.bin.part.0"
        removable.write_bytes(b"legacy")
        other = self.root / "file.bin.part.1"
        other.write_bytes(b"legacy")
        task = FakePlanTask(use_range=True, existing_segments=[(0, 0, 99)],
                            migrated=[str(removable), str(other)])
        with patch("fetchdock.download.segments.os.remove", side_effect=OSError("locked")):
            segments.plan(task)
        self.assertTrue(removable.exists())
        task = FakePlanTask(use_range=True, existing_segments=[(0, 0, 99)],
                            migrated=[str(removable)])
        segments.plan(task)
        self.assertFalse(removable.exists())


class MigrateLegacyPartsTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)

    def test_no_legacy_parts_is_noop(self):
        task = FakeMoveTask(str(self.root))
        task._segments = [(0, 0, 99)]
        self.assertEqual(segments.migrate_legacy_parts(task, open, 16), [])
        self.assertEqual(task.logs, [])

    def test_migrates_uncommitted_bytes_and_returns_sources(self):
        task = FakeMoveTask(str(self.root))
        task._segments = [(0, 0, 49), (1, 50, 99)]
        task._segment_downloaded = {0: 10, 1: 50}
        Path(task._data_path()).write_bytes(bytes(100))
        part0 = self.root / "file.bin.part.0"
        part1 = self.root / "file.bin.part.1"
        legacy_bytes = bytes(range(30))
        part0.write_bytes(legacy_bytes)
        part1.write_bytes(b"z" * 40)
        migrated = segments.migrate_legacy_parts(task, open, 7)
        self.assertEqual(migrated, [str(part0), str(part1)])
        data = Path(task._data_path()).read_bytes()
        self.assertEqual(data[:10], bytes(10))
        self.assertEqual(data[10:30], legacy_bytes[10:30])
        self.assertEqual(data[30:50], bytes(20))
        self.assertEqual(data[50:], bytes(50))
        self.assertEqual(task._segment_downloaded, {0: 30, 1: 50})
        self.assertIn("检测到旧版分片，正在迁移到单文件布局…", task.logs)

    def test_skips_legacy_part_larger_than_segment(self):
        task = FakeMoveTask(str(self.root), total=10)
        task._segments = [(0, 0, 9)]
        task._segment_downloaded = {0: 0}
        Path(task._data_path()).write_bytes(bytes(10))
        oversized = self.root / "file.bin.part.0"
        oversized.write_bytes(b"x" * 11)
        self.assertEqual(segments.migrate_legacy_parts(task, open, 4), [])
        self.assertEqual(Path(task._data_path()).read_bytes(), bytes(10))
        self.assertEqual(task._segment_downloaded, {0: 0})
        self.assertTrue(oversized.exists())

    def test_ignores_legacy_parts_without_matching_segment(self):
        task = FakeMoveTask(str(self.root), total=10)
        task._segments = [(0, 0, 9)]
        task._segment_downloaded = {0: 0}
        Path(task._data_path()).write_bytes(bytes(10))
        lone = self.root / "file.bin.part.5"
        lone.write_bytes(b"orphan")
        self.assertEqual(segments.migrate_legacy_parts(task, open, 4), [])
        self.assertTrue(lone.exists())

    def test_short_write_raises_and_preserves_original_parts(self):
        task = FakeMoveTask(str(self.root), total=10)
        task._segments = [(0, 0, 9)]
        task._segment_downloaded = {0: 0}
        Path(task._data_path()).write_bytes(bytes(10))
        part = self.root / "file.bin.part.0"
        part.write_bytes(b"abcde")

        class ShortWriter(io.BytesIO):
            def __enter__(self):
                return self

            def __exit__(self, *exc_info):
                return False

            def write(self, data):
                return 0

        def opener(path, mode, *args, **kwargs):
            if mode == "r+b":
                return ShortWriter()
            return open(path, mode, *args, **kwargs)

        with self.assertRaisesRegex(IOError, "旧分片迁移未完成，已保留原件"):
            segments.migrate_legacy_parts(task, opener, 4)
        self.assertTrue(part.exists())
        self.assertEqual(Path(task._data_path()).read_bytes(), bytes(10))
        self.assertEqual(task._segment_downloaded, {0: 0})


class SplitActiveSegmentTests(unittest.TestCase):
    def _task(self, segments, downloaded, active_ends, save_ok=True):
        task = SimpleNamespace(
            _use_range=True,
            _segments=list(segments),
            _segment_downloaded=dict(downloaded),
            _active_ends=dict(active_ends),
            saved=[],
            save_ok=save_ok,
        )

        def save_meta(layout=None):
            task.saved.append(layout)
            return task.save_ok

        task._save_meta = save_meta
        return task

    def test_requires_range_mode_and_active_segments(self):
        task = self._task([(0, 0, 99)], {0: 0}, {})
        self.assertIsNone(segments.split_active_segment(task, 10))
        task._use_range = False
        task._active_ends = {0: 99}
        self.assertIsNone(segments.split_active_segment(task, 10))
        self.assertEqual(task.saved, [])

    def test_splits_largest_active_segment_only(self):
        task = self._task(
            [(0, 0, 999), (1, 1000, 1099)],
            {0: 0, 1: 0},
            {1: 1099},
        )
        child = segments.split_active_segment(task, 10)
        self.assertEqual(child, (2, 1050, 1099))
        self.assertEqual(task._segments,
                         [(0, 0, 999), (1, 1000, 1049), (2, 1050, 1099)])
        self.assertEqual(task._active_ends, {1: 1049})
        self.assertEqual(task._segment_downloaded, {0: 0, 1: 0, 2: 0})
        self.assertEqual(task.saved, [[(0, 0, 999), (1, 1000, 1049), (2, 1050, 1099)]])

    def test_threshold_boundary_exact_and_below(self):
        task = self._task([(0, 0, 19)], {0: 0}, {0: 19})
        self.assertEqual(segments.split_active_segment(task, 10)[0], 1)
        task = self._task([(0, 0, 18)], {0: 0}, {0: 18})
        self.assertIsNone(segments.split_active_segment(task, 10))
        self.assertEqual(task.saved, [])

    def test_odd_remaining_length_split_math(self):
        task = self._task([(0, 0, 20)], {0: 0}, {0: 20})
        child = segments.split_active_segment(task, 10)
        self.assertEqual(child, (1, 11, 20))
        self.assertEqual(task._segments, [(0, 0, 10), (1, 11, 20)])
        self.assertEqual(task._active_ends, {0: 10})

    def test_save_meta_failure_leaves_task_unchanged(self):
        task = self._task([(0, 0, 99)], {0: 0}, {0: 99}, save_ok=False)
        before_segments = list(task._segments)
        before_downloaded = dict(task._segment_downloaded)
        before_active = dict(task._active_ends)
        self.assertIsNone(segments.split_active_segment(task, 10))
        self.assertEqual(task._segments, before_segments)
        self.assertEqual(task._segment_downloaded, before_downloaded)
        self.assertEqual(task._active_ends, before_active)
        self.assertEqual(len(task.saved), 1)

    def test_uses_highest_segment_index_plus_one(self):
        task = self._task([(0, 0, 19), (7, 20, 99)], {0: 0, 7: 0}, {0: 19, 7: 99})
        child = segments.split_active_segment(task, 10)
        self.assertEqual(child[0], 8)
        self.assertEqual(child, (8, 60, 99))
        self.assertEqual(task._segments, [(0, 0, 19), (7, 20, 59), (8, 60, 99)])


if __name__ == "__main__":
    unittest.main()
