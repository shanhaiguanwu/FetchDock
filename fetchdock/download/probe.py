"""Probe, identity verification and browser reconnection checks for DownloadTask."""
import os
import re
import urllib.error
import urllib.request

from .. import mirror_source, tls_backend
from .checkpoint import META_VERSION
from .errors import AntiBotBlockedError, CancelledError
from .filenames import infer_filename
from .net import DEFAULT_UA, http_open


def merge_extra_headers(task, headers, extra_headers=None):
    """把附加请求头（Referer/Cookie 等）合并进 headers（不覆盖 Range）。"""
    extra = task.extra_headers if extra_headers is None else extra_headers
    for k, v in extra.items():
        if str(k).lower() == "range":
            continue
        headers[str(k)] = str(v)


def probe_url(task, url, *, mirror=False, extra_headers=None, opener=http_open):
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
        task._merge_extra_headers(headers, extra_headers)
    req = urllib.request.Request(url, headers=headers)
    try:
        resp = opener(req, proxy=task.proxy, context=None if mirror else task.context)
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


def probe(task):
    """探测当前下载 URL，校验完成前不覆盖旧文件基准。"""
    total, accept_ranges, etag, cd, ctype, final_url = task._probe_url(task.url)
    filename = infer_filename(task.url, cd)
    return total, accept_ranges, filename, ctype, etag, final_url


def notify_probe_failed(task, exc):
    """探测阶段出现连接类失败时通知界面（只通知，不改变任务状态）。

    过期类错误（401/403/404/410）不通知：换镜像解决不了链接失效或权限问题，
    交给既有的续链流程。回调自身的异常一律吞掉，绝不影响下载流程。
    """
    hook = task._on_probe_failed
    if hook is None or task._cancel_evt.is_set():
        return
    try:
        if not mirror_source.is_connection_failure(exc):
            return
        hook(task, exc)
    except Exception as err:
        task._log("探测失败通知异常：%s" % err)


def validate_new_url(task, new_url):
    """校验续链得到的新地址与当前任务是否指向同一文件。返回 (ok, 原因)。"""
    try:
        total2, accept2, etag2, _cd, ctype, _final_url = task._probe_url(new_url)
    except Exception as e:
        return False, "请求失败（%s）" % e
    return task._check_identity(total2, accept2, etag2, ctype)


def probe_browser_reconnect(task, url, browser_headers, meta, opener=http_open, chunk_size=64 * 1024):
    probe_result = task._probe_url(url, extra_headers=browser_headers)
    total, ranges, etag, _cd, ctype, final_url = probe_result
    ok, reason = task._check_identity(total, ranges, etag, ctype)
    if not ok:
        raise IOError(reason)
    if not task._has_parts():
        return probe_result
    if not meta or not task.total or not task._use_range or not ranges:
        raise IOError("缺少可续传的文件信息，无法安全回接")
    if final_url == task.url and etag and etag == task._etag and not etag.startswith("W/"):
        return probe_result
    if meta.get("format") != META_VERSION or not os.path.isfile(task._data_path()) or task._legacy_parts():
        raise IOError("无法核对旧格式的分片，请先确认文件来源")
    # A tag is scoped to its resource URL. For a new URL, check every byte we will keep.
    task._log("正在核对浏览器新地址与已保存的分片...")
    with open(task._data_path(), "rb") as data:
        for idx, start, _end in task._segments:
            size = task._segment_downloaded[idx]
            if not size:
                continue
            end = start + size - 1
            headers = {"User-Agent": DEFAULT_UA, "Range": "bytes=%d-%d" % (start, end)}
            task._merge_extra_headers(headers, browser_headers)
            headers["Accept-Encoding"] = "identity"
            if etag and not etag.startswith("W/"):
                headers["If-Match"] = etag
            request = urllib.request.Request(url, headers=headers)
            with opener(request, proxy=task.proxy, context=task.context) as response:
                expected = "bytes %d-%d/%d" % (start, end, total)
                if (response.status != 206 or response.headers.get("Content-Range", "").lower() != expected
                        or response.headers.get("Content-Encoding", "identity").lower() != "identity"
                        or (etag and not etag.startswith("W/") and response.headers.get("ETag") != etag)):
                    raise IOError("新地址无法返回可核对的分片")
                data.seek(start)
                while size:
                    task._pause_evt.wait()
                    if task._cancel_evt.is_set():
                        raise CancelledError()
                    chunk = response.read(min(size, chunk_size))
                    if not chunk or chunk != data.read(len(chunk)):
                        raise IOError("新地址的文件内容与已保存的分片不一致")
                    size -= len(chunk)
    return probe_result


def check_identity(task, total2, accept2, etag2, ctype):
    if ("text/html" in ctype.lower() or "application/xhtml" in ctype.lower()) and \
            "html" not in (task._content_type or "").lower():
        return False, "服务器返回了网页而不是文件，请检查登录或下载地址"
    if task.total and total2:
        if total2 != task.total:
            return False, ("文件大小不一致（原 %d 字节 / 新 %d 字节），"
                           "可能不是同一个文件" % (task.total, total2))
    elif task.total and not total2:
        return False, "无法读取新地址的文件大小"
    if (task._etag and etag2 and task._etag != etag2
            and not task._etag.startswith("W/") and not etag2.startswith("W/")):
        return False, "文件内容指纹（ETag）与旧地址不一致，可能不是同一个文件"
    if task._use_range and task.total and not accept2:
        return False, "新地址不支持分段下载（无法从断点继续）"
    return True, ""

