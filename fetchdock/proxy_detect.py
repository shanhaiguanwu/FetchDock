"""代理配置解析与本机代理自动识别（仅标准库，不依赖任何界面模块）。

代理配置值约定（完全向后兼容既有设置）：
- 空字符串 FOLLOW_SYSTEM：跟随系统 / 环境变量代理；
- DIRECT（"direct"）：不使用任何代理，强制直连；
- 其他非空字符串：显式代理地址（如 http://127.0.0.1:7897、socks5://127.0.0.1:1080）。

本模块位于基础网络层：界面层与下载域都可以导入它，它不导入 tkinter 或任何界面模块。
"""
import os
import socket
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor

try:
    import winreg
except ImportError:  # pragma: no cover - 非 Windows 平台
    winreg = None

FOLLOW_SYSTEM = ""
DIRECT = "direct"
PROXY_SCHEMES = ("http", "https", "socks5")
REGISTRY_PATH = r"Software\Microsoft\Windows\CurrentVersion\Internet Settings"
LOCAL_PROXY_HOST = "127.0.0.1"
# 常见本机代理客户端（Clash / Mihomo / v2ray / Xray / Shadowsocks 等）的监听端口，
# 顺序即候选列表的优先展示顺序。
LOCAL_PROXY_PORTS = (
    7897, 7890, 7891, 7892, 10808, 10809, 10810,
    1080, 1081, 2080, 7893, 8080, 8888, 8118,
)
PROBE_TIMEOUT = 0.15
_SCHEME_ORDER = ("https", "http", "all", "socks5", "socks4", "socks")
_ENV_NAMES = ("http_proxy", "https_proxy", "all_proxy")


# ---------------------------------------------------------------------------
# 代理配置解析（向后兼容）
# ---------------------------------------------------------------------------

def parse_proxy_config(value):
    """把代理配置值规范化为 ""（跟随系统）、"direct"（直连）或代理 URL。"""
    if value is None:
        return FOLLOW_SYSTEM
    text = str(value).strip()
    if not text:
        return FOLLOW_SYSTEM
    if text.lower() == DIRECT:
        return DIRECT
    return text


def proxy_mode(value):
    """返回代理配置模式："system" / "direct" / "custom"。"""
    setting = parse_proxy_config(value)
    if not setting:
        return "system"
    if setting == DIRECT:
        return "direct"
    return "custom"


def is_direct_proxy(value):
    """配置值是否明确要求不使用代理（直连）。"""
    return parse_proxy_config(value) == DIRECT


def valid_proxy_url(value):
    """判断值是否为合法的显式代理地址（仅接受 http:// / https:// / socks5://）。"""
    setting = parse_proxy_config(value)
    if not setting or setting == DIRECT or any(ch.isspace() for ch in setting):
        return False
    try:
        parsed = urllib.parse.urlsplit(setting)
        port = parsed.port
    except ValueError:
        return False
    if parsed.scheme.lower() not in PROXY_SCHEMES or not parsed.hostname:
        return False
    return port != 0


# ---------------------------------------------------------------------------
# 系统代理 / 环境变量代理识别
# ---------------------------------------------------------------------------

def ensure_proxy_url(value, default_scheme="http"):
    """给缺少协议的地址补全协议；已有协议时原样返回。"""
    text = str(value or "").strip()
    if not text:
        return ""
    if "://" in text:
        return text
    return default_scheme + "://" + text


def _mapping_urls(mapping):
    """按固定协议优先级从 {scheme: url} 映射中取出非空 URL 列表。"""
    urls = []
    for scheme in _SCHEME_ORDER:
        value = mapping.get(scheme) if isinstance(mapping, dict) else None
        if isinstance(value, str) and value.strip():
            urls.append(value.strip())
    return urls


def dedupe_proxies(items):
    """按出现顺序去重（忽略大小写与末尾斜杠），跳过空值与 direct。"""
    result = []
    seen = set()
    for item in items or ():
        if not isinstance(item, str):
            continue
        text = item.strip()
        if not text or text.lower() == DIRECT:
            continue
        key = text.rstrip("/").lower()
        if key in seen:
            continue
        seen.add(key)
        result.append(text)
    return result


def parse_windows_proxy_server(server):
    """解析 Windows Internet Settings 的 ProxyServer 值为 {scheme: url}。"""
    text = str(server or "").strip()
    if not text:
        return {}
    entries = []
    if "=" in text or ";" in text:
        for part in text.split(";"):
            if "=" not in part:
                continue
            scheme, address = part.split("=", 1)
            scheme, address = scheme.strip().lower(), address.strip()
            if scheme and address:
                entries.append((scheme, address))
    else:
        entries = [("http", text), ("https", text)]
    proxies = {}
    for scheme, address in entries:
        if scheme not in ("http", "https", "all", "socks", "socks4", "socks5"):
            continue
        default = "socks5" if scheme.startswith("socks") else "http"
        proxies[scheme] = ensure_proxy_url(address, default)
    return proxies


def read_windows_registry_proxies():
    """从 Windows 注册表读取当前用户启用的代理（非 Windows 或读取失败返回 {}）。"""
    if winreg is None:
        return {}
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, REGISTRY_PATH) as key:
            enabled = winreg.QueryValueEx(key, "ProxyEnable")[0]
            if not enabled:
                return {}
            server = winreg.QueryValueEx(key, "ProxyServer")[0]
    except Exception:
        return {}
    return parse_windows_proxy_server(server)


def detect_urllib_proxies():
    """读取 urllib.request.getproxies() 的结果（环境变量优先，其次系统注册表）。"""
    try:
        raw = urllib.request.getproxies() or {}
    except Exception:
        return {}
    proxies = {}
    if not isinstance(raw, dict):
        return proxies
    for scheme in _SCHEME_ORDER:
        value = raw.get(scheme)
        if isinstance(value, str) and value.strip():
            default = "socks5" if scheme.startswith("socks") else "http"
            proxies[scheme] = ensure_proxy_url(value, default)
    return proxies


def detect_system_proxies():
    """识别系统代理（urllib.request.getproxies() 与 Windows 注册表合并去重）。"""
    urls = _mapping_urls(detect_urllib_proxies())
    urls.extend(_mapping_urls(read_windows_registry_proxies()))
    return dedupe_proxies(urls)


def detect_env_proxies(environ=None):
    """识别环境变量代理 HTTP_PROXY / HTTPS_PROXY / ALL_PROXY（小写变量优先）。"""
    env = os.environ if environ is None else environ
    found = {}
    for key, value in env.items():
        if not isinstance(key, str):
            continue
        lower = key.lower()
        if lower not in _ENV_NAMES:
            continue
        if not isinstance(value, str) or not value.strip():
            continue
        scheme = lower[:-len("_proxy")]
        if scheme not in found or key == lower:
            found[scheme] = ensure_proxy_url(value.strip(), "http")
    return {scheme: found[scheme] for scheme in ("http", "https", "all") if scheme in found}


def detect_configured_proxies(environ=None):
    """快速识别系统与环境变量代理（不探测端口、不阻塞），供界面先渲染。"""
    system = detect_system_proxies()
    environment = dedupe_proxies(list(detect_env_proxies(environ).values()))
    return {
        "system": system,
        "environment": environment,
        "local": [],
        "candidates": dedupe_proxies(system + environment),
    }


# ---------------------------------------------------------------------------
# 本机代理端口探测
# ---------------------------------------------------------------------------

def probe_proxy_port(host, port, timeout=PROBE_TIMEOUT):
    """单端口 TCP 连通性探测；连接成功即视为候选代理可用。"""
    try:
        with socket.create_connection((host, int(port)), timeout=timeout):
            return True
    except (OSError, ValueError):
        return False


def probe_local_proxies(host=LOCAL_PROXY_HOST, ports=LOCAL_PROXY_PORTS,
                        timeout=PROBE_TIMEOUT, probe=None):
    """并发探测本机常见代理端口，按 ports 优先级去重返回可连通代理 URL。"""
    unique_ports = []
    for port in ports or ():
        try:
            number = int(port)
        except (TypeError, ValueError):
            continue
        if 0 < number < 65536 and number not in unique_ports:
            unique_ports.append(number)
    if not unique_ports:
        return []
    check = probe or probe_proxy_port
    reachable = set()
    if len(unique_ports) == 1:
        try:
            if check(host, unique_ports[0], timeout):
                reachable.add(unique_ports[0])
        except Exception:
            pass
        return ["http://%s:%d" % (host, port) for port in unique_ports if port in reachable]
    workers = min(8, len(unique_ports))
    with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="proxy-probe") as pool:
        futures = {port: pool.submit(check, host, port, timeout) for port in unique_ports}
        for port, future in futures.items():
            try:
                if future.result():
                    reachable.add(port)
            except Exception:
                continue
    return ["http://%s:%d" % (host, port) for port in unique_ports if port in reachable]


def detect_proxy_candidates(environ=None, host=LOCAL_PROXY_HOST, ports=LOCAL_PROXY_PORTS,
                            timeout=PROBE_TIMEOUT, probe=None):
    """完整识别：系统代理 + 环境变量代理 + 本机可连通端口，全部去重。"""
    summary = detect_configured_proxies(environ)
    local = probe_local_proxies(host, ports, timeout, probe)
    summary["local"] = local
    summary["candidates"] = dedupe_proxies(summary["candidates"] + local)
    return summary
