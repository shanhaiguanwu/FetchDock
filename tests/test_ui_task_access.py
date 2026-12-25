"""Verify UI task operations use controlled DownloadTask interfaces."""
import ast
import json
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from fetchdock.downloader import DownloadTask
from fetchdock.ui import mirror_panel, task_queue

ROOT = Path(__file__).resolve().parent.parent
FORBIDDEN_PRIVATE_NAMES = {
    "_worker", "_lock", "_state_lock", "_has_parts", "_pending_url",
    "_pending_browser_headers", "_pending_mirror_url", "_pause_evt",
    "_cancel_evt", "_use_range", "_degraded", "_segments", "_segment_downloaded",
    "_data_file", "_active_ends", "_downloaded", "_resume_bytes", "_meta_dirty",
    "_etag", "_content_type", "_refresh_hook", "_thread_limit_override",
}


def _private_task_accesses(path):
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    found = []
    task_names = {"task", "t", "previous", "existing", "restored", "created"}
    for node in ast.walk(tree):
        if (isinstance(node, ast.Attribute) and node.attr in FORBIDDEN_PRIVATE_NAMES
                and isinstance(node.value, ast.Name) and node.value.id in task_names):
            found.append((node.lineno, node.value.id, node.attr))
        if (isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
                and node.func.id == "getattr" and len(node.args) >= 2
                and isinstance(node.args[0], ast.Name) and node.args[0].id in task_names
                and isinstance(node.args[1], ast.Constant)
                and node.args[1].value in FORBIDDEN_PRIVATE_NAMES):
            found.append((node.lineno, node.args[0].id, node.args[1].value))
    return found


class UiTaskAccessTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)

    def test_ui_modules_do_not_access_forbidden_download_task_privates(self):
        for relative in ("fetchdock/ui/mirror_panel.py", "fetchdock/ui/task_queue.py"):
            with self.subTest(module=relative):
                self.assertEqual(_private_task_accesses(ROOT / relative), [])

    def test_handle_expired_tasks_prompts_once_and_resets_per_task(self):
        first = SimpleNamespace(state="expired")
        second = SimpleNamespace(state="expired")
        app = SimpleNamespace(tasks=[first])
        prompted = []
        app._prompt_new_url = prompted.append
        mirror_panel._handle_expired_tasks(app)
        mirror_panel._handle_expired_tasks(app)
        self.assertEqual(prompted, [first])
        first.state = "running"
        mirror_panel._handle_expired_tasks(app)
        first.state = "expired"
        mirror_panel._handle_expired_tasks(app)
        self.assertEqual(prompted, [first, first])
        app.tasks = [first, second]
        mirror_panel._handle_expired_tasks(app)
        self.assertEqual(prompted, [first, first, second])
        app.tasks = [second]
        mirror_panel._handle_expired_tasks(app)
        app.tasks = [first, second]
        mirror_panel._handle_expired_tasks(app)
        self.assertEqual(prompted, [first, first, second, first])

    def test_supply_new_url_resets_task_state_and_honors_parallel_limit(self):
        task = DownloadTask("https://example.test/old.bin", str(self.root), filename="file.bin")
        task.state = "expired"
        task.error = "expired"
        task._pause_evt.clear()
        task._cancel_evt.set()
        started = []
        task.start = lambda: started.append(task.state)
        logs = []
        saves = []
        messages = []
        app = SimpleNamespace(max_concurrent=3, _running_count=lambda: 0,
                              _log=logs.append,
                              _save_pending_tasks=lambda: saves.append(True))
        mirror_panel._supply_new_url(
            app, lambda _app, title, text: messages.append((title, text)),
            task, "https://example.test/new.bin")
        self.assertEqual(messages, [])
        self.assertEqual(started, ["idle"])
        self.assertEqual(task.state, "idle")
        self.assertIsNone(task.error)
        self.assertEqual(task.persistence_snapshot()["pending_url"],
                         "https://example.test/new.bin")
        self.assertTrue(task._pause_evt.is_set())
        self.assertFalse(task._cancel_evt.is_set())
        self.assertIn("已提供新的下载地址", logs[-1])
        self.assertEqual(saves, [True])

        queued = DownloadTask("https://example.test/old.bin", str(self.root), filename="q.bin")
        queued.state = "expired"
        queued.error = "expired"
        queued.start = lambda: started.append("unexpected")
        app._running_count = lambda: 3
        mirror_panel._supply_new_url(
            app, lambda _app, title, text: messages.append((title, text)),
            queued, "https://example.test/queued.bin")
        self.assertEqual(queued.state, "queued")
        self.assertEqual(started, ["idle"])
        self.assertIn("并行任务已达上限（3）", logs[-1])
        self.assertEqual(len(saves), 2)

    def test_supply_new_url_rejects_invalid_urls_before_mutating_task(self):
        task = DownloadTask("https://example.test/old.bin", str(self.root), filename="file.bin")
        task.state = "error"
        task.error = "broken"
        app = SimpleNamespace(max_concurrent=3, _running_count=lambda: 0,
                              _log=lambda _message: None,
                              _save_pending_tasks=lambda: None)
        messages = []
        show = lambda _app, title, text: messages.append((title, text))
        mirror_panel._supply_new_url(app, show, task, "not-a-url")
        self.assertEqual(messages, [("地址无效", "请输入以 http:// 或 https:// 开头的下载地址。")])
        self.assertEqual(task.state, "error")
        self.assertIsNone(task.persistence_snapshot()["pending_url"])
        messages.clear()
        mirror_panel._supply_new_url(app, show, task, "http://")
        self.assertEqual(len(messages), 1)
        self.assertEqual(messages[0][0], "地址无效")
        self.assertIn("有效的 HTTP/HTTPS", messages[0][1])
        self.assertIsNone(task.persistence_snapshot()["pending_url"])

    def test_save_pending_tasks_uses_snapshot_and_keeps_non_http_records(self):
        task = DownloadTask("https://example.test/file.bin", str(self.root), threads=3,
                            filename="file.bin", extra_headers={"Cookie": "session=old"},
                            source_url="https://example.test/entry")
        task.total = 100
        task.set_thread_limit(6)
        task.reject_webpage = True
        task.replace_url("https://example.test/new.bin",
                         browser_headers={"Cookie": "session=fresh"})
        done = DownloadTask("https://example.test/done.bin", str(self.root))
        done.state = "done"
        cancelled = DownloadTask("https://example.test/cancelled.bin", str(self.root))
        cancelled.state = "cancelled"
        media = SimpleNamespace(
            state="running", url="https://media.example/list.m3u8",
            output_dir=str(self.root), filename="video.m3u8", max_workers=5,
            total=None, extra_headers={"Referer": "https://example.test/"})
        app = SimpleNamespace(
            tasks=[task, done, cancelled, media],
            task_options={
                id(task): {"kind": "http", "rate": 256, "proxy": "http://127.0.0.1:7897"},
                id(media): {"kind": "hls", "rate": 0, "proxy": ""},
            },
            _remember_completed_task=lambda _task: remembered.append(_task),
            _save_completed_history=lambda: history_saves.append(True))
        remembered = []
        history_saves = []
        saved = []
        task_queue._save_pending_tasks(
            app, lambda records: saved.append(records), lambda _url: "detected")
        self.assertEqual(remembered, [done])
        self.assertEqual(history_saves, [True])
        self.assertEqual(len(saved), 1)
        records = saved[0]
        self.assertEqual(len(records), 2)
        self.assertEqual(records[0], {
            "url": "https://example.test/file.bin",
            "output_dir": str(self.root),
            "kind": "http",
            "threads": 6,
            "rate": 256,
            "proxy": "http://127.0.0.1:7897",
            "filename": "file.bin",
            "total": 100,
            "extra_headers": {"Cookie": "session=old"},
            "reject_webpage": True,
            "source_url": "https://example.test/entry",
            "pending_url": "https://example.test/new.bin",
            "pending_browser_headers": {"Cookie": "session=fresh"},
        })
        self.assertNotIn("pending_mirror_url", records[0])
        self.assertEqual(records[1], {
            "url": "https://media.example/list.m3u8",
            "output_dir": str(self.root),
            "kind": "hls",
            "threads": 5,
            "rate": 0,
            "proxy": "",
            "filename": "video.m3u8",
            "total": None,
            "extra_headers": {"Referer": "https://example.test/"},
        })

    def test_import_resume_meta_restores_transfer_mode_through_public_method(self):
        meta = {
            "url": "https://example.test/file.bin",
            "filename": "file.bin",
            "total": 100,
            "threads": 4,
            "use_range": False,
            "degraded": True,
        }
        meta_path = self.root / "file.bin.tdm.json"
        meta_path.write_text(json.dumps(meta), encoding="utf-8")
        created = []

        class Var:
            def get(self):
                return ""

        app = SimpleNamespace(tasks=[], proxy_var=Var(), dir_var=SimpleNamespace(get=lambda: str(self.root)),
                              _make_task=lambda url, out, threads, rate, kind, **kw:
                                  DownloadTask(url, out, threads=threads, **kw),
                              _register_task=lambda task, *args, **kwargs: app.tasks.append(task),
                              _save_pending_tasks=lambda: None,
                              _log=lambda _message: None)
        messages = []
        with patch.object(task_queue.filedialog, "askopenfilename",
                          return_value=str(meta_path)):
            task_queue._import_resume_meta(
                app, lambda _app, title, text: messages.append((title, text)))
        self.assertEqual(messages, [])
        self.assertEqual(len(app.tasks), 1)
        task = app.tasks[0]
        created.append(task)
        self.assertEqual(task.total, 100)
        self.assertEqual(task.state, "paused")
        self.assertEqual(task.final_path, os.path.join(str(self.root), "file.bin"))
        self.assertEqual(task.get_stats()["threads"], 1)
        self.assertTrue(task._save_meta())
        saved_meta = json.loads(Path(task._meta_path()).read_text(encoding="utf-8"))
        self.assertFalse(saved_meta["use_range"])
        self.assertTrue(saved_meta["degraded"])
        self.assertEqual(saved_meta["threads"], 1)
        with patch.object(task_queue.filedialog, "askopenfilename",
                          return_value=str(meta_path)):
            task_queue._import_resume_meta(
                app, lambda _app, title, text: messages.append((title, text)))
        self.assertEqual(messages, [("任务已存在", "该断点任务已经在列表中。")])
        self.assertEqual(len(app.tasks), 1)


if __name__ == "__main__":
    unittest.main()
