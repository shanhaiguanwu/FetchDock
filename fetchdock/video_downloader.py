# -*- coding: utf-8 -*-
"""
视频站下载模块（复用 TDM Fast 自带 yt-dlp + ffmpeg）
====================================================
- 支持 YouTube / B站 / 抖音 / 快手 / 微博 / 小红书 / X(Twitter) / Instagram /
  Facebook / Twitch / TikTok / 腾讯视频 / 爱奇艺 / 优酷 / AcFun 等视频站点
- 底层调用 yt-dlp；分片并发数映射为 -N，支持限速（--limit-rate）
- 提供与 DownloadTask 一致的 get_stats() 接口，供 CLI / GUI 进度展示
"""
import os
import re
import shutil
import subprocess
import threading
import time
from urllib.parse import urlsplit
from .diagnostics import failure_kind
from .paths import APP_ROOT
from .transfer import redact_log

TDM_BIN = str(APP_ROOT / "bin")

# 常见视频站点域名（用于 URL 自动识别；未命中也可用 yt-dlp 兜底探测）
VIDEO_HOSTS = (
    "youtube.com", "youtu.be", "bilibili.com", "b23.tv", "douyin.com",
    "iesdouyin.com", "kuaishou.com", "weibo.com", "xiaohongshu.com",
    "xhslink.com", "x.com", "twitter.com", "instagram.com", "facebook.com",
    "fb.watch", "twitch.tv", "tiktok.com", "vimeo.com", "dailymotion.com",
    "iqiyi.com", "youku.com", "qq.com", "sohu.com", "acfun.cn", "miaopai.com",
)

# 进度行示例: [download]  67.2% of   33.01MiB at    1.01MiB/s ETA 00:10
_PROG_RE = re.compile(
    r"\[download\]\s+([\d.]+)%\s+of\s+~?([\d.]+)([KMG]iB)\s+at\s+([\d.]+)([KMG]iB)/s"
)


def find_ytdlp():
    """定位 yt-dlp 可执行文件：优先 TDM Fast 自带，其次系统 PATH。"""
    for p in (os.path.join(TDM_BIN, "yt-dlp.exe"),):
        if os.path.isfile(p):
            return p
    w = shutil.which("yt-dlp")
    return w or ""


def find_ffmpeg_dir():
    """定位 ffmpeg 所在目录：优先 TDM Fast bin，其次系统 PATH。"""
    if os.path.isfile(os.path.join(TDM_BIN, "ffmpeg.exe")):
        return TDM_BIN
    w = shutil.which("ffmpeg")
    return os.path.dirname(w) if w else ""


def is_video_url(url):
    """URL 是否命中已知视频站点域名。"""
    try:
        hostname = (urlsplit(url).hostname or "").lower()
    except ValueError:
        return False
    return any(hostname == host or hostname.endswith("." + host) for host in VIDEO_HOSTS)


class VideoDownloader:
    """yt-dlp 视频站下载任务。"""

    def __init__(self, url, output_dir, max_workers=4, max_rate=0, on_log=None, proxy=None,
                 extra_headers=None):
        self.url = url
        self.output_dir = output_dir
        self.filename = ""
        self.max_workers = max(1, int(max_workers or 1))
        self.max_rate = float(max_rate or 0)  # KB/s，0=不限
        self._on_log = on_log
        self.proxy = (proxy or "").strip() or None
        self.extra_headers = dict(extra_headers or {})

        self.state = "idle"        # idle/probing/running/done/error/cancelled
        self.error = None
        self.failure_kind = None
        self.final_path = None
        self.total = None          # 字节数（解析自 yt-dlp 进度）
        self._downloaded = 0       # 字节数
        self._speed = 0.0
        self._eta = None
        self._last_time = time.time()
        self._last_bytes = 0
        self._lock = threading.Lock()
        self._proc = None
        self._cancel_evt = threading.Event()
        self._paused = False
        self._worker = None

    # ---------------- 对外接口 ----------------
    def set_thread_limit(self, limit):
        self.max_workers = max(1, int(limit))

    def start(self):
        if self.state not in ("idle", "error"):
            return
        os.makedirs(self.output_dir, exist_ok=True)
        previous = self._worker
        self._set_state("probing")

        def run():
            if previous is not None:
                previous.join()
            with self._lock:
                if threading.current_thread() is not self._worker or self.state != "probing":
                    return
                self._paused = False
                self._cancel_evt.clear()
            self._run()

        self._worker = threading.Thread(target=run, daemon=True,
                                        name="video-%s" % id(self))
        self._worker.start()

    def cancel(self, keep_parts=True):
        self._stop("cancelled")

    def pause(self):
        """停止当前 yt-dlp 进程但保留其临时文件，之后可继续。"""
        if self.state not in ("running", "probing"):
            return
        self._stop("paused")

    def _stop(self, state):
        with self._lock:
            self._paused = state == "paused"
            self._cancel_evt.set()
            self.state = state
            process = self._proc
        if process and process.poll() is None:
            try:
                process.terminate()
            except OSError:
                pass
        self._log("状态: %s" % state)

    def resume(self):
        """重新调用 yt-dlp；它会自动复用已存在的临时下载文件。"""
        if self.state in ("paused", "error", "cancelled"):
            self.error = None
            self.state = "idle"
            self.start()

    def get_stats(self):
        now = time.time()
        with self._lock:
            d = self._downloaded
            t = self.total
            s = self._speed
            e = self._eta
            st = self.state
        if now - self._last_time >= 0.5:
            speed = (d - self._last_bytes) / (now - self._last_time)
            self._last_bytes = d
            self._last_time = now
            with self._lock:
                self._speed = speed
            s = speed
        progress = 0.0
        if t:
            progress = min(1.0, d / t)
        return {
            "state": st,
            "filename": self.filename,
            "url": self.url,
            "downloaded": d,
            "total": t,
            "progress": progress,
            "speed": max(0.0, s),
            "eta": e,
            "error": self.error,
            "final_path": self.final_path,
        }

    # ---------------- 内部实现 ----------------
    def _log(self, msg):
        if self._on_log:
            try:
                self._on_log("[%s] %s" % (time.strftime("%H:%M:%S"), redact_log(msg, self.extra_headers)))
            except Exception:
                pass

    def _set_state(self, st):
        self.state = st
        self._log("状态: %s" % st)

    def _finish(self, error=None):
        with self._lock:
            if self._cancel_evt.is_set():
                return
            self.failure_kind = failure_kind(error) if error else None
            message = str(error) or type(error).__name__
            self.error = redact_log(message, self.extra_headers) if error else None
            self.state = state = "error" if error else "done"
        self._log("状态: %s" % state)
        if not error:
            self._log("下载完成: %s" % (self.final_path or self.url))

    def _run(self):
        ytdlp = find_ytdlp()
        if not ytdlp:
            self._finish("未找到 yt-dlp（可安装 TDM Fast 或加入 PATH）")
            return
        fdir = find_ffmpeg_dir()
        args = [ytdlp, "--encoding", "utf-8", "--no-playlist", "--no-warnings",
                "--print", "after_move:FETCHDOCK_FILEPATH=%(filepath)s", "--no-quiet",
                "--newline", "-N", str(self.max_workers),
                "-f", "bv*+ba/b", "--merge-output-format", "mp4",
                "-o", os.path.join(self.output_dir, "%(title)s.%(ext)s")]
        if fdir:
            args += ["--ffmpeg-location", fdir]
        if self.max_rate > 0:
            args += ["--limit-rate", "%dK" % int(self.max_rate)]
        if self.proxy:
            # proxy="direct" = 强制直连：yt-dlp 用空 --proxy 表示不使用代理
            args += ["--proxy", "" if self.proxy == "direct" else self.proxy]
        for hk, hv in self.extra_headers.items():
            hk_s, hv_s = str(hk), str(hv)
            if hk_s.lower() == "referer":
                args += ["--referer", hv_s]
            else:
                args += ["--add-header", "%s:%s" % (hk_s, hv_s)]
        args.append(self.url)
        self._log("yt-dlp: %s" % " ".join(args))

        if self._cancel_evt.is_set():
            return
        try:
            process = subprocess.Popen(
                args, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                text=True, encoding="utf-8", errors="replace",
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        except Exception as e:
            self._finish(e)
            return

        with self._lock:
            self._proc = process
            stopped = self._cancel_evt.is_set()
            if not stopped:
                self.state = "running"
        if stopped:
            try:
                process.terminate()
            except OSError:
                pass
        else:
            self._log("状态: running")
        errors = []
        reader = threading.Thread(target=self._read_output, args=(process, errors), daemon=True)
        reader.start()
        code = process.wait()
        reader.join(timeout=2)
        if self._cancel_evt.is_set():
            if self._paused:
                self._log("下载已暂停，可继续")
            else:
                self._log("下载已取消")
            return
        if code != 0:
            self._finish(errors[-1] if errors else "yt-dlp 退出码 %d（可能需要登录或该站点不支持）" % code)
            return
        self._finish()

    def _read_output(self, process, errors):
        """读取 yt-dlp 输出：解析进度、Destination 与合并路径。"""
        for line in process.stdout:
            self._parse_line(line)
        for line in process.stderr:
            if line.startswith("ERROR:"):
                errors[:] = [line.strip()]
            self._parse_line(line)

    def _parse_line(self, line):
        line = line.strip()
        if line.startswith("FETCHDOCK_FILEPATH="):
            self.final_path = line.split("=", 1)[1]
            return
        m = _PROG_RE.search(line)
        if m:
            pct = float(m.group(1))
            size = float(m.group(2))
            unit = m.group(3)
            speed = float(m.group(4))
            sunit = m.group(5)
            total_bytes = _to_bytes(size, unit)
            speed_bytes = _to_bytes(speed, sunit)
            with self._lock:
                self.total = total_bytes
                self._downloaded = int(total_bytes * pct / 100.0)
                self._speed = speed_bytes
            return
        # 合并完成行
        mm = re.search(r'Merging formats into "([^"]+)"', line)
        if mm:
            self.final_path = mm.group(1)
            return
        md = re.search(r'Destination:\s+(.+)$', line)
        if md and not self.final_path:
            p = md.group(1).strip()
            if os.path.exists(p):
                self.final_path = p
            return
        if re.search(r'\[download\]\s+100', line):
            self._set_state("running")


def _to_bytes(n, unit):
    mult = {"KiB": 1024, "MiB": 1024 ** 2, "GiB": 1024 ** 3, "TiB": 1024 ** 4}
    return int(n * mult.get(unit, 1))
