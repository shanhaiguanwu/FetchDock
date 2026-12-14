"""Failure categories shared by the download workers and the desktop."""

import errno
from http.client import IncompleteRead
import re
import socket
import ssl
from urllib.error import HTTPError, URLError


def _http_failure(status):
    if status in (401, 403, 404, 410):
        return "source"
    if status == 407:
        return "proxy"
    if status == 429:
        return "throttled"
    if status == 408:
        return "network"
    if 500 <= status < 600:
        return "server"
    return "unknown"


def failure_kind(error):
    """Use structured errors when available, with a fallback for tool output."""
    status = error.code if isinstance(error, HTTPError) else getattr(error, "http_status", None)
    if status is not None:
        return _http_failure(status)
    if isinstance(error, URLError):
        kind = failure_kind(error.reason)
        return kind if kind in ("tls", "proxy") else "network"
    if isinstance(error, ssl.SSLError):
        return "tls"
    if isinstance(error, (ConnectionError, TimeoutError, socket.gaierror, IncompleteRead)):
        return "network"
    if isinstance(error, OSError):
        if error.errno in (errno.ENOSPC, getattr(errno, "EDQUOT", -1)) or getattr(error, "winerror", None) in (39, 112):
            return "disk"
        if isinstance(error, PermissionError) or getattr(error, "winerror", None) in (5, 32, 33):
            return "permission"
    text = str(error or "").casefold()
    for kind, phrases in (
        ("disk", ("磁盘空间不足", "no space left on device", "not enough space on the disk", "disk quota exceeded")),
        ("checkpoint", ("续传校验失败", "换址校验失败", "缺少断点文件身份信息",
                        "新地址停止支持分段下载", "文件总大小已变化")),
        ("tools", ("未找到 yt-dlp", "ffmpeg not found", "ffprobe and ffmpeg not found")),
        ("proxy", ("proxyerror", "proxy error", "tunnel connection failed", "代理连接失败")),
        ("tls", ("certificate verify failed", "sslerror", "ssl: ", "tls 握手")),
        ("source", ("地址已过期", "链接已过期", "下载源已过期")),
        ("permission", ("permission denied", "access is denied", "拒绝访问", "权限不足")),
        ("network", ("timed out", "connection reset", "connection refused", "remote end closed",
                     "name or service not known", "getaddrinfo failed", "连接超时", "连接被重置", "短读")),
    ):
        if any(phrase in text for phrase in phrases):
            return kind
    status = re.search(r"\bhttp(?:\s+error)?\s+(\d{3})\b", text)
    return _http_failure(int(status[1])) if status else "unknown"


# Each entry supplies the reason, a short recovery hint, and the primary action.
DIAGNOSES = {
    "source": ("下载地址不可用", "链接可能已失效，或站点要求登录。", "link"),
    "checkpoint": ("断点校验未通过", "确认新链接指向同一个文件，再尝试回接。", "link"),
    "disk": ("磁盘空间不足", "释放保存盘的空间后，再继续此任务。", "folder"),
    "permission": ("文件无法写入或正被占用", "检查保存目录权限，或关闭占用文件的程序。", "folder"),
    "network": ("网络连接未完成", "检查网络是否恢复，然后重试此任务。", "retry"),
    "server": ("下载服务器暂时出错", "稍等片刻后重试此任务。", "retry"),
    "throttled": ("下载请求过于频繁", "等待站点解除限流后再重试。", "retry"),
    "proxy": ("代理连接失败", "检查代理地址、连接状态或登录凭据。", "proxy"),
    "tls": ("安全连接失败", "检查系统时间、证书和代理，再重试。", "retry"),
    "tools": ("缺少下载工具", "确认安装目录包含 yt-dlp 和 FFmpeg，再重试。", "retry"),
    "unknown": ("任务未完成", "可重试此任务，或复制诊断查看原始报错。", "retry"),
}
