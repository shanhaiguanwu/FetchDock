"""Direct unit tests for fetchdock.ui.update_controller and GUI compatibility."""
import os
from pathlib import Path
import queue
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from fetchdock import updater
from fetchdock.gui import DownloaderApp
from fetchdock.ui.update_controller import (
    AUTO_UPDATE_INTERVAL_MS, BUSY_TASK_STATES, UpdateController, UpdateState,
    installation_blocked,
)


class SyncThread:
    def __init__(self, target, daemon=None, name=None):
        self.target = target

    def start(self):
        self.target()


class RecordingThread:
    instances = []

    def __init__(self, target, daemon=None, name=None):
        self.target = target
        self.started = False
        self.daemon = daemon
        self.name = name
        RecordingThread.instances.append(self)

    def start(self):
        self.started = True


class FakeUpdater:
    UpdateError = updater.UpdateError

    def __init__(self, *, release=None, release_error=None, download_path=None,
                 download_error=None, launch_error=None, save_error=None):
        self.release = release
        self.release_error = release_error
        self.download_path = download_path
        self.download_error = download_error
        self.launch_error = launch_error
        self.save_error = save_error
        self.checks = 0
        self.downloads = []
        self.launches = []
        self.saved = []

    def check_release(self):
        self.checks += 1
        if self.release_error is not None:
            raise self.release_error
        return self.release

    def download_release(self, release, root):
        self.downloads.append((release, root))
        if self.download_error is not None:
            raise self.download_error
        if self.download_path is not None:
            return self.download_path
        return Path(root) / "FetchDock-setup.exe"

    def launch_installer(self, path, release, root, pid):
        self.launches.append((path, release, root, pid))
        if self.launch_error is not None:
            raise self.launch_error
        return object()

    def save_token(self, token):
        self.saved.append(token)
        if self.save_error is not None:
            raise self.save_error


def build_controller(fake_updater=None, *, state=None, blocked=False, schedule=None,
                     executable=None, version="2.0.0", thread_factory=SyncThread):
    statuses = []
    logs = []
    closed = []
    blocked_state = {"value": blocked if isinstance(blocked, bool) else False}
    blocked_fn = blocked if callable(blocked) else (lambda: blocked_state["value"])
    controller = UpdateController(
        state=state,
        set_status=statuses.append,
        log=logs.append,
        install_blocked=blocked_fn,
        on_close=lambda: closed.append(True),
        schedule_after=schedule,
        version=version,
        executable=executable,
        updater_module=fake_updater if fake_updater is not None else FakeUpdater(),
        thread_factory=thread_factory,
    )
    return controller, statuses, logs, closed, blocked_state


def drain(queue_obj):
    items = []
    while True:
        try:
            items.append(queue_obj.get_nowait())
        except queue.Empty:
            return items


class UpdateControllerTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.executable = str(self.root / "FetchDock.exe")
        self.release = {"version": "9.9.9", "name": "FetchDock-9.9.9-windows-x64-setup.exe"}
        self.installer = self.root / ".updates" / "FetchDock-9.9.9-windows-x64-setup.exe"

    def test_state_defaults_and_controller_properties(self):
        state = UpdateState()
        self.assertIsInstance(state.events, queue.Queue)
        self.assertIsInstance(state.lock, type(threading.Lock()))
        self.assertFalse(state.busy)
        self.assertIsNone(state.pending)
        self.assertFalse(state.applying)
        controller, *_ = build_controller(FakeUpdater(), state=state)
        self.assertIs(controller.state, state)
        self.assertIs(controller.events, state.events)
        self.assertIs(controller.lock, state.lock)
        self.assertFalse(controller.busy)
        self.assertIsNone(controller.pending)
        self.assertFalse(controller.applying)

    def test_check_is_ignored_while_busy_or_pending(self):
        fake = FakeUpdater()
        controller, statuses, *_ = build_controller(fake)
        controller.state.busy = True
        self.assertFalse(controller.check())
        self.assertEqual(fake.checks, 0)
        self.assertEqual(statuses, [])
        controller.state.busy = False
        controller.state.pending = (self.release, self.installer)
        self.assertFalse(controller.check())
        self.assertEqual(fake.checks, 0)
        controller.state.pending = None
        self.assertTrue(controller.check())
        self.assertEqual(fake.checks, 1)

    def test_check_no_release_emits_latest_and_process_reports_version(self):
        fake = FakeUpdater(release=None)
        controller, statuses, *_ = build_controller(fake)
        self.assertTrue(controller.check())
        self.assertEqual(list(controller.events.queue), [("latest", None)])
        self.assertTrue(controller.busy)
        self.assertFalse(controller.process())
        self.assertFalse(controller.busy)
        self.assertEqual(statuses, ["正在检查更新…", "2.0.0 · 已是最新版本"])
        self.assertIsNone(controller.pending)

    def test_check_release_downloads_and_process_blocks_until_safe(self):
        fake = FakeUpdater(release=self.release, download_path=self.installer)
        controller, statuses, logs, closed, blocked = build_controller(
            fake, executable=self.executable, blocked=True)
        self.assertTrue(controller.check())
        self.assertEqual(list(controller.events.queue),
                         [("downloading", "9.9.9"), ("ready", (self.release, self.installer))])
        self.assertEqual(len(fake.downloads), 1)
        self.assertEqual(fake.downloads[0][0], self.release)
        self.assertEqual(fake.downloads[0][1], Path(self.executable).resolve().parent)
        self.assertEqual(statuses, ["正在检查更新…"])
        self.assertFalse(controller.process())
        self.assertFalse(controller.busy)
        self.assertEqual(controller.pending, (self.release, self.installer))
        self.assertFalse(controller.applying)
        self.assertEqual(statuses,
                         ["正在检查更新…", "正在下载 9.9.9…", "新版已下载，等待任务完成后自动更新"])
        self.assertEqual(fake.launches, [])
        self.assertEqual(closed, [])
        self.assertEqual(logs, [])
        # The lock is released after deferring installation.
        self.assertTrue(controller.lock.acquire(blocking=False))
        controller.lock.release()

    def test_check_uses_injected_thread_factory_and_runs_work_async(self):
        fake = FakeUpdater(release=self.release, download_path=self.installer)
        RecordingThread.instances.clear()
        controller, statuses, *_ = build_controller(
            fake, executable=self.executable, thread_factory=RecordingThread)
        self.assertTrue(controller.check())
        self.assertEqual(len(RecordingThread.instances), 1)
        worker_thread = RecordingThread.instances[0]
        self.assertTrue(worker_thread.started)
        self.assertEqual(worker_thread.daemon, True)
        self.assertEqual(worker_thread.name, "fetchdock-update")
        self.assertEqual(drain(controller.events), [])
        self.assertEqual(statuses, ["正在检查更新…"])
        worker_thread.target()
        self.assertEqual(drain(controller.events),
                         [("downloading", "9.9.9"), ("ready", (self.release, self.installer))])

    def test_automatic_failed_marker_stops_auto_retry_but_allows_manual_retry(self):
        (self.root / ".updates").mkdir()
        (self.root / ".updates" / "failed-version.txt").write_text("9.9.9\n", encoding="ascii")
        fake = FakeUpdater(release=self.release, download_path=self.installer)
        controller, statuses, logs, *_ = build_controller(fake, executable=self.executable)
        self.assertTrue(controller.check(automatic=True))
        events = list(controller.events.queue)
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0][0], "error")
        self.assertIn("上次安装失败", events[0][1])
        self.assertEqual(fake.downloads, [])
        self.assertFalse(controller.process())
        self.assertFalse(controller.busy)
        self.assertIn(events[0][1], logs)
        self.assertEqual(statuses[-1], "更新暂不可用，详见运行日志")
        self.assertTrue(controller.check())
        self.assertEqual(drain(controller.events),
                         [("downloading", "9.9.9"), ("ready", (self.release, self.installer))])
        self.assertEqual(len(fake.downloads), 1)

    def test_automatic_failed_marker_for_other_version_does_not_block(self):
        (self.root / ".updates").mkdir()
        (self.root / ".updates" / "failed-version.txt").write_text("1.0.0", encoding="ascii")
        fake = FakeUpdater(release=self.release, download_path=self.installer)
        controller, *_ = build_controller(fake, executable=self.executable)
        self.assertTrue(controller.check(automatic=True))
        self.assertEqual(drain(controller.events)[0][0], "downloading")
        self.assertEqual(len(fake.downloads), 1)

    def test_check_reports_update_errors_and_generic_failures(self):
        cases = [
            (FakeUpdater(release_error=updater.UpdateError("自定义错误")), "自定义错误"),
            (FakeUpdater(release_error=RuntimeError("boom")),
             "更新未完成，请检查网络和更新凭据后重试。"),
            (FakeUpdater(release=self.release, download_error=updater.UpdateError("下载失败")),
             "下载失败"),
        ]
        for fake, expected in cases:
            with self.subTest(expected=expected):
                controller, *_ = build_controller(fake, executable=self.executable)
                self.assertTrue(controller.check())
                events = drain(controller.events)
                self.assertEqual(events[-1], ("error", expected))

    def test_process_error_event_logs_and_clears_busy(self):
        controller, statuses, logs, *_ = build_controller(FakeUpdater())
        controller.state.busy = True
        controller.events.put(("error", "详细错误"))
        self.assertFalse(controller.process())
        self.assertFalse(controller.busy)
        self.assertEqual(statuses, ["更新暂不可用，详见运行日志"])
        self.assertEqual(logs, ["详细错误"])

    def test_process_without_pending_or_events_is_noop(self):
        controller, statuses, logs, closed, _ = build_controller(FakeUpdater())
        self.assertFalse(controller.process())
        self.assertEqual(statuses, [])
        self.assertEqual(logs, [])
        self.assertEqual(closed, [])

    def test_process_defers_when_blocked_and_installs_when_safe(self):
        fake = FakeUpdater()
        controller, statuses, logs, closed, blocked = build_controller(
            fake, executable=self.executable, blocked=True)
        controller.state.pending = (self.release, self.installer)
        self.assertFalse(controller.process())
        self.assertFalse(controller.applying)
        self.assertEqual(controller.pending, (self.release, self.installer))
        self.assertEqual(statuses, ["新版已下载，等待任务完成后自动更新"])
        self.assertEqual(fake.launches, [])
        self.assertTrue(controller.lock.acquire(blocking=False))
        controller.lock.release()
        blocked["value"] = False
        self.assertTrue(controller.process())
        self.assertTrue(controller.applying)
        self.assertEqual(closed, [True])
        self.assertEqual(fake.launches, [
            (self.installer, self.release, Path(self.executable).resolve().parent, os.getpid())])
        self.assertEqual(controller.pending, (self.release, self.installer))
        self.assertEqual(logs, [])

    def test_process_returns_false_when_install_lock_is_held(self):
        fake = FakeUpdater()
        controller, statuses, logs, closed, _ = build_controller(
            fake, executable=self.executable)
        controller.state.pending = (self.release, self.installer)
        self.assertTrue(controller.lock.acquire(blocking=False))
        try:
            self.assertFalse(controller.process())
        finally:
            controller.lock.release()
        self.assertEqual(statuses, [])
        self.assertFalse(controller.applying)
        self.assertEqual(fake.launches, [])
        self.assertTrue(controller.process())
        self.assertEqual(len(fake.launches), 1)
        self.assertEqual(closed, [True])

    def test_process_launch_failure_resets_state_and_allows_retry(self):
        fake = FakeUpdater(launch_error=RuntimeError("installer failed"))
        controller, statuses, logs, closed, _ = build_controller(
            fake, executable=self.executable)
        controller.state.pending = (self.release, self.installer)
        self.assertFalse(controller.process())
        self.assertFalse(controller.applying)
        self.assertIsNone(controller.pending)
        self.assertEqual(statuses, ["自动安装未启动，请重新检查更新"])
        self.assertEqual(logs, ["自动安装未启动，现有版本继续运行。"])
        self.assertEqual(closed, [])
        fake.launch_error = None
        controller.state.pending = (self.release, self.installer)
        self.assertTrue(controller.process())
        self.assertTrue(controller.applying)
        self.assertEqual(closed, [True])
        self.assertEqual(len(fake.launches), 2)

    def test_process_drains_multiple_events_before_install_check(self):
        controller, statuses, logs, closed, _ = build_controller(
            FakeUpdater(), executable=self.executable, blocked=True)
        controller.events.put(("downloading", "9.9.9"))
        controller.events.put(("ready", (self.release, self.installer)))
        self.assertFalse(controller.process())
        self.assertFalse(controller.busy)
        self.assertEqual(controller.pending, (self.release, self.installer))
        self.assertEqual(statuses,
                         ["正在下载 9.9.9…", "新版已下载，等待任务完成后自动更新"])
        self.assertEqual(closed, [])

    def test_auto_update_checks_and_reschedules(self):
        fake = FakeUpdater(release=None)
        scheduled = []
        controller, statuses, *_ = build_controller(
            fake, schedule=lambda delay, callback: scheduled.append((delay, callback)))
        controller.auto_update()
        self.assertEqual(drain(controller.events), [("latest", None)])
        self.assertEqual(len(scheduled), 1)
        self.assertEqual(scheduled[0][0], AUTO_UPDATE_INTERVAL_MS)
        self.assertEqual(scheduled[0][0], 6 * 60 * 60 * 1000)
        self.assertEqual(scheduled[0][1], controller.auto_update)
        no_schedule, *_ = build_controller(FakeUpdater(release=None), schedule=None)
        no_schedule.auto_update()
        self.assertEqual(no_schedule.state.busy, True)

    def test_save_token_validation_and_success_flow(self):
        fake = FakeUpdater(release=None)
        controller, statuses, *_ = build_controller(fake)
        errors = []
        cleared = []
        self.assertFalse(controller.save_token("   ", error=errors.append,
                                               clear_input=lambda: cleared.append(True)))
        self.assertEqual(errors, ["", "请输入令牌。"])
        self.assertEqual(cleared, [])
        self.assertEqual(fake.saved, [])
        self.assertEqual(statuses, [])
        errors.clear()
        self.assertTrue(controller.save_token("  token-123  ", error=errors.append,
                                              clear_input=lambda: cleared.append(True)))
        self.assertEqual(fake.saved, ["token-123"])
        self.assertEqual(errors, ["", "已保存。"])
        self.assertEqual(cleared, [True])
        self.assertEqual(statuses, ["正在检查更新…"])
        self.assertEqual(drain(controller.events), [("latest", None)])

    def test_save_token_reports_updater_error_without_checking(self):
        fake = FakeUpdater(save_error=updater.UpdateError("令牌无效"))
        controller, statuses, *_ = build_controller(fake)
        errors = []
        cleared = []
        self.assertFalse(controller.save_token("bad", error=errors.append,
                                               clear_input=lambda: cleared.append(True)))
        self.assertEqual(errors, ["", "令牌无效"])
        self.assertEqual(cleared, [])
        self.assertEqual(fake.checks, 0)
        self.assertEqual(statuses, [])

    def test_installation_blocked_pure_helper(self):
        self.assertEqual(BUSY_TASK_STATES, ("running", "probing", "merging", "queued"))
        for state in BUSY_TASK_STATES:
            with self.subTest(state=state):
                self.assertTrue(installation_blocked(
                    tasks=[SimpleNamespace(state=state)]))
        for state in ("idle", "paused", "done", "error", "expired", "cancelled"):
            with self.subTest(state=state):
                self.assertFalse(installation_blocked(
                    tasks=[SimpleNamespace(state=state)]))
        self.assertFalse(installation_blocked())
        bridge_queue = queue.Queue()
        self.assertFalse(installation_blocked(bridge_queue=bridge_queue))
        bridge_queue.put({"url": "https://example.test/a"})
        self.assertTrue(installation_blocked(bridge_queue=bridge_queue))
        self.assertTrue(installation_blocked(bridge_folders={"req": [{}]}))
        self.assertFalse(installation_blocked(bridge_folders={}))
        dead = SimpleNamespace(has_live_worker=lambda: False)
        live = SimpleNamespace(has_live_worker=lambda: True)
        self.assertFalse(installation_blocked(removed_tasks=[dead]))
        self.assertTrue(installation_blocked(removed_tasks=[dead, live]))


class CompatGuiTests(unittest.TestCase):
    def test_legacy_update_attributes_proxy_shared_state(self):
        app = object.__new__(DownloaderApp)
        self.assertFalse(app._update_busy)
        self.assertIsNone(app._pending_update)
        self.assertIsInstance(app._update_events, queue.Queue)
        self.assertIsInstance(app._update_lock, type(threading.Lock()))
        self.assertFalse(app._applying_update)
        state = app._update_state_data()
        app._update_busy = 1
        app._pending_update = ("release", "path")
        events = queue.Queue()
        app._update_events = events
        lock = threading.Lock()
        app._update_lock = lock
        app._applying_update = 1
        self.assertTrue(state.busy)
        self.assertEqual(state.pending, ("release", "path"))
        self.assertIs(state.events, events)
        self.assertIs(state.lock, lock)
        self.assertTrue(state.applying)
        self.assertIs(app._update_state_data(), state)

    def test_gui_save_update_token_delegates_and_calls_check(self):
        app = object.__new__(DownloaderApp)
        app._update_state = UpdateState()

        class Var:
            def __init__(self, value=""):
                self.value = value

            def get(self):
                return self.value

            def set(self, value):
                self.value = value

        app._token_var = Var("  abc  ")
        app._token_error = Var("old")
        app.update_status = Var("")
        app._log = lambda message: None
        with patch("fetchdock.gui.updater.save_token") as save, \
                patch("fetchdock.gui.updater.check_release", return_value=None), \
                patch("fetchdock.gui.threading.Thread",
                      side_effect=lambda target, **kwargs: SimpleNamespace(start=target)):
            app._save_update_token()
        save.assert_called_once_with("abc")
        self.assertEqual(app._token_var.get(), "")
        self.assertEqual(app._token_error.get(), "已保存。")
        self.assertEqual(app.update_status.get(), "正在检查更新…")
        self.assertEqual(app._update_events.get_nowait(), ("latest", None))

    def test_gui_auto_update_schedules_next_run(self):
        app = object.__new__(DownloaderApp)
        app._update_state = UpdateState()
        app.update_status = SimpleNamespace(set=lambda _text: None)
        app._log = lambda message: None
        scheduled = []
        app.after = lambda delay, callback: scheduled.append((delay, callback))
        with patch("fetchdock.gui.updater.check_release", return_value=None), \
                patch("fetchdock.gui.threading.Thread",
                      side_effect=lambda target, **kwargs: SimpleNamespace(start=target)):
            app._auto_update()
        self.assertEqual(len(scheduled), 1)
        self.assertEqual(scheduled[0][0], AUTO_UPDATE_INTERVAL_MS)
        self.assertEqual(scheduled[0][1], app._auto_update)
        self.assertEqual(app._update_events.get_nowait(), ("latest", None))


if __name__ == "__main__":
    unittest.main()
