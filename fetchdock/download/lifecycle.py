"""Task lifecycle, state transitions and thread controls for DownloadTask."""
import os
import threading
import time

from ..diagnostics import failure_kind
from ..transfer import redact_log
from .errors import AntiBotBlockedError, CancelledError
from .net import hf_source_url, valid_download_url


def set_thread_limit(task, limit, min_threads, max_threads):
    task._thread_limit_override = max(min_threads, min(int(limit), max_threads))


def has_live_worker(task):
    worker = task._worker
    return worker is not None and worker.is_alive()


def attempt_token(task):
    """Identify the current download attempt by worker and URL."""
    with task._state_lock:
        return task._worker, task.url


def start(task):
    """启动下载（异步，立即返回）。"""
    if task.state not in ("idle", "error", "expired"):
        return
    os.makedirs(task.output_dir, exist_ok=True)
    previous = task._worker
    if previous is not None and previous.is_alive():
        if not (task._pending_url or task._pending_mirror_url):
            return
        # A paused worker must release its handles without deleting the checkpoint.
        task._keep_parts = True
        task._cancel_evt.set()
    task._pause_evt.set()
    task._set_state("probing")

    def run():
        if previous is not None and previous.is_alive():
            previous.join()
        if task.state == "cancelled":
            return
        task._cancel_evt.clear()
        task._keep_parts = False
        task._run()

    task._worker = threading.Thread(target=run, daemon=True,
                                    name="task-%s" % id(task))
    task._worker.start()


def replace_url(task, url, *, browser_headers=None):
    """暂存候选地址；工作线程校验通过后才提交，不在 GUI 线程联网。"""
    if not valid_download_url(url):
        raise ValueError("请输入有效的 HTTP/HTTPS 下载地址")
    with task._lock:
        task._pending_mirror_url = None
        task._pending_url = hf_source_url(url) or url
        task._pending_browser_headers = dict(browser_headers) if browser_headers is not None else None


def switch_source(task, url):
    """暂存用户确认的换源；下载线程校验镜像后才丢弃原断点。"""
    if not valid_download_url(url):
        raise ValueError("请输入有效的 HTTP/HTTPS 下载地址")
    if url in (task.url, task.source_url):
        raise ValueError("镜像地址与原下载源相同")
    if task.state not in ("idle", "error", "expired"):
        raise RuntimeError("仅可为新任务或失败的任务更换下载源")
    task._pending_url = None
    task._pending_browser_headers = None
    task._pending_mirror_url = url


def adopt_mirror(task, url, source_url=None):
    task.extra_headers.clear()
    task.context = None
    task.reject_webpage = True
    task.source_url = source_url
    task.url = url
    task._pending_mirror_url = None


def pause(task):
    """暂停下载（保留分片与元数据，可继续）。"""
    with task._state_lock:
        if task.state in ("running", "probing"):
            task._set_state("paused")
            task._pause_evt.clear()


def resume(task):
    """从暂停/错误/已过期状态继续（保留已有分片续传）。"""
    if task.state not in ("paused", "error", "expired"):
        return
    if task._pending_url:
        task._set_state("idle")
        task.start()
        return
    if task.state == "paused":
        worker = task._worker
        if worker is not None and worker.is_alive():
            # 暂停时工作线程可能停在分片循环或探测后的暂停检查点，唤醒即可继续。
            with task._state_lock:
                if task.state != "paused":
                    return
                task._pause_evt.set()
                task._set_state("running")
            return
        # 从上次程序启动恢复的任务没有工作线程，需要重新启动；
        # _run 会读取已有 .part 文件并自动跳过已下载的数据。
        task._pause_evt.set()
        task._cancel_evt.clear()
        task.error = None
        task._set_state("idle")
        task.start()
    else:
        # error / expired：重新启动一条新线程（保留分片续传）
        task._pause_evt.set()
        task._cancel_evt.clear()
        task.error = None
        if task._worker is not None and task._worker.is_alive():
            task._worker.join(timeout=5)
        task._set_state("idle")
        task.start()


def cancel(task, keep_parts=False):
    """取消下载。默认清理数据文件与元数据；keep_parts=True 时保留以便日后续传。

    清理由工作线程在退出前完成（它在 finally 里看到取消标志后再删），
    这里只在它已结束或超时未退出时兜底，避免与正在写入的分片线程竞争。
    """
    task._keep_parts = bool(keep_parts)
    with task._state_lock:
        task._cancel_evt.set()
        task._pause_evt.set()       # 唤醒所有等待中的分片线程
        task._set_state("cancelled")
    if keep_parts:
        return
    worker = task._worker
    if worker is not None and worker.is_alive() and worker is not threading.current_thread():
        worker.join(timeout=3)
    if not keep_parts and task.final_path and not task._has_parts():
        return                      # 工作线程已经清理过
    with task._lock:
        task._cleanup()


def prepare_for_restart(task):
    """Reset pause/cancel gates so a task with a replaced URL can run again."""
    with task._state_lock:
        task._pause_evt.set()
        task._cancel_evt.clear()


def persistence_snapshot(task):
    """Copy the fields needed to persist a pending task under the progress lock."""
    with task._lock:
        return {
            "state": task.state,
            "url": task.url,
            "output_dir": task.output_dir,
            "filename": task.filename or "",
            "total": task.total,
            "threads": thread_limit(task),
            "extra_headers": dict(task.extra_headers) if task.extra_headers else {},
            "reject_webpage": bool(task.reject_webpage),
            "source_url": task.source_url,
            "pending_url": task._pending_url,
            "pending_browser_headers": (dict(task._pending_browser_headers)
                                        if task._pending_browser_headers is not None else None),
            "pending_mirror_url": task._pending_mirror_url,
        }


def restore_transfer_mode(task, *, use_range=True, degraded=False):
    """Restore transfer-mode flags recorded in an imported .tdm.json file."""
    with task._state_lock:
        task._use_range = bool(use_range)
        task._degraded = bool(degraded)


def log(task, msg):
    if task._on_log:
        try:
            task._on_log("[%s] %s" % (time.strftime("%H:%M:%S"), redact_log(msg, task.extra_headers)))
        except Exception:
            pass


def set_state(task, state):
    task.state = state
    if task._on_state:
        try:
            task._on_state(state)
        except Exception:
            pass


def enter_running(task):
    """进入运行态；探测期间若已暂停则等待恢复，不覆盖暂停状态。"""
    while True:
        with task._state_lock:
            if task._cancel_evt.is_set():
                raise CancelledError()
            if task._pause_evt.is_set() and task.state != "paused":
                if task.state != "running":
                    task._set_state("running")
                return
        task._pause_evt.wait()
        if task._cancel_evt.is_set():
            raise CancelledError()


def set_error(task, error):
    task.failure_kind = failure_kind(error)
    task.error = str(error)
    if isinstance(error, AntiBotBlockedError) and error.http_status is not None:
        task.error = "HTTP %d · %s" % (error.http_status, task.error)
    task._set_state("error")


def set_expired(task, msg):
    """进入「已过期」状态：保留分片，等待换新地址或配置续链命令。"""
    task.error = msg
    task._set_state("expired")
    task._log(msg)


def thread_limit(task):
    return task._thread_limit_override or task.threads
