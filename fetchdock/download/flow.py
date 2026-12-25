"""Main download flow, expiry handling and finalization for DownloadTask."""
import os
import urllib.error
import urllib.request

from .. import mirror_source
from ..transfer import redact_log
from .errors import CancelledError, describe_expiry, is_expiry_http_error
from .filenames import infer_filename, unique_filename
from .net import hf_source_url, valid_download_url
from .refresh import run_refresh_hook


def probe_mirror(task):
    url = task._pending_mirror_url
    try:
        total, ranges, etag, cd, ctype, final_url = task._probe_url(url, mirror=True)
    except Exception as exc:
        if task._cancel_evt.is_set():
            raise CancelledError() from exc
        task._pending_mirror_url = None
        raise IOError("镜像校验失败（已保留原地址和分片）：%s" % exc) from exc
    task._pause_evt.wait()
    dropped = task.checkpoint_bytes()
    with task._lock:
        if task._cancel_evt.is_set():
            raise CancelledError()
        task._cleanup(strict=True)
        task.total = None
        task._etag = None
        task._content_type = None
        task._downloaded = 0
        task._resume_bytes = 0
        task._segment_downloaded = {}
        task._segments = []
        task._use_range = True
        task._degraded = False
        task._refresh_rounds = 0
        task._refresh_strikes = 0
        task._refresh_last_bytes = None
        task._adopt_mirror(url)
    task._log("已切换下载源并清空已有分片（丢弃 %d 字节）: %s"
              % (dropped, url))
    return total, ranges, infer_filename(url, cd), ctype, etag, final_url


def run(task):
    """任务主线程：探测 -> 恢复/规划 -> 分段下载 -> 合并 -> 完成。"""
    task._log("开始探测: %s" % task.url)
    with task._state_lock:
        if task.state in ("idle", "probing"):
            task._set_state("probing")
    task._refresh_rounds = 0
    task._refresh_strikes = 0
    task._refresh_last_bytes = None
    task._segments = []
    task._segment_downloaded = {}
    try:
        meta = None
        browser_probe = None
        if task.filename:
            task.final_path = os.path.join(task.output_dir, task.filename)
            meta = task._load_meta()
            task._restore_resume_identity(meta)
            # 断点可能已写入镜像地址，而队列尚未保存换源结果。
            if (task._pending_mirror_url and meta and task._has_parts()
                    and valid_download_url(meta.get("url"))
                    and task._pending_mirror_url in (meta["url"], meta.get("source_url"))):
                with task._lock:
                    task._adopt_mirror(meta["url"], meta.get("source_url"))
        if task._pending_url:
            candidate, browser_headers = task._pending_url, task._pending_browser_headers
            try:
                if browser_headers is None:
                    ok, why = task._validate_new_url(candidate)
                    if not ok:
                        raise IOError(why)
                else:
                    browser_probe = task._probe_browser_reconnect(candidate, browser_headers, meta)
                    if task._cancel_evt.is_set():
                        raise CancelledError()
            except CancelledError:
                raise
            except Exception as exc:
                with task._lock:
                    if task._pending_url != candidate or task._pending_browser_headers is not browser_headers:
                        return
                    if task._cancel_evt.is_set():
                        raise CancelledError() from exc
                    task._pending_url = task._pending_browser_headers = None
                message = redact_log(str(exc), browser_headers)
                raise IOError("换址校验失败：%s（已保留原地址和分片）" % message) from None
            with task._lock:
                if task._pending_url != candidate or task._pending_browser_headers is not browser_headers:
                    return
                if task._cancel_evt.is_set():
                    raise CancelledError()
                task._pending_url = task._pending_browser_headers = None
                task.url = candidate
                task.source_url = hf_source_url(candidate) or task.source_url
                if browser_headers is not None:
                    task.extra_headers = browser_headers
        # 探测；若链接已过期且配置了续链方式，自动换新地址后重探
        while True:
            if browser_probe is not None:
                total, accept_ranges, etag, cd, ctype, final_url = browser_probe
                filename = infer_filename(task.url, cd)
                break
            if task._pending_mirror_url:
                total, accept_ranges, filename, ctype, etag, final_url = task._probe_mirror()
                break
            try:
                total, accept_ranges, filename, ctype, etag, final_url = task._probe()
                break
            except urllib.error.HTTPError as e:
                if is_expiry_http_error(e):
                    task.error = describe_expiry(e)
                    task._log("探测失败：%s，尝试自动续链..." % task.error)
                    if task._handle_expiry():
                        continue
                    return
                task._notify_probe_failed(e)
                raise
            except Exception as e:
                # 连接类失败（DNS/超时/TLS/连接重置）：通知界面可发起镜像测速
                task._notify_probe_failed(e)
                raise
        if task._cancel_evt.is_set():
            raise CancelledError()
        if hf_source_url(task.source_url) and "html" in ctype.lower():
            task._set_expired("HF 返回了网页而不是文件，请检查来源地址和登录权限；已有分片已保留")
            return
        pure_url = task.url.split("?", 1)[0].split("#", 1)[0].lower()
        if (task.reject_webpage and mirror_source.is_html_response(ctype) and
                not pure_url.endswith((".html", ".htm", ".xhtml", ".shtml"))):
            raise IOError("链接返回了网页。若要保存网页，请关闭扩展的「安全检查」后重新提交。")
        if not task.filename:
            task.filename = filename
        task.final_path = os.path.join(task.output_dir, task.filename)
        # 全新任务且最终文件已存在时自动重命名，避免覆盖
        meta = task._load_meta()
        if task._has_parts():
            task._restore_resume_identity(meta)
            if not task.total:
                raise IOError("缺少断点文件身份信息，已保留分片；请确认来源后重新下载")
            ok, why = task._check_identity(total, accept_ranges, etag, ctype)
            if not ok:
                raise IOError("续传校验失败：%s（已保留分片）" % why)
        else:
            task.filename = unique_filename(task.output_dir, task.filename)
        task.final_path = os.path.join(task.output_dir, task.filename)
        task.total = total
        task._etag = etag
        task._content_type = ctype
        if browser_probe is not None:
            # The newly supplied credentials belong to the new entry, not the old one.
            task.source_url = hf_source_url(task.url)
        if valid_download_url(final_url) and task.url != final_url:
            # 保留用户最初给出的入口，不能只留下会过期的跳转结果。
            task.source_url = task.source_url or task.url
            task.url = final_url

        if accept_ranges and total and total > 0:
            task._use_range = True
        else:
            # 服务器不支持 Range / 大小未知 -> 降级单线程整包
            task._log("服务器不支持 Range 或大小未知，降级为单线程整包下载")
            task._use_range = False
            task.threads = 1

        task._plan()
        task._enter_running()

        while True:
            result = task._run_segments()
            if result == "ok":
                break
            if result == "degrade":
                if browser_probe is not None and task._resume_bytes:
                    raise IOError("新地址停止支持分段下载，已保留断点")
                # 分片请求遇到服务器忽略 Range（返回 200）-> 清理后整包重下
                task._log("检测到服务器忽略 Range，自动降级为单线程整包下载")
                task._cleanup()
                task._use_range = False
                task.threads = 1
                task._resume_bytes = 0
                task._downloaded = 0
                task._segment_downloaded = {}
                task._segments = []
                task._plan()
                task._degraded = True
                continue
            if result == "expired":
                # 下载源疑似过期：尝试自动续链，成功则用新地址继续
                task._log("检测到下载源可能已过期（%s），尝试自动续链..."
                          % (task.error or "原因未知"))
                if task._handle_expiry():
                    continue
                return
            # result == "error"：分片失败，保留现场供续传
            return

        task._finalize()
        task._set_state("done")
        task._log("下载完成: %s" % task.final_path)
    except CancelledError:
        task._log("已取消下载")
        # 分片线程都已退出，这里清理不会有竞争；keep_parts 时保留以便续传。
        if not task._keep_parts and task.final_path:
            with task._lock:
                task._cleanup()
    except urllib.error.HTTPError as e:
        if is_expiry_http_error(e):
            task._set_expired("下载源已过期或失效（%s）。请更新下载地址后"
                              "从断点继续（已下载分片均保留）。" % describe_expiry(e))
        else:
            task._set_error(e)
            task._log("下载失败: %s" % task.error)
    except Exception as e:
        task._set_error(e)
        task._log("下载失败: %s" % e)


def handle_expiry(task, opener, default_ua, max_rounds, max_strikes):
    """下载源疑似过期：尝试自动续链。返回 True 表示已换新地址、可继续。"""
    if task._cancel_evt.is_set():
        raise CancelledError()
    reason = task.error or "原因未知"
    progress = task.downloaded_total()
    if task._refresh_last_bytes is not None and progress <= task._refresh_last_bytes:
        task._refresh_strikes += 1
    else:
        task._refresh_strikes = 0
    task._refresh_last_bytes = progress
    if task._refresh_strikes >= max_strikes:
        task._set_expired("下载源持续过期（连续 %d 次自动续链后仍无下载进展）。"
                          "请更新下载地址后从断点继续（已下载分片均保留）。"
                          % task._refresh_strikes)
        return False
    if task._refresh_rounds >= max_rounds:
        task._set_expired("自动续链接连尝试 %d 次仍未完成下载。请更新下载地址后"
                          "从断点继续（已下载分片均保留）。" % task._refresh_rounds)
        return False
    task._refresh_rounds += 1
    if not task.source_url and task._refresh_hook is None:
        task._set_expired("下载源已过期或失效（%s）。请更新下载地址后从断点继续"
                          "（已下载分片均保留）。" % reason)
        return False
    task._log("尝试自动获取新的下载地址（第 %d 次）..." % task._refresh_rounds)
    new_url = run_refresh_hook(task._refresh_hook, task.url, task._log)
    if task._cancel_evt.is_set():
        raise CancelledError()
    if not new_url and task.source_url:
        try:
            headers = {"User-Agent": default_ua, "Range": "bytes=0-0",
                       "Accept-Encoding": "identity", "Cache-Control": "no-cache"}
            task._merge_extra_headers(headers)
            req = urllib.request.Request(task.source_url, headers=headers)
            with opener(req, proxy=task.proxy, context=task.context) as resp:
                new_url = resp.geturl()
            if not valid_download_url(new_url):
                raise ValueError("原始下载入口返回了无效地址")
        except Exception as exc:
            if isinstance(exc, urllib.error.HTTPError):
                exc.close()
            if task._cancel_evt.is_set():
                raise CancelledError() from exc
            task._set_expired("重新访问原始下载入口失败：%s；已保留分片，可手动换址或检查登录权限" % exc)
            return False
    if task._cancel_evt.is_set():
        raise CancelledError()
    if not new_url:
        task._set_expired("自动续链未获取到有效的新地址（%s）。请更新下载地址后"
                          "从断点继续（已下载分片均保留）。" % reason)
        return False
    ok, why = task._validate_new_url(new_url)
    if task._cancel_evt.is_set():
        raise CancelledError()
    if not ok:
        task._set_expired("自动续链得到的新地址不可用：%s。请更新下载地址后"
                          "从断点继续（已下载分片均保留）。" % why)
        return False
    task._log("已自动切换到新地址，从断点继续: %s" % new_url)
    task.url = new_url
    task._save_meta()
    return True


def finalize(task, opener):
    """所有区间写完后：校验大小，把数据文件重命名为目标文件，清理元数据。"""
    task._set_state("merging")       # 沿用状态名，界面显示「完成中」
    with task._lock:
        incomplete = [(idx, task._segment_downloaded.get(idx, 0), end - start + 1 if end is not None else None)
                      for idx, start, end in task._segments
                      if end is not None and task._segment_downloaded.get(idx, 0) < end - start + 1]
    if incomplete:
        raise IOError("有 %d 个区间未完成，无法合并" % len(incomplete))
    data = task._data_path()
    if task.total:
        actual = os.path.getsize(data) if os.path.exists(data) else 0
        if actual != task.total:
            raise IOError("数据文件大小不一致：got %d / expect %d" % (actual, task.total))
    with opener(data, "r+b", buffering=0) as file:
        os.fsync(file.fileno())
    os.replace(data, task.final_path)
    task._cleanup()
