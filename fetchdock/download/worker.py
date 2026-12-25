"""Segment scheduling, worker lifecycle and HTTP segment execution for DownloadTask."""
import os
import re
import threading
import time
import urllib.error
import urllib.request
from collections import deque

from .. import mirror_source
from .errors import (
    CancelledError, PartialDownloadError, RangeNotSupportedError, UrlExpiredError,
    _WorkerRetired, describe_expiry, is_expiry_error, is_expiry_http_error,
)
from .net import DEFAULT_UA


def run_segments(task):
    """按当前上限调度分片。返回 'ok' / 'degrade' / 'error' / 'expired'。"""
    # 旧版分片已在 _plan 阶段迁移；这里只按进度表续传
    task._resume_bytes = 0
    for idx, _s, _e in task._segments:
        task._resume_bytes += task._segment_downloaded.get(idx, 0)
    with task._lock:
        task._downloaded = 0
        task._active_ends.clear()
    if not task._save_meta():
        raise IOError("无法保存分片布局，已保留现有分片")
    task._last_time = time.time()
    task._last_bytes = 0

    pending = deque(task._segments)
    results = []
    active = set()
    finished = threading.Event()
    while True:
        with task._lock:
            if not results and not task._cancel_evt.is_set() and task._pause_evt.is_set():
                limit = task.thread_limit if task._use_range else 1
                for slot in range(limit):
                    if len(active) >= limit:
                        break
                    if slot in active:
                        continue
                    segment = pending.popleft() if pending else task._split_active_segment()
                    if segment is None:
                        break
                    idx, _start, end = segment
                    task._active_ends[idx] = end
                    thread = threading.Thread(target=task._segment_worker,
                                              args=(slot, segment, pending, results, active, finished),
                                              daemon=True, name="seg-%d" % slot)
                    try:
                        thread.start()
                    except RuntimeError as exc:
                        task._active_ends.pop(idx)
                        results.append(exc)
                        break
                    active.add(slot)
            if not active and (not pending or results or task._cancel_evt.is_set()):
                break
        finished.wait(0.1)
        finished.clear()
    task._persist_progress(force=True)   # 所有写入已结束，保存最终进度

    if task._cancel_evt.is_set():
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
        task.error = describe_expiry(expired)
        return "expired"
    if err is not None:
        task._set_error(err)
        task._log("分片下载失败: %s（已保留分片，可稍后重试续传）" % err)
        return "error"
    return "ok"


def segment_worker(task, slot, segment, pending, results, active, finished):
    idx, start, end = segment
    problem = None
    retired = False
    try:
        task._download_segment(idx, start, end, slot)
    except _WorkerRetired:
        retired = True
    except CancelledError:
        pass
    except RangeNotSupportedError:
        problem = "degrade"
    except Exception as exc:
        problem = exc
    finally:
        with task._lock:
            end = task._active_ends.pop(idx)
            if retired:
                pending.appendleft((idx, start, end))
            if problem is not None:
                results.append(problem)
            active.remove(slot)
            finished.set()


def download_segment(task, idx, start, end, slot, max_retry, expiry_max_attempts):
    """下载区间 [start, end]（end 为 None 时到文件末尾），按偏移写入数据文件。"""
    expected = None if end is None else (end - start + 1)
    done = task._segment_downloaded.get(idx, 0)
    with task._lock:
        task._segment_downloaded[idx] = done
    attempt = 0
    while True:
        if task._cancel_evt.is_set():
            raise CancelledError()
        task._pause_evt.wait()
        if slot >= task.thread_limit:
            raise _WorkerRetired()
        with task._lock:
            if task._cancel_evt.is_set():
                raise CancelledError()
            end = task._active_ends.get(idx, end)
        if end is not None:
            expected = end - start + 1
            if done >= expected:
                return
        try:
            done = task._download_one_attempt(idx, start, end, done, expected, slot)
            return
        except CancelledError:
            raise
        except (RangeNotSupportedError, UrlExpiredError, _WorkerRetired):
            raise
        except Exception as e:
            # 尝试失败时以进度表为准：_download_one_attempt 每写一块都会更新它，
            # 异常中断也能拿到真实写入数，下一次 Range 请求从正确的位置续传。
            with task._lock:
                done = task._segment_downloaded.get(idx, done)
            if not task._use_range and done > 0:
                # 整包模式无法从中间续传：从头重来
                task._log("单线程整包模式：从头重新下载（已有 %d 字节）" % done)
                with task._lock:
                    task._resume_bytes = max(0, task._resume_bytes - done)
                done = 0
            with task._lock:
                task._segment_downloaded[idx] = done
            attempt += 1
            expires_like = is_expiry_http_error(e)
            if attempt >= (expiry_max_attempts if expires_like else max_retry):
                if expires_like:
                    # 链接很可能已过期：交给主流程走自动续链 / 提示换址
                    raise UrlExpiredError(describe_expiry(e)) from e
                raise
            if expires_like:
                wait = attempt          # 过期类错误：1s、2s 快速重试后即上报
            else:
                wait = min(2 ** attempt, 8)
            task._log("区间 %d 第 %d 次重试（%s），%.1fs 后继续" % (idx, attempt, e, wait))
            time.sleep(wait)


def open_data_file(task, truncate_to, opener):
    """打开数据文件供当前线程写入；每个分片线程各持一个句柄，避免 seek 竞争。"""
    path = task._data_path()
    if not os.path.exists(path):
        with opener(path, "wb"):
            pass
    f = opener(path, "r+b", buffering=0)
    if truncate_to is not None:
        f.seek(0)
        f.truncate(truncate_to)
    return f


def download_one_attempt(task, idx, start, end, done, expected, slot, opener, chunk_size):
    """执行一次区间下载尝试；返回实际写入的字节数（异常时也反映已写入进度）。"""
    headers = {"User-Agent": DEFAULT_UA, "Accept": "*/*"}
    if task._use_range and start is not None:
        if end is not None:
            headers["Range"] = "bytes=%d-%d" % (start + done, end)
        else:
            headers["Range"] = "bytes=%d-" % (start + done)
    task._merge_extra_headers(headers)

    req = urllib.request.Request(task.url, headers=headers)
    try:
        resp = opener(req, proxy=task.proxy, context=task.context)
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
        if (task.reject_webpage and mirror_source.is_html_response(ctype)
                and not mirror_source.is_html_response(task._content_type or "")):
            raise UrlExpiredError("服务器返回了网页而不是文件内容（链接可能已过期）")
        etag = resp.headers.get("ETag")
        if (task._etag and etag and task._etag != etag
                and not task._etag.startswith("W/") and not etag.startswith("W/")):
            raise IOError("文件内容指纹（ETag）已变化，已停止写入")
        # 收到 Range 后必须返回精确的 206 区间。
        if task._use_range and start is not None and expected is not None:
            requested_start = start + done
            content_range = resp.headers.get("Content-Range", "")
            match = re.match(r"bytes\s+(\d+)-(\d+)/(\d+|\*)", content_range,
                             re.IGNORECASE)
            if status != 206 or not match or int(match.group(1)) != requested_start:
                task._log("区间 %d 的 Range 响应无效（状态 %s，%s）"
                          % (idx, status, content_range or "无 Content-Range"))
                ctype = (resp.headers.get("Content-Type") or "").lower()
                if ("text/html" in ctype
                        and "text/html" not in (task._content_type or "").lower()):
                    # 服务器把错误网页当内容返回（链接过期/需重新登录的典型表现）
                    raise UrlExpiredError(
                        "服务器返回了网页而不是文件内容（链接可能已过期）")
                # 主流程会清理不可信数据，并退回单线程完整下载。
                raise RangeNotSupportedError()
            if int(match.group(2)) > end:
                raise PartialDownloadError(
                    "区间 %d 响应范围超出请求: %s" % (idx, content_range))
            if match.group(3) != "*" and int(match.group(3)) != task.total:
                raise PartialDownloadError("文件总大小已变化，已停止写入")
        if task._cancel_evt.is_set():
            raise CancelledError()
        # 整包模式无法从中间续传：任何残留都从头重来；续传则从 done 处开始写。
        f = task._open_data_file(None if task._use_range else done)
        try:
            f.seek((start or 0) + done)   # 未知大小时 start 为 None，整包从 0 起
            while True:
                if task._cancel_evt.is_set():
                    raise CancelledError()
                task._pause_evt.wait()
                if slot >= task.thread_limit:
                    raise _WorkerRetired()
                chunk = resp.read(chunk_size)
                if not chunk:
                    break
                with task._lock:
                    if task._cancel_evt.is_set():
                        raise CancelledError()
                    if expected is not None and done + len(chunk) > expected:
                        raise PartialDownloadError(
                            "区间 %d 返回的数据超出请求范围" % idx)
                    # 正在读取的旧响应可能跨过刚拆出的边界，只写本区间仍拥有的字节。
                    current_end = task._active_ends.get(idx, end)
                    shortened = current_end != end
                    if shortened:
                        chunk = chunk[:current_end - start + 1 - done]
                    if f.write(chunk) != len(chunk):
                        raise IOError("写入下载数据未完成")
                    done += len(chunk)
                    task._downloaded += len(chunk)
                    task._segment_downloaded[idx] = done
                if chunk:
                    task._throttle(len(chunk))
                    task._persist_progress()
                if shortened and done == current_end - start + 1:
                    break
        finally:
            f.close()
    finally:
        resp.close()
    # 校验区间完整性（短读保护）
    with task._lock:
        current_end = task._active_ends.get(idx, end)
        final_expected = (current_end - (start or 0) + 1) if current_end is not None else None
    if final_expected is not None and done < final_expected:
        raise PartialDownloadError(
            "区间 %d 短读: got %d / expect %d" % (idx, done, final_expected))
    return done


def throttle(task, nbytes):
    """全局严格限速：每秒配额 max_rate 字节，超额线程等待窗口结束再续。"""
    if task.max_rate <= 0:
        return
    while True:
        with task._lock:
            now = time.time()
            if now - task._rate_start >= 1.0:
                task._rate_start = now
                task._rate_bytes = 0
            task._rate_bytes += nbytes
            if task._rate_bytes <= task.max_rate:
                return
            # 配额用尽：回退本次计数，睡到窗口结束
            task._rate_bytes -= nbytes
            wait = (task._rate_start + 1.0) - now
        if task._cancel_evt.is_set():
            raise CancelledError()          # 限速等待期间被取消：立刻退出，不拖到窗口结束
        if task._pause_evt.is_set():
            task._pause_evt.wait(0.05)      # 暂停时让出 CPU，由外层循环决定何时继续
            continue
        if wait > 0:
            task._pause_evt.wait(wait)      # 用事件等待替代 sleep：暂停/取消能立即唤醒


def persist_progress(task, force=False):
    """按时间节流把进度表写进元数据（每 2 秒最多一次）。

    进度表是续传的唯一依据；不落盘的话重启后会从区间起点重下。
    """
    with task._lock:
        now = time.monotonic()
        if not force and now - task._meta_dirty < 2.0:
            return
        task._meta_dirty = now
        task._save_meta()
