"""Task registration, persistence, queue limits and task controls for DownloaderApp."""
import json
import os
import secrets
import sqlite3
import time
import urllib.parse
import urllib.request
from tkinter import filedialog, ttk

import tkinter as tk

from ..downloader import DownloadTask, infer_filename, make_command_refresh
from ..formatting import in_progress
from ..proxy_detect import DIRECT, parse_proxy_config, valid_proxy_url
from ..task_factory import build_task
from ..transfer import normalize_item
from .common import CANCELLABLE_STATES, PendingTask, download_limit
from .dialogs import TextPrompt, _titlebar


def _on_proxy_change(app, *_args):
    app._refresh_proxy_hint()


def _refresh_proxy_hint(app):
    """显示当前代理设置的实际生效方式：跟随系统、直连或显式代理。"""
    try:
        if getattr(app, "_proxy_ui_custom", False):
            custom = app.__dict__.get("proxy_custom_var")
            if custom is None or not valid_proxy_url(custom.get()):
                app.proxy_hint_var.set("请输入自定义代理地址（以 http://、https:// 或 socks5:// 开头）")
                return
        setting = parse_proxy_config(app.proxy_var.get())
        if setting == DIRECT:
            app.proxy_hint_var.set("(直连：不使用任何代理)")
            return
        if setting:
            app.proxy_hint_var.set("(使用代理 %s)" % setting)
            return
        proxies = urllib.request.getproxies()
        p = proxies.get("https") or proxies.get("http") or ""
        app.proxy_hint_var.set(
            "(跟随系统 %s)" % p if p else "(跟随系统：未检测到系统代理，将直接连接)")
    except Exception:
        app.proxy_hint_var.set("")


def _log_proxy_status(app):
    """启动时把「实际走不走代理」写进日志，避免代理设置被误解。"""
    try:
        setting = parse_proxy_config(app.proxy_var.get())
        if setting == DIRECT:
            app._log("网络代理：不使用代理（直连）")
        elif setting:
            app._log("网络代理：已手动设置 %s" % setting)
        else:
            proxies = urllib.request.getproxies()
            p = proxies.get("https") or proxies.get("http") or ""
            if p:
                app._log("网络代理：未填写，正在跟随系统环境变量代理 %s"
                         "（想强制直连，请在代理设置中选择“不使用代理（直连）”）" % p)
            else:
                app._log("网络代理：直连（未使用代理）")
    except Exception:
        pass


def _remember_download_dir(app, *_args):
    if not app._updating_task_directory:
        app._download_dir = app.dir_var.get()


def _choose_dir(app):
    d = filedialog.askdirectory(parent=app, title="选择保存目录",
                                 initialdir=app.dir_var.get() or os.path.expanduser("~"))
    if d:
        app.dir_var.set(d)
        app._save_settings()


def _open_dir(app):
    d = app.dir_var.get()
    if d and os.path.isdir(d):
        app._open_path(d)


def _add_task(app, show_message, detect_kind):
    url = app.url_var.get().strip()
    if not url:
        show_message(app, "提示", "请输入下载地址。")
        return
    out = app.dir_var.get().strip()
    if not out:
        out = os.path.join(os.path.expanduser("~"), "Downloads")
    try:
        rate = max(0, float(app.rate_var.get()))
    except (TypeError, ValueError):
        rate = 0
    proxy = app.proxy_var.get().strip()

    kind = detect_kind(url)
    task = app._make_task(url, out, app.threads_per_task, rate, kind, proxy=proxy)
    if app._should_queue_task(task):
        task.state = "queued"
        app._register_task(task, kind, rate, proxy, queued=True)
        app._log("已加入队列: %s [%s]" % (url, kind.upper()))
    else:
        app._register_task(task, kind, rate, proxy)
        app._log("添加任务: %s [%s]" % (url, kind.upper()))
        task.start()
    app._save_pending_tasks()
    app._save_settings()


def _make_task(app, url, out, threads, rate, kind, filename=None, proxy='', extra_headers=None, source_url=None):
    """按任务类型构造下载器，供新建与恢复共用。"""
    return build_task(url, out, threads, rate, kind, proxy,
                      refresh=app._refresh_hook(), on_log=app._enqueue_log,
                      filename=filename, extra_headers=extra_headers,
                      source_url=source_url, on_state=app._enqueue_state,
                      on_probe_failed=app._on_probe_failed)


def _register_task(app, task, kind, rate, proxy='', restored=False, queued=False):
    app.tasks.append(task)
    bridge_id = getattr(task, "_bridge_id_hint", None) or secrets.token_hex(6)
    while bridge_id in app._bridge_tasks and not isinstance(app._bridge_tasks[bridge_id], PendingTask):
        bridge_id = secrets.token_hex(6)
    app._bridge_ids[id(task)] = bridge_id
    app._bridge_tasks[bridge_id] = task      # 替换 addUri 时登记的占位
    label = task.filename or os.path.basename(task.url)
    if restored:
        state = "已暂停"
    elif queued:
        state = "排队中"
    else:
        state = "排队"
    item = app.tree.insert("", "end", values=(label, state, "-", "-", "0%"))
    app.task_rows[id(task)] = item
    app._row_meta[item] = ("", 0.0)
    app._row_values.pop(item, None)
    app.task_options[id(task)] = {"kind": kind, "rate": rate, "proxy": proxy}
    app.empty_panel.place_forget()
    app.queue_var.set("%d 个任务 / %d 项进行中" % (len(app.tasks), app._in_progress_count()))
    if app._queue_filter != "all":
        app._apply_queue_filter()
    if not app.tree.selection():
        app.tree.selection_set(item)
        app.tree.focus(item)
        app.selected = item
    app._queue_overlay.redraw()


def _restore_tasks(app, load_tasks, detect_kind):
    """把上次未完成的任务放回列表；仅在用户点击“继续”后联网。"""
    restored = 0
    for record in load_tasks():
        try:
            url = str(record["url"])
            out = str(record["output_dir"])
            kind = record.get("kind") or detect_kind(url)
            threads = max(1, min(64, int(record.get("threads", 8))))
            rate = max(0, float(record.get("rate", 0)))
            proxy = str(record.get("proxy", "") or "")
            extra = record.get("extra_headers")
            if not isinstance(extra, dict):
                extra = None
            task = app._make_task(url, out, threads, rate, kind,
                                   filename=record.get("filename") or None,
                                   proxy=proxy, extra_headers=extra,
                                   source_url=record.get("source_url"))
            if isinstance(task, DownloadTask):
                task.set_thread_limit(threads)
                task.reject_webpage = record.get("reject_webpage") is True
                if record.get("pending_url"):
                    headers = record.get("pending_browser_headers")
                    if headers is not None:
                        try:
                            headers = normalize_item({"url": record["pending_url"], "headers": headers})["extra_headers"]
                        except ValueError:
                            headers = None
                    if headers is not None or "pending_browser_headers" not in record:
                        task.replace_url(record["pending_url"], browser_headers=headers)
                if record.get("pending_mirror_url") and record["pending_mirror_url"] != url:
                    task.switch_source(record["pending_mirror_url"])
            # 新建对象没有工作线程；标为暂停，让 resume() 重建工作线程。
            task.state = "paused"
            task.total = record.get("total")
            task.final_path = (os.path.join(out, task.filename)
                               if task.filename else None)
            app._register_task(task, kind, rate, proxy=proxy, restored=True)
            restored += 1
        except (KeyError, TypeError, ValueError):
            continue
    if restored:
        app._log("已恢复 %d 个未完成任务；选中后点击“继续”即可断点续传。" % restored)


def _read_checkpoint_meta(path):
    try:
        with open(path, "r", encoding="utf-8") as f:
            meta = json.load(f)
        url, filename, total = str(meta["url"]), str(meta["filename"]), int(meta["total"])
        threads = max(1, min(64, int(meta.get("threads", 8))))
        if not url.startswith(("http://", "https://")) or not filename or total <= 0:
            raise ValueError("缺少有效的 URL、文件名或文件大小")
        return meta, url, filename, total, threads
    except (OSError, TypeError, ValueError, KeyError, json.JSONDecodeError) as e:
        raise ValueError(str(e)) from e


def _import_checkpoint_file(app, show_message, path):
    """从 HTTP 下载器生成的 .tdm.json 元数据导入一项断点任务。"""
    try:
        meta, url, filename, total, threads = _read_checkpoint_meta(path)
    except ValueError as e:
        show_message(app, "无法恢复任务", "这不是有效的 .tdm.json 断点文件：\n%s" % e)
        return None
    output_dir = os.path.dirname(path)
    for existing in app.tasks:
        if (existing.url == url and existing.output_dir == output_dir
                and existing.filename == filename):
            show_message(app, "任务已存在", "该断点任务已经在列表中。")
            return existing
    proxy = app.proxy_var.get().strip()
    task = app._make_task(url, output_dir, threads, 0, "http", filename=filename,
                           proxy=proxy, source_url=meta.get("source_url"))
    task.total = total
    task.final_path = os.path.join(output_dir, filename)
    task.restore_transfer_mode(use_range=bool(meta.get("use_range", True)),
                               degraded=bool(meta.get("degraded", False)))
    task.state = "paused"
    app._register_task(task, "http", 0, proxy=proxy, restored=True)
    app._save_pending_tasks()
    app._log("已导入断点任务: %s；选中后点击“继续”即可恢复。" % filename)
    return task


def _import_resume_meta(app, show_message):
    """手动选择 .tdm.json 断点文件并放回队列（扫描列表的兜底入口）。"""
    path = filedialog.askopenfilename(
        title="选择断点任务元数据文件",
        initialdir=app.dir_var.get() or os.path.expanduser("~"),
        filetypes=[("TDM 断点任务", "*.tdm.json"), ("JSON 文件", "*.json"),
                   ("所有文件", "*.*")])
    if not path:
        return None
    return _import_checkpoint_file(app, show_message, path)


def _remember_completed_task(app, task):
    if task.state != "done":
        return
    options = app.task_options[id(task)]
    if options.get("history_added"):
        return
    completed_at = time.time()
    for output in getattr(task, "output_files", ()) or (task.final_path,):
        path = os.path.abspath(output) if output else None
        folder = os.path.dirname(path) if path else os.path.abspath(task.output_dir)
        name = os.path.basename(path) if path else task.filename or infer_filename(task.url)
        app._pending_history.append((name, folder, path, completed_at))
    options["history_added"] = True


def _save_completed_history(app):
    pending = app.__dict__.get("_pending_history")
    if not pending:
        return
    try:
        app.download_history.add(pending)
    except (OSError, sqlite3.Error) as error:
        if not app._history_save_failed:
            app._log("无法保存下载历史，将重试：%s" % error)
        app._history_save_failed = True
        return
    pending.clear()
    app._history_save_failed = False
    if app._history_window is not None and app._history_window.winfo_exists():
        app._history_window.refresh()


def _save_pending_tasks(app, save_tasks, detect_kind):
    """保存可继续的任务，并把已完成的任务写入下载历史。"""
    records = []
    for task in app.tasks:
        is_http = isinstance(task, DownloadTask)
        # HTTP 换源同时修改地址和请求头，保存时读取同一份持锁快照。
        snapshot = task.persistence_snapshot() if is_http else None
        state = snapshot["state"] if snapshot is not None else task.state
        if state == "done":
            app._remember_completed_task(task)
            continue
        if state == "cancelled":
            continue
        options = app.task_options.get(id(task), {})
        if snapshot is not None:
            url = snapshot["url"]
            rec = {
                "url": url,
                "output_dir": snapshot["output_dir"],
                "kind": options.get("kind", detect_kind(url)),
                "threads": snapshot["threads"],
                "rate": options.get("rate", 0),
                "proxy": options.get("proxy", ""),
                "filename": snapshot["filename"],
                "total": snapshot["total"],
            }
            if snapshot["extra_headers"]:
                rec["extra_headers"] = dict(snapshot["extra_headers"])
            if snapshot["reject_webpage"]:
                rec["reject_webpage"] = True
            if snapshot["source_url"]:
                rec["source_url"] = snapshot["source_url"]
            if snapshot["pending_url"]:
                rec["pending_url"] = snapshot["pending_url"]
                if snapshot["pending_browser_headers"] is not None:
                    rec["pending_browser_headers"] = dict(snapshot["pending_browser_headers"])
            if snapshot["pending_mirror_url"]:
                rec["pending_mirror_url"] = snapshot["pending_mirror_url"]
        else:
            rec = {
                "url": task.url,
                "output_dir": task.output_dir,
                "kind": options.get("kind", detect_kind(task.url)),
                "threads": getattr(task, "threads", getattr(task, "max_workers", 8)),
                "rate": options.get("rate", 0),
                "proxy": options.get("proxy", ""),
                "filename": task.filename or "",
                "total": getattr(task, "total", getattr(task, "_total", None)),
            }
            extra = getattr(task, "extra_headers", None)
            if extra:
                rec["extra_headers"] = dict(extra)
        records.append(rec)
    app._save_completed_history()
    save_tasks(records)


def _in_progress_count(app):
    return sum(1 for task in app.tasks if in_progress(task.state))


def _running_count(app):
    """占用并行槽位的任务数（含刚启动、状态尚未转换的任务——防并发竞态）。"""
    return sum(1 for t in app.tasks
               if t.state in ("idle", "probing", "running", "merging"))


def _waiting_for_removed_http_task(app, task):
    if not isinstance(task, DownloadTask):
        return False
    directory = os.path.normcase(os.path.abspath(task.output_dir))
    urls = {task.url, task.source_url} - {None}
    for previous in app._removed_http_tasks:
        if (not previous.has_live_worker()
                or os.path.normcase(os.path.abspath(previous.output_dir)) != directory):
            continue
        if urls.intersection((previous.url, previous.source_url)):
            return True
        if task.filename and task.filename.casefold() == previous.filename.casefold():
            return True
    return False


def _should_queue_task(app, task):
    return (app._queue_drag_point is not None or app._running_count() >= app.max_concurrent
            or any(previous.state == "queued" for previous in app.tasks)
            or app._waiting_for_removed_http_task(task))


def _try_start_queued(app):
    """按顺序启动排队任务，直到填满并行上限。"""
    app._removed_http_tasks[:] = [task for task in app._removed_http_tasks if task.has_live_worker()]
    if app._queue_drag_point is not None:
        return
    for t in app.tasks:
        if t.state != "queued":
            continue
        if app._running_count() >= app.max_concurrent or app._waiting_for_removed_http_task(t):
            break
        t.state = "idle"
        t.error = None
        t.start()


def _on_download_limits_change(app, *_trace_args):
    try:
        thread_input = app.getvar(str(app.threads_var))
        task_input = app.getvar(str(app.max_tasks_var))
    except tk.TclError:
        return
    threads = download_limit(thread_input, app.threads_per_task, 64)
    max_tasks = download_limit(task_input, app.max_concurrent, 16)
    threads_changed = threads != app.threads_per_task
    max_changed = max_tasks != app.max_concurrent
    app.threads_per_task = threads
    app.max_concurrent = max_tasks
    if threads_changed:
        for task in app.tasks:
            if task.state != "done":
                task.set_thread_limit(threads)
        app._save_pending_tasks()
    if max_changed:
        app._try_start_queued()
    if threads_changed or max_changed:
        app._save_settings()


def _commit_download_limits(app, event=None):
    edited = str(event.widget.cget("textvariable")) if event is not None else None
    for variable, value in ((app.threads_var, app.threads_per_task),
                            (app.max_tasks_var, app.max_concurrent)):
        name = str(variable)
        if (edited is None or edited == name) and str(app.getvar(name)) != str(value):
            variable.set(value)


def _selected_task(app):
    if app.selected is None:
        return None
    for t in app.tasks:
        if app.task_rows.get(id(t)) == app.selected:
            return t
    return None


def _toggle_download(app, show_message, action):
    task = app._selected_task()
    state = task.state if task else None
    if action and action == app._download_action(task, state):
        if action == "play":
            if app._waiting_for_removed_http_task(task):
                show_message(app, "正在保存断点", "请等上一项下载停止后再继续。")
                return
            if app._running_count() >= app.max_concurrent:
                show_message(app, "已达并行上限", "请等待正在进行的任务结束，或调高「同时下载」。")
                return
            task.resume()
        elif state == "queued":
            task.state = "paused"
        else:
            task.pause()
        app._save_pending_tasks()
    app._sync_row_actions()


def _replace_url(app, show_message):
    """更新失败/暂停 HTTP 任务的地址，同时保留已有分片。"""
    task = app._selected_task()
    if not isinstance(task, DownloadTask):
        show_message(app, "无法更换地址", "请先选择一个 HTTP/HTTPS 下载任务。")
        return
    if task.state in ("running", "probing", "merging"):
        show_message(app, "请先暂停", "请先暂停该任务，再更换下载地址。")
        return
    url = TextPrompt(
        "更换下载地址", "粘贴新的 HTTP/HTTPS 下载地址：",
        initialvalue=task.url, parent=app,
        alternate=app._browser_reconnect_action(task)).result
    if url is None:
        return
    url = url.strip()
    if not url.startswith(("http://", "https://")):
        show_message(app, "地址无效", "请输入以 http:// 或 https:// 开头的下载地址。")
        return
    try:
        task.replace_url(url)
    except ValueError as exc:
        show_message(app, "地址无效", str(exc))
        return
    task.error = None
    if task.state in ("error", "expired"):
        task.state = "paused"
    app._save_pending_tasks()
    app._log("已保存候选地址；点击“继续”后校验并恢复，原有分片将保留。")


def _browser_reconnect_action(app, task):
    if isinstance(task, DownloadTask) and task.state in ("paused", "expired", "error"):
        return "从浏览器重新取链", lambda: app._begin_browser_reconnect(task)
    return None


def _begin_browser_reconnect(app, show_message, task):
    if app.bridge is None:
        show_message(app, "浏览器增强未开启", "请在侧边栏「浏览器增强」开启连接后再取链。")
        return
    if app._browser_reconnect is not None:
        app._browser_reconnect[0].lift()
        return

    attempt = task.attempt_token()

    def available():
        return (task in app.tasks and task.state in ("paused", "expired", "error")
                and task.attempt_token() == attempt)

    if not available():
        return
    dialog = tk.Toplevel(app)
    dialog.title("从浏览器重新取链")
    dialog.transient(app)
    app._paint(dialog, "popover")
    dialog.minsize(460, 172)
    dialog.resizable(False, False)
    if os.name == "nt":
        dialog.after_idle(lambda: _titlebar(dialog, app.theme_mode))
    frame = ttk.Frame(dialog, padding=18)
    frame.pack(fill="both", expand=True)
    name = task.filename or infer_filename(task.url)
    ttk.Label(frame, text=name, style="Section.TLabel", wraplength=440).pack(anchor="w")
    status = tk.StringVar(dialog, value="在 FetchDock 浏览器扩展里重新取链。\n只推送这个文件，再回到这里确认。")
    ttk.Label(frame, textvariable=status, wraplength=424, justify="left",
              style="Muted.TLabel").pack(anchor="w", pady=(8, 14))
    buttons = ttk.Frame(frame)
    buttons.pack(fill="x")
    candidate = None

    def confirm():
        if candidate is None or not available():
            status.set("任务状态已变化，请重新选择要回接的任务。")
            accept.state(["disabled"])
            return
        try:
            task.replace_url(candidate["url"], browser_headers=candidate["extra_headers"])
        except ValueError as error:
            status.set(str(error))
            return
        task.state = "queued"
        task.error = None
        app._save_pending_tasks()
        dialog.destroy()
        app._log("已收到浏览器的新地址，将先校验文件，再从断点继续。")
        app._try_start_queued()

    accept = ttk.Button(buttons, text="校验并继续", style="Primary.TButton", command=confirm)
    accept.state(["disabled"])
    accept.pack(side="right")
    cancel = ttk.Button(buttons, text="取消", command=dialog.destroy)
    cancel.pack(side="right", padx=(0, 8))
    cancel.focus_set()
    dialog.bind("<Escape>", lambda _event: dialog.destroy())

    def receive(item):
        nonlocal candidate
        if not available():
            status.set("旧任务已变化，请关闭窗口后重试。")
            app._reconnect_token = None
            return False
        candidate = item
        app._reconnect_token = None
        filename = item["filename"] or infer_filename(item["url"])
        host = urllib.parse.urlsplit(item["url"]).hostname
        status.set("浏览器已推送「%s」\n来源 %s\n确认后，FetchDock 会先核对新链接和已有分片。" % (filename, host))
        accept.state(["!disabled"])
        dialog.lift()
        return True

    def closed(event):
        if event.widget is dialog:
            app._browser_reconnect = app._reconnect_token = None

    dialog.bind("<Destroy>", closed)
    app._browser_reconnect = (dialog, receive)
    app._reconnect_token = secrets.token_hex(16)


def _confirm_queue_action(app, ask_yes_no, title, message):
    app._hide_tip()
    return ask_yes_no(app, title, message, ok="确认", cancel="取消", destructive=True)


def _cancel(app):
    task = app._selected_task()
    if task is None or task.state not in CANCELLABLE_STATES:
        return
    label = app.tree.set(app.task_rows[id(task)], "name")
    message = "取消「%s」的下载？\n\n任务会保留在队列中。" % label
    if isinstance(task, DownloadTask):
        message += "\n未完成的下载数据和断点记录将被清除。"
    if not app._confirm_queue_action("取消下载", message):
        return
    if id(task) in app.task_rows and task.state in CANCELLABLE_STATES:
        task.cancel()
        app._save_pending_tasks()
        app._sync_row_actions()


def _remove_task(app, show_message):
    task = app._selected_task()
    if task is None or task.state == "merging":
        return
    row = app.task_rows[id(task)]
    label = app.tree.set(row, "name")
    if not app._confirm_queue_action(
        "删除下载任务",
        "从下载队列删除「%s」？\n\n仍在下载的任务将停止，已保存的文件会保留。" % label,
    ):
        return
    task_id = id(task)
    if task_id not in app.task_rows:
        return
    if task.state == "merging":
        show_message(app, "正在合并", "请在文件合并完成后删除此任务。")
        return
    if task.state not in ("done", "cancelled"):
        if isinstance(task, DownloadTask):
            task.cancel(keep_parts=True)
        else:
            task.cancel()
    if isinstance(task, DownloadTask) and task.has_live_worker():
        app._removed_http_tasks.append(task)

    next_row = app.tree.next(row) or app.tree.prev(row)
    if app._hover_item == row:
        app._hover_item = None
    app._remember_completed_task(task)
    app.tasks.remove(task)
    app.task_rows.pop(task_id)
    app.task_options.pop(task_id)
    app._row_values.pop(row, None)
    app._row_meta.pop(row, None)
    app._bridge_tasks.pop(app._bridge_ids.pop(task_id, None), None)
    app.tree.delete(row)
    if next_row and not app.tree.selection():
        app.tree.selection_set(next_row)
        app.tree.focus(next_row)
    if not app.tasks:
        app.empty_panel.place(relx=0.5, rely=0.5, anchor="center")
    app._save_pending_tasks()
    app._on_select(None)
    app._queue_overlay.redraw()


def _refresh_hook(app):
    """返回续链回调：过期时执行界面上配置的续链命令。

    命令在调用时才读取（随改随生效），输出最后一行为新的下载地址。
    """
    def _hook(old_url):
        cmd = app._refresh_command
        if not cmd:
            return None
        return make_command_refresh(cmd)(old_url)
    return _hook


def _show_refresh_help(app):
    app._open_settings("proxy")
