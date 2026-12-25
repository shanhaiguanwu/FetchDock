# -*- coding: utf-8 -*-
"""
HTTP/HTTPS 多线程分段下载核心模块（仿 TDM Fast）
=================================================
仅依赖 Python 标准库（urllib / threading / os / shutil / json）。

特性：
  - Range 并行下载，空闲线程可以接手未完成分片的尾段
  - 预分配单文件 + 按偏移写入：所有分片直接写进 <目标>.tdm.part 的对应区间，
    下载完成只做一次重命名，没有合并阶段；.tdm.json 记录区间布局与各区间的已完成字节
  - 断点续传：中断/暂停后保留 .tdm.part 与元数据，再次对同一 URL 下载时自动续传；
    2.0.4 及更早版本遗留的 .part.N 分片会在续传前自动迁移进数据文件
  - 服务器不支持 Range 时自动降级为单线程整包下载
  - 实时进度统计（已下载 / 总大小 / 速度 / 剩余时间）
  - 暂停 / 继续 / 取消
  - 下载源过期自动续链：配置「续链命令」后自动获取新地址继续下载；
    未配置时进入「已过期」状态，可由界面提示换址，均从断点续传
  - 文件名自动从 Content-Disposition 或 URL 推断
  - 网络异常重试（指数退避）、磁盘空间预检、合并后大小校验
"""

import os
import shutil
import subprocess
import threading
import time
import urllib.request

# os、shutil、subprocess、urllib.request 在本文件中无直接调用，但既有测试会
# patch fetchdock.downloader 上的这些名字，因此必须留在模块上。
from .download.errors import (
    EXPIRY_HTTP_CODES, AntiBotBlockedError, CancelledError, PartialDownloadError,
    RangeNotSupportedError, UrlExpiredError, _WorkerRetired, describe_expiry,
    is_expiry_error, is_expiry_http_error,
)
from .download.filenames import (
    DOUBLE_EXT_RE, ILLEGAL_CHARS, MAX_FILENAME_LENGTH, WINDOWS_RESERVED_NAMES,
    infer_filename, parse_content_disposition, sanitize_filename, split_stem_ext,
    unique_filename,
)
from .download.net import (
    DEFAULT_UA, SOCKET_TIMEOUT, hf_source_url, http_open, is_loopback_or_private,
    valid_download_url,
)
from .download.refresh import make_command_refresh, run_refresh_hook
from .download import checkpoint
from .download.checkpoint import DATA_SUFFIX, META_SUFFIX, META_VERSION, PART_SUFFIX
from .download import probe
from .download import segments
from .download import worker
from .download import lifecycle
from .download import flow

# ---------------------------------------------------------------------------
# 常量
# ---------------------------------------------------------------------------

CHUNK_SIZE = 64 * 1024          # 读网络流块大小
MIN_SPLIT_SIZE = 256 * 1024     # 动态拆分后每段至少保留的未下载字节数
MAX_RETRY = 5                   # 单个分片最大重试次数
MAX_THREADS = 64                # 线程数上限
MIN_THREADS = 1                 # 线程数下限

EXPIRY_MAX_ATTEMPTS = 3         # 过期类错误的快速重试上限（之后走续链/换址流程）
MAX_REFRESH_ROUNDS = 30         # 自动续链的最大轮数（防御性上限）
MAX_REFRESH_STRIKES = 3         # 连续多轮续链均无数据进展时的放弃阈值

__all__ = [
    "DownloadTask", "FragmentSlots",
    "CHUNK_SIZE", "MIN_SPLIT_SIZE", "MAX_RETRY", "MAX_THREADS", "MIN_THREADS",
    "EXPIRY_MAX_ATTEMPTS", "MAX_REFRESH_ROUNDS", "MAX_REFRESH_STRIKES",
    "EXPIRY_HTTP_CODES", "AntiBotBlockedError", "CancelledError", "PartialDownloadError",
    "RangeNotSupportedError", "UrlExpiredError", "describe_expiry",
    "is_expiry_error", "is_expiry_http_error",
    "DOUBLE_EXT_RE", "ILLEGAL_CHARS", "MAX_FILENAME_LENGTH", "WINDOWS_RESERVED_NAMES",
    "infer_filename", "parse_content_disposition", "sanitize_filename", "split_stem_ext",
    "unique_filename",
    "DEFAULT_UA", "SOCKET_TIMEOUT", "hf_source_url", "http_open", "is_loopback_or_private",
    "valid_download_url",
    "make_command_refresh", "run_refresh_hook",
    "DATA_SUFFIX", "META_SUFFIX", "META_VERSION", "PART_SUFFIX",
]

class FragmentSlots:
    """HLS/DASH 在分片边界应用线程上限。"""

    def __init__(self, limit):
        self._condition = threading.Condition()
        self._limit = limit
        self._active = 0

    def set_limit(self, limit):
        with self._condition:
            self._limit = limit
            self._condition.notify_all()

    def acquire(self):
        with self._condition:
            self._condition.wait_for(lambda: self._active < self._limit)
            self._active += 1

    def release(self):
        with self._condition:
            self._active -= 1
            self._condition.notify()


# ---------------------------------------------------------------------------
# 下载任务（核心类）
# ---------------------------------------------------------------------------

class DownloadTask:
    """
    单个 URL 的多线程分段下载任务。

    状态机：idle -> probing -> running <-> paused -> merging -> done
            |-> error（保留分片可续传）   |-> expired（下载源过期，换新地址可续传）
            |-> cancelled（清理分片）
    """

    def __init__(self, url, output_dir, threads=8, max_rate=0,
                 filename=None, on_log=None, on_state=None, context=None,
                 proxy=None, refresh=None, extra_headers=None, source_url=None,
                 on_probe_failed=None):
        """
        :param url:       下载地址（http/https）
        :param output_dir: 保存目录
        :param threads:    分片线程数（1-64）
        :param max_rate:   限速，单位 KB/s，0 表示不限
        :param filename:   指定文件名；为空则自动推断
        :param on_log:     log 回调（线程安全，建议投递到队列）
        :param on_state:   状态变更回调
        :param context:    可选 SSL 上下文
        :param proxy:      可选 HTTP 代理，如 http://127.0.0.1:7897
        :param refresh:    可选续链回调：refresh(旧地址) 返回新地址或 None，
                           下载源过期时用于自动获取新地址
        :param extra_headers: 可选附加请求头 dict（如 Referer/Cookie，
                           浏览器扩展投递任务时使用）
        :param source_url: 原始下载入口；过期后重新访问，以获取新的跳转地址
        :param on_probe_failed: 可选回调，探测阶段出现「连接类失败」时调用：
                           on_probe_failed(task, exc)。仅通知，不改变任务状态；
                           供界面发起镜像测速并让用户决定是否换源。
        """
        if source_url and not valid_download_url(source_url):
            raise ValueError("原始下载入口必须是有效的 HTTP/HTTPS 地址")
        self.source_url = hf_source_url(source_url or url) or source_url
        self.url = hf_source_url(url) or url
        self._pending_url = None
        self._pending_browser_headers = None
        self._pending_mirror_url = None
        self.output_dir = output_dir
        self.threads = max(MIN_THREADS, min(int(threads), MAX_THREADS))
        self._thread_limit_override = None
        self.max_rate = float(max_rate or 0) * 1024.0   # KB/s -> B/s
        self.context = context
        self.proxy = (proxy or "").strip() or None
        self._refresh_hook = refresh    # 续链回调（可为 None）
        self._on_probe_failed = on_probe_failed  # 探测失败通知（可为 None）
        self.extra_headers = dict(extra_headers or {})  # 附加请求头
        self.filename = filename or ""
        self._on_log = on_log
        self._on_state = on_state

        self.state = "idle"             # idle/probing/running/paused/merging/done/error/expired/cancelled
        self.total = None               # 文件总字节数（探测后可知）
        self.error = None               # 错误信息
        self.failure_kind = None
        self.final_path = None          # 合并后的最终文件路径

        self._lock = threading.Lock()   # 进度统计锁
        self._state_lock = threading.RLock()  # 状态/暂停/取消切换锁
        self._downloaded = 0            # 本次运行写入的字节数
        self._resume_bytes = 0          # 恢复时已有分片的字节数
        self._speed = 0.0               # 瞬时速度（B/s）
        self._last_time = time.time()
        self._last_bytes = 0

        self._pause_evt = threading.Event()   # set=允许继续；clear=暂停
        self._pause_evt.set()
        self._cancel_evt = threading.Event()  # set=取消
        self._worker = None             # 任务主线程

        # 限速滑动窗口
        self._rate_start = time.time()
        self._rate_bytes = 0

        # 分片规划（由 _run 填充）
        self._segments = []             # [(idx, start, end)]  end 可为 None 表示到末尾
        self._segment_downloaded = {}   # 每个区间已确认写入的字节数（持久化到元数据）
        self._keep_parts = False        # 取消时是否保留数据文件（cancel(keep_parts=True)）
        self._meta_dirty = 0.0           # 进度表上次落盘时间；区间进度按时间节流持久化
        self._data_file = None          # 工作线程持有的数据文件句柄（主线程不触碰）
        self._active_ends = {}          # 当前工作中的分片及其可写末尾
        self._use_range = True
        self._degraded = False          # 是否已降级为单线程整包
        self._etag = None               # 探测得到的 ETag（用于校验续链后的新地址）
        self._content_type = None       # 探测得到的 Content-Type（用于识别错误网页）
        self.reject_webpage = False
        self._refresh_rounds = 0        # 本次任务已自动续链的轮数
        self._refresh_strikes = 0       # 连续无下载进展的续链次数
        self._refresh_last_bytes = None # 上次续链时的已下载字节数

    # -------------------- 对外控制接口 --------------------

    @property
    def thread_limit(self):
        return lifecycle.thread_limit(self)

    def set_thread_limit(self, limit):
        return lifecycle.set_thread_limit(self, limit, MIN_THREADS, MAX_THREADS)

    def has_live_worker(self):
        return lifecycle.has_live_worker(self)

    def attempt_token(self):
        """当前下载尝试令牌；工作线程或地址变化后旧令牌失效。"""
        return lifecycle.attempt_token(self)

    def has_parts(self):
        """是否已有可续传的数据（新数据文件或旧版分片）。"""
        return checkpoint.has_parts(self)

    def prepare_for_restart(self):
        """复位暂停/取消门控，供替换地址后重新启动或排队。"""
        return lifecycle.prepare_for_restart(self)

    def persistence_snapshot(self):
        """返回保存待续任务所需的一致状态快照（线程安全副本）。"""
        return lifecycle.persistence_snapshot(self)

    def restore_transfer_mode(self, *, use_range=True, degraded=False):
        """恢复导入断点元数据记录的传输模式标志。"""
        return lifecycle.restore_transfer_mode(self, use_range=use_range, degraded=degraded)

    def start(self):
        """启动下载（异步，立即返回）。"""
        return lifecycle.start(self)

    def replace_url(self, url, *, browser_headers=None):
        """暂存候选地址；工作线程校验通过后才提交，不在 GUI 线程联网。"""
        return lifecycle.replace_url(self, url, browser_headers=browser_headers)

    def switch_source(self, url):
        """暂存用户确认的换源；下载线程校验镜像后才丢弃原断点。"""
        return lifecycle.switch_source(self, url)

    def checkpoint_bytes(self):
        """换源时会丢弃的已知进度，含还未进入分段下载的恢复记录。"""
        return checkpoint.checkpoint_bytes(self)

    def _adopt_mirror(self, url, source_url=None):
        return lifecycle.adopt_mirror(self, url, source_url)

    def _probe_mirror(self):
        return flow.probe_mirror(self)

    def pause(self):
        """暂停下载（保留分片与元数据，可继续）。"""
        return lifecycle.pause(self)

    def resume(self):
        """从暂停/错误/已过期状态继续（保留已有分片续传）。"""
        return lifecycle.resume(self)

    def cancel(self, keep_parts=False):
        """取消下载。默认清理数据文件与元数据；keep_parts=True 时保留以便日后续传。

        清理由工作线程在退出前完成（它在 finally 里看到取消标志后再删），
        这里只在它已结束或超时未退出时兜底，避免与正在写入的分片线程竞争。
        """
        return lifecycle.cancel(self, keep_parts=keep_parts)

    # -------------------- 内部实现 --------------------

    def _log(self, msg):
        return lifecycle.log(self, msg)

    def _set_state(self, state):
        return lifecycle.set_state(self, state)

    def _enter_running(self):
        """进入运行态；探测期间若已暂停则等待恢复，不覆盖暂停状态。"""
        return lifecycle.enter_running(self)

    def _data_path(self):
        """单一数据文件路径：所有分片按偏移写入其中，完成后重命名为目标文件。"""
        return checkpoint.data_path(self)

    def _legacy_parts(self):
        """旧版（<=2.0.4）遗留的 .part.N 分片路径，按分片序号排序。"""
        return checkpoint.legacy_parts(self)

    def _has_parts(self):
        """是否已有可续传的数据（新数据文件或旧版分片）。"""
        return checkpoint.has_parts(self)

    def _meta_path(self):
        return checkpoint.meta_path(self)

    def _save_meta(self, segments=None):
        """写入断点续传元数据。"""
        return checkpoint.save_meta(self, segments)

    def _load_meta(self):
        """先读取旧文件基准，换址后仍须用它校验，而不是丢弃断点身份。"""
        return checkpoint.load_meta(self)

    def _restore_resume_identity(self, meta):
        return checkpoint.restore_resume_identity(self, meta, MIN_THREADS, MAX_THREADS)

    def _default_layout(self, threads=None):
        return checkpoint.default_layout(self, threads)

    def _restore_progress(self, downloaded):
        """从元数据恢复各区间进度；缺失或越界的值夹到 [0, 区间长度]。"""
        return checkpoint.restore_progress(self, downloaded)

    def _restore_segment_layout(self, layout):
        return checkpoint.restore_segment_layout(self, layout)

    def _cleanup(self, *, strict=False):
        """删除数据文件、旧版分片、元数据与合并临时文件。"""
        return checkpoint.cleanup(self, strict=strict)

    # -------------------- 探测 --------------------

    def _merge_extra_headers(self, headers, extra_headers=None):
        """把附加请求头（Referer/Cookie 等）合并进 headers（不覆盖 Range）。"""
        return probe.merge_extra_headers(self, headers, extra_headers)

    def _probe_url(self, url, *, mirror=False, extra_headers=None):
        """探测任意 URL 的资源信息，返回 (大小, 是否支持 Range, ETag, 文件名, 类型, 最终 URL)。"""
        return probe.probe_url(self, url, mirror=mirror, extra_headers=extra_headers, opener=http_open)

    def _probe(self):
        """探测当前下载 URL，校验完成前不覆盖旧文件基准。"""
        return probe.probe(self)

    def _notify_probe_failed(self, exc):
        """探测阶段出现连接类失败时通知界面（只通知，不改变任务状态）。"""
        return probe.notify_probe_failed(self, exc)

    # -------------------- 主流程 --------------------

    def _run(self):
        """任务主线程：探测 -> 恢复/规划 -> 分段下载 -> 合并 -> 完成。"""
        return flow.run(self)

    def _plan(self):
        """保留恢复的区间，否则为新旧任务生成初始区间；预分配数据文件。"""
        return segments.plan(self)

    def _preallocate(self):
        """预检数据文件还需扩展的大小，保留已有分片空间。"""
        return segments.preallocate(self, open)

    def _migrate_legacy_parts(self):
        """补写旧分片的未提交部分，返回可在检查点提交后删除的原件。"""
        return segments.migrate_legacy_parts(self, open, CHUNK_SIZE)

    def _run_segments(self):
        """按当前上限调度分片。返回 'ok' / 'degrade' / 'error' / 'expired'。"""
        return worker.run_segments(self)

    # -------------------- 下载源过期 / 自动续链 --------------------

    def _set_error(self, error):
        return lifecycle.set_error(self, error)

    def _set_expired(self, msg):
        """进入「已过期」状态：保留分片，等待换新地址或配置续链命令。"""
        return lifecycle.set_expired(self, msg)

    def _handle_expiry(self):
        """下载源疑似过期：尝试自动续链。返回 True 表示已换新地址、可继续。"""
        return flow.handle_expiry(self, http_open, DEFAULT_UA, MAX_REFRESH_ROUNDS, MAX_REFRESH_STRIKES)

    def _validate_new_url(self, new_url):
        """校验续链得到的新地址与当前任务是否指向同一文件。返回 (ok, 原因)。"""
        return probe.validate_new_url(self, new_url)

    def _probe_browser_reconnect(self, url, browser_headers, meta):
        return probe.probe_browser_reconnect(self, url, browser_headers, meta, http_open, CHUNK_SIZE)

    def _check_identity(self, total2, accept2, etag2, ctype):
        return probe.check_identity(self, total2, accept2, etag2, ctype)

    def _split_active_segment(self):
        """持有进度锁时，将最大未完成区间的尾部交给空闲线程。"""
        return segments.split_active_segment(self, MIN_SPLIT_SIZE)

    def _segment_worker(self, slot, segment, pending, results, active, finished):
        return worker.segment_worker(self, slot, segment, pending, results, active, finished)

    def _download_segment(self, idx, start, end, slot):
        """下载区间 [start, end]（end 为 None 时到文件末尾），按偏移写入数据文件。"""
        return worker.download_segment(self, idx, start, end, slot,
                                        MAX_RETRY, EXPIRY_MAX_ATTEMPTS)

    def _persist_progress(self, force=False):
        """按时间节流把进度表写进元数据（每 2 秒最多一次）。

        进度表是续传的唯一依据；不落盘的话重启后会从区间起点重下。
        """
        return worker.persist_progress(self, force=force)

    def _open_data_file(self, truncate_to=None):
        """打开数据文件供当前线程写入；每个分片线程各持一个句柄，避免 seek 竞争。"""
        return worker.open_data_file(self, truncate_to, open)

    def _download_one_attempt(self, idx, start, end, done, expected, slot=0):
        """执行一次区间下载尝试；返回实际写入的字节数（异常时也反映已写入进度）。"""
        return worker.download_one_attempt(self, idx, start, end, done, expected, slot,
                                           http_open, CHUNK_SIZE)

    # -------------------- 限速 --------------------

    def _throttle(self, nbytes):
        """全局严格限速：每秒配额 max_rate 字节，超额线程等待窗口结束再续。"""
        return worker.throttle(self, nbytes)

    # -------------------- 合并 --------------------

    def _finalize(self):
        """所有区间写完后：校验大小，把数据文件重命名为目标文件，清理元数据。"""
        return flow.finalize(self, open)

    # -------------------- 统计 --------------------

    def downloaded_total(self):
        """当前总已下载字节数（恢复分片 + 本次写入）。"""
        with self._lock:
            return self._resume_bytes + self._downloaded

    def get_segments(self):
        """返回 (名称, 已下载, 总量, 单位)，仅复制选中任务的内存快照。"""
        with self._lock:
            return [("%02d" % (idx + 1), self._segment_downloaded.get(idx, 0),
                     end - start + 1 if end is not None else self.total, "B")
                    for idx, start, end in self._segments]

    def get_stats(self):
        """返回进度统计字典，供 GUI/CLI 轮询。"""
        now = time.time()
        d = self.downloaded_total()
        if now - self._last_time >= 0.5:
            self._speed = (d - self._last_bytes) / (now - self._last_time)
            self._last_bytes = d
            self._last_time = now
        speed = max(0.0, self._speed)
        progress = 0.0
        eta = None
        if self.total:
            progress = min(1.0, d / self.total)
            if speed > 0 and d < self.total:
                eta = (self.total - d) / speed
        return {
            "state": self.state,
            "filename": self.filename,
            "url": self.url,
            "downloaded": d,
            "total": self.total,
            "progress": progress,
            "speed": speed,
            "eta": eta,
            "threads": self.thread_limit if self._use_range else 1,
            "error": self.error,
            "final_path": self.final_path,
        }
