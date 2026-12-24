"""Exceptions and expiry classification shared by download workers."""
import urllib.error

# 视为「下载源可能已过期/失效」的 HTTP 状态码（401/403/404/410）
EXPIRY_HTTP_CODES = (401, 403, 404, 410)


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


class CancelledError(Exception):
    """用户取消下载。"""


class _WorkerRetired(Exception):
    """线程上限降低，剩余区间交回调度。"""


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

