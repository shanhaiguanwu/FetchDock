"""Browser bridge, aria2 RPC and external hand-off coordination for DownloaderApp."""
import os
import queue
import re
import secrets
import sys
import time
import urllib.parse
import urllib.request
from concurrent.futures import Future
from pathlib import Path
from tkinter import filedialog

from .. import native_host, tls_backend
from ..app_version import VERSION
from ..aria2_rpc import Aria2Service
from .. import downloader
from ..downloader import DownloadTask, DEFAULT_UA, sanitize_filename
from ..transfer import normalize_item, redact_log
from .common import CANCELLABLE_STATES, PendingTask

try:
    from ..browser_bridge import BrowserBridge
    BRIDGE_AVAILABLE = True
except Exception:
    BrowserBridge = None
    BRIDGE_AVAILABLE = False


def _apply_tls_backend(app, app_data_dir):
    """在用户启用时准备可选后端，取消勾选后恢复默认后端。"""
    if not app.tls_var.get():
        tls_backend.set_enabled(False)
        app.tls_status_var.set("未启用（使用系统默认 TLS）")
        return
    try:
        if getattr(sys, "frozen", False) and not tls_backend.available():
            app.tls_status_var.set("正在离线安装 TLS 组件…")
            app.update_idletasks()
            tls_backend.install_bundled(Path(app_data_dir) / "tls-backend")
        if not tls_backend.set_enabled(True):
            raise tls_backend.TlsBackendUnavailable("当前 Python 未安装 curl_cffi")
    except tls_backend.TlsBackendUnavailable as exc:
        tls_backend.set_enabled(False)
        app.tls_var.set(False)
        app.tls_status_var.set(str(exc))
        return
    app.tls_status_var.set("已启用（指纹：%s）" % tls_backend.impersonate())


def _on_tls_toggle(app):
    app._apply_tls_backend()
    app._save_settings()


def _on_bridge_toggle(app):
    app._save_settings()
    if app.bridge_var.get():
        app._start_bridge()
    else:
        app._stop_bridge()
        app.bridge_status_var.set("已关闭")
        app._log("浏览器增强已关闭。")


def _show_bridge_help(app):
    app._open_settings("bridge_help")


def _inspect_native_host(app):
    return native_host.inspect_registration()


def _register_native_host(app, browser=None):
    try:
        native_host.install([], browser=browser)
    except (SystemExit, Exception) as exc:
        return False, str(exc) or "注册失败"
    return True, "已为当前用户完成 Chrome / Edge 启动器注册。"


def _start_bridge(app):
    """启动本地桥接服务，供浏览器扩展投递下载任务。"""
    if not app.bridge_var.get():
        app.bridge_status_var.set("已关闭")
        return
    if not BRIDGE_AVAILABLE:
        app.bridge_status_var.set("不可用（缺少 browser_bridge.py）")
        return
    if app.bridge is not None:
        return
    try:
        port = app._cfg.get("bridge_port")
        port = int(port) if port else None
    except (TypeError, ValueError):
        port = None
    try:
        rpc_origin = str(app._cfg.get("rpc_origin") or "") if app._cfg.get("rpc_secret") else ""
        app.bridge = BrowserBridge(port=port, on_add=app._bridge_on_add,
                                    on_ping=lambda: {**app._bridge_status_cache, "download_capture": True,
                                                     "choose_directory": True,
                                                     "reconnect_token": app._reconnect_token},
                                    on_tasks=app._bridge_task_list, on_action=app._bridge_on_action,
                                    on_rpc=app._on_rpc, rpc_origin=rpc_origin)
        app.bridge.start()
        app._cfg["bridge_port"] = app.bridge.port
        app.bridge_status_var.set("已开启（端口 %d）" % app.bridge.port)
        app._log("浏览器增强已开启：本机端口 %d。"
                  "安装 browser_ext 扩展后可在浏览器里右键下载。" % app.bridge.port)
    except Exception as e:
        app.bridge = None
        app.bridge_status_var.set("启动失败：%s" % e)
        app._log("浏览器增强启动失败：%s" % e)


def _stop_bridge(app):
    reconnect = app.__dict__.get("_browser_reconnect")
    if reconnect is not None:
        reconnect[0].destroy()
    b = app.bridge
    app.bridge = None
    if b is not None:
        try:
            b.stop()
        except Exception:
            pass


def _bridge_task_list(app):
    """GET /tasks 的数据源（HTTP 线程调用）：只读、脱敏的任务快照。

    不返回 URL（直链常带签名）、请求头或 Cookie；只给扩展展示与操作所需的最小字段。
    """
    snapshot = list(app.tasks)
    rows = []
    for bridge_id, pending in list(app._bridge_tasks.items()):
        if isinstance(pending, PendingTask):
            rows.append({"id": bridge_id, "name": pending.name or os.path.basename(pending.url),
                         "state": "queued", "kind": "http", "dir": "",
                         "downloaded": 0, "total": None, "progress": 0.0, "speed": 0, "eta": None,
                         "error": ""})
    for task in snapshot:
        bridge_id = app._bridge_ids.get(id(task))
        if not bridge_id:
            continue
        try:
            st = task.get_stats()
        except Exception:
            continue
        rows.append({
            "id": bridge_id,
            "name": st.get("filename") or os.path.basename(st.get("url") or ""),
            "state": st.get("state"),
            "kind": app.task_options.get(id(task), {}).get("kind", "http"),
            "dir": getattr(task, "output_dir", ""),
            "downloaded": st.get("downloaded"),
            "total": st.get("total"),
            "progress": round(st.get("progress") or 0.0, 4),
            "speed": st.get("speed"),
            "eta": st.get("eta"),
            "error": redact_log(st.get("error") or "") if st.get("error") else "",
        })
    return rows


def _default_download_dir(app):
    """仅主线程调用：获取用户配置的默认下载目录。"""
    out = app._download_dir.strip()
    return out or os.path.join(os.path.expanduser("~"), "Downloads")


def _download_dir_for_bridge(app):
    """任意线程调用：返回主线程最近一次 tick 缓存的下载目录。"""
    return getattr(app, "_bridge_default_dir", None) or os.path.join(os.path.expanduser("~"), "Downloads")


def _rpc_service(app):
    """懒构造 aria2 兼容服务；secret 变化时重建。"""
    secret = str(app._cfg.get("rpc_secret") or "")
    service = getattr(app, "_rpc", None)
    if service is not None and service.secret == secret:
        return service
    service = Aria2Service(add_task=app._rpc_add_task, tasks=app._bridge_task_list,
                           action=app._bridge_on_action,   # 投递到主线程执行并等待结果，不碰 Tk
                           options=lambda: {},
                           default_dir=app._download_dir_for_bridge(), secret=secret)
    app._rpc = service
    return service


def _on_rpc(app, raw):
    """POST /jsonrpc（HTTP 线程调用）。查询/控制只需读快照或在主线程执行动作。"""
    service = app._rpc_service()
    return service.handle(raw)


def _rpc_add_task(app, url, headers, relative_dir, name):
    """aria2.addUri：预分配任务 ID，投递到主线程，立即返回 GID。"""
    if app._applying_update:
        return None
    target = app._download_dir_for_bridge()
    if relative_dir:
        candidate = os.path.normpath(os.path.join(target, *relative_dir))
        base = os.path.normpath(target)
        if not (candidate + os.sep).startswith(base + os.sep) or candidate == base:
            return None
        target = candidate
    gid = secrets.token_hex(6)
    while gid in app._bridge_tasks:
        gid = secrets.token_hex(6)
    # 先登记占位：aria2 语义要求 addUri 返回的 GID 立即可查，而任务要等主线程 tick 才真正注册
    app._bridge_tasks[gid] = PendingTask(gid, url, name or "")
    item = normalize_item({"url": url, "filename": name or "", "headers": headers or {}, "kind": "http"})
    item["output_dir"] = target
    item["bridge_id"] = gid
    with app._update_lock:
        app._bridge_queue.put(item)
    return gid


def _bridge_on_action(app, task_id, action):
    """POST /action（HTTP 线程调用）：投递到主线程执行并等待结果。

    Tk 对象只能在主线程触碰，所以这里只入队；主线程 _process_bridge_actions
    执行后把结果放进 Future。超时或主线程繁忙时返回失败而不阻塞桥接线程。
    """
    if app._applying_update:
        return {"ok": False, "error": "下载器正在更新，请稍后重试。"}
    acknowledged = Future()
    app._bridge_action_queue.put((task_id, action, acknowledged))
    try:
        return acknowledged.result(timeout=app.BRIDGE_ACTION_TIMEOUT)
    except TimeoutError:
        acknowledged.cancel()
        return {"ok": False, "error": "桌面端繁忙，操作未在 %d 秒内完成" % app.BRIDGE_ACTION_TIMEOUT}
    except Exception as exc:
        return {"ok": False, "error": "操作失败：%s" % redact_log(str(exc))}


def _process_bridge_actions(app):
    """主线程：执行扩展发起的任务操作。"""
    action_queue = getattr(app, "_bridge_action_queue", None)
    if action_queue is None:
        return
    while True:
        try:
            task_id, action, acknowledged = action_queue.get_nowait()
        except queue.Empty:
            return
        if acknowledged.done():
            continue
        try:
            acknowledged.set_result(app._apply_bridge_action(task_id, action))
        except Exception as exc:
            try:
                acknowledged.set_result({"ok": False, "error": "操作失败：%s" % redact_log(str(exc))})
            except Exception:
                pass


def _apply_bridge_action(app, task_id, action):
    task = app._bridge_tasks.get(task_id)
    if task is None:
        return {"ok": False, "error": "task not found"}
    state = getattr(task, "state", None)
    if action == "pause":
        if state == "queued":
            task.state = "paused"
        elif state in ("running", "probing"):
            task.pause()
        else:
            return {"ok": False, "error": "任务当前状态不能暂停"}
        app._save_pending_tasks()
        return {"ok": True, "message": "已暂停"}
    if action == "resume":
        if state not in ("queued", "paused", "error", "expired"):
            return {"ok": False, "error": "任务当前状态不能继续"}
        if app._waiting_for_removed_http_task(task):
            return {"ok": False, "error": "请等上一项下载停止后再继续"}
        if app._running_count() >= app.max_concurrent:
            return {"ok": False, "error": "并行任务已达上限"}
        if state == "queued":
            task.state = "idle"
            task.start()
        else:
            task.resume()
        app._save_pending_tasks()
        return {"ok": True, "message": "已继续"}
    if action == "cancel":
        if state not in CANCELLABLE_STATES:
            return {"ok": False, "error": "任务当前状态不能取消"}
        task.cancel()
        app._save_pending_tasks()
        return {"ok": True, "message": "已取消"}
    if action == "open":
        path = getattr(task, "final_path", None)
        if state != "done" or not path or not os.path.exists(path):
            return {"ok": False, "error": "文件尚未生成"}
        os.startfile(path)  # noqa
        return {"ok": True, "message": "已打开"}
    return {"ok": False, "error": "unsupported action"}


def _bridge_on_add(app, payload):
    if "reconnect_token" in payload:
        return app._bridge_reconnect(payload)
    folder_request = payload.get("directory_request")
    if folder_request is not None and (
        not isinstance(folder_request, str) or not re.fullmatch(r"[0-9a-f]{32}", folder_request)
    ):
        return {"ok": False, "added": 0, "results": [], "error": "无效的目录选择请求"}
    if payload.get("source") == "browser-auto-capture":
        return app._bridge_capture(payload, folder_request)
    with app._update_lock:
        if app._applying_update:
            return {"ok": False, "added": 0, "results": [], "error": "下载器正在更新，请稍后重试。"}
        return app._bridge_accept(payload, folder_request)


def _bridge_reconnect(app, detect_kind, payload):
    """Transfer one explicitly paired browser item to the desktop review window."""
    token, items = payload["reconnect_token"], payload.get("items")

    def response(accepted, message):
        return {"ok": True, "added": int(accepted),
                "results": [{"ok": accepted, "message": message}]}

    if (not isinstance(token, str) or not token or token != app._reconnect_token
            or not isinstance(items, list) or len(items) != 1
            or payload.get("source") not in ("browser-extension", "cloud-extension")):
        return response(False, "回接请求已失效，请在桌面端重新取链。")
    try:
        item = normalize_item(items[0])
        if (item.get("kind") or detect_kind(item["url"])) != "http":
            raise ValueError("目前仅支持回接普通 HTTP/HTTPS 文件。")
    except ValueError as exc:
        return response(False, str(exc))
    acknowledged = Future()
    with app._update_lock:
        if app._applying_update:
            return response(False, "下载器正在更新，请稍后重试。")
        app._bridge_queue.put(dict(item, reconnect_token=token, reconnect_ack=acknowledged))
    try:
        if acknowledged.result(timeout=5):
            return {**response(True, "请在 FetchDock 确认回接旧任务。"), "awaiting_reconnect": True}
    except TimeoutError:
        acknowledged.cancel()
    return response(False, "桌面端未接收回接，请返回旧任务重新取链。")


def _bridge_capture(app, payload, folder_request=None):
    deadline = time.monotonic() + 6
    declined = {"ok": True, "added": 0, "results": [{"ok": False}]}
    items = payload.get("items")
    size, mime = payload.get("expected_size"), payload.get("expected_mime")
    if (not isinstance(items, list) or len(items) != 1 or type(size) is not int or size <= 0
            or not isinstance(mime, str) or not mime or not isinstance(items[0], dict)):
        return declined
    try:
        raw = items[0]
        item = normalize_item({"url": raw.get("url"), "filename": raw.get("filename"), "kind": "http"})
    except ValueError:
        return declined
    ok, _ = app._bridge_precheck(item["url"], item["extra_headers"], expected=(size, mime))
    if not ok:
        return declined
    acknowledged = Future()
    with app._update_lock:
        if app._applying_update or time.monotonic() >= deadline:
            return declined
        app._bridge_queue.put(dict(item, capture_ack=acknowledged, directory_request=folder_request))
    try:
        if acknowledged.result(timeout=max(0, deadline - time.monotonic())):
            return {"ok": True, "added": 1, "results": [{"ok": True}]}
    except TimeoutError:
        acknowledged.cancel()
    return declined


def _bridge_accept(app, detect_kind, payload, folder_request=None):
    """桥接服务收到下载请求（HTTP 线程调用），返回给扩展的响应。

    这里只做校验与轻量预检，真正的任务添加通过队列投递到主线程。
    """
    raw_items = payload.get("items")
    if not isinstance(raw_items, list) or not raw_items:
        return {"ok": False, "added": 0, "results": [],
                "message": "没有可添加的任务"}
    # 仅单个链接（右键场景）做预检，避免批量时逐个探测拖慢
    do_check = (payload.get("skip_check") is not True) and len(raw_items) == 1
    results = []
    if len(raw_items) > 50:
        return {"ok": False, "added": 0, "results": [],
                "error": "每批最多 50 个任务，请拆包提交"}
    for it in raw_items:
        try:
            normalized = normalize_item(it)
        except ValueError as exc:
            results.append({"ok": False, "reason": "invalid_item",
                            "message": str(exc)})
            continue
        url = normalized["url"]
        extra = normalized["extra_headers"]
        info = {}
        if do_check:
            kind = normalized.get("kind") or detect_kind(url)
            if payload.get("defer_precheck") is True and kind == "http":
                normalized["reject_webpage"] = True
            else:
                ok, info = app._bridge_precheck(url, extra)
                if not ok:
                    results.append(info)
                    continue
        if folder_request:
            normalized["directory_request"] = folder_request
        app._bridge_queue.put(normalized)
        results.append({"url": url, "ok": True, "reason": "",
                        "size": info.get("size"),
                        "message": "已提交下载"})
    added = sum(1 for r in results if r.get("ok"))
    return {"ok": True, "added": added, "results": results}


def _bridge_precheck(app, url, extra_headers, expected=None):
    """轻量预检：识别「网页链接」等明显不是文件的目标（尽力而为）。

    返回 (ok, info)：ok=False 时为明确拒绝（info 直接作为给扩展的结果）。
    手动推送的网络错误交给下载器处理。自动接管必须验证浏览器看到的文件大小和类型。
    """
    pure = url.split("?", 1)[0].split("#", 1)[0].lower()
    if expected is None and pure.endswith((".html", ".htm", ".xhtml", ".shtml")):
        return True, {}
    try:
        headers = {"User-Agent": DEFAULT_UA, "Accept": "*/*",
                   "Range": "bytes=0-0"}
        for k, v in (extra_headers or {}).items():
            if str(k).lower() != "range":
                headers[str(k)] = str(v)
        req = urllib.request.Request(url, headers=headers)
        resp = downloader.http_open(req, timeout=3 if expected else 6,
                                    proxy=app._bridge_proxy_cache or None)
        try:
            ctype = (resp.headers.get("Content-Type") or "").lower()
            size = None
            cr = resp.headers.get("Content-Range") or ""
            if "/" in cr:
                tail = cr.rsplit("/", 1)[1].strip()
                if tail.isdigit():
                    size = int(tail)
            if size is None:
                cl = resp.headers.get("Content-Length") or ""
                if cl.isdigit():
                    size = int(cl)
            if expected is not None:
                mime = ctype.split(";", 1)[0].strip()
                encoding = (resp.headers.get("Content-Encoding") or "identity").lower()
                same = ((size, mime) == expected and encoding == "identity" and
                        mime not in ("text/html", "application/xhtml+xml") and
                        (resp.status == 200 or resp.status == 206 and cr == "bytes 0-0/%d" % size))
                return same, {"size": size}
            if "text/html" in ctype or "application/xhtml" in ctype:
                return False, {
                    "url": url, "ok": False, "reason": "looks_like_page",
                    "message": "这像是一个网页（不是文件），已跳过。"
                               "如确认要下载它，请在扩展设置里关闭「安全检查」。",
                }
            return True, {"size": size}
        finally:
            resp.close()
    except Exception:
        return expected is None, {}


def _add_external_items(app, detect_kind, items, *, source='来自浏览器'):
    """在主线程把已准备好的任务加入下载队列。"""
    out = app._default_download_dir()
    try:
        rate = max(0, float(app.rate_var.get()))
    except (TypeError, ValueError):
        rate = 0
    proxy = app.proxy_var.get().strip()
    added = 0
    accepted_captures = []
    for it in items:
        capture = it.get("capture_ack")
        if capture is not None and not capture.set_running_or_notify_cancel():
            continue
        try:
            url = str(it.get("url") or "")
            kind = it.get("kind") or detect_kind(url)
            target = it.get("output_dir") or out   # aria2 RPC 可指定默认目录下的子目录
            task = app._make_task(url, target, app.threads_per_task, rate, kind,
                                   filename=sanitize_filename(it.get("filename")) or None,
                                   proxy=proxy,
                                   extra_headers=it.get("extra_headers"))
            if isinstance(task, DownloadTask):
                task.reject_webpage = it.get("reject_webpage") is True
            if it.get("bridge_id"):
                task._bridge_id_hint = it["bridge_id"]
            if app._should_queue_task(task):
                task.state = "queued"
                app._register_task(task, kind, rate, proxy, queued=True)
            else:
                app._register_task(task, kind, rate, proxy)
                task.start()
            app._log("%s：已添加 %s [%s]" % (source, url, kind.upper()))
            added += 1
            if capture is not None:
                accepted_captures.append(capture)
        except Exception as e:
            if capture is not None:
                capture.set_result(False)
            if isinstance(it, dict) and it.get("bridge_id"):
                app._bridge_tasks.pop(it["bridge_id"], None)   # 拒绝的任务不留占位
            app._log("%s的任务添加失败：%s（%s）"
                      % (source, it.get("url") if isinstance(it, dict) else it, e))
    if added:
        app._save_pending_tasks()
    for capture in accepted_captures:
        capture.set_result(True)
    return added


def _process_bridge_queue(app):
    """处理扩展投递的任务/操作队列 + 刷新桥接状态缓存（主线程）。"""
    app._process_bridge_actions()
    try:
        app._bridge_proxy_cache = app.proxy_var.get().strip()
        # Tk 变量只能在主线程读取；HTTP 线程（桥接 / addUri）只能用这里缓存的值
        app._bridge_default_dir = app._default_download_dir()
        app._bridge_status_cache = {
            "tasks_total": len(app.tasks),
            "tasks_running": app._running_count(),
            "desktop_version": VERSION,
            "extension_version": app._extension_version,
            **native_host.bridge_paths(),
        }
    except Exception:
        pass
    pending = []
    try:
        while True:
            pending.append(app._bridge_queue.get_nowait())
    except queue.Empty:
        pass
    ready = []
    schedule_picker = not app._bridge_folder_items
    for item in pending:
        if (ack := item.pop("reconnect_ack", None)) is not None:
            if ack.set_running_or_notify_cancel():
                token = item.pop("reconnect_token")
                accepted = bool(token == app._reconnect_token and app._browser_reconnect
                                and app._browser_reconnect[1](item))
                ack.set_result(accepted)
            continue
        request = item.pop("directory_request", None)
        if not request:
            ready.append(item)
            continue
        if request in app._bridge_folder_choices:
            target = app._bridge_folder_choices[request]
            if target:
                item["output_dir"] = target
                ready.append(item)
            elif (capture := item.get("capture_ack")) is not None and capture.set_running_or_notify_cancel():
                capture.set_result(False)
            continue
        capture = item.pop("capture_ack", None)
        if capture is not None and not capture.set_running_or_notify_cancel():
            continue
        app._bridge_folder_items.setdefault(request, []).append(item)
        if capture is not None:
            capture.set_result(True)
    if ready:
        app._add_external_items(ready)
    if schedule_picker and app._bridge_folder_items:
        app.after(0, app._choose_bridge_folder)


def _choose_bridge_folder(app):
    request = next(iter(app._bridge_folder_items))
    app.deiconify()
    app.lift()
    target = filedialog.askdirectory(parent=app, title="选择下载保存目录", mustexist=True,
                                     initialdir=app._default_download_dir())
    items = app._bridge_folder_items.pop(request)
    # A submission can arrive in several HTTP batches while the chooser is open.
    if len(app._bridge_folder_choices) >= 128:
        app._bridge_folder_choices.pop(next(iter(app._bridge_folder_choices)))
    app._bridge_folder_choices[request] = target
    if target:
        for item in items:
            item["output_dir"] = target
        app._add_external_items(items)
    else:
        app._log("未选择目录，已取消这批浏览器下载。")
    if app._bridge_folder_items:
        app.after(0, app._choose_bridge_folder)
