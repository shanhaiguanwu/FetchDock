"""可选的 TLS 指纹后端（curl_cffi）。

为什么需要：`urllib` 的 TLS 握手特征固定且易被识别，部分站点（Cloudflare 等）
据此直接返回 403/503 拦截页。`curl_cffi` 能模拟主流浏览器的指纹。

设计边界（见 docs/adr/0001-zero-dependency.md）：
  - **默认关闭**，Windows 发行包在用户启用时离线安装。未启用时，`http_open()` 完全走 urllib。
  - 导入只发生在 `available()` / `open_request()` 内部，模块顶层不 import，
    保证未安装时 `import tls_backend` 仍然成功。
  - 返回值适配成与 `http.client.HTTPResponse` 相同的鸭子类型接口
    （`read`/`status`/`headers`/`geturl`/`close`），下载代码无需分支。
  - 任何失败（未安装、不支持该方法、代理配置异常）都抛 `TlsBackendUnavailable`，
    由调用方决定是否退回 urllib。

仅使用标准库；`curl_cffi` 是可选依赖。
"""

import hashlib
import importlib
import os
import sys
import tempfile
import urllib.error
import zipfile
from pathlib import Path, PurePosixPath

from .paths import APP_ROOT

#: 支持的浏览器指纹；顺序即自动选择时的优先级
IMPERSONATE = ("chrome", "edge", "safari", "firefox")

#: 默认指纹：新版 Chrome，覆盖面最广
DEFAULT_IMPERSONATE = "chrome"

#: 被这些状态码 + 页面特征判定为「反爬拦截」而非普通错误
BLOCK_STATUS = (403, 429, 503)

#: 页面正文里的拦截特征（小写匹配）
BLOCK_MARKERS = (
    "cf-browser-verification",
    "cf_chl_opt",
    "checking your browser",
    "just a moment",
    "attention required! | cloudflare",
    "enable javascript and cookies to continue",
    "ddos protection by",
    "_incapsula_resource",
    "captcha",
)

_enabled = False
_impersonate = DEFAULT_IMPERSONATE


class TlsBackendUnavailable(RuntimeError):
    """curl_cffi 未安装、版本不兼容或调用失败。调用方应退回 urllib。"""


def _bundle_path(path):
    if os.name == "nt":
        # Keep the extended path through extraction and import so Windows can load the DLLs.
        path = os.path.abspath(path)
        if not path.startswith("\\\\?\\"):
            if path.startswith("\\\\"):
                path = "\\\\?\\UNC\\" + path[2:]
            else:
                path = "\\\\?\\" + path
    return Path(path).resolve()


def install_bundled(cache_dir):
    """Install the release payload in a private, content-versioned directory."""
    try:
        payload = _bundle_path(APP_ROOT / "tls-backend.zip")
        with payload.open("rb") as source:
            version = hashlib.file_digest(source, "sha256").hexdigest()
        cache_dir = _bundle_path(cache_dir)
        cache_dir.mkdir(parents=True, exist_ok=True)
        destination = cache_dir / version
        with zipfile.ZipFile(payload) as archive:
            files = []
            for entry in archive.infolist():
                if entry.is_dir():
                    continue
                relative = PurePosixPath(entry.filename)
                if (relative.is_absolute() or ".." in relative.parts or
                        any("\\" in part or ":" in part for part in relative.parts)):
                    raise TlsBackendUnavailable("TLS 组件包包含无效路径。")
                files.append(entry)
            if not files:
                raise TlsBackendUnavailable("TLS 组件包为空。")
            if not destination.is_dir():
                with tempfile.TemporaryDirectory(prefix=".tls-", dir=cache_dir) as work:
                    site = Path(work) / "site"
                    site.mkdir()
                    archive.extractall(site, files)
                    try:
                        site.rename(destination)
                    except FileExistsError:
                        if not destination.is_dir():
                            raise
            # Verify files before adding native modules to the import path.
            for entry in files:
                local = destination / entry.filename
                if local.resolve() != local.absolute():
                    raise TlsBackendUnavailable("TLS 组件缓存包含无效路径。")
                with local.open("rb") as saved, archive.open(entry) as original:
                    if (hashlib.file_digest(saved, "sha256").digest() !=
                            hashlib.file_digest(original, "sha256").digest()):
                        raise TlsBackendUnavailable("TLS 组件缓存的文件校验失败。")
    except (OSError, zipfile.BadZipFile) as exc:
        raise TlsBackendUnavailable("无法安装随包提供的 TLS 组件。") from exc
    directory = os.fspath(destination)
    if directory not in sys.path:
        sys.path.append(directory)
        importlib.invalidate_caches()
    try:
        importlib.import_module("curl_cffi")
    except (ImportError, OSError) as exc:
        sys.path.remove(directory)
        detail = exc.name if isinstance(exc, ImportError) else None
        suffix = "（%s）" % detail if detail else ""
        raise TlsBackendUnavailable("TLS 组件安装后无法加载" + suffix + "。") from exc


def available():
    """curl_cffi 是否可导入。每次调用都尝试导入，结果不缓存（便于测试注入）。"""
    try:
        import curl_cffi  # noqa: F401
        return True
    except Exception:
        return False


def version():
    """返回 curl_cffi 版本号，不可用时返回空串。"""
    try:
        import curl_cffi
        return getattr(curl_cffi, "__version__", "") or ""
    except Exception:
        return ""


def enabled():
    """用户是否显式启用了 TLS 指纹后端。"""
    return bool(_enabled)


def set_enabled(value):
    """设置开关。启用时若依赖不可用则返回 False 并保持关闭。"""
    global _enabled
    if value and not available():
        _enabled = False
        return False
    _enabled = bool(value)
    return True


def impersonate():
    return _impersonate


def set_impersonate(name):
    """设置浏览器指纹；不在白名单内时返回 False 并保持原值。"""
    global _impersonate
    if name not in IMPERSONATE:
        return False
    _impersonate = name
    return True


def reset():
    """恢复默认（供测试使用）。"""
    global _enabled, _impersonate
    _enabled = False
    _impersonate = DEFAULT_IMPERSONATE


# ---------------------------------------------------------------------------
# 响应适配
# ---------------------------------------------------------------------------

class CurlResponse:
    """把 curl_cffi 的 Response 适配成 http.client.HTTPResponse 的常用子集。

    下载代码只用这些成员：`status`、`headers`（支持 `.get`）、`read(amt)`、
    `geturl()`、`close()`、以及可选的 `readable()`。
    """

    def __init__(self, raw, url):
        self._raw = raw
        self._url = url
        self._chunks = filter(None, raw.iter_content())
        self._pending = b""
        self._closed = False
        self.status = getattr(raw, "status_code", None) or getattr(raw, "status", 0)
        self.headers = _Headers(getattr(raw, "headers", None))
        self.reason = getattr(raw, "reason", "") or ""

    def read(self, amount=-1):
        if self._closed or amount == 0:
            return b""
        if amount is None or amount < 0:
            pending, self._pending = self._pending, b""
            return pending + b"".join(self._chunks)
        data = bytearray()
        while len(data) < amount:
            if not self._pending:
                self._pending = next(self._chunks, b"")
                if not self._pending:
                    break
            take = amount - len(data)
            data.extend(self._pending[:take])
            self._pending = self._pending[take:]
        return bytes(data)

    def readable(self):
        return True

    def geturl(self):
        return self._url

    def getcode(self):
        return self.status

    def getheader(self, name, default=None):
        return self.headers.get(name, default)

    def close(self):
        if not self._closed:
            self._closed = True
            self._pending = b""
            self._raw.close()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()
        return False


class _Headers:
    """大小写不敏感的 headers 包装，模仿 http.client.HTTPMessage 的常用行为。"""

    def __init__(self, raw):
        self._items = []
        if raw is None:
            return
        try:
            pairs = raw.multi_items() if hasattr(raw, "multi_items") else raw.items()
        except Exception:
            pairs = []
        self._items = [(str(k), str(v)) for k, v in pairs]

    def _find(self, name):
        low = str(name).lower()
        return [(k, v) for k, v in self._items if k.lower() == low]

    def get(self, name, default=None):
        found = self._find(name)
        return found[0][1] if found else default

    def get_all(self, name):
        return [v for _k, v in self._find(name)]

    def __getitem__(self, name):
        value = self.get(name)
        if value is None:
            raise KeyError(name)
        return value

    def __contains__(self, name):
        return bool(self._find(name))

    def __iter__(self):
        return iter([k for k, _v in self._items])

    def items(self):
        return list(self._items)

    def keys(self):
        return [k for k, _v in self._items]

    def values(self):
        return [v for _k, v in self._items]

    def __len__(self):
        return len(self._items)

    def __repr__(self):
        return "_Headers(%r)" % (self._items,)


# ---------------------------------------------------------------------------
# 请求
# ---------------------------------------------------------------------------

def _request_parts(req):
    """从 urllib.request.Request 提取 (url, method, headers, body)。"""
    url = req.full_url if hasattr(req, "full_url") else str(req)
    method = (getattr(req, "get_method", lambda: "GET")() or "GET").upper()
    headers = {}
    try:
        headers = dict(getattr(req, "header_items", lambda: [])())
    except Exception:
        headers = dict(getattr(req, "headers", {}) or {})
    body = getattr(req, "data", None)
    return url, method, headers, body


def open_request(req, timeout=20, proxy=None):
    """用 curl_cffi 发起请求，返回 CurlResponse。

    未启用或不可用时抛 TlsBackendUnavailable，调用方应退回 urllib。
    proxy 语义与 http_open 一致：None=跟随环境变量，"direct"=强制直连。
    """
    if not _enabled:
        raise TlsBackendUnavailable("TLS 指纹后端未启用")
    try:
        from curl_cffi import requests as curl_requests
    except Exception as exc:
        raise TlsBackendUnavailable("curl_cffi 不可用：%s" % exc) from exc

    url, method, headers, body = _request_parts(req)
    proxies = None
    if proxy == "direct":
        proxies = {"http": "", "https": ""}
    elif proxy:
        proxies = {"http": proxy, "https": proxy}

    kwargs = {"timeout": timeout, "impersonate": _impersonate, "allow_redirects": True,
              "stream": True, "accept_encoding": "identity"}
    if proxies is not None:
        kwargs["proxies"] = proxies
    if headers:
        kwargs["headers"] = headers
    if body is not None:
        kwargs["data"] = body
    try:
        raw = curl_requests.request(method, url, **kwargs)
    except Exception as exc:
        raise TlsBackendUnavailable("curl_cffi 请求失败：%s" % exc) from exc
    response = CurlResponse(raw, getattr(raw, "url", url) or url)
    if not 200 <= response.status < 300:
        raise urllib.error.HTTPError(response.geturl(), response.status, response.reason,
                                     response.headers, response)
    return response


# ---------------------------------------------------------------------------
# 反爬拦截识别
# ---------------------------------------------------------------------------

def is_block_response(status, headers=None, body=b""):
    """判断响应是否为反爬拦截页。

    判据（满足其一）：
      1. 状态码在 BLOCK_STATUS 内，且响应头含 Cloudflare/Incapsula 特征；
      2. 正文前 64 KB 含已知拦截标记。
    普通 403（如防盗链）不应误判，因此单独的状态码不足以判定。
    """
    if status not in BLOCK_STATUS:
        return False
    marker_found = False
    lowered = (body or b"")[:65536].lower()
    for marker in BLOCK_MARKERS:
        if marker.encode("utf-8") in lowered:
            marker_found = True
            break
    if marker_found:
        return True
    server = ""
    try:
        server = (headers.get("Server") if hasattr(headers, "get") else "") or ""
    except Exception:
        server = ""
    if "cloudflare" in server.lower() or "incapsula" in server.lower():
        return True
    # 429/503 常见于限流与挑战，即使没有特征也值得提示（但不阻断）
    return status in (429, 503)


def hint_text():
    """给界面用的安装/启用提示。"""
    if not available():
        if getattr(sys, "frozen", False) and (APP_ROOT / "tls-backend.zip").is_file():
            return "可在设置中启用「TLS 指纹伪装」，由 FetchDock 离线安装可选组件后重试。"
        return ("该站点疑似启用了反爬拦截（Cloudflare 等）。可安装可选依赖 curl_cffi "
                "并在设置中启用「TLS 指纹伪装」后重试：pip install curl_cffi")
    if not _enabled:
        return ("该站点疑似启用了反爬拦截（Cloudflare 等）。可在设置中启用"
                "「TLS 指纹伪装」后重试（已检测到 curl_cffi）。")
    return ("该站点疑似启用了反爬拦截（Cloudflare 等）。已启用 TLS 指纹伪装，"
            "可尝试更换指纹（chrome/edge/safari/firefox）或稍后重试。")


__all__ = ["available", "version", "enabled", "set_enabled", "impersonate", "set_impersonate",
           "reset", "open_request", "is_block_response", "hint_text", "CurlResponse",
           "TlsBackendUnavailable", "IMPERSONATE", "DEFAULT_IMPERSONATE", "BLOCK_STATUS"]
