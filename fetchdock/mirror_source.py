# -*- coding: utf-8 -*-
"""
国内镜像源映射与轻量测速
========================

用途：下载源探测失败后，对「直连 + 可用镜像」并发测速，挑出最优来源供用户选择。

设计约束（见 docs/adr/0004-mirror-failover.md）：

- 只为**已知存在镜像**的域名提供映射，不做通用前缀猜测；找不到映射就不弹窗。
- 测速是**轻量探测式**：连通性 + 首字节延迟 + 1.5 秒吞吐，全部候选并发，
  总耗时约 2 秒；不复用 tools/speed_test.py 的 8 秒人工诊断模式。
- 直连候选必须强制绕过环境变量代理（ProxyHandler({})），与 tools/speed_test.py
  一致；镜像站可能拒绝浏览器 UA，需要备用 UA。
- 仅使用标准库（见 docs/adr/0001-zero-dependency.md）。

镜像清单与实测数据见 docs/MIRROR_SOURCES.md。
"""

import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

# ---------------------------------------------------------------------------
# 常量
# ---------------------------------------------------------------------------

# 浏览器 UA：多数镜像站接受
UA_BROWSER = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
              "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36")
# 备用 UA：部分镜像站会拒绝浏览器 UA（tools/speed_test.py 的既有经验）
UA_CURL = "curl/8.4.0"

PROBE_TIMEOUT = 5.0        # 连通性探测超时（秒）
SPEED_WINDOW = 1.5         # 吞吐测量窗口（秒）
SPEED_RANGE = 8 * 1024 * 1024   # 测速请求的区间大小：够大才不会测到小文件末尾
CHUNK_SIZE = 64 * 1024     # 读流块大小
MAX_CANDIDATES = 4         # 候选集上限（直连 + 最多 3 个镜像）
MIN_SPEED_RATIO = 1.3      # 镜像需超过直连这么多倍才推荐


# ---------------------------------------------------------------------------
# 镜像映射表
# ---------------------------------------------------------------------------
#
# 只收录 2026-12-07 实测可用的入口。已实测失效的镜像（hub.fastgit.org、
# mirror.ghproxy.com、gitclone.com、kkgithub.com、bgithub.xyz、dockerpull.org、
# docker.1panel.live）与限流的高校站（清华 TUNA、中科大、北外）**不得**加入。

def _swap_host(url, host):
    """替换主机名，仅保留已审查的路径和查询参数。"""
    parsed = urllib.parse.urlsplit(url)
    return urllib.parse.urlunsplit(("https", host, parsed.path, parsed.query, ""))


def _prefix_url(url, prefix):
    """整条地址前加反代前缀（GitHub 加速的常见形式）。"""
    return prefix + url


# 域名 -> [(镜像名称, 变换函数, 变换参数)]
MIRROR_MAP = {
    "huggingface.co": [
        ("hf-mirror.com", _swap_host, "hf-mirror.com"),
    ],
    "github.com": [
        ("gh-proxy.com", _prefix_url, "https://gh-proxy.com/"),
    ],
    "raw.githubusercontent.com": [
        ("gh-proxy.com", _prefix_url, "https://gh-proxy.com/"),
    ],
}

PUBLIC_FILE_PATHS = {
    "huggingface.co": re.compile(
        r"/(?:(?:datasets|spaces)/[^/]+/[^/]+|[^/]+(?:/[^/]+)?)/resolve/[^/]+/.+"),
    "github.com": re.compile(r"/[^/]+/[^/]+/(?:releases/download/[^/]+|archive|raw/[^/]+)/.+"),
    "raw.githubusercontent.com": re.compile(r"/[^/]+/[^/]+/[^/]+/.+"),
}
SAFE_TASK_HEADERS = {"accept", "accept-encoding", "referer", "user-agent"}


def is_valid_url(url):
    """是否为可用于测速的 HTTP/HTTPS 地址（不接受内嵌凭据）。"""
    if not isinstance(url, str) or not url or re.search(r"[\x00-\x20\x7f]", url):
        return False
    try:
        parsed = urllib.parse.urlsplit(url)
        port = parsed.port
    except ValueError:
        return False
    return (parsed.scheme in ("http", "https") and bool(parsed.hostname)
            and parsed.username is None and parsed.password is None and port != 0)


def candidates_for(url, headers=None):
    """返回候选列表，第 0 项恒为原直连地址。

    无映射、无效地址或超出上限时，只返回直连（或空列表）。
    """
    if not is_valid_url(url):
        return []
    result = [{"name": "直连", "url": url, "mirror": False}]
    parsed = urllib.parse.urlsplit(url)
    host = parsed.hostname
    path = PUBLIC_FILE_PATHS.get(host)
    safe_query = not parsed.query or (host == "huggingface.co" and parsed.query == "download=true")
    if (parsed.scheme != "https" or parsed.port not in (None, 443) or parsed.fragment
            or not safe_query or path is None or not path.fullmatch(parsed.path)
            or any(key.lower() not in SAFE_TASK_HEADERS for key in (headers or {}))):
        return result
    for name, transform, arg in MIRROR_MAP.get(host, ()):
        mapped = transform(url, arg)
        if mapped and is_valid_url(mapped) and len(result) < MAX_CANDIDATES:
            result.append({"name": name, "url": mapped, "mirror": True})
    return result


# ---------------------------------------------------------------------------
# 测速
# ---------------------------------------------------------------------------

def _opener(proxy):
    """直连必须绕过环境变量代理；指定代理时按代理走。"""
    if proxy is None or proxy == "direct":
        return urllib.request.build_opener(urllib.request.ProxyHandler({}))
    return urllib.request.build_opener(
        urllib.request.ProxyHandler({"http": proxy, "https": proxy}))


def _open_once(url, opener, ua, byte_range, timeout):
    """发一次请求，返回 (响应, 耗时秒)；失败抛异常。"""
    req = urllib.request.Request(url, headers={
        "User-Agent": ua,
        "Range": byte_range,
        "Accept": "*/*",
        "Accept-Encoding": "identity",
    })
    started = time.time()
    resp = opener.open(req, timeout=timeout)
    return resp, time.time() - started


def is_html_response(content_type):
    mime = content_type.split(";", 1)[0].strip().lower()
    return mime in ("text/html", "application/xhtml+xml")


def is_file_response(status, content_type):
    return status in (200, 206) and not is_html_response(content_type)


def probe_quality(url, proxy=None, timeout=PROBE_TIMEOUT, window=SPEED_WINDOW):
    """测单个来源的质量。

    分两步：先用 1 字节 Range 探活并记录首字节延迟；连通后再发一次
    大区间请求测吞吐。**不能用探活那次响应测速**——`bytes=0-0` 只返回
    1 字节，算出来的速度毫无意义。

    返回 dict：{ok, ttfb_ms, speed, error}
      ok       是否连通
      ttfb_ms  首字节延迟（毫秒整数），失败为 0
      speed    吞吐（字节/秒），失败为 0.0
      error    失败原因（已截断），成功为空串
    """
    result = {"ok": False, "ttfb_ms": 0, "speed": 0.0, "error": ""}
    if not is_valid_url(url):
        result["error"] = "地址无效"
        return result

    opener = _opener(proxy)
    for ua in (UA_BROWSER, UA_CURL):
        # ---- 第一步：探活（1 字节），取连通性与首字节延迟 ----
        try:
            resp, elapsed = _open_once(url, opener, ua, "bytes=0-0", timeout)
        except urllib.error.HTTPError as exc:
            # 4xx/5xx 都算「有响应」，但只有 2xx/206 视为可用下载源
            code = getattr(exc, "code", 0)
            exc.close()
            result["error"] = "HTTP %d" % code
            if code in (401, 403, 404, 410):
                return result          # 换 UA 也不会变，直接放弃
            continue
        except Exception as exc:
            result["error"] = _short(exc)
            continue
        try:
            if not is_file_response(resp.status, resp.headers.get("Content-Type", "")):
                result["error"] = "未返回可下载的文件"
                return result
            result["ok"] = True
            result["ttfb_ms"] = int(elapsed * 1000)
            result["error"] = ""
        finally:
            try:
                resp.close()
            except Exception:
                pass
        # ---- 第二步：另发大区间请求测吞吐 ----
        if window > 0:
            speed = _speed_of(url, opener, ua, timeout, window)
            if speed is None:
                result.update(ok=False, error="测速请求未返回可下载的文件")
            else:
                result["speed"] = speed
        return result
    return result


def _speed_of(url, opener, ua, timeout, window):
    """网络失败按 0 处理，确认响应不是文件时返回 None。"""
    try:
        resp, _elapsed = _open_once(url, opener, ua,
                                    "bytes=0-%d" % (SPEED_RANGE - 1), timeout)
    except Exception:
        return 0.0
    try:
        if not is_file_response(resp.status, resp.headers.get("Content-Type", "")):
            return None
        return _measure_speed(resp, window)
    finally:
        try:
            resp.close()
        except Exception:
            pass


def _measure_speed(resp, window):
    """在窗口时间内尽量读取，返回字节/秒。"""
    started = time.time()
    got = 0
    try:
        while time.time() - started < window:
            chunk = resp.read(CHUNK_SIZE)
            if not chunk:
                break
            got += len(chunk)
    except Exception:
        pass
    elapsed = max(time.time() - started, 0.001)
    return got / elapsed


def _short(exc):
    text = str(exc) or exc.__class__.__name__
    return text[:80]


def measure_all(candidates, proxy=None, timeout=PROBE_TIMEOUT,
                window=SPEED_WINDOW):
    """并发测速全部候选。返回按「连通优先、速度次之」排序的列表。

    每项在原候选基础上附加 {ok, ttfb_ms, speed, error}。
    """
    if not candidates:
        return []
    rows = [dict(item) for item in candidates]
    for row in rows:
        row.update({"ok": False, "ttfb_ms": 0, "speed": 0.0, "error": ""})

    def worker(row):
        try:
            row.update(probe_quality(row["url"], proxy=proxy,
                                     timeout=timeout, window=window))
        except Exception as exc:                      # 测速绝不抛给调用方
            row["error"] = _short(exc)

    threads = [threading.Thread(target=worker, args=(row,), daemon=True)
               for row in rows]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=timeout + window + 2.0)
    return sorted(rows, key=_rank_key)


def _rank_key(row):
    """连通排前；同为连通时速度快者在前。"""
    return (0 if row.get("ok") else 1, -float(row.get("speed") or 0.0))


# ---------------------------------------------------------------------------
# 决策
# ---------------------------------------------------------------------------

def recommend(rows):
    """从测速结果中挑出推荐项；没有更优解时返回 None。

    规则：
      - 直连不可达且存在连通镜像 -> 推荐最快的镜像；
      - 直连可达但镜像明显更快（>= MIN_SPEED_RATIO 倍）-> 推荐该镜像；
      - 其余情况（无镜像、镜像更慢、全部不通）-> None，不弹窗。
    """
    if not rows:
        return None
    direct = next((row for row in rows if not row.get("mirror")), None)
    mirrors = [row for row in rows if row.get("mirror") and row.get("ok")]
    if not mirrors:
        return None
    best = max(mirrors, key=lambda row: float(row.get("speed") or 0.0))
    if direct is None or not direct.get("ok"):
        return best                       # 直连不可用：镜像能用就推荐
    direct_speed = float(direct.get("speed") or 0.0)
    best_speed = float(best.get("speed") or 0.0)
    if direct_speed <= 0:
        return best if best_speed > 0 else None
    if best_speed >= direct_speed * MIN_SPEED_RATIO:
        return best
    return None


def is_connection_failure(exc):
    """异常是否属于「连接类失败」（值得测速换源）。

    过期类（401/403/404/410）不算：换镜像解决不了链接失效或权限问题，
    交给既有的续链流程（见 downloader.is_expiry_http_error）。
    """
    if isinstance(exc, urllib.error.HTTPError):
        code = getattr(exc, "code", 0)
        return code >= 500                 # 5xx 视为源端故障
    if isinstance(exc, urllib.error.URLError):
        return True                        # DNS / 连接 / TLS 握手
    if isinstance(exc, (TimeoutError, OSError)):
        return True
    return False
