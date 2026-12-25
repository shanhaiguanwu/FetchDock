"""Mirror probing prompts and expired-source URL recovery for DownloaderApp."""
import os
import queue
import threading
import time
import urllib.parse
import urllib.request

import tkinter as tk
from tkinter import ttk

from .. import mirror_source
from ..downloader import DownloadTask
from ..formatting import human_size
from ..transfer import redact_log
from ..ui_theme import TextPrompt


def _auto_mirror_enabled(app):
    var = app.__dict__.get("mirror_auto_var")
    if var is None:
        return True
    try:
        return bool(var.get())
    except Exception:
        return True                  # 读不到就按默认开启，不阻断下载


def _current_proxy(app):
    """读取手动测速使用的代理设置。"""
    var = app.__dict__.get("proxy_var")
    if var is None:
        return None
    try:
        return var.get().strip() or None
    except Exception:
        return None


def _on_probe_failed(app, task, exc):
    """探测失败钩子（下载线程调用）：后台测速，结果投递给主线程弹窗。"""
    if not app._mirror_auto or id(task) in app._mirror_prompted:
        return
    attempt = task.attempt_token()
    targets = mirror_source.candidates_for(task.source_url or task.url, task.extra_headers)
    if len(targets) < 2:
        return                        # 无镜像候选：不测速、不弹窗
    app._mirror_prompted.add(id(task))
    proxy = task.proxy

    def work():
        try:
            rows = mirror_source.measure_all(targets, proxy=proxy)
            best = mirror_source.recommend(rows)
            if best:
                app._mirror_queue.put((task, attempt, rows, best))
        except Exception as err:      # 测速异常静默忽略，不影响下载
            app._enqueue_log("镜像测速失败：%s" % err)

    threading.Thread(target=work, daemon=True, name="mirror-probe").start()


def _handle_mirror_prompts(app):
    """主线程消费测速结果并弹窗（一次只弹一个，避免窗口叠加）。"""
    if app._mirror_dialog is not None:
        return
    try:
        task, attempt, rows, best = app._mirror_queue.get_nowait()
    except queue.Empty:
        return
    if app._can_switch_mirror(task, attempt):
        app._prompt_mirror(task, rows, best)


def _can_switch_mirror(app, task, attempt):
    return (task in app.tasks and task.state in ("error", "expired")
            and task.attempt_token() == attempt)


def _prompt_mirror(app, task, rows, best):
    """弹窗展示测速结果，让用户选择镜像或直连。"""
    label = task.filename or os.path.basename(urllib.parse.urlsplit(task.url).path) or "下载任务"
    attempt = task.attempt_token()
    dropped = task.checkpoint_bytes()
    lines = ["任务「%s」探测失败：" % label,
             redact_log(task.error or "原因未知", task.extra_headers), "", "已对以下来源测速：", ""]
    for row in rows:
        if row.get("ok"):
            lines.append("  %-16s 连通   %4d ms   %s/s%s" % (
                row["name"], row.get("ttfb_ms") or 0,
                human_size(row.get("speed") or 0),
                "   ★ 推荐" if row is best else ""))
        else:
            lines.append("  %-16s 失败   %s" % (
                row["name"], row.get("error") or "不可用"))
    lines.append("")
    if dropped > 0:
        lines.append("换源说明：换到镜像后将从头下载，已下载的 %s 将被丢弃。"
                     % human_size(dropped))
    elif task.has_parts():
        lines.append("换源说明：换到镜像后将从头下载，已有断点文件会被清除，字节数未知。")
    else:
        lines.append("换源说明：当前尚无已下载内容，换源无损失。")
    lines.append("镜像文件可能比原站旧（镜像同步有延迟）。")

    def choose(choice):
        if choice == "mirror" and app._can_switch_mirror(task, attempt):
            app._switch_to_mirror(task, best["url"])

    app._ask_mirror_choice("\n".join(lines), choose)


def _ask_mirror_choice(app, text, choose):
    """弹窗使用回调，保持队列与浏览器桥接的定时处理。"""
    dialog = tk.Toplevel(app)
    app._mirror_dialog = dialog
    dialog.title("网络质量检测")
    dialog.transient(app)
    app._paint(dialog, "popover")
    dialog.resizable(False, False)
    frame = ttk.Frame(dialog, padding=(18, 14))
    frame.pack(fill="both", expand=True)
    app._note(frame, text, width=520)
    box = ttk.Frame(frame)
    box.pack(fill="x", pady=(14, 0))

    def pick(value):
        dialog.destroy()
        choose(value)

    def closed(event):
        if event.widget is dialog:
            app._mirror_dialog = None

    ttk.Button(box, text="使用镜像（重下）", style="Primary.TButton",
               command=lambda: pick("mirror")).pack(side="right")
    ttk.Button(box, text="保持直连",
               command=lambda: pick("direct")).pack(side="right", padx=(0, 8))
    ttk.Button(box, text="取消",
               command=lambda: pick("cancel")).pack(side="right", padx=(0, 8))
    dialog.protocol("WM_DELETE_WINDOW", lambda: pick("cancel"))
    dialog.bind("<Destroy>", closed)


def _switch_to_mirror(app, show_message, task, url):
    """将待校验的换源请求交给普通队列调度。"""
    try:
        task.switch_source(url)
    except (ValueError, RuntimeError) as exc:
        show_message(app, "无法换源", str(exc))
        return
    app._log("已选择镜像，将在校验通过后重新下载：%s" % redact_log(url))
    task.state = "queued"
    app._save_pending_tasks()
    app._try_start_queued()


def _start_manual_speed_test(app):
    """对内置镜像入口与当前直连各测一次（与具体任务无关）。"""
    if app._mirror_measuring:
        return
    app._mirror_measuring = True
    app.mirror_test_button.configure(state="disabled", text="测速中…")
    app.mirror_result_var.set("正在测速，请稍候…")
    proxy = app._current_proxy()
    targets = [{"name": "直连", "url": "https://huggingface.co/gpt2/resolve/main/config.json",
                "mirror": False}]
    for host, entries in mirror_source.MIRROR_MAP.items():
        for name, _transform, arg in entries:
            probe = arg if str(arg).startswith("http") else "https://%s/gpt2/resolve/main/config.json" % arg
            if not any(row["url"] == probe for row in targets):
                targets.append({"name": name, "url": probe, "mirror": True})
    targets = targets[:mirror_source.MAX_CANDIDATES]

    def work():
        try:
            rows = mirror_source.measure_all(targets, proxy=proxy)
            app.after(0, lambda: app._finish_manual_speed_test(rows))
        except Exception as err:
            app.after(0, lambda: app._finish_manual_speed_test(
                [], error=str(err)))

    threading.Thread(target=work, daemon=True, name="mirror-manual").start()


def _finish_manual_speed_test(app, rows, error=''):
    app._mirror_measuring = False
    button = getattr(app, "mirror_test_button", None)
    if button is not None:
        button.configure(state="normal", text="立即测速")
    if error:
        app.mirror_result_var.set("测速失败：%s" % error)
        return
    app._mirror_result = {
        "time": time.strftime("%Y-%m-%d %H:%M"),
        "rows": [{"name": row.get("name", ""),
                  "ok": bool(row.get("ok")),
                  "ttfb_ms": int(row.get("ttfb_ms") or 0),
                  "speed": float(row.get("speed") or 0.0),
                  "error": str(row.get("error") or "")[:80]}
                 for row in rows],
    }
    app._render_mirror_result()
    app._save_settings()


def _render_mirror_result(app):
    """把最近一次测速结果渲染成文本（不含任何用户链接或凭据）。"""
    var = getattr(app, "mirror_result_var", None)
    if var is None:
        return
    data = app._mirror_result
    if not data or not data.get("rows"):
        var.set("尚未测速。点击「立即测速」查看当前网络下各来源的连通性与速度。")
        return
    lines = ["最近一次测速（%s）" % data.get("time", "未知")]
    for row in data["rows"][:mirror_source.MAX_CANDIDATES]:
        if row.get("ok"):
            lines.append("  %-16s 连通   %4d ms   %s/s" % (
                row["name"], row.get("ttfb_ms") or 0,
                human_size(row.get("speed") or 0)))
        else:
            lines.append("  %-16s 失败   %s" % (
                row["name"], row.get("error") or "不可用"))
    var.set("\n".join(lines))


def _clear_mirror_result(app):
    app._mirror_result = None
    app._render_mirror_result()
    app._save_settings()


def _handle_expired_tasks(app):
    """轮询发现「源已过期」的任务时弹一次换址提示（不重复打扰）。"""
    prompted = app.__dict__.get("_expired_prompted")
    if prompted is None:
        prompted = set()
        app.__dict__["_expired_prompted"] = prompted
    prompted.intersection_update(id(task) for task in app.tasks)
    for task in app.tasks:
        if task.state == "expired":
            if id(task) not in prompted:
                prompted.add(id(task))
                app._prompt_new_url(task)
        else:
            prompted.discard(id(task))


def _prompt_new_url(app, task):
    """弹窗让用户粘贴新的下载地址（可被测试替换）。"""
    label = task.filename or os.path.basename(task.url) or task.url
    url = TextPrompt(
        "下载源已过期",
        "任务「%s」的下载源已过期：\n%s\n\n"
        "已下载的内容不会丢失。\n"
        "粘贴新的下载地址后将自动从断点继续：\n"
        "点“取消”可稍后把指针移到该行，点“更换地址”手动处理"
        % (label, task.error or ""),
        parent=app, alternate=app._browser_reconnect_action(task)).result
    if url and task in app.tasks:
        app._supply_new_url(task, url.strip())


def _supply_new_url(app, show_message, task, url):
    """把新地址交给任务并（受并行上限约束地）恢复下载。"""
    if not url.startswith(("http://", "https://")):
        show_message(app, "地址无效", "请输入以 http:// 或 https:// 开头的下载地址。")
        return
    if isinstance(task, DownloadTask):
        try:
            task.replace_url(url)
        except ValueError as exc:
            show_message(app, "地址无效", str(exc))
            return
        task.prepare_for_restart()
    else:
        task.url = url
    task.error = None
    app._log("已提供新的下载地址，将从断点继续: %s" % url)
    if app._running_count() >= app.max_concurrent:
        task.state = "queued"
        app._log("并行任务已达上限（%d），该任务将排队等待。" % app.max_concurrent)
    else:
        task.state = "idle"
        task.start()
    app._save_pending_tasks()
