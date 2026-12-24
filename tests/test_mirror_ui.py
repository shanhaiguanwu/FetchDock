"""镜像测速的界面层测试：钩子触发、弹窗时机、结果渲染与设置持久化。

沿用 tests/test_refresh.py 的做法：用 object.__new__(DownloaderApp) 构造应用，
不真正拉起 tkinter 窗口。
"""
import queue
import tempfile
import unittest
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch

from fetchdock import mirror_source as ms
from fetchdock.downloader import DownloadTask
from fetchdock.gui import DownloaderApp


def _bare_app(**attrs):
    """构造一个不初始化 tkinter 的应用实例。"""
    app = object.__new__(DownloaderApp)
    app._cfg = {}
    app.tasks = []
    app._mirror_queue = queue.Queue()
    app._mirror_prompted = set()
    app._mirror_dialog = None
    app._mirror_measuring = False
    app._mirror_result = None
    app.max_concurrent = 3
    app._queue_drag_point = None
    app._removed_http_tasks = []
    app._log = lambda *_: None
    app._save_pending_tasks = lambda: None
    app._save_settings = lambda: None
    app._enqueue_log = lambda *_: None
    for key, value in attrs.items():
        setattr(app, key, value)
    app._mirror_auto = app._auto_mirror_enabled()
    return app


def _task(url="https://huggingface.co/a/b/resolve/main/c", state="error"):
    task = DownloadTask(url, ".", filename="c", threads=1)
    task.state = state
    task.error = "连接超时"
    return task


class _Var:
    """tk 变量的最小替身。"""

    def __init__(self, value=""):
        self._value = value

    def get(self):
        return self._value

    def set(self, value):
        self._value = value


class ProbeFailedHookTests(unittest.TestCase):
    """探测失败钩子：什么时候测速、什么时候不测速。"""

    def test_hook_skips_when_auto_disabled(self):
        app = _bare_app(mirror_auto_var=_Var(False), proxy_var=_Var(""))
        task = _task()
        app._on_probe_failed(task, TimeoutError("x"))
        self.assertEqual(app._mirror_queue.qsize(), 0)

    def test_hook_skips_when_no_mirror_candidate(self):
        """网盘直链没有镜像：不测速、不弹窗。"""
        app = _bare_app(mirror_auto_var=_Var(True), proxy_var=_Var(""))
        task = _task(url="https://pan.baidu.com/s/1abc?sign=x")
        app._on_probe_failed(task, TimeoutError("x"))
        self.assertEqual(app._mirror_queue.qsize(), 0)
        self.assertEqual(app._mirror_prompted, set())

    def test_hook_skips_when_already_prompted(self):
        app = _bare_app(mirror_auto_var=_Var(True), proxy_var=_Var(""))
        task = _task()
        app._mirror_prompted.add(id(task))
        with patch.object(ms, "measure_all") as measure:
            app._on_probe_failed(task, TimeoutError("x"))
        measure.assert_not_called()

    def test_hook_queues_result_when_mirror_faster(self):
        app = _bare_app(mirror_auto_var=_Var(True), proxy_var=_Var(""))
        task = _task()
        rows = [
            {"name": "直连", "url": task.url, "mirror": False,
             "ok": False, "speed": 0.0, "error": "timeout"},
            {"name": "hf-mirror.com", "url": "https://hf-mirror.com/a/b/resolve/main/c",
             "mirror": True, "ok": True, "speed": 9_000_000.0, "error": ""},
        ]
        with patch.object(ms, "measure_all", return_value=rows):
            app._on_probe_failed(task, TimeoutError("x"))
            # 等待后台测速线程投递结果
            for _ in range(100):
                if app._mirror_queue.qsize():
                    break
                import time
                time.sleep(0.02)
        self.assertEqual(app._mirror_queue.qsize(), 1)
        queued_task, _, queued_rows, best = app._mirror_queue.get_nowait()
        self.assertIs(queued_task, task)
        self.assertEqual(len(queued_rows), 2)
        self.assertTrue(best["mirror"])

    def test_hook_never_starts_network_work_for_signed_or_authenticated_task(self):
        for url, headers in (
            ("https://github.com/a/b/releases/download/v1/c.bin?signature=fixture", {}),
            ("https://huggingface.co/a/b/resolve/main/c", {"Cookie": "session=fixture"}),
        ):
            with self.subTest(url=url):
                app = _bare_app()
                task = _task(url=url)
                task.extra_headers.update(headers)
                with patch("fetchdock.gui.threading.Thread") as worker:
                    app._on_probe_failed(task, TimeoutError("x"))
                worker.assert_not_called()

    def test_redirected_task_uses_saved_public_entry_without_cdn_signature(self):
        for original in ("https://github.com/a/b/releases/download/v1/c.bin",
                         "https://huggingface.co/a/b/resolve/main/c?download=true"):
            with self.subTest(original=original):
                app = _bare_app()
                task = _task(url="https://cdn.example.test/file?signature=fixture")
                task.source_url = original
                candidates = ms.candidates_for(original)
                rows = [dict(candidates[0], ok=False), dict(candidates[1], ok=True)]
                with patch.object(ms, "measure_all", return_value=rows) as measure:
                    app._on_probe_failed(task, TimeoutError("x"))
                    self.assertIs(app._mirror_queue.get(timeout=2)[0], task)
                measure.assert_called_once_with(candidates, proxy=None)

    def test_hook_does_not_queue_when_no_better_option(self):
        """镜像不比直连快：不弹窗。"""
        app = _bare_app(mirror_auto_var=_Var(True), proxy_var=_Var(""))
        task = _task()
        rows = [
            {"name": "直连", "url": task.url, "mirror": False,
             "ok": True, "speed": 9_000_000.0, "error": ""},
            {"name": "hf-mirror.com", "url": "https://hf-mirror.com/a/b/resolve/main/c",
             "mirror": True, "ok": True, "speed": 1_000.0, "error": ""},
        ]
        with patch.object(ms, "measure_all", return_value=rows):
            app._on_probe_failed(task, TimeoutError("x"))
            import time
            time.sleep(0.2)
        self.assertEqual(app._mirror_queue.qsize(), 0)

    def test_hook_swallows_measurement_error(self):
        app = _bare_app(mirror_auto_var=_Var(True), proxy_var=_Var(""))
        task = _task()
        with patch.object(ms, "measure_all", side_effect=RuntimeError("boom")):
            app._on_probe_failed(task, TimeoutError("x"))
            import time
            time.sleep(0.2)
        self.assertEqual(app._mirror_queue.qsize(), 0)


class MirrorPromptTests(unittest.TestCase):
    """弹窗时机与用户选择。"""

    def test_no_prompt_when_queue_empty(self):
        app = _bare_app()
        called = []
        app._prompt_mirror = lambda *a: called.append(a)
        app._handle_mirror_prompts()
        self.assertEqual(called, [])

    def test_prompt_shown_for_failed_task(self):
        app = _bare_app()
        task = _task()
        app.tasks = [task]
        rows = [{"name": "hf-mirror.com", "mirror": True, "ok": True,
                 "speed": 9.0, "ttfb_ms": 100, "url": "https://hf-mirror.com/x"}]
        app._mirror_queue.put((task, (task._worker, task.url), rows, rows[0]))
        seen = []
        app._prompt_mirror = lambda *a: seen.append(a)
        app._handle_mirror_prompts()
        self.assertEqual(len(seen), 1)

    def test_stale_result_is_discarded_for_removed_task(self):
        app = _bare_app()
        task = _task()
        rows = [{"name": "m", "mirror": True, "ok": True, "speed": 9.0, "url": "u"}]
        app._mirror_queue.put((task, (task._worker, task.url), rows, rows[0]))
        seen = []
        app._prompt_mirror = lambda *a: seen.append(a)
        app._handle_mirror_prompts()          # task 不在 app.tasks 中
        self.assertEqual(seen, [])

    def test_result_discarded_when_task_recovered(self):
        app = _bare_app()
        task = _task(state="running")
        app.tasks = [task]
        rows = [{"name": "m", "mirror": True, "ok": True, "speed": 9.0, "url": "u"}]
        app._mirror_queue.put((task, (task._worker, task.url), rows, rows[0]))
        seen = []
        app._prompt_mirror = lambda *a: seen.append(a)
        app._handle_mirror_prompts()
        self.assertEqual(seen, [])

    def test_choosing_direct_keeps_progress(self):
        """选择「保持直连」：分片与进度不得变化。"""
        app = _bare_app()
        task = _task()
        app.tasks = [task]
        before_url = task.url
        task._downloaded = 4096
        rows = [{"name": "hf-mirror.com", "mirror": True, "ok": True,
                 "speed": 9.0, "ttfb_ms": 100,
                 "url": "https://hf-mirror.com/a/b/resolve/main/c"}]
        app._ask_mirror_choice = lambda _text, choose: choose("direct")
        switched = []
        app._switch_to_mirror = lambda *a: switched.append(a)
        app._prompt_mirror(task, rows, rows[0])
        self.assertEqual(switched, [])
        self.assertEqual(task.url, before_url)
        self.assertEqual(task.downloaded_total(), 4096)

    def test_choosing_cancel_keeps_progress(self):
        app = _bare_app()
        task = _task()
        app.tasks = [task]
        rows = [{"name": "m", "mirror": True, "ok": True, "speed": 9.0,
                 "ttfb_ms": 100, "url": "https://hf-mirror.com/x"}]
        app._ask_mirror_choice = lambda _text, choose: choose("cancel")
        switched = []
        app._switch_to_mirror = lambda *a: switched.append(a)
        app._prompt_mirror(task, rows, rows[0])
        self.assertEqual(switched, [])

    def test_choosing_mirror_switches_source(self):
        app = _bare_app()
        task = _task()
        app.tasks = [task]
        best = {"name": "hf-mirror.com", "mirror": True, "ok": True,
                "speed": 9.0, "ttfb_ms": 100,
                "url": "https://hf-mirror.com/a/b/resolve/main/c"}
        app._ask_mirror_choice = lambda _text, choose: choose("mirror")
        switched = []
        app._switch_to_mirror = lambda *a: switched.append(a)
        app._prompt_mirror(task, [best], best)
        self.assertEqual(len(switched), 1)
        self.assertEqual(switched[0][1], "https://hf-mirror.com/a/b/resolve/main/c")

    def test_prompt_text_reports_dropped_bytes(self):
        app = _bare_app()
        task = _task()
        task._downloaded = 2 * 1024 * 1024
        app.tasks = [task]
        best = {"name": "hf-mirror.com", "mirror": True, "ok": True,
                "speed": 9.0, "ttfb_ms": 100,
                "url": "https://hf-mirror.com/a/b/resolve/main/c"}
        captured = {}

        def fake_ask(text, _choose):
            captured["text"] = text

        app._ask_mirror_choice = fake_ask
        app._prompt_mirror(task, [best], best)
        self.assertIn("2.0 MB", captured["text"])
        self.assertIn("丢弃", captured["text"])

    def test_prompt_text_marks_recommended_row(self):
        app = _bare_app()
        task = _task()
        app.tasks = [task]
        best = {"name": "hf-mirror.com", "mirror": True, "ok": True,
                "speed": 9.0, "ttfb_ms": 100,
                "url": "https://hf-mirror.com/a/b/resolve/main/c"}
        captured = {}
        app._ask_mirror_choice = lambda text, _choose: captured.setdefault("text", text)
        app._prompt_mirror(task, [best], best)
        self.assertIn("推荐", captured["text"])

    def test_prompt_text_redacts_credentials(self):
        """弹窗文案必须脱敏，不能泄露带凭据的地址。"""
        app = _bare_app()
        task = _task()
        task.error = "失败 https://user:secret@example.com/x?token=abc"
        app.tasks = [task]
        best = {"name": "m", "mirror": True, "ok": True, "speed": 9.0,
                "ttfb_ms": 100, "url": "https://hf-mirror.com/x"}
        captured = {}

        def fake_ask(text, _choose):
            captured["text"] = text

        app._ask_mirror_choice = fake_ask
        app._prompt_mirror(task, [best], best)
        self.assertNotIn("secret", captured["text"])
        self.assertNotIn("token=abc", captured["text"])

    def test_restarted_task_ignores_stale_mirror_choice(self):
        app = _bare_app()
        task = _task()
        app.tasks = [task]
        best = {"name": "m", "mirror": True, "ok": True, "url": "https://hf-mirror.com/x"}
        callbacks = []
        app._ask_mirror_choice = lambda _text, choose: callbacks.append(choose)
        with patch.object(app, "_switch_to_mirror") as switch:
            app._prompt_mirror(task, [best], best)
            task._worker = object()
            callbacks[0]("mirror")
        switch.assert_not_called()

    def test_prompt_does_not_promise_no_loss_for_unmeasured_checkpoint(self):
        with tempfile.TemporaryDirectory() as directory:
            app = _bare_app()
            task = _task()
            task.output_dir = directory
            task.final_path = str(Path(directory) / task.filename)
            Path(task._data_path()).write_bytes(b"fixture")
            app.tasks = [task]
            best = {"name": "m", "mirror": True, "ok": True, "url": "https://hf-mirror.com/x"}
            with patch.object(app, "_ask_mirror_choice") as ask:
                app._prompt_mirror(task, [best], best)
            text = ask.call_args.args[0]
            self.assertIn("字节数未知", text)
            self.assertNotIn("无损失", text)


class SwitchToMirrorTests(unittest.TestCase):
    """确认换源后的行为。"""

    def test_switch_queues_validation_and_preserves_progress_until_download_starts(self):
        app = _bare_app()
        task = _task()
        app.tasks = [task]
        task._downloaded = 4096
        started = []
        task.start = lambda: started.append(True)
        app._switch_to_mirror(task, "https://hf-mirror.com/a/b/resolve/main/c")
        self.assertEqual(task._pending_mirror_url, "https://hf-mirror.com/a/b/resolve/main/c")
        self.assertEqual(task.downloaded_total(), 4096)
        self.assertEqual(started, [True])

    def test_switch_queues_when_at_limit(self):
        app = _bare_app()
        app._running_count = lambda: 3
        task = _task()
        app.tasks = [task]
        started = []
        task.start = lambda: started.append(True)
        app._switch_to_mirror(task, "https://hf-mirror.com/a/b/resolve/main/c")
        self.assertEqual(task.state, "queued")
        self.assertEqual(started, [])

    def test_switch_error_is_reported_not_raised(self):
        app = _bare_app()
        task = _task()
        app.tasks = [task]
        with patch.object(app, "_switch_to_mirror", wraps=app._switch_to_mirror), \
                patch("fetchdock.gui.show_message") as show:
            app._switch_to_mirror(task, "not a url")
        show.assert_called_once()

    def test_switch_waits_for_drag_and_keeps_queue_order(self):
        waiting = _task(state="queued")
        failed = _task()
        app = _bare_app(tasks=[waiting, failed], _queue_drag_point=(20, 20), max_concurrent=1)
        started = []
        waiting.start = lambda: started.append("earlier")
        failed.start = lambda: started.append("mirror")
        app._switch_to_mirror(failed, "https://hf-mirror.com/a/b/resolve/main/c")
        self.assertEqual(started, [])
        app._queue_drag_point = None
        app._try_start_queued()
        self.assertEqual(started, ["earlier"])
        self.assertEqual(failed.state, "queued")
        waiting.state = "done"
        app._try_start_queued()
        self.assertEqual(started, ["earlier", "mirror"])


class ManualSpeedTestTests(unittest.TestCase):
    """手动测速与结果渲染。"""

    def test_render_without_result(self):
        app = _bare_app(mirror_result_var=_Var(""))
        app._render_mirror_result()
        self.assertIn("尚未测速", app.mirror_result_var.get())

    def test_render_with_result(self):
        app = _bare_app(mirror_result_var=_Var(""))
        app._mirror_result = {
            "time": "2026-12-07 11:00",
            "rows": [
                {"name": "直连", "ok": True, "ttfb_ms": 180, "speed": 8_000_000.0},
                {"name": "hf-mirror.com", "ok": False, "ttfb_ms": 0,
                 "speed": 0.0, "error": "timeout"},
            ],
        }
        app._render_mirror_result()
        text = app.mirror_result_var.get()
        self.assertIn("2026-12-07 11:00", text)
        self.assertIn("直连", text)
        self.assertIn("连通", text)
        self.assertIn("失败", text)

    def test_finish_stores_only_safe_fields(self):
        """持久化结果不得包含用户链接或凭据。"""
        app = _bare_app(mirror_result_var=_Var(""))
        app.mirror_test_button = None
        rows = [{"name": "直连", "url": "https://user:secret@example.com/x?token=abc",
                 "mirror": False, "ok": True, "ttfb_ms": 100, "speed": 1.0,
                 "error": ""}]
        app._finish_manual_speed_test(rows)
        stored = app._mirror_result["rows"][0]
        self.assertEqual(set(stored), {"name", "ok", "ttfb_ms", "speed", "error"})
        self.assertNotIn("url", stored)
        self.assertNotIn("secret", repr(stored))

    def test_clear_result_resets_state(self):
        app = _bare_app(mirror_result_var=_Var(""))
        app._mirror_result = {"time": "t", "rows": [{"name": "x", "ok": True}]}
        app._clear_mirror_result()
        self.assertIsNone(app._mirror_result)
        self.assertIn("尚未测速", app.mirror_result_var.get())

    def test_manual_test_guards_against_reentry(self):
        app = _bare_app(mirror_result_var=_Var(""))
        app._mirror_measuring = True
        with patch.object(ms, "measure_all") as measure:
            app._start_manual_speed_test()
        measure.assert_not_called()

    def test_finish_reports_error(self):
        app = _bare_app(mirror_result_var=_Var(""))
        app.mirror_test_button = None
        app._finish_manual_speed_test([], error="网络不可用")
        self.assertIn("网络不可用", app.mirror_result_var.get())


class SettingsPersistenceTests(unittest.TestCase):
    """设置项的读写。"""

    def test_auto_flag_defaults_to_enabled(self):
        app = _bare_app()
        self.assertTrue(app._auto_mirror_enabled())

    def test_auto_flag_reads_variable(self):
        app = _bare_app(mirror_auto_var=_Var(False))
        self.assertFalse(app._auto_mirror_enabled())

    def test_auto_flag_survives_tcl_error(self):
        class Broken:
            def get(self):
                raise RuntimeError("tcl gone")

        app = _bare_app(mirror_auto_var=Broken())
        self.assertTrue(app._auto_mirror_enabled())

    def test_auto_flag_on_uninitialized_tk_instance(self):
        """tk.Tk.__getattr__ 在未初始化实例上会无限递归，必须绕过。

        下载线程可能在界面建好之前就调用这个方法。
        """
        app = object.__new__(DownloaderApp)   # 连 mirror_auto_var 都没有
        self.assertTrue(app._auto_mirror_enabled())

    def test_current_proxy_on_uninitialized_tk_instance(self):
        app = object.__new__(DownloaderApp)
        self.assertIsNone(app._current_proxy())

    def test_current_proxy_reads_variable(self):
        app = _bare_app(proxy_var=_Var("  http://127.0.0.1:7897  "))
        self.assertEqual(app._current_proxy(), "http://127.0.0.1:7897")

    def test_current_proxy_blank_means_none(self):
        app = _bare_app(proxy_var=_Var("   "))
        self.assertIsNone(app._current_proxy())


class GuiStartupTests(unittest.TestCase):
    """真实构造 DownloaderApp，确保初始化顺序正确。

    曾经的问题：镜像相关状态在 self._cfg 赋值之前就读取它，导致 GUI 启动即崩溃；
    而用 object.__new__ 构造的测试无法发现这类顺序错误。
    """

    @contextmanager
    def _app(self, cfg):
        """真实构造应用并隔离设置、任务和浏览器桥接。"""
        import json

        from fetchdock import gui as gui_module

        with tempfile.TemporaryDirectory() as directory:
            config = Path(directory) / "settings.json"
            config.write_text(json.dumps(cfg), encoding="utf-8")
            with patch.object(gui_module, "CONFIG_PATH", str(config)), \
                    patch.object(gui_module, "TASKS_PATH",
                                 str(Path(directory) / "tasks.json")), \
                    patch.object(gui_module, "APP_DATA_DIR", directory), \
                    patch.object(DownloaderApp, "_start_bridge", lambda self: None), \
                    patch.object(DownloaderApp, "_restore_tasks", lambda self: None), \
                    patch.object(DownloaderApp, "_auto_update", lambda self: None):
                app = DownloaderApp()
                try:
                    yield app
                finally:
                    app.destroy()

    def _launch(self, cfg):
        with patch.object(DownloaderApp, "after", lambda self, *a, **k: None), self._app(cfg) as app:
            return app

    def test_startup_without_saved_settings(self):
        app = self._launch({"dir": ".", "proxy": "direct", "threads": 3})
        self.assertIsNone(app._mirror_result)
        self.assertTrue(app._auto_mirror_enabled())

    def test_startup_restores_saved_result(self):
        saved = {"time": "2026-12-07 11:00",
                 "rows": [{"name": "直连", "ok": True, "ttfb_ms": 120,
                           "speed": 5_000_000.0, "error": ""}]}
        app = self._launch({"dir": ".", "proxy": "direct", "threads": 3,
                            "mirror_last_result": saved})
        self.assertEqual(app._mirror_result["time"], "2026-12-07 11:00")

    def test_startup_ignores_malformed_saved_result(self):
        app = self._launch({"dir": ".", "proxy": "direct", "threads": 3,
                            "mirror_last_result": "not-a-dict"})
        self.assertIsNone(app._mirror_result)

    def test_startup_restores_disabled_autotest(self):
        app = self._launch({"dir": ".", "proxy": "direct", "threads": 3,
                            "mirror_autotest": False})
        self.assertFalse(app._auto_mirror_enabled())

    def test_mirror_settings_page_is_registered(self):
        from fetchdock import gui as gui_module

        app = self._launch({"dir": ".", "proxy": "direct", "threads": 3})
        self.assertIn("mirror", app._pages)
        self.assertEqual(gui_module.PAGE_TITLES["mirror"], "镜像测速")

    def test_bridge_and_queue_continue_while_mirror_dialog_is_open(self):
        with self._app({"dir": ".", "proxy": "direct", "max_tasks": 2}) as app:
            failed, waiting = _task(), _task(state="queued")
            app.tasks = [failed, waiting]
            best = {"name": "m", "mirror": True, "ok": True, "url": "https://hf-mirror.com/x"}
            app._mirror_queue.put((failed, (failed._worker, failed.url), [best], best))
            observed = []
            with patch.object(app, "_process_bridge_queue", wraps=app._process_bridge_queue) as bridge, \
                    patch.object(waiting, "start") as start:
                def finish():
                    dialogs = [child for child in app.winfo_children()
                               if child.winfo_class() == "Toplevel" and child.title() == "网络质量检测"]
                    observed.append((bool(dialogs), bridge.call_count, start.call_count))
                    for dialog in dialogs:
                        dialog.destroy()
                    app.quit()

                app.after(700, finish)
                app.mainloop()
            dialog_open, ticks, starts = observed[0]
            self.assertTrue(dialog_open)
            self.assertGreaterEqual(ticks, 2)
            self.assertEqual(starts, 1)


if __name__ == "__main__":
    unittest.main()
