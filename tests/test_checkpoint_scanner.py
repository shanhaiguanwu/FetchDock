"""Unit tests for checkpoint_scanner and its restore/duplicate-prevention flow.

Every test uses temporary directories or temporary SQLite databases; the real
%APPDATA%/tdm_downloader directory is never read or written.
"""
import ast
import json
import os
import sqlite3
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from fetchdock import checkpoint_scanner as scanner
from fetchdock import settings_pages
from fetchdock.downloader import DownloadTask
from fetchdock.ui import task_queue

ROOT = Path(__file__).resolve().parent.parent


def write_meta(path, **fields):
    meta = {
        "url": "https://example.test/file.bin",
        "filename": "file.bin",
        "total": 1000,
        "threads": 4,
        "use_range": True,
        "degraded": False,
    }
    meta.update(fields)
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(meta), encoding="utf-8")
    return path


def create_history_db(path, rows, extra_columns=()):
    path = Path(path)
    columns = [
        "id INTEGER PRIMARY KEY",
        "filename TEXT NOT NULL",
        "folder TEXT NOT NULL",
        "path TEXT",
        "completed_at REAL NOT NULL",
    ] + ["%s TEXT" % name for name in extra_columns]
    db = sqlite3.connect(path)
    try:
        db.execute("CREATE TABLE history (%s)" % ", ".join(columns))
        for row in rows:
            names = list(row.keys())
            placeholders = ", ".join("?" for _ in names)
            db.execute("INSERT INTO history (%s) VALUES (%s)" % (", ".join(names), placeholders),
                       [row[name] for name in names])
        db.commit()
    finally:
        db.close()


class FakeTree:
    def __init__(self):
        self.selected = []
        self.focused = None
        self.seen = []

    def selection_set(self, row):
        self.selected = [row]

    def focus(self, row):
        self.focused = row

    def see(self, row):
        self.seen.append(row)


class FakeVar:
    def __init__(self, value=""):
        self.value = value

    def get(self):
        return self.value

    def set(self, value):
        self.value = value


class ParseCheckpointTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)

    def test_parse_extracts_display_metadata_and_segment_progress(self):
        meta_path = write_meta(
            self.root / "report.bin.tdm.json",
            url="https://example.test/report.bin",
            filename="report.bin",
            total=200,
            threads=6,
            use_range=True,
            degraded=True,
            source_url="https://example.test/entry",
            segments=[[0, 0, 99], [1, 100, 199]],
            downloaded={"0": 150, "1": -5, "bad": 7},
        )
        os.utime(meta_path, (1234567890, 1234567890))
        candidate = scanner.parse_checkpoint(str(meta_path))
        self.assertIsNotNone(candidate)
        self.assertEqual(candidate.path, os.path.normpath(str(meta_path)))
        self.assertEqual(candidate.directory, str(self.root))
        self.assertEqual(candidate.filename, "report.bin")
        self.assertEqual(candidate.url, "https://example.test/report.bin")
        self.assertEqual(candidate.source, "下载器中断")
        self.assertEqual(candidate.source_label, "下载器中断")
        self.assertEqual(candidate.priority, scanner.PRIORITY_DOWNLOADER)
        self.assertEqual(candidate.total_bytes, 200)
        self.assertEqual(candidate.downloaded_bytes, 100)
        self.assertAlmostEqual(candidate.progress_percent, 50.0)
        self.assertEqual(candidate.modified_at, os.path.getmtime(meta_path))
        self.assertEqual(candidate.threads, 6)
        self.assertTrue(candidate.use_range)
        self.assertTrue(candidate.degraded)
        self.assertEqual(candidate.source_url, "https://example.test/entry")
        self.assertFalse(candidate.in_queue)

    def test_parse_falls_back_to_data_file_size_without_progress_map(self):
        meta_path = write_meta(
            self.root / "plain.bin.tdm.json",
            filename="plain.bin",
            total=1000,
            use_range=False,
        )
        (self.root / "plain.bin.tdm.part").write_bytes(b"x" * 250)
        candidate = scanner.parse_checkpoint(str(meta_path))
        self.assertEqual(candidate.downloaded_bytes, 250)
        self.assertAlmostEqual(candidate.progress_percent, 25.0)
        self.assertEqual(candidate.threads, 4)
        (self.root / "plain.bin.tdm.part").write_bytes(b"x" * 5000)
        candidate = scanner.parse_checkpoint(str(meta_path))
        self.assertEqual(candidate.downloaded_bytes, 1000)
        self.assertAlmostEqual(candidate.progress_percent, 100.0)

    def test_parse_skips_finished_leftover_metadata(self):
        meta_path = write_meta(self.root / "done.bin.tdm.json", filename="done.bin")
        (self.root / "done.bin").write_bytes(b"finished")
        self.assertIsNone(scanner.parse_checkpoint(str(meta_path)))
        (self.root / "done.bin.tdm.part").write_bytes(b"partial")
        self.assertIsNotNone(scanner.parse_checkpoint(str(meta_path)))

    def test_parse_rejects_corrupt_missing_and_invalid_metadata(self):
        cases = {
            "broken.tdm.json": "{broken",
            "list.tdm.json": "[]",
            "null.tdm.json": "null",
            "text.tdm.json": '"text"',
        }
        for name, payload in cases.items():
            path = self.root / name
            path.write_text(payload, encoding="utf-8")
            with self.subTest(name=name):
                self.assertIsNone(scanner.parse_checkpoint(str(path)))
        invalid_fields = [
            {"url": "ftp://example.test/a.bin"},
            {"url": 123},
            {"filename": ""},
            {"filename": "../evil.bin"},
            {"filename": "sub/evil.bin"},
            {"total": 0},
            {"total": -5},
            {"total": "not-a-number"},
            {"total": True},
            {"url": None, "filename": None},
        ]
        for index, override in enumerate(invalid_fields):
            path = write_meta(self.root / ("bad%d.tdm.json" % index), **override)
            with self.subTest(override=override):
                self.assertIsNone(scanner.parse_checkpoint(str(path)))

    def test_parse_handles_missing_directory_and_permission_errors(self):
        self.assertIsNone(scanner.parse_checkpoint(""))
        self.assertIsNone(scanner.parse_checkpoint(str(self.root / "missing.tdm.json")))
        self.assertIsNone(scanner.parse_checkpoint(str(self.root)))
        meta_path = write_meta(self.root / "denied.bin.tdm.json", filename="denied.bin")
        with patch("fetchdock.checkpoint_scanner.open", side_effect=PermissionError("denied"),
                   create=True):
            self.assertIsNone(scanner.parse_checkpoint(str(meta_path)))

    def test_parse_sanitizes_invalid_optional_fields(self):
        path = write_meta(
            self.root / "opt.bin.tdm.json",
            filename="opt.bin",
            threads="bad",
            downloaded={"0": "bad", "1": True},
            segments=[[0, 0, 499], [1, 500, 999]],
            source_url=123,
            use_range=False,
            degraded=0,
        )
        candidate = scanner.parse_checkpoint(str(path))
        self.assertEqual(candidate.threads, 8)
        self.assertEqual(candidate.downloaded_bytes, 0)
        self.assertEqual(candidate.source_url, "")
        self.assertFalse(candidate.use_range)
        self.assertFalse(candidate.degraded)


class ScanPriorityAndDedupeTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)

    def test_priority_order_puts_downloader_before_history_and_dedupes(self):
        download_dir = self.root / "downloads"
        history_dir = self.root / "old-saves"
        queued_meta = write_meta(download_dir / "queued.bin.tdm.json",
                                 filename="queued.bin", total=100, downloaded={"0": 10},
                                 segments=[[0, 0, 99]])
        swept_meta = write_meta(download_dir / "swept.bin.tdm.json",
                                filename="swept.bin", total=100, downloaded={"0": 20},
                                segments=[[0, 0, 99]])
        history_meta = write_meta(history_dir / "historic.bin.tdm.json",
                                  filename="historic.bin", total=100, downloaded={"0": 30},
                                  segments=[[0, 0, 99]])
        os.utime(queued_meta, (1000, 1000))
        os.utime(swept_meta, (500, 500))
        os.utime(history_meta, (3000, 3000))
        db = self.root / "history.sqlite3"
        create_history_db(db, [
            {"filename": "queued.bin", "folder": str(download_dir),
             "path": str(download_dir / "queued.bin"), "completed_at": 1.0},
            {"filename": "historic.bin", "folder": str(history_dir),
             "path": str(history_dir / "historic.bin"), "completed_at": 2.0},
        ])
        queue_task = SimpleNamespace(state="paused", url="https://example.test/file.bin",
                                     output_dir=str(download_dir), filename="queued.bin",
                                     final_path=str(download_dir / "queued.bin"))
        result = scanner.scan_checkpoints(
            queue_tasks=[queue_task], default_dir=str(download_dir), history_path=db)
        self.assertEqual([item.filename for item in result],
                         ["queued.bin", "swept.bin", "historic.bin"])
        self.assertEqual([item.source for item in result],
                         ["下载器中断", "下载器中断", "历史记录"])
        self.assertEqual([item.priority for item in result], [0, 0, 1])
        self.assertEqual(len({scanner.path_key(item.path) for item in result}), 3)
        self.assertTrue(result[0].in_queue)
        self.assertFalse(result[1].in_queue)
        self.assertFalse(result[2].in_queue)

    def test_dedupe_keeps_downloader_source_for_same_normalized_path(self):
        subdir = self.root / "sub"
        subdir.mkdir()
        download_dir = self.root / "downloads"
        meta_path = write_meta(download_dir / "shared.bin.tdm.json",
                               filename="shared.bin", total=100, downloaded={"0": 40},
                               segments=[[0, 0, 99]])
        os.utime(meta_path, (100, 100))
        variant_dir = os.path.join(str(self.root), "sub", "..", "downloads")
        history_variant = os.path.join(str(self.root), "sub", "..", "downloads", "")
        db = self.root / "history.sqlite3"
        create_history_db(db, [
            {"filename": "shared.bin", "folder": history_variant,
             "path": str(meta_path), "completed_at": 1.0},
        ])
        variant_meta = os.path.join(variant_dir, "shared.bin.tdm.json")
        queue_task = {"state": "expired", "url": "https://example.test/file.bin",
                      "output_dir": variant_dir, "filename": "shared.bin"}
        result = scanner.scan_checkpoints(queue_tasks=[queue_task], task_records=[queue_task],
                                          scan_dirs=[variant_dir], history_path=db)
        self.assertEqual(len(result), 1)
        candidate = result[0]
        self.assertEqual(candidate.source, "下载器中断")
        self.assertEqual(candidate.priority, 0)
        self.assertEqual(scanner.path_key(candidate.path), scanner.path_key(meta_path))
        self.assertTrue(candidate.in_queue)
        self.assertEqual(scanner.path_key(variant_meta), scanner.path_key(meta_path))

    def test_task_records_include_unfinished_states_and_skip_terminal_states(self):
        records = []
        expected = []
        states = [("paused", True), ("error", True), ("expired", True),
                  ("running", True), (None, True), ("done", False), ("cancelled", False)]
        for index, (state, should_include) in enumerate(states):
            folder = self.root / ("task%d" % index)
            filename = "task%d.bin" % index
            write_meta(folder / (filename + ".tdm.json"), filename=filename,
                       total=100, downloaded={"0": 10}, segments=[[0, 0, 99]])
            record = {"url": "https://example.test/%s" % filename,
                      "output_dir": str(folder), "filename": filename}
            if state is not None:
                record["state"] = state
            records.append(record)
            if should_include:
                expected.append(filename)
        result = scanner.scan_checkpoints(task_records=records)
        self.assertEqual(sorted(item.filename for item in result), sorted(expected))
        self.assertEqual(len(result), len(expected))
        for item in result:
            self.assertEqual(item.source, "下载器中断")
            self.assertFalse(item.in_queue)

    def test_terminal_queue_tasks_are_ignored_while_unfinished_are_included(self):
        done_dir = self.root / "done-task"
        paused_dir = self.root / "paused-task"
        write_meta(done_dir / "done.bin.tdm.json", filename="done.bin")
        write_meta(paused_dir / "paused.bin.tdm.json", filename="paused.bin")
        tasks = [
            SimpleNamespace(state="done", url="https://example.test/a", output_dir=str(done_dir),
                            filename="done.bin", final_path=str(done_dir / "done.bin")),
            SimpleNamespace(state="paused", url="https://example.test/b",
                            output_dir=str(paused_dir), filename="paused.bin",
                            final_path=str(paused_dir / "paused.bin")),
        ]
        result = scanner.scan_checkpoints(queue_tasks=tasks)
        self.assertEqual([item.filename for item in result], ["paused.bin"])
        self.assertTrue(result[0].in_queue)

    def test_history_database_paths_and_directory_sweep(self):
        history_dir = self.root / "history-folder"
        path_dir = self.root / "by-path"
        referenced = write_meta(history_dir / "referenced.bin.tdm.json",
                                filename="referenced.bin")
        extra = write_meta(history_dir / "extra.bin.tdm.json", filename="extra.bin")
        by_path_meta = write_meta(path_dir / "viapath.bin.tdm.json",
                                  filename="viapath.bin")
        (history_dir / "corrupt.tdm.json").write_text("{broken", encoding="utf-8")
        (history_dir / "ignored.json").write_text("{}", encoding="utf-8")
        os.utime(referenced, (100, 100))
        os.utime(extra, (300, 300))
        os.utime(by_path_meta, (200, 200))
        db = self.root / "history.sqlite3"
        create_history_db(db, [
            {"filename": "unrelated-name.bin", "folder": str(history_dir),
             "path": None, "completed_at": 2.0},
            {"filename": "viapath.bin", "folder": str(self.root / "missing-folder"),
             "path": str(path_dir / "viapath.bin"), "completed_at": 1.0},
            {"filename": "ghost.bin", "folder": str(self.root / "no-such-dir"),
             "path": str(self.root / "no-such-dir" / "ghost.bin"), "completed_at": 0.0},
        ])
        result = scanner.scan_checkpoints(history_path=db)
        self.assertEqual([item.filename for item in result],
                         ["extra.bin", "viapath.bin", "referenced.bin"])
        self.assertTrue(all(item.source == "历史记录" for item in result))
        self.assertTrue(all(item.priority == scanner.PRIORITY_HISTORY for item in result))

    def test_history_schema_with_status_column_is_tolerated(self):
        folder = self.root / "saves"
        meta_path = write_meta(folder / "failed.bin.tdm.json", filename="failed.bin")
        db = self.root / "history.sqlite3"
        create_history_db(db, [
            {"filename": "failed.bin", "folder": str(folder),
             "path": str(folder / "failed.bin"), "completed_at": 3.0, "status": "failed"},
            {"filename": "cancelled.bin", "folder": str(folder),
             "path": str(folder / "cancelled.bin"), "completed_at": 2.0, "status": "cancelled"},
        ], extra_columns=("status",))
        rows = scanner.load_history_rows(db)
        self.assertEqual({row["status"] for row in rows}, {"failed", "cancelled"})
        result = scanner.scan_checkpoints(history_path=db)
        self.assertEqual([item.filename for item in result], ["failed.bin"])
        self.assertEqual(result[0].source, "历史记录")

    def test_corrupt_or_missing_history_database_is_skipped(self):
        download_dir = self.root / "downloads"
        write_meta(download_dir / "live.bin.tdm.json", filename="live.bin")
        broken_db = self.root / "history.sqlite3"
        broken_db.write_bytes(b"this is not a sqlite database")
        self.assertEqual(scanner.load_history_rows(broken_db), [])
        result = scanner.scan_checkpoints(history_path=broken_db, default_dir=str(download_dir))
        self.assertEqual([item.filename for item in result], ["live.bin"])
        self.assertEqual(scanner.scan_checkpoints(history_path=self.root / "missing.sqlite3"), [])
        empty_db = self.root / "empty.sqlite3"
        conn = sqlite3.connect(empty_db)
        try:
            conn.execute("CREATE TABLE other (id INTEGER)")
            conn.commit()
        finally:
            conn.close()
        self.assertEqual(scanner.load_history_rows(empty_db), [])

    def test_scan_tolerates_unreadable_directories_and_empty_inputs(self):
        good_dir = self.root / "good"
        bad_dir = self.root / "denied"
        bad_dir.mkdir()
        write_meta(good_dir / "good.bin.tdm.json", filename="good.bin")
        real_scandir = os.scandir

        def guarded_scandir(path):
            if scanner.path_key(path) == scanner.path_key(bad_dir):
                raise PermissionError("denied")
            return real_scandir(path)

        with patch.object(scanner.os, "scandir", side_effect=guarded_scandir):
            result = scanner.scan_checkpoints(scan_dirs=[str(bad_dir), str(good_dir)])
        self.assertEqual([item.filename for item in result], ["good.bin"])
        self.assertEqual(scanner.scan_checkpoints(), [])

    def test_scan_module_does_not_import_ui_layers(self):
        path = ROOT / "fetchdock" / "checkpoint_scanner.py"
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        imported = []
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imported.extend(alias.name for alias in node.names)
            elif isinstance(node, ast.ImportFrom):
                imported.append(node.module or "")
        forbidden = ("gui", "ui", "ui_theme", "settings_pages", "batch_import",
                     "download_history", "queue_table", "window_frame", "tkinter")
        for module in imported:
            head = module.split(".")[0]
            self.assertNotIn(head, forbidden, "checkpoint_scanner imports %s" % module)
            self.assertNotEqual(module, "fetchdock.ui")


class QueueMatchingTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)

    def test_find_queue_task_matches_normalized_path_and_task_identity(self):
        folder = self.root / "downloads"
        meta_path = write_meta(folder / "match.bin.tdm.json", filename="match.bin",
                               url="https://example.test/match.bin")
        candidate = scanner.parse_checkpoint(str(meta_path))
        subdir = self.root / "sub"
        subdir.mkdir()
        variant = os.path.join(str(self.root), "sub", "..", "downloads")
        by_path = SimpleNamespace(state="paused", url="https://example.test/other.bin",
                                  output_dir="elsewhere", filename="other.bin",
                                  final_path=str(meta_path)[:-len(scanner.META_SUFFIX)])
        self.assertIs(scanner.find_queue_task([by_path], candidate), by_path)
        by_identity = SimpleNamespace(state="error", url="https://example.test/match.bin",
                                      output_dir=variant, filename="match.bin",
                                      final_path=None)
        self.assertIs(scanner.find_queue_task([by_identity], candidate), by_identity)
        self.assertTrue(scanner.is_in_queue(candidate, [by_identity]))
        self.assertFalse(scanner.is_in_queue(candidate, [
            SimpleNamespace(state="paused", url="https://example.test/x",
                            output_dir=str(folder), filename="x.bin", final_path=None)]))
        self.assertIsNone(scanner.find_queue_task([], candidate))

    def test_find_queue_task_accepts_record_dicts(self):
        folder = self.root / "downloads"
        meta_path = write_meta(folder / "dict.bin.tdm.json", filename="dict.bin")
        candidate = scanner.parse_checkpoint(str(meta_path))
        record = {"state": "paused", "url": candidate.url, "output_dir": str(folder),
                  "filename": "dict.bin"}
        self.assertIs(scanner.find_queue_task([record], candidate), record)
        self.assertIs(scanner.find_queue_task([record], url=candidate.url,
                                              output_dir=str(folder), filename="dict.bin"),
                      record)

    def test_mark_queue_status_refreshes_flags(self):
        folder = self.root / "downloads"
        meta_path = write_meta(folder / "flag.bin.tdm.json", filename="flag.bin")
        candidate = scanner.parse_checkpoint(str(meta_path))
        self.assertFalse(candidate.in_queue)
        task = SimpleNamespace(state="paused", url=candidate.url, output_dir=str(folder),
                               filename="flag.bin", final_path=str(folder / "flag.bin"))
        marked = scanner.mark_queue_status([candidate], [])
        self.assertFalse(marked[0].in_queue)
        marked = scanner.mark_queue_status([candidate], [task])
        self.assertTrue(marked[0].in_queue)
        self.assertFalse(candidate.in_queue)


class RestoreDuplicatePreventionTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)

    def _candidate(self, name="dup.bin"):
        meta_path = write_meta(self.root / (name + ".tdm.json"), filename=name,
                               url="https://example.test/" + name)
        return scanner.parse_checkpoint(str(meta_path))

    def test_restore_existing_task_locates_instead_of_inserting(self):
        candidate = self._candidate()
        existing = SimpleNamespace(state="paused", url=candidate.url,
                                   output_dir=candidate.directory,
                                   filename=candidate.filename, final_path=None)
        queue_page = []
        app = SimpleNamespace(
            tasks=[existing],
            task_rows={id(existing): "row-existing"},
            tree=FakeTree(),
            _select_page=queue_page.append,
            _import_checkpoint_file=lambda _path: self.fail("must not import duplicate"),
        )
        messages = []
        show = lambda _app, title, text: messages.append((title, text))
        result = settings_pages.restore_resume_checkpoint(app, candidate, show)
        self.assertIs(result, existing)
        self.assertEqual(len(app.tasks), 1)
        self.assertEqual(app.tree.selected, ["row-existing"])
        self.assertEqual(app.tree.focused, "row-existing")
        self.assertEqual(queue_page, ["queue"])
        self.assertEqual(messages, [("任务已存在", "该断点任务已经在队列中，已定位并选中。")])
        self.assertEqual(settings_pages.locate_resume_task(app, candidate, show), existing)

    def test_restore_then_repeat_does_not_duplicate(self):
        candidate = self._candidate("once.bin")
        imported = []
        pages = []
        app = SimpleNamespace(
            tasks=[],
            task_rows={},
            tree=FakeTree(),
            selected=None,
            _select_page=pages.append,
            _log=lambda _message: None,
            resume_scan_status_var=FakeVar(),
            _resume_candidates=[candidate],
        )

        def import_file(path):
            imported.append(path)
            task = SimpleNamespace(state="paused", url=candidate.url,
                                   output_dir=candidate.directory,
                                   filename=candidate.filename, final_path=None)
            app.tasks.append(task)
            app.task_rows[id(task)] = "row-new"
            return task

        app._import_checkpoint_file = import_file
        messages = []
        show = lambda _app, title, text: messages.append((title, text))
        first = settings_pages.restore_resume_checkpoint(app, candidate, show)
        self.assertIsNotNone(first)
        self.assertEqual(len(app.tasks), 1)
        self.assertEqual(imported, [candidate.path])
        self.assertIn("once.bin", app.resume_scan_status_var.get())
        self.assertEqual(messages, [])
        second = settings_pages.restore_resume_checkpoint(app, candidate, show)
        self.assertIs(second, first)
        self.assertEqual(len(app.tasks), 1)
        self.assertEqual(imported, [candidate.path])
        self.assertEqual(messages, [("任务已存在", "该断点任务已经在队列中，已定位并选中。")])
        self.assertEqual(app.tree.selected, ["row-new"])
        self.assertEqual(pages[-1], "queue")

    def test_restore_returns_none_when_import_fails(self):
        candidate = self._candidate("bad.bin")
        messages = []
        show = lambda _app, title, text: messages.append((title, text))
        app = SimpleNamespace(tasks=[], _import_checkpoint_file=lambda _path: None)
        self.assertIsNone(settings_pages.restore_resume_checkpoint(app, candidate, show))
        self.assertEqual(messages, [])
        self.assertEqual(settings_pages.locate_resume_task(app, candidate, show), None)
        self.assertEqual(messages[-1][0], "任务已不存在")


class TaskQueueCheckpointImportTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)

    def test_import_checkpoint_file_restores_once_and_reports_existing(self):
        meta_path = write_meta(
            self.root / "imported.bin.tdm.json",
            url="https://example.test/imported.bin",
            filename="imported.bin",
            total=100,
            threads=3,
            use_range=False,
            degraded=True,
        )
        messages = []

        class Var:
            def get(self):
                return ""

        app = SimpleNamespace(
            tasks=[],
            proxy_var=Var(),
            _make_task=lambda url, out, threads, rate, kind, **kw:
                DownloadTask(url, out, threads=threads, **kw),
            _register_task=lambda task, *args, **kwargs: app.tasks.append(task),
            _save_pending_tasks=lambda: None,
            _log=lambda _message: None,
        )
        show = lambda _app, title, text: messages.append((title, text))
        first = task_queue._import_checkpoint_file(app, show, str(meta_path))
        self.assertIsNotNone(first)
        self.assertEqual(len(app.tasks), 1)
        self.assertEqual(first.state, "paused")
        self.assertEqual(first.final_path, str(self.root / "imported.bin"))
        self.assertEqual(messages, [])
        second = task_queue._import_checkpoint_file(app, show, str(meta_path))
        self.assertIs(second, first)
        self.assertEqual(len(app.tasks), 1)
        self.assertEqual(messages, [("任务已存在", "该断点任务已经在列表中。")])

    def test_import_checkpoint_file_rejects_invalid_file(self):
        bad_path = self.root / "bad.bin.tdm.json"
        bad_path.write_text("{broken", encoding="utf-8")
        messages = []
        app = SimpleNamespace(tasks=[], proxy_var=SimpleNamespace(get=lambda: ""),
                              _log=lambda _message: None)
        result = task_queue._import_checkpoint_file(
            app, lambda _app, title, text: messages.append((title, text)), str(bad_path))
        self.assertIsNone(result)
        self.assertEqual(messages[0][0], "无法恢复任务")
        self.assertIn("无法恢复任务", messages[0][0])


if __name__ == "__main__":
    unittest.main()
