"""HTTP request entry points and URL validation helpers."""
import ipaddress
import re
import urllib.parse
import urllib.request
from .. import tls_backend
from ..proxy_detect import DIRECT, parse_proxy_config

DEFAULT_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
)
SOCKET_TIMEOUT = 30             # 网络超时（秒）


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

    proxy 为空（None 或 ""）时与 urllib.request.urlopen 行为一致（跟随系统
    HTTP(S)_PROXY），但**回环与内网地址例外**：这类请求总是直连，因为把
    127.0.0.1 交给代理几乎总是错的（本地测试服务、内网 NAS 等会因此失败）。
    proxy="direct" 表示强制直连：使用空 ProxyHandler({})，忽略系统/环境变量代理。

    若用户显式启用了可选的 TLS 指纹后端（tls_backend），优先走它；后端不可用
    或请求失败时静默退回 urllib，保证默认行为完全不变。
    """
    url = req.full_url if hasattr(req, "full_url") else str(req)
    proxy = parse_proxy_config(proxy)
    if not proxy and is_loopback_or_private(url):
        proxy = DIRECT                           # 本机/内网：绝不走系统代理
    if tls_backend.enabled():
        try:
            return tls_backend.open_request(req, timeout=timeout, proxy=proxy or None)
        except tls_backend.TlsBackendUnavailable:
            pass                                    # 退回 urllib，不打断下载
    if proxy == DIRECT:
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

