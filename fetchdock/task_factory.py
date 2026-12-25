"""Shared download-kind detection and task construction for the CLI and desktop queue."""

from .dash_downloader import DashDownloader
from .downloader import DownloadTask
from .hls_downloader import HlsDownloader
from .video_downloader import VideoDownloader, is_video_url


def detect_kind(url):
    """根据 URL 后缀/域名自动判断下载类型。"""
    low = url.lower().split("#", 1)[0].split("?", 1)[0]
    if low.endswith(".m3u8"):
        return "hls"
    if low.endswith(".mpd"):
        return "dash"
    if is_video_url(url):
        return "video"
    return "http"


def build_task(url, out, threads, rate, kind, proxy="", refresh=None, on_log=None,
               filename=None, extra_headers=None, source_url=None,
               on_state=None, on_probe_failed=None):
    """按类型创建下载任务。命令行与桌面队列共用这一入口。"""
    if kind == "hls":
        return HlsDownloader(url, out, filename=filename, max_workers=threads,
                             proxy=proxy, refresh=refresh, extra_headers=extra_headers,
                             on_log=on_log, on_state=on_state)
    if kind == "dash":
        return DashDownloader(url, out, filename=filename, max_workers=threads,
                              proxy=proxy, refresh=refresh, extra_headers=extra_headers,
                              on_log=on_log, on_state=on_state)
    if kind == "video":
        return VideoDownloader(url, out, max_workers=threads, max_rate=rate,
                               proxy=proxy, extra_headers=extra_headers, on_log=on_log)
    return DownloadTask(url, out, threads=threads, max_rate=rate, filename=filename,
                        on_log=on_log, on_state=on_state, proxy=proxy, refresh=refresh,
                        extra_headers=extra_headers, source_url=source_url,
                        on_probe_failed=on_probe_failed)
