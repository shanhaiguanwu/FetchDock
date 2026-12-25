"""Update check, download and install coordination for the desktop app."""
from dataclasses import dataclass, field
import inspect
import os
from pathlib import Path
import queue
import sys
import threading

from .. import updater
from ..app_version import VERSION
from ..proxy_detect import parse_proxy_config

AUTO_UPDATE_INTERVAL_MS = 6 * 60 * 60 * 1000
BUSY_TASK_STATES = ("running", "probing", "merging", "queued")
FAILED_VERSION_RELATIVE = (".updates", "failed-version.txt")


@dataclass
class UpdateState:
    """Mutable update state shared between the controller and compatibility accessors."""

    events: queue.Queue = field(default_factory=queue.Queue)
    lock: threading.Lock = field(default_factory=threading.Lock)
    busy: bool = False
    pending: object = None
    applying: bool = False


def installation_blocked(tasks=(), removed_tasks=(), bridge_queue=None, bridge_folders=None):
    """Return True while UI or download activity makes automatic installation unsafe."""
    if bridge_queue is not None and not bridge_queue.empty():
        return True
    if bridge_folders:
        return True
    if any(task.has_live_worker() for task in removed_tasks):
        return True
    return any(task.state in BUSY_TASK_STATES for task in tasks)


class UpdateController:
    """Coordinate update checks, background downloads and automatic installation.

    The controller does not read attributes from the Tk application: every UI
    or application effect arrives through explicit callbacks, and all mutable
    state lives in an injected :class:`UpdateState`.
    """

    def __init__(self, *, state, set_status, log=None, install_blocked=None,
                 on_close=None, schedule_after=None, version=VERSION,
                 executable=None, updater_module=None, thread_factory=None,
                 proxy_getter=None):
        self.state = state if state is not None else UpdateState()
        self._set_status = set_status
        self._log = log or (lambda _message: None)
        self._install_blocked = install_blocked or (lambda: False)
        self._on_close = on_close
        self._schedule_after = schedule_after
        self._version = version
        self._executable = executable
        self._updater = updater_module if updater_module is not None else updater
        self._thread_factory = thread_factory
        self._proxy_getter = proxy_getter

    @property
    def events(self):
        return self.state.events

    @property
    def lock(self):
        return self.state.lock

    @property
    def busy(self):
        return self.state.busy

    @property
    def pending(self):
        return self.state.pending

    @property
    def applying(self):
        return self.state.applying

    def _executable_root(self):
        executable = self._executable if self._executable is not None else sys.executable
        return Path(executable).resolve().parent

    def _request_proxy(self):
        """在主线程读取代理配置（""=跟随系统，"direct"=直连，其余为代理 URL）。"""
        if self._proxy_getter is None:
            return ""
        try:
            return parse_proxy_config(self._proxy_getter())
        except Exception:
            return ""

    @staticmethod
    def _call_updater(func, *args, proxy="", **kwargs):
        """显式代理配置只传给支持 proxy 参数的 updater，保持旧版/测试替身兼容。"""
        if proxy:
            try:
                accepts = "proxy" in inspect.signature(func).parameters
            except (TypeError, ValueError):
                accepts = False
            if accepts:
                kwargs["proxy"] = proxy
        return func(*args, **kwargs)

    def check(self, automatic=False):
        """Start one background update check; ignored while busy or a release is pending."""
        if self.state.busy or self.state.pending:
            return False
        self.state.busy = True
        self._set_status("正在检查更新…")
        events = self.state.events
        updater_module = self._updater
        root = self._executable_root()
        proxy = self._request_proxy()

        def work():
            try:
                release = self._call_updater(updater_module.check_release, proxy=proxy)
                if release is None:
                    events.put(("latest", None))
                    return
                failed = root.joinpath(*FAILED_VERSION_RELATIVE)
                if (automatic and failed.exists()
                        and failed.read_text(encoding="ascii").strip() == release["version"]):
                    raise updater_module.UpdateError(
                        "此版本上次安装失败，已停止自动重试。请查看安装日志后点击“检查更新”重试。")
                events.put(("downloading", release["version"]))
                path = self._call_updater(updater_module.download_release, release, root, proxy=proxy)
                events.put(("ready", (release, path)))
            except updater_module.UpdateError as error:
                events.put(("error", str(error)))
            except Exception:
                events.put(("error", "更新未完成，请检查网络和更新凭据后重试。"))

        factory = self._thread_factory or threading.Thread
        factory(target=work, daemon=True, name="fetchdock-update").start()
        return True

    def process(self):
        """Consume background events and install a pending release when safe.

        Returns True only when the installer was launched and the app should stop.
        """
        while True:
            try:
                kind, value = self.state.events.get_nowait()
            except queue.Empty:
                break
            if kind == "downloading":
                self._set_status("正在下载 %s…" % value)
                continue
            self.state.busy = False
            if kind == "ready":
                self.state.pending = value
            elif kind == "latest":
                self._set_status("%s · 已是最新版本" % self._version)
            else:
                self._set_status("更新暂不可用，详见运行日志")
                self._log(value)
        if not self.state.pending or not self.state.lock.acquire(blocking=False):
            return False
        try:
            if self._install_blocked():
                self._set_status("新版已下载，等待任务完成后自动更新")
                return False
            self.state.applying = True
        finally:
            self.state.lock.release()
        release, path = self.state.pending
        try:
            self._updater.launch_installer(path, release, self._executable_root(), os.getpid())
        except Exception:
            self.state.applying = False
            self.state.pending = None
            self._set_status("自动安装未启动，请重新检查更新")
            self._log("自动安装未启动，现有版本继续运行。")
            return False
        if self._on_close is not None:
            self._on_close()
        return True

    def auto_update(self):
        """Run a scheduled automatic check and queue the next one."""
        self.check(automatic=True)
        if self._schedule_after is not None:
            self._schedule_after(AUTO_UPDATE_INTERVAL_MS, self.auto_update)

    def save_token(self, value, *, error, clear_input=None):
        """Validate and persist an update token.

        `error` receives the status message and `clear_input` clears the entry
        after a successful save. Returns True when a fresh check was started.
        """
        error("")
        token = value.strip()
        if not token:
            error("请输入令牌。")
            return False
        try:
            self._updater.save_token(token)
        except self._updater.UpdateError as exc:
            error(str(exc))
            return False
        if clear_input is not None:
            clear_input()
        error("已保存。")
        self.check()
        return True
