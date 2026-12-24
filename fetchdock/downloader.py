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
import re
import io
import json
import time
import shutil
import subprocess
import threading
import urllib.parse
import urllib.request
import urllib.error
import ipaddress
from collections import deque
from .diagnostics import failure_kind
from .transfer import redact_log
from . import mirror_source, tls_backend

# ---------------------------------------------------------------------------
# 常量
# ---------------------------------------------------------------------------

DEFAULT_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
)
CHUNK_SIZE = 64 * 1024          # 读网络流块大小
MIN_SPLIT_SIZE = 256 * 1024     # 动态拆分后每段至少保留的未下载字节数
MAX_RETRY = 5                   # 单个分片最大重试次数
SOCKET_TIMEOUT = 30             # 网络超时（秒）
MAX_THREADS = 64                # 线程数上限
MIN_THREADS = 1                 # 线程数下限
META_SUFFIX = ".tdm.json"       # 断点续传元数据后缀
PART_SUFFIX = ".part"           # 旧版分片文件后缀（最终名 + .part.N），仅用于迁移
DATA_SUFFIX = ".tdm.part"      # 单一数据文件：所有分片按偏移写入其中
META_VERSION = 3                # 单文件偏移写入，进度仅在数据同步后提交

# 视为「下载源可能已过期/失效」的 HTTP 状态码（401/403/404/410）
EXPIRY_HTTP_CODES = (401, 403, 404, 410)
EXPIRY_MAX_ATTEMPTS = 3         # 过期类错误的快速重试上限（之后走续链/换址流程）
MAX_REFRESH_ROUNDS = 30         # 自动续链的最大轮数（防御性上限）
MAX_REFRESH_STRIKES = 3         # 连续多轮续链均无数据进展时的放弃阈值

ILLEGAL_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
# Windows 不允许作为文件名主体的保留设备名（不带扩展名也拒绝）
WINDOWS_RESERVED_NAMES = frozenset(
    {"CON", "PRN", "AUX", "NUL", "CONIN$", "CONOUT$"}
    | {prefix + digit for prefix in ("COM", "LPT") for digit in "123456789¹²³"})
# 常见双扩展名归档：截断时把整段后缀当作扩展名保留
DOUBLE_EXT_RE = re.compile(r"\.[A-Za-z0-9]{1,4}\.(?:bz2?|gz|lzma|lzo|xz|z|zst)$", re.IGNORECASE)
MAX_FILENAME_LENGTH = 200


class UrlExpiredError(Exception):
    """下载源（链接）已过期或失效。"""


def is_expiry_http_error(exc):
    """HTTP 错误是否属于「链接可能已过期/失效」类。"""
    return (isinstance(exc, urllib.error.HTTPError)
            and exc.code in EXPIRY_HTTP_CODES)


def is_expiry_error(exc):
    """任意异常是否属于「链接可能已过期/失效」类。"""
    return isinstance(exc, UrlExpiredError) or is_expiry_http_error(exc)


def describe_expiry(exc):
    """把过期类异常转成简短可读的原因文本。"""
    if isinstance(exc, urllib.error.HTTPError):
        reason = (getattr(exc, "reason", "") or "").strip()
        return ("HTTP %d %s" % (exc.code, reason)).strip()
    return str(exc) or exc.__class__.__name__


def run_refresh_hook(hook, old_url, log=None):
    """调用续链回调，返回新的下载地址；失败返回 None。"""
    if hook is None:
        return None
    try:
        new_url = hook(old_url)
    except Exception as e:
        if log:
            log("续链命令执行失败: %s" % e)
        return None
    new_url = new_url.strip() if isinstance(new_url, str) else ""
    if valid_download_url(new_url):
        return new_url
    if log:
        log("续链命令未返回有效地址（需输出以 http:// 或 https:// 开头的地址）")
    return None


def make_command_refresh(command, timeout=180):
    """把命令行封装成续链回调：取其 stdout 最后一行为新的下载地址。

    命令经系统 shell 执行（Windows 为 cmd.exe）；旧地址通过环境变量
    TDM_EXPIRED_URL 传入，便于脚本直接复用。
    """
    def _hook(old_url):
        env = dict(os.environ)
        env["TDM_EXPIRED_URL"] = old_url or ""
        # Windows 下避免弹出黑色控制台小窗（GUI 场景静默执行）
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        proc = subprocess.run(command, shell=True, capture_output=True,
                              timeout=timeout, env=env, creationflags=flags)
        out = (proc.stdout or b"").decode("utf-8", "replace")
        lines = [ln.strip() for ln in out.splitlines() if ln.strip()]
        if proc.returncode != 0:
            err = (proc.stderr or b"").decode("utf-8", "replace").strip()
            raise RuntimeError("续链命令退出码 %s：%s"
                               % (proc.returncode, err[-200:] or "无错误输出"))
        if lines and valid_download_url(lines[-1]):
            return lines[-1]
        return None
    return _hook


def valid_download_url(url):
    if not isinstance(url, str) or re.search(r"[\x00-\x20\x7f]", url):
        return False
    try:
        parsed = urllib.parse.urlsplit(url)
        port = parsed.port
        return (parsed.scheme in ("http", "https") and bool(parsed.hostname)
                and not parsed.username and port != 0)
    except ValueError:
        return False


def hf_source_url(url):
    """只认明确的 HF 文件路径，保留原 revision；不猜测 CDN 地址的来源。"""
    if not valid_download_url(url):
        return None
    parsed = urllib.parse.urlsplit(url)
    if parsed.hostname != "huggingface.co" or parsed.scheme != "https" or parsed.port not in (None, 443):
        return None
    if not re.match(r"^/(?:datasets/|spaces/)?[^/]+/[^/]+/(?:blob|resolve)/[^/]+/.+", parsed.path):
        return None
    path = re.sub(r"^(/(?:datasets/|spaces/)?[^/]+/[^/]+)/blob/", r"\1/resolve/", parsed.path)
    query = urllib.parse.parse_qsl(parsed.query, keep_blank_values=True)
    query = [(key, value) for key, value in query if key != "download"]
    query.append(("download", "true"))
    return urllib.parse.urlunsplit((parsed.scheme, parsed.netloc, path,
                                    urllib.parse.urlencode(query), ""))


def is_loopback_or_private(url):
    """判断 URL 是否指向本机或内网地址（这类请求不应经过系统代理）。

    覆盖：localhost、127.0.0.0/8、::1、10/8、172.16/12、192.168/16、169.254/16。
    """
    try:
        host = (urllib.parse.urlsplit(url).hostname or "").strip().lower()
    except Exception:
        return False
    if not host:
        return False
    if host == "localhost" or host.endswith(".localhost"):
        return True
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return False
    return ip.is_loopback or ip.is_private or ip.is_link_local


def http_open(req, timeout=SOCKET_TIMEOUT, proxy=None, context=None):
    """统一的 HTTP 请求入口：支持可选代理（形如 http://127.0.0.1:7897）。

    proxy 为空时与 urllib.request.urlopen 行为一致（跟随系统 HTTP(S)_PROXY），
    但**回环与内网地址例外**：这类请求总是直连，因为把 127.0.0.1 交给代理几乎
    总是错的（本地测试服务、内网 NAS 等会因此失败）。
    proxy="direct" 表示强制直连：不使用任何代理（忽略环境变量）。

    若用户显式启用了可选的 TLS 指纹后端（tls_backend），优先走它；后端不可用
    或请求失败时静默退回 urllib，保证默认行为完全不变。
    """
    url = req.full_url if hasattr(req, "full_url") else str(req)
    if proxy is None and is_loopback_or_private(url):
        proxy = "direct"                        # 本机/内网：绝不走系统代理
    if tls_backend.enabled():
        try:
            return tls_backend.open_request(req, timeout=timeout, proxy=proxy)
        except tls_backend.TlsBackendUnavailable:
            pass                                    # 退回 urllib，不打断下载
    if proxy == "direct":
        handlers = [urllib.request.ProxyHandler({})]
        if context is not None:
            handlers.append(urllib.request.HTTPSHandler(context=context))
        return urllib.request.build_opener(*handlers).open(req, timeout=timeout)
    if not proxy and context is None:
        return urllib.request.urlopen(req, timeout=timeout)
    handlers = []
    if proxy:
        handlers.append(urllib.request.ProxyHandler({"http": proxy, "https": proxy}))
    if context is not None:
        handlers.append(urllib.request.HTTPSHandler(context=context))
    opener = urllib.request.build_opener(*handlers)
    return opener.open(req, timeout=timeout)

class CancelledError(Exception):
    """用户取消下载。"""


class _WorkerRetired(Exception):
    """线程上限降低，剩余区间交回调度。"""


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


class RangeNotSupportedError(Exception):
    """服务器忽略 Range 请求（返回 200 整包）。"""


class PartialDownloadError(Exception):
    """分片未完整下载（短读）。"""


class AntiBotBlockedError(IOError):
    """站点返回反爬拦截页（Cloudflare 等），而不是真实内容。

    单独成类是为了让界面能给出「启用 TLS 指纹伪装」的针对性提示，
    而不是显示一个无法理解的 HTTP 403。
    """

    def __init__(self, message, *, http_status=None):
        super().__init__(message)
        self.http_status = http_status


def split_stem_ext(name):
    """把文件名切成 (主体, 扩展名)，双扩展名（.tar.gz 等）作为整体保留。"""
    match = DOUBLE_EXT_RE.search(name)
    if match:
        return name[:match.start()], name[match.start():]
    stem, ext = os.path.splitext(name)
    if not stem:          # 只有扩展名（如 ".gitignore"）：整体视为无扩展名
        return name, ""
    return stem, ext


def sanitize_filename(name):
    """清洗文件名，生成 Windows/Linux 均可落盘的名字。

    顺序：非法字符与路径分隔符替换为 _ -> 剥离控制符、首尾空白与结尾的点
    -> 拒绝 . 与 .. -> 保留设备名前置 _ -> 限长并保留扩展名。
    空结果返回 ""，由调用方决定兜底名。
    """
    # 先剥离首尾空白与控制符，避免被替换成 _ 后残留在两端
    cleaned = (name or "").strip().rstrip(". ")
    cleaned = ILLEGAL_CHARS.sub("_", cleaned).rstrip(". ")
    if cleaned in ("", ".", ".."):
        return ""
    stem, ext = split_stem_ext(cleaned)
    if cleaned.partition(".")[0].rstrip(" ").upper() in WINDOWS_RESERVED_NAMES:
        cleaned, stem = "_" + cleaned, "_" + stem
    if len(cleaned) > MAX_FILENAME_LENGTH:
        keep = MAX_FILENAME_LENGTH - len(ext)
        cleaned = (stem[:max(1, keep)] + ext) if keep > 0 else stem[:MAX_FILENAME_LENGTH]
        cleaned = cleaned.rstrip(". ")
    return cleaned


def parse_content_disposition(cd):
    """从 Content-Disposition 响应头解析文件名，优先 RFC 5987 filename*。"""
    if not cd:
        return None
    m = re.search(r"filename\*\s*=\s*(?:UTF-8|utf-8)\'\'([^;]+)", cd)
    if m:
        try:
            return urllib.parse.unquote(m.group(1).strip().strip('"'))
        except Exception:
            return m.group(1).strip().strip('"')
    m = re.search(r'filename\s*=\s*"?([^";]+)"?', cd)
    if m:
        return m.group(1).strip()
    return None


def infer_filename(url, cd=None, fallback="download"):
    """推断保存文件名：Content-Disposition > URL 路径最后一段 > 兜底名。"""
    name = parse_content_disposition(cd)
    if name:
        return sanitize_filename(name) or fallback
    path = urllib.parse.urlparse(url).path
    base = os.path.basename(path)
    if base:
        try:
            base = urllib.parse.unquote(base)
        except Exception:
            pass
        base = sanitize_filename(base)
        if base and base != "/":
            return base
    return fallback


def unique_filename(directory, name, *, reserved=()):
    """若目标文件已存在则自动重命名：name (1).ext、name (2).ext ...（保留双扩展名）"""
    base, ext = split_stem_ext(name)
    candidate, i = name, 0
    while candidate.casefold() in reserved or os.path.exists(os.path.join(directory, candidate)):
        i += 1
        suffix = " (%d)" % i
        ending = suffix + ext[:MAX_FILENAME_LENGTH - len(suffix) - 1]
        candidate = base[:MAX_FILENAME_LENGTH - len(ending)] + ending
    return candidate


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
        return self._thread_limit_override or self.threads

    def set_thread_limit(self, limit):
        self._thread_limit_override = max(MIN_THREADS, min(int(limit), MAX_THREADS))

    def has_live_worker(self):
        worker = self._worker
        return worker is not None and worker.is_alive()

    def start(self):
        """启动下载（异步，立即返回）。"""
        if self.state not in ("idle", "error", "expired"):
            return
        os.makedirs(self.output_dir, exist_ok=True)
        previous = self._worker
        if previous is not None and previous.is_alive():
            if not (self._pending_url or self._pending_mirror_url):
                return
            # A paused worker must release its handles without deleting the checkpoint.
            self._keep_parts = True
            self._cancel_evt.set()
        self._pause_evt.set()
        self._set_state("probing")

        def run():
            if previous is not None and previous.is_alive():
                previous.join()
            if self.state == "cancelled":
                return
            self._cancel_evt.clear()
            self._keep_parts = False
            self._run()

        self._worker = threading.Thread(target=run, daemon=True,
                                        name="task-%s" % id(self))
        self._worker.start()

    def replace_url(self, url, *, browser_headers=None):
        """暂存候选地址；工作线程校验通过后才提交，不在 GUI 线程联网。"""
        if not valid_download_url(url):
            raise ValueError("请输入有效的 HTTP/HTTPS 下载地址")
        with self._lock:
            self._pending_mirror_url = None
            self._pending_url = hf_source_url(url) or url
            self._pending_browser_headers = dict(browser_headers) if browser_headers is not None else None

    def switch_source(self, url):
        """暂存用户确认的换源；下载线程校验镜像后才丢弃原断点。"""
        if not valid_download_url(url):
            raise ValueError("请输入有效的 HTTP/HTTPS 下载地址")
        if url in (self.url, self.source_url):
            raise ValueError("镜像地址与原下载源相同")
        if self.state not in ("idle", "error", "expired"):
            raise RuntimeError("仅可为新任务或失败的任务更换下载源")
        self._pending_url = None
        self._pending_browser_headers = None
        self._pending_mirror_url = url

    def checkpoint_bytes(self):
        """换源时会丢弃的已知进度，含还未进入分段下载的恢复记录。"""
        with self._lock:
            return max(self._resume_bytes + self._downloaded, sum(self._segment_downloaded.values()))

    def _adopt_mirror(self, url, source_url=None):
        self.extra_headers.clear()
        self.context = None
        self.reject_webpage = True
        self.source_url = source_url
        self.url = url
        self._pending_mirror_url = None

    def _probe_mirror(self):
        url = self._pending_mirror_url
        try:
            total, ranges, etag, cd, ctype, final_url = self._probe_url(url, mirror=True)
        except Exception as exc:
            if self._cancel_evt.is_set():
                raise CancelledError() from exc
            self._pending_mirror_url = None
            raise IOError("镜像校验失败（已保留原地址和分片）：%s" % exc) from exc
        self._pause_evt.wait()
        dropped = self.checkpoint_bytes()
        with self._lock:
            if self._cancel_evt.is_set():
                raise CancelledError()
            self._cleanup(strict=True)
            self.total = None
            self._etag = None
            self._content_type = None
            self._downloaded = 0
            self._resume_bytes = 0
            self._segment_downloaded = {}
            self._segments = []
            self._use_range = True
            self._degraded = False
            self._refresh_rounds = 0
            self._refresh_strikes = 0
            self._refresh_last_bytes = None
            self._adopt_mirror(url)
        self._log("已切换下载源并清空已有分片（丢弃 %d 字节）: %s"
                  % (dropped, url))
        return total, ranges, infer_filename(url, cd), ctype, etag, final_url

    def pause(self):
        """暂停下载（保留分片与元数据，可继续）。"""
        with self._state_lock:
            if self.state in ("running", "probing"):
                self._set_state("paused")
                self._pause_evt.clear()

    def resume(self):
        """从暂停/错误/已过期状态继续（保留已有分片续传）。"""
        if self.state not in ("paused", "error", "expired"):
            return
        if self._pending_url:
            self._set_state("idle")
            self.start()
            return
        if self.state == "paused":
            worker = self._worker
            if worker is not None and worker.is_alive():
                # 暂停时工作线程可能停在分片循环或探测后的暂停检查点，唤醒即可继续。
                with self._state_lock:
                    if self.state != "paused":
                        return
                    self._pause_evt.set()
                    self._set_state("running")
                return
            # 从上次程序启动恢复的任务没有工作线程，需要重新启动；
            # _run 会读取已有 .part 文件并自动跳过已下载的数据。
            self._pause_evt.set()
            self._cancel_evt.clear()
            self.error = None
            self._set_state("idle")
            self.start()
        else:
            # error / expired：重新启动一条新线程（保留分片续传）
            self._pause_evt.set()
            self._cancel_evt.clear()
            self.error = None
            if self._worker is not None and self._worker.is_alive():
                self._worker.join(timeout=5)
            self._set_state("idle")
            self.start()

    def cancel(self, keep_parts=False):
        """取消下载。默认清理数据文件与元数据；keep_parts=True 时保留以便日后续传。

        清理由工作线程在退出前完成（它在 finally 里看到取消标志后再删），
        这里只在它已结束或超时未退出时兜底，避免与正在写入的分片线程竞争。
        """
        self._keep_parts = bool(keep_parts)
        with self._state_lock:
            self._cancel_evt.set()
            self._pause_evt.set()       # 唤醒所有等待中的分片线程
            self._set_state("cancelled")
        if keep_parts:
            return
        worker = self._worker
        if worker is not None and worker.is_alive() and worker is not threading.current_thread():
            worker.join(timeout=3)
        if not keep_parts and self.final_path and not self._has_parts():
            return                      # 工作线程已经清理过
        with self._lock:
            self._cleanup()

    # -------------------- 内部实现 --------------------

    def _log(self, msg):
        if self._on_log:
            try:
                self._on_log("[%s] %s" % (time.strftime("%H:%M:%S"), redact_log(msg, self.extra_headers)))
            except Exception:
                pass

    def _set_state(self, state):
        self.state = state
        if self._on_state:
            try:
                self._on_state(state)
            except Exception:
                pass

    def _enter_running(self):
        """进入运行态；探测期间若已暂停则等待恢复，不覆盖暂停状态。"""
        while True:
            with self._state_lock:
                if self._cancel_evt.is_set():
                    raise CancelledError()
                if self._pause_evt.is_set() and self.state != "paused":
                    if self.state != "running":
                        self._set_state("running")
                    return
            self._pause_evt.wait()
            if self._cancel_evt.is_set():
                raise CancelledError()

    def _data_path(self):
        """单一数据文件路径：所有分片按偏移写入其中，完成后重命名为目标文件。"""
        return self.final_path + DATA_SUFFIX

    def _legacy_parts(self):
        """旧版（<=2.0.4）遗留的 .part.N 分片路径，按分片序号排序。"""
        if not self.final_path:
            return []
        prefix = os.path.basename(self.final_path) + PART_SUFFIX + "."
        found = []
        try:
            for f in os.listdir(self.output_dir):
                if f.startswith(prefix) and f[len(prefix):].isdigit():
                    found.append((int(f[len(prefix):]), os.path.join(self.output_dir, f)))
        except OSError:
            return []
        return [path for _idx, path in sorted(found)]

    def _has_parts(self):
        """是否已有可续传的数据（新数据文件或旧版分片）。"""
        if not self.final_path:
            return False
        if os.path.exists(self._data_path()):
            return True
        return bool(self._legacy_parts())

    def _meta_path(self):
        return self.final_path + META_SUFFIX

    def _save_meta(self, segments=None):
        """写入断点续传元数据。"""
        if not self.final_path:
            # 目标文件名尚未确定（探测/续链阶段）：暂不落盘，稍后 _plan 会写入
            return False
        meta = {
            "url": self.url,
            "filename": self.filename,
            "total": self.total,
            "threads": self.thread_limit if self._use_range else 1,
            "use_range": self._use_range,
            "degraded": self._degraded,
            "etag": getattr(self, "_etag", None),
            "source_url": self.source_url,
            "created": time.time(),
        }
        layout = self._segments if segments is None else segments
        if self._use_range and layout:
            meta["segments"] = layout
            # 各区间的已完成字节数：单文件偏移写入无法从文件大小推断，必须显式记录
            meta["downloaded"] = {str(idx): int(self._segment_downloaded.get(idx, 0))
                                  for idx, _s, _e in layout}
            meta["format"] = META_VERSION
        tmp = self._meta_path() + ".tmp"
        try:
            if any(meta.get("downloaded", {}).values()):
                with open(self._data_path(), "r+b", buffering=0) as data:
                    os.fsync(data.fileno())
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(meta, f)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, self._meta_path())
            return True
        except Exception as e:
            if segments is None:
                self._log("写元数据失败: %s" % e)
            return False

    def _load_meta(self):
        """先读取旧文件基准，换址后仍须用它校验，而不是丢弃断点身份。"""
        try:
            with open(self._meta_path(), "r", encoding="utf-8") as f:
                m = json.load(f)
        except Exception:
            return None
        if not isinstance(m, dict) or m.get("filename") != self.filename:
            return None
        return m

    def _restore_resume_identity(self, meta):
        if not meta or not self._has_parts():
            return
        self.total = meta.get("total")
        self._etag = meta.get("etag")
        self.threads = max(MIN_THREADS, min(int(meta.get("threads", self.threads)), MAX_THREADS))
        self._use_range = bool(meta.get("use_range", True))
        if "segments" in meta:
            self._restore_segment_layout(meta["segments"])
        elif self._use_range and type(self.total) is int and self.total > 0:
            # 旧元数据可能没有布局：按记录的线程数重建默认布局，进度表才能对上区间
            self._segments = self._default_layout(self.threads)
        else:
            self._segments = [(0, None, None)]
        # 旧版进度可能先于数据缓冲写入。保留区间和身份，但重新下载无法验证的字节。
        data = self._data_path()
        if meta.get("format") == META_VERSION and os.path.isfile(data):
            self._restore_progress(meta.get("downloaded"))
            size = os.path.getsize(data)
            for idx, start, _end in self._segments:
                self._segment_downloaded[idx] = min(self._segment_downloaded[idx], max(0, size - (start or 0)))
        else:
            self._restore_progress(None)
        source = meta.get("source_url")
        if not self.source_url:
            self.source_url = (hf_source_url(source or meta.get("url")) or
                               (source if valid_download_url(source) else None))

    def _default_layout(self, threads=None):
        threads = self.thread_limit if threads is None else threads
        chunk = (self.total + threads - 1) // threads
        return [(idx, start, min(start + chunk, self.total) - 1)
                for idx, start in enumerate(range(0, self.total, chunk))]

    def _restore_progress(self, downloaded):
        """从元数据恢复各区间进度；缺失或越界的值夹到 [0, 区间长度]。"""
        self._segment_downloaded = {}
        downloaded = downloaded if isinstance(downloaded, dict) else {}
        for idx, start, end in self._segments:
            length = (end - start + 1) if end is not None else None
            try:
                value = int(downloaded.get(str(idx), 0))
            except (TypeError, ValueError, OverflowError):
                value = 0
            value = max(0, value)
            if length is not None:
                value = min(value, length)
            self._segment_downloaded[idx] = value

    def _restore_segment_layout(self, layout):
        invalid = "断点分片布局无效，已保留现有分片"
        if not self._use_range or type(self.total) is not int or not isinstance(layout, list):
            raise IOError(invalid)
        next_start = 0
        ids = set()
        segments = []
        for segment in layout:
            if (not isinstance(segment, list) or len(segment) != 3
                    or any(type(value) is not int for value in segment)):
                raise IOError(invalid)
            idx, start, end = segment
            if idx < 0 or idx in ids or start != next_start or not start <= end < self.total:
                raise IOError(invalid)
            ids.add(idx)
            next_start = end + 1
            segments.append((idx, start, end))
        if not segments or next_start != self.total:
            raise IOError(invalid)
        self._segments = segments

    def _cleanup(self, *, strict=False):
        """删除数据文件、旧版分片、元数据与合并临时文件。"""
        if not self.final_path:
            return
        candidates = [self._data_path(), self._meta_path(), self._meta_path() + ".tmp",
                      self.final_path + ".tdm.tmp"] + self._legacy_parts()
        for path in candidates:
            try:
                os.remove(path)
            except FileNotFoundError:
                pass
            except OSError:
                if strict:
                    raise

    # -------------------- 探测 --------------------

    def _merge_extra_headers(self, headers, extra_headers=None):
        """把附加请求头（Referer/Cookie 等）合并进 headers（不覆盖 Range）。"""
        extra = self.extra_headers if extra_headers is None else extra_headers
        for k, v in extra.items():
            if str(k).lower() == "range":
                continue
            headers[str(k)] = str(v)

    def _probe_url(self, url, *, mirror=False, extra_headers=None):
        """
        探测任意 URL 的资源信息。
        :return: (total, accept_ranges, etag, content_disposition, content_type, final_url)
        total 为 None 表示未知大小；accept_ranges=False 表示不支持分段。
        """
        headers = {
            "User-Agent": DEFAULT_UA,
            "Accept": "*/*",
            "Range": "bytes=0-0",       # 轻量探测：请求 1 字节验证 Range 支持
        }
        if mirror:
            headers["Accept-Encoding"] = "identity"
        else:
            self._merge_extra_headers(headers, extra_headers)
        req = urllib.request.Request(url, headers=headers)
        try:
            resp = http_open(req, proxy=self.proxy, context=None if mirror else self.context)
        except urllib.error.HTTPError as exc:
            # 403/429/503 可能是反爬拦截页而非真实错误：读一点正文再判断
            body = b""
            try:
                body = exc.read(65536)
            except Exception:
                pass
            finally:
                exc.close()
            if tls_backend.is_block_response(getattr(exc, "code", 0), getattr(exc, "headers", None), body):
                raise AntiBotBlockedError(tls_backend.hint_text(), http_status=exc.code) from None
            raise
        total = None
        accept_ranges = False
        etag = None
        cd = None
        ctype = ""
        try:
            final_url = resp.geturl()
            status = getattr(resp, "status", 200)
            cd = resp.headers.get("Content-Disposition")
            ctype = resp.headers.get("Content-Type", "")
            if mirror and not mirror_source.is_file_response(status, ctype):
                raise IOError("镜像未返回可下载的文件")
            etag = resp.headers.get("ETag")
            cr = resp.headers.get("Content-Range")
            if status == 206:
                m = re.fullmatch(r"bytes\s+0-0/(\d+|\*)", (cr or "").strip(), re.IGNORECASE)
                if not m:
                    raise IOError("Range 探测响应无效：缺少精确的 bytes 0-0/总大小")
                if m.group(1) != "*":
                    total = int(m.group(1))
                    if total < 1:
                        raise IOError("Range 探测返回了无效的文件大小")
                accept_ranges = True
                cl = resp.headers.get("Content-Length")
                if cl is not None and int(cl) != 1:
                    raise IOError("Range 探测未返回请求的单字节区间")
            else:
                cl = resp.headers.get("Content-Length")
                if cl:
                    total = int(cl)
        finally:
            resp.close()
        return total, accept_ranges, etag, cd, ctype, final_url

    def _probe(self):
        """探测当前下载 URL，校验完成前不覆盖旧文件基准。"""
        total, accept_ranges, etag, cd, ctype, final_url = self._probe_url(self.url)
        filename = infer_filename(self.url, cd)
        return total, accept_ranges, filename, ctype, etag, final_url

    def _notify_probe_failed(self, exc):
        """探测阶段出现连接类失败时通知界面（只通知，不改变任务状态）。

        过期类错误（401/403/404/410）不通知：换镜像解决不了链接失效或权限问题，
        交给既有的续链流程。回调自身的异常一律吞掉，绝不影响下载流程。
        """
        hook = self._on_probe_failed
        if hook is None or self._cancel_evt.is_set():
            return
        try:
            if not mirror_source.is_connection_failure(exc):
                return
            hook(self, exc)
        except Exception as err:
            self._log("探测失败通知异常：%s" % err)

    # -------------------- 主流程 --------------------

    def _run(self):
        """任务主线程：探测 -> 恢复/规划 -> 分段下载 -> 合并 -> 完成。"""
        self._log("开始探测: %s" % self.url)
        with self._state_lock:
            if self.state in ("idle", "probing"):
                self._set_state("probing")
        self._refresh_rounds = 0
        self._refresh_strikes = 0
        self._refresh_last_bytes = None
        self._segments = []
        self._segment_downloaded = {}
        try:
            meta = None
            browser_probe = None
            if self.filename:
                self.final_path = os.path.join(self.output_dir, self.filename)
                meta = self._load_meta()
                self._restore_resume_identity(meta)
                # 断点可能已写入镜像地址，而队列尚未保存换源结果。
                if (self._pending_mirror_url and meta and self._has_parts()
                        and valid_download_url(meta.get("url"))
                        and self._pending_mirror_url in (meta["url"], meta.get("source_url"))):
                    with self._lock:
                        self._adopt_mirror(meta["url"], meta.get("source_url"))
            if self._pending_url:
                candidate, browser_headers = self._pending_url, self._pending_browser_headers
                try:
                    if browser_headers is None:
                        ok, why = self._validate_new_url(candidate)
                        if not ok:
                            raise IOError(why)
                    else:
                        browser_probe = self._probe_browser_reconnect(candidate, browser_headers, meta)
                        if self._cancel_evt.is_set():
                            raise CancelledError()
                except CancelledError:
                    raise
                except Exception as exc:
                    with self._lock:
                        if self._pending_url != candidate or self._pending_browser_headers is not browser_headers:
                            return
                        if self._cancel_evt.is_set():
                            raise CancelledError() from exc
                        self._pending_url = self._pending_browser_headers = None
                    message = redact_log(str(exc), browser_headers)
                    raise IOError("换址校验失败：%s（已保留原地址和分片）" % message) from None
                with self._lock:
                    if self._pending_url != candidate or self._pending_browser_headers is not browser_headers:
                        return
                    if self._cancel_evt.is_set():
                        raise CancelledError()
                    self._pending_url = self._pending_browser_headers = None
                    self.url = candidate
                    self.source_url = hf_source_url(candidate) or self.source_url
                    if browser_headers is not None:
                        self.extra_headers = browser_headers
            # 探测；若链接已过期且配置了续链方式，自动换新地址后重探
            while True:
                if browser_probe is not None:
                    total, accept_ranges, etag, cd, ctype, final_url = browser_probe
                    filename = infer_filename(self.url, cd)
                    break
                if self._pending_mirror_url:
                    total, accept_ranges, filename, ctype, etag, final_url = self._probe_mirror()
                    break
                try:
                    total, accept_ranges, filename, ctype, etag, final_url = self._probe()
                    break
                except urllib.error.HTTPError as e:
                    if is_expiry_http_error(e):
                        self.error = describe_expiry(e)
                        self._log("探测失败：%s，尝试自动续链..." % self.error)
                        if self._handle_expiry():
                            continue
                        return
                    self._notify_probe_failed(e)
                    raise
                except Exception as e:
                    # 连接类失败（DNS/超时/TLS/连接重置）：通知界面可发起镜像测速
                    self._notify_probe_failed(e)
                    raise
            if self._cancel_evt.is_set():
                raise CancelledError()
            if hf_source_url(self.source_url) and "html" in ctype.lower():
                self._set_expired("HF 返回了网页而不是文件，请检查来源地址和登录权限；已有分片已保留")
                return
            pure_url = self.url.split("?", 1)[0].split("#", 1)[0].lower()
            if (self.reject_webpage and mirror_source.is_html_response(ctype) and
                    not pure_url.endswith((".html", ".htm", ".xhtml", ".shtml"))):
                raise IOError("链接返回了网页。若要保存网页，请关闭扩展的「安全检查」后重新提交。")
            if not self.filename:
                self.filename = filename
            self.final_path = os.path.join(self.output_dir, self.filename)
            # 全新任务且最终文件已存在时自动重命名，避免覆盖
            meta = self._load_meta()
            if self._has_parts():
                self._restore_resume_identity(meta)
                if not self.total:
                    raise IOError("缺少断点文件身份信息，已保留分片；请确认来源后重新下载")
                ok, why = self._check_identity(total, accept_ranges, etag, ctype)
                if not ok:
                    raise IOError("续传校验失败：%s（已保留分片）" % why)
            else:
                self.filename = unique_filename(self.output_dir, self.filename)
            self.final_path = os.path.join(self.output_dir, self.filename)
            self.total = total
            self._etag = etag
            self._content_type = ctype
            if browser_probe is not None:
                # The newly supplied credentials belong to the new entry, not the old one.
                self.source_url = hf_source_url(self.url)
            if valid_download_url(final_url) and self.url != final_url:
                # 保留用户最初给出的入口，不能只留下会过期的跳转结果。
                self.source_url = self.source_url or self.url
                self.url = final_url

            if accept_ranges and total and total > 0:
                self._use_range = True
            else:
                # 服务器不支持 Range / 大小未知 -> 降级单线程整包
                self._log("服务器不支持 Range 或大小未知，降级为单线程整包下载")
                self._use_range = False
                self.threads = 1

            self._plan()
            self._enter_running()

            while True:
                result = self._run_segments()
                if result == "ok":
                    break
                if result == "degrade":
                    if browser_probe is not None and self._resume_bytes:
                        raise IOError("新地址停止支持分段下载，已保留断点")
                    # 分片请求遇到服务器忽略 Range（返回 200）-> 清理后整包重下
                    self._log("检测到服务器忽略 Range，自动降级为单线程整包下载")
                    self._cleanup()
                    self._use_range = False
                    self.threads = 1
                    self._resume_bytes = 0
                    self._downloaded = 0
                    self._segment_downloaded = {}
                    self._segments = []
                    self._plan()
                    self._degraded = True
                    continue
                if result == "expired":
                    # 下载源疑似过期：尝试自动续链，成功则用新地址继续
                    self._log("检测到下载源可能已过期（%s），尝试自动续链..."
                              % (self.error or "原因未知"))
                    if self._handle_expiry():
                        continue
                    return
                # result == "error"：分片失败，保留现场供续传
                return

            self._finalize()
            self._set_state("done")
            self._log("下载完成: %s" % self.final_path)
        except CancelledError:
            self._log("已取消下载")
            # 分片线程都已退出，这里清理不会有竞争；keep_parts 时保留以便续传。
            if not self._keep_parts and self.final_path:
                with self._lock:
                    self._cleanup()
        except urllib.error.HTTPError as e:
            if is_expiry_http_error(e):
                self._set_expired("下载源已过期或失效（%s）。请更新下载地址后"
                                  "从断点继续（已下载分片均保留）。" % describe_expiry(e))
            else:
                self._set_error(e)
                self._log("下载失败: %s" % self.error)
        except Exception as e:
            self._set_error(e)
            self._log("下载失败: %s" % e)

    def _plan(self):
        """保留恢复的区间，否则为新旧任务生成初始区间；预分配数据文件。"""
        if not self._use_range or not self.total:
            self._segments = [(0, None, None)]
        elif not self._segments:
            self._segments = self._default_layout()
        self._restore_progress({str(k): v for k, v in self._segment_downloaded.items()})
        self._preallocate()
        migrated = self._migrate_legacy_parts() if self._use_range else []
        if not self._save_meta():
            raise IOError("无法保存分片布局，已保留现有分片")
        for path in migrated:
            try:
                os.remove(path)
            except OSError:
                pass

    def _preallocate(self):
        """预检数据文件还需扩展的大小，保留已有分片空间。"""
        if not self.total:
            return
        path = self._data_path()
        current = os.path.getsize(path) if os.path.exists(path) else 0
        if current >= self.total:
            return
        need = self.total - current
        try:
            free = shutil.disk_usage(self.output_dir).free
        except OSError:
            free = None
        if free is not None and need > free:
            raise IOError("磁盘空间不足：还需要 %.1f MB，剩余 %.1f MB"
                          % (need / 1048576, free / 1048576))
        with open(path, "r+b" if current else "wb+") as f:
            f.truncate(self.total)

    def _migrate_legacy_parts(self):
        """补写旧分片的未提交部分，返回可在检查点提交后删除的原件。"""
        legacy = {int(path.rsplit(".", 1)[1]): path for path in self._legacy_parts()}
        if not legacy:
            return []
        self._log("检测到旧版分片，正在迁移到单文件布局…")
        migrated = []
        with open(self._data_path(), "r+b") as out:
            for idx, start, end in self._segments:
                path = legacy.get(idx)
                if path is None:
                    continue
                size = os.path.getsize(path)
                if size > end - start + 1:
                    continue
                done = self._segment_downloaded[idx]
                if done < size:
                    with open(path, "rb") as fin:
                        fin.seek(done)
                        out.seek(start + done)
                        while done < size:
                            chunk = fin.read(min(CHUNK_SIZE, size - done))
                            if not chunk or out.write(chunk) != len(chunk):
                                raise IOError("旧分片迁移未完成，已保留原件")
                            done += len(chunk)
                    self._segment_downloaded[idx] = done
                migrated.append(path)
        return migrated

    def _run_segments(self):
        """按当前上限调度分片。返回 'ok' / 'degrade' / 'error' / 'expired'。"""
        # 旧版分片已在 _plan 阶段迁移；这里只按进度表续传
        self._resume_bytes = 0
        for idx, _s, _e in self._segments:
            self._resume_bytes += self._segment_downloaded.get(idx, 0)
        with self._lock:
            self._downloaded = 0
            self._active_ends.clear()
        if not self._save_meta():
            raise IOError("无法保存分片布局，已保留现有分片")
        self._last_time = time.time()
        self._last_bytes = 0

        pending = deque(self._segments)
        results = []
        active = set()
        finished = threading.Event()
        while True:
            with self._lock:
                if not results and not self._cancel_evt.is_set() and self._pause_evt.is_set():
                    limit = self.thread_limit if self._use_range else 1
                    for slot in range(limit):
                        if len(active) >= limit:
                            break
                        if slot in active:
                            continue
                        segment = pending.popleft() if pending else self._split_active_segment()
                        if segment is None:
                            break
                        idx, _start, end = segment
                        self._active_ends[idx] = end
                        worker = threading.Thread(target=self._segment_worker,
                                                  args=(slot, segment, pending, results, active, finished),
                                                  daemon=True, name="seg-%d" % slot)
                        try:
                            worker.start()
                        except RuntimeError as exc:
                            self._active_ends.pop(idx)
                            results.append(exc)
                            break
                        active.add(slot)
                if not active and (not pending or results or self._cancel_evt.is_set()):
                    break
            finished.wait(0.1)
            finished.clear()
        self._persist_progress(force=True)   # 所有写入已结束，保存最终进度

        if self._cancel_evt.is_set():
            raise CancelledError()
        # 汇总结果：过期类错误优先处理（可走自动续链），其次是普通错误
        err = None
        expired = None
        for r in results:
            if r == "degrade":
                return "degrade"
            if is_expiry_error(r):
                if expired is None:
                    expired = r
            elif err is None:
                err = r
        if expired is not None:
            self.error = describe_expiry(expired)
            return "expired"
        if err is not None:
            self._set_error(err)
            self._log("分片下载失败: %s（已保留分片，可稍后重试续传）" % err)
            return "error"
        return "ok"

    # -------------------- 下载源过期 / 自动续链 --------------------

    def _set_error(self, error):
        self.failure_kind = failure_kind(error)
        self.error = str(error)
        if isinstance(error, AntiBotBlockedError) and error.http_status is not None:
            self.error = "HTTP %d · %s" % (error.http_status, self.error)
        self._set_state("error")

    def _set_expired(self, msg):
        """进入「已过期」状态：保留分片，等待换新地址或配置续链命令。"""
        self.error = msg
        self._set_state("expired")
        self._log(msg)

    def _handle_expiry(self):
        """下载源疑似过期：尝试自动续链。返回 True 表示已换新地址、可继续。"""
        if self._cancel_evt.is_set():
            raise CancelledError()
        reason = self.error or "原因未知"
        progress = self.downloaded_total()
        if self._refresh_last_bytes is not None and progress <= self._refresh_last_bytes:
            self._refresh_strikes += 1
        else:
            self._refresh_strikes = 0
        self._refresh_last_bytes = progress
        if self._refresh_strikes >= MAX_REFRESH_STRIKES:
            self._set_expired("下载源持续过期（连续 %d 次自动续链后仍无下载进展）。"
                              "请更新下载地址后从断点继续（已下载分片均保留）。"
                              % self._refresh_strikes)
            return False
        if self._refresh_rounds >= MAX_REFRESH_ROUNDS:
            self._set_expired("自动续链接连尝试 %d 次仍未完成下载。请更新下载地址后"
                              "从断点继续（已下载分片均保留）。" % self._refresh_rounds)
            return False
        self._refresh_rounds += 1
        if not self.source_url and self._refresh_hook is None:
            self._set_expired("下载源已过期或失效（%s）。请更新下载地址后从断点继续"
                              "（已下载分片均保留）。" % reason)
            return False
        self._log("尝试自动获取新的下载地址（第 %d 次）..." % self._refresh_rounds)
        new_url = run_refresh_hook(self._refresh_hook, self.url, self._log)
        if self._cancel_evt.is_set():
            raise CancelledError()
        if not new_url and self.source_url:
            try:
                headers = {"User-Agent": DEFAULT_UA, "Range": "bytes=0-0",
                           "Accept-Encoding": "identity", "Cache-Control": "no-cache"}
                self._merge_extra_headers(headers)
                req = urllib.request.Request(self.source_url, headers=headers)
                with http_open(req, proxy=self.proxy, context=self.context) as resp:
                    new_url = resp.geturl()
                if not valid_download_url(new_url):
                    raise ValueError("原始下载入口返回了无效地址")
            except Exception as exc:
                if isinstance(exc, urllib.error.HTTPError):
                    exc.close()
                if self._cancel_evt.is_set():
                    raise CancelledError() from exc
                self._set_expired("重新访问原始下载入口失败：%s；已保留分片，可手动换址或检查登录权限" % exc)
                return False
        if self._cancel_evt.is_set():
            raise CancelledError()
        if not new_url:
            self._set_expired("自动续链未获取到有效的新地址（%s）。请更新下载地址后"
                              "从断点继续（已下载分片均保留）。" % reason)
            return False
        ok, why = self._validate_new_url(new_url)
        if self._cancel_evt.is_set():
            raise CancelledError()
        if not ok:
            self._set_expired("自动续链得到的新地址不可用：%s。请更新下载地址后"
                              "从断点继续（已下载分片均保留）。" % why)
            return False
        self._log("已自动切换到新地址，从断点继续: %s" % new_url)
        self.url = new_url
        self._save_meta()
        return True

    def _validate_new_url(self, new_url):
        """校验续链得到的新地址与当前任务是否指向同一文件。返回 (ok, 原因)。"""
        try:
            total2, accept2, etag2, _cd, ctype, _final_url = self._probe_url(new_url)
        except Exception as e:
            return False, "请求失败（%s）" % e
        return self._check_identity(total2, accept2, etag2, ctype)

    def _probe_browser_reconnect(self, url, browser_headers, meta):
        probe = self._probe_url(url, extra_headers=browser_headers)
        total, ranges, etag, _cd, ctype, final_url = probe
        ok, reason = self._check_identity(total, ranges, etag, ctype)
        if not ok:
            raise IOError(reason)
        if not self._has_parts():
            return probe
        if not meta or not self.total or not self._use_range or not ranges:
            raise IOError("缺少可续传的文件信息，无法安全回接")
        if final_url == self.url and etag and etag == self._etag and not etag.startswith("W/"):
            return probe
        if meta.get("format") != META_VERSION or not os.path.isfile(self._data_path()) or self._legacy_parts():
            raise IOError("无法核对旧格式的分片，请先确认文件来源")
        # A tag is scoped to its resource URL. For a new URL, check every byte we will keep.
        self._log("正在核对浏览器新地址与已保存的分片...")
        with open(self._data_path(), "rb") as data:
            for idx, start, _end in self._segments:
                size = self._segment_downloaded[idx]
                if not size:
                    continue
                end = start + size - 1
                headers = {"User-Agent": DEFAULT_UA, "Range": "bytes=%d-%d" % (start, end)}
                self._merge_extra_headers(headers, browser_headers)
                headers["Accept-Encoding"] = "identity"
                if etag and not etag.startswith("W/"):
                    headers["If-Match"] = etag
                request = urllib.request.Request(url, headers=headers)
                with http_open(request, proxy=self.proxy, context=self.context) as response:
                    expected = "bytes %d-%d/%d" % (start, end, total)
                    if (response.status != 206 or response.headers.get("Content-Range", "").lower() != expected
                            or response.headers.get("Content-Encoding", "identity").lower() != "identity"
                            or (etag and not etag.startswith("W/") and response.headers.get("ETag") != etag)):
                        raise IOError("新地址无法返回可核对的分片")
                    data.seek(start)
                    while size:
                        self._pause_evt.wait()
                        if self._cancel_evt.is_set():
                            raise CancelledError()
                        chunk = response.read(min(size, CHUNK_SIZE))
                        if not chunk or chunk != data.read(len(chunk)):
                            raise IOError("新地址的文件内容与已保存的分片不一致")
                        size -= len(chunk)
        return probe

    def _check_identity(self, total2, accept2, etag2, ctype):
        if ("text/html" in ctype.lower() or "application/xhtml" in ctype.lower()) and \
                "html" not in (self._content_type or "").lower():
            return False, "服务器返回了网页而不是文件，请检查登录或下载地址"
        if self.total and total2:
            if total2 != self.total:
                return False, ("文件大小不一致（原 %d 字节 / 新 %d 字节），"
                               "可能不是同一个文件" % (self.total, total2))
        elif self.total and not total2:
            return False, "无法读取新地址的文件大小"
        if (self._etag and etag2 and self._etag != etag2
                and not self._etag.startswith("W/") and not etag2.startswith("W/")):
            return False, "文件内容指纹（ETag）与旧地址不一致，可能不是同一个文件"
        if self._use_range and self.total and not accept2:
            return False, "新地址不支持分段下载（无法从断点继续）"
        return True, ""

    def _split_active_segment(self):
        """持有进度锁时，将最大未完成区间的尾部交给空闲线程。"""
        if not self._use_range or not self._active_ends:
            return None
        victim = None
        largest = 0
        for position, (idx, start, end) in enumerate(self._segments):
            if idx not in self._active_ends:
                continue
            remaining = end - start + 1 - self._segment_downloaded[idx]
            if remaining > largest:
                victim = position, idx, start, end
                largest = remaining
        if largest < 2 * MIN_SPLIT_SIZE:
            return None
        position, idx, start, end = victim
        split = end + 1 - largest // 2
        new_idx = max(part[0] for part in self._segments) + 1
        # 单文件布局下区间序号只是逻辑标识，不会与磁盘上的旧文件冲突。
        child = (new_idx, split, end)
        layout = self._segments[:]
        layout[position:position + 1] = [(idx, start, split - 1), child]
        # 新区间开始写入前，先持久化边界。重启才能按同一字节区间读分片。
        if not self._save_meta(layout):
            return None
        self._segments = layout
        self._active_ends[idx] = split - 1
        self._segment_downloaded[child[0]] = 0
        return child

    def _segment_worker(self, slot, segment, pending, results, active, finished):
        idx, start, end = segment
        problem = None
        retired = False
        try:
            self._download_segment(idx, start, end, slot)
        except _WorkerRetired:
            retired = True
        except CancelledError:
            pass
        except RangeNotSupportedError:
            problem = "degrade"
        except Exception as exc:
            problem = exc
        finally:
            with self._lock:
                end = self._active_ends.pop(idx)
                if retired:
                    pending.appendleft((idx, start, end))
                if problem is not None:
                    results.append(problem)
                active.remove(slot)
                finished.set()

    def _download_segment(self, idx, start, end, slot):
        """下载区间 [start, end]（end 为 None 时到文件末尾），按偏移写入数据文件。"""
        expected = None if end is None else (end - start + 1)
        done = self._segment_downloaded.get(idx, 0)
        with self._lock:
            self._segment_downloaded[idx] = done
        attempt = 0
        while True:
            if self._cancel_evt.is_set():
                raise CancelledError()
            self._pause_evt.wait()
            if slot >= self.thread_limit:
                raise _WorkerRetired()
            with self._lock:
                if self._cancel_evt.is_set():
                    raise CancelledError()
                end = self._active_ends.get(idx, end)
            if end is not None:
                expected = end - start + 1
                if done >= expected:
                    return
            try:
                done = self._download_one_attempt(idx, start, end, done, expected, slot)
                return
            except CancelledError:
                raise
            except (RangeNotSupportedError, UrlExpiredError, _WorkerRetired):
                raise
            except Exception as e:
                # 尝试失败时以进度表为准：_download_one_attempt 每写一块都会更新它，
                # 异常中断也能拿到真实写入数，下一次 Range 请求从正确的位置续传。
                with self._lock:
                    done = self._segment_downloaded.get(idx, done)
                if not self._use_range and done > 0:
                    # 整包模式无法从中间续传：从头重来
                    self._log("单线程整包模式：从头重新下载（已有 %d 字节）" % done)
                    with self._lock:
                        self._resume_bytes = max(0, self._resume_bytes - done)
                    done = 0
                with self._lock:
                    self._segment_downloaded[idx] = done
                attempt += 1
                expires_like = is_expiry_http_error(e)
                if attempt >= (EXPIRY_MAX_ATTEMPTS if expires_like else MAX_RETRY):
                    if expires_like:
                        # 链接很可能已过期：交给主流程走自动续链 / 提示换址
                        raise UrlExpiredError(describe_expiry(e)) from e
                    raise
                if expires_like:
                    wait = attempt          # 过期类错误：1s、2s 快速重试后即上报
                else:
                    wait = min(2 ** attempt, 8)
                self._log("区间 %d 第 %d 次重试（%s），%.1fs 后继续" % (idx, attempt, e, wait))
                time.sleep(wait)

    def _persist_progress(self, force=False):
        """按时间节流把进度表写进元数据（每 2 秒最多一次）。

        进度表是续传的唯一依据；不落盘的话重启后会从区间起点重下。
        """
        with self._lock:
            now = time.monotonic()
            if not force and now - self._meta_dirty < 2.0:
                return
            self._meta_dirty = now
            self._save_meta()

    def _open_data_file(self, truncate_to=None):
        """打开数据文件供当前线程写入；每个分片线程各持一个句柄，避免 seek 竞争。"""
        path = self._data_path()
        if not os.path.exists(path):
            with open(path, "wb"):
                pass
        f = open(path, "r+b", buffering=0)
        if truncate_to is not None:
            f.seek(0)
            f.truncate(truncate_to)
        return f

    def _download_one_attempt(self, idx, start, end, done, expected, slot=0):
        """执行一次区间下载尝试；返回实际写入的字节数（异常时也反映已写入进度）。"""
        headers = {"User-Agent": DEFAULT_UA, "Accept": "*/*"}
        if self._use_range and start is not None:
            if end is not None:
                headers["Range"] = "bytes=%d-%d" % (start + done, end)
            else:
                headers["Range"] = "bytes=%d-" % (start + done)
        self._merge_extra_headers(headers)

        req = urllib.request.Request(self.url, headers=headers)
        try:
            resp = http_open(req, proxy=self.proxy, context=self.context)
        except urllib.error.HTTPError as e:
            e.close()
            if e.code == 416:
                # 区间不可满足：说明该区间实际上已下完或文件已变化
                if expected is not None and done >= expected:
                    return done
            raise
        status = getattr(resp, "status", 200)
        try:
            ctype = resp.headers.get("Content-Type", "")
            if (self.reject_webpage and mirror_source.is_html_response(ctype)
                    and not mirror_source.is_html_response(self._content_type or "")):
                raise UrlExpiredError("服务器返回了网页而不是文件内容（链接可能已过期）")
            etag = resp.headers.get("ETag")
            if (self._etag and etag and self._etag != etag
                    and not self._etag.startswith("W/") and not etag.startswith("W/")):
                raise IOError("文件内容指纹（ETag）已变化，已停止写入")
            # 收到 Range 后必须返回精确的 206 区间。
            if self._use_range and start is not None and expected is not None:
                requested_start = start + done
                content_range = resp.headers.get("Content-Range", "")
                match = re.match(r"bytes\s+(\d+)-(\d+)/(\d+|\*)", content_range,
                                 re.IGNORECASE)
                if status != 206 or not match or int(match.group(1)) != requested_start:
                    self._log("区间 %d 的 Range 响应无效（状态 %s，%s）"
                              % (idx, status, content_range or "无 Content-Range"))
                    ctype = (resp.headers.get("Content-Type") or "").lower()
                    if ("text/html" in ctype
                            and "text/html" not in (self._content_type or "").lower()):
                        # 服务器把错误网页当内容返回（链接过期/需重新登录的典型表现）
                        raise UrlExpiredError(
                            "服务器返回了网页而不是文件内容（链接可能已过期）")
                    # 主流程会清理不可信数据，并退回单线程完整下载。
                    raise RangeNotSupportedError()
                if int(match.group(2)) > end:
                    raise PartialDownloadError(
                        "区间 %d 响应范围超出请求: %s" % (idx, content_range))
                if match.group(3) != "*" and int(match.group(3)) != self.total:
                    raise PartialDownloadError("文件总大小已变化，已停止写入")
            if self._cancel_evt.is_set():
                raise CancelledError()
            # 整包模式无法从中间续传：任何残留都从头重来；续传则从 done 处开始写。
            f = self._open_data_file(None if self._use_range else done)
            try:
                f.seek((start or 0) + done)   # 未知大小时 start 为 None，整包从 0 起
                while True:
                    if self._cancel_evt.is_set():
                        raise CancelledError()
                    self._pause_evt.wait()
                    if slot >= self.thread_limit:
                        raise _WorkerRetired()
                    chunk = resp.read(CHUNK_SIZE)
                    if not chunk:
                        break
                    with self._lock:
                        if self._cancel_evt.is_set():
                            raise CancelledError()
                        if expected is not None and done + len(chunk) > expected:
                            raise PartialDownloadError(
                                "区间 %d 返回的数据超出请求范围" % idx)
                        # 正在读取的旧响应可能跨过刚拆出的边界，只写本区间仍拥有的字节。
                        current_end = self._active_ends.get(idx, end)
                        shortened = current_end != end
                        if shortened:
                            chunk = chunk[:current_end - start + 1 - done]
                        if f.write(chunk) != len(chunk):
                            raise IOError("写入下载数据未完成")
                        done += len(chunk)
                        self._downloaded += len(chunk)
                        self._segment_downloaded[idx] = done
                    if chunk:
                        self._throttle(len(chunk))
                        self._persist_progress()
                    if shortened and done == current_end - start + 1:
                        break
            finally:
                f.close()
        finally:
            resp.close()
        # 校验区间完整性（短读保护）
        with self._lock:
            current_end = self._active_ends.get(idx, end)
            final_expected = (current_end - (start or 0) + 1) if current_end is not None else None
        if final_expected is not None and done < final_expected:
            raise PartialDownloadError(
                "区间 %d 短读: got %d / expect %d" % (idx, done, final_expected))
        return done

    # -------------------- 限速 --------------------

    def _throttle(self, nbytes):
        """全局严格限速：每秒配额 max_rate 字节，超额线程等待窗口结束再续。"""
        if self.max_rate <= 0:
            return
        while True:
            with self._lock:
                now = time.time()
                if now - self._rate_start >= 1.0:
                    self._rate_start = now
                    self._rate_bytes = 0
                self._rate_bytes += nbytes
                if self._rate_bytes <= self.max_rate:
                    return
                # 配额用尽：回退本次计数，睡到窗口结束
                self._rate_bytes -= nbytes
                wait = (self._rate_start + 1.0) - now
            if self._cancel_evt.is_set():
                raise CancelledError()          # 限速等待期间被取消：立刻退出，不拖到窗口结束
            if self._pause_evt.is_set():
                self._pause_evt.wait(0.05)      # 暂停时让出 CPU，由外层循环决定何时继续
                continue
            if wait > 0:
                self._pause_evt.wait(wait)      # 用事件等待替代 sleep：暂停/取消能立即唤醒

    # -------------------- 合并 --------------------

    def _finalize(self):
        """所有区间写完后：校验大小，把数据文件重命名为目标文件，清理元数据。"""
        self._set_state("merging")       # 沿用状态名，界面显示「完成中」
        with self._lock:
            incomplete = [(idx, self._segment_downloaded.get(idx, 0), end - start + 1 if end is not None else None)
                          for idx, start, end in self._segments
                          if end is not None and self._segment_downloaded.get(idx, 0) < end - start + 1]
        if incomplete:
            raise IOError("有 %d 个区间未完成，无法合并" % len(incomplete))
        data = self._data_path()
        if self.total:
            actual = os.path.getsize(data) if os.path.exists(data) else 0
            if actual != self.total:
                raise IOError("数据文件大小不一致：got %d / expect %d" % (actual, self.total))
        with open(data, "r+b", buffering=0) as file:
            os.fsync(file.fileno())
        os.replace(data, self.final_path)
        self._cleanup()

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
