"""Settings sub-pages hosted in the main area of the desktop window."""
import os
import queue
import sys
import threading
import time

import tkinter as tk
from tkinter import filedialog, ttk

from .app_config import (
    build_refresh_command,
    refresh_cmd_from_config,
    refresh_cmd_status,
)

from . import checkpoint_scanner as scanner
from .formatting import human_size
from .ui.widgets import Scrollbar


def build_pages(app):
    """Create every settings page inside app._page_host and register it in app._pages."""
    specs = [
        ("resume", "恢复断点任务",
         "把以前保存的 .tdm.json 断点任务放回队列，选中后点“继续”即从断点接着下。", page_resume),
        ("proxy", "代理与自动续链", "设置下载代理，以及下载源过期时自动换取新地址的命令。", page_proxy),
        ("mirror", "镜像测速",
         "下载源探测失败时，自动对直连和可用镜像测速，并在有更快来源时询问是否换源。", page_mirror),
        ("theme", "主题", "窗口有深色和浅色两套主题，切换后立即生效。", page_theme),
        ("bridge", "浏览器增强", "开启后，FetchDock 扩展可发送右键下载、网盘和自动接管的任务。",
         page_bridge),
        ("bridge_help", "安装说明", "在 Edge / Chrome 中加载扩展，并连接到本机下载器。", page_bridge_help),
        ("tls", "TLS 指纹伪装", "启用后使用 curl_cffi 模拟浏览器 TLS 指纹；组件不可用时会自动关闭。",
         page_tls),
    ]
    if getattr(sys, "frozen", False):
        specs.append(("version", "版本", "检查更新，并管理更新凭据。", page_version))
    for key, title, description, build in specs:
        page = ttk.Frame(app._page_host, style="Page.TFrame")
        page.grid(row=0, column=0, sticky="nsew")
        page.columnconfigure(0, minsize=608)      # one content measure for every page
        head = ttk.Frame(page, style="Page.TFrame")
        head.grid(row=0, column=0, sticky="w", pady=(0, 16))
        ttk.Label(head, text=title, style="Page.Heading.TLabel").pack(anchor="w")
        app._note(head, description, width=560, style="Page.Muted.TLabel", pady=(6, 0))
        card = ttk.Frame(page, style="Card.TFrame", padding=24)
        card.grid(row=1, column=0, sticky="ew")
        build(app, card)
        app._pages[key] = page


def page_resume(app, page):
    app._resume_candidates = []
    app._resume_scan_queue = queue.Queue()
    app._resume_scan_running = False
    app._resume_scan_pending = False
    app._resume_scan_generation = 0
    app._resume_scan_poll_job = None
    app._resume_list_frame = None
    app._resume_canvas = None

    actions = ttk.Frame(page)
    actions.pack(fill="x")
    app.resume_scan_button = ttk.Button(actions, text="重新扫描", style="Primary.TButton",
                                        command=lambda: app._scan_resume_checkpoints(True))
    app.resume_scan_button.pack(side="left")
    ttk.Button(actions, text="选择断点文件", style="Outline.TButton",
               command=app._import_resume_meta).pack(side="left", padx=(8, 0))

    app.resume_scan_status_var = tk.StringVar(value="正在扫描本机的断点任务…")
    ttk.Label(page, textvariable=app.resume_scan_status_var, wraplength=560, justify="left",
              style="Muted.Small.TLabel").pack(anchor="w", pady=(10, 8))

    host = ttk.Frame(page, style="TableInCard.TFrame", padding=4)
    host.pack(fill="x")
    canvas = app._paint(tk.Canvas(host, highlightthickness=0, bd=0, height=64), "card")
    scrollbar = Scrollbar(host, orient="vertical", command=canvas.yview)
    canvas.configure(yscrollcommand=scrollbar.set)
    inner = ttk.Frame(canvas)
    window = canvas.create_window((0, 0), window=inner, anchor="nw")
    inner.bind("<Configure>", lambda _event: canvas.configure(scrollregion=canvas.bbox("all")))
    canvas.bind("<Configure>", lambda event: canvas.itemconfigure(window, width=event.width))
    canvas.pack(side="left", fill="both", expand=True)
    scrollbar.pack(side="right", fill="y")
    app._resume_list_frame = inner
    app._resume_canvas = canvas
    render_resume_checkpoints(app)
    app.after_idle(lambda: app._scan_resume_checkpoints(False))


def _resume_task_snapshot(task):
    try:
        return {
            "state": getattr(task, "state", None),
            "url": getattr(task, "url", None),
            "output_dir": getattr(task, "output_dir", None),
            "filename": getattr(task, "filename", None),
            "final_path": getattr(task, "final_path", None),
        }
    except Exception:
        return None


def _resume_scan_args(app, load_tasks, app_data_dir):
    queue_tasks = []
    for task in list(getattr(app, "tasks", ()) or ()):
        snapshot = _resume_task_snapshot(task)
        if snapshot is not None:
            queue_tasks.append(snapshot)
    try:
        task_records = list(load_tasks() or ()) if callable(load_tasks) else []
    except Exception:
        task_records = []
    scan_dirs = []
    try:
        default_dir = app._default_download_dir()
    except Exception:
        default_dir = ""
    try:
        current_dir = getattr(app, "_download_dir", "") or ""
        if not current_dir:
            var = getattr(app, "dir_var", None)
            current_dir = var.get() if var is not None else ""
    except Exception:
        current_dir = ""
    if not default_dir:
        default_dir = current_dir or os.path.join(os.path.expanduser("~"), "Downloads")
    if current_dir:
        scan_dirs.append(current_dir)
    history = getattr(app, "download_history", None)
    history_path = getattr(history, "path", None)
    if history_path is None and app_data_dir:
        history_path = os.path.join(app_data_dir, "history.sqlite3")
    return {"queue_tasks": queue_tasks, "task_records": task_records,
            "scan_dirs": scan_dirs, "default_dir": default_dir,
            "history_path": history_path}


def start_resume_scan(app, load_tasks, app_data_dir, manual=False):
    """后台扫描本机可恢复断点任务；完成后由主线程轮询渲染。"""
    scan_queue = getattr(app, "_resume_scan_queue", None)
    if scan_queue is None:
        return
    if getattr(app, "_resume_scan_running", False):
        if manual:
            app._resume_scan_pending = True
        return
    args = _resume_scan_args(app, load_tasks, app_data_dir)
    app._resume_scan_loader = load_tasks
    app._resume_scan_data_dir = app_data_dir
    app._resume_scan_running = True
    app._resume_scan_pending = False
    generation = int(getattr(app, "_resume_scan_generation", 0)) + 1
    app._resume_scan_generation = generation
    status_var = getattr(app, "resume_scan_status_var", None)
    if status_var is not None:
        status_var.set("正在扫描本机的断点任务…")
    button = getattr(app, "resume_scan_button", None)
    if button is not None:
        try:
            button.state(["disabled"])
        except tk.TclError:
            pass

    def work():
        try:
            candidates = scanner.scan_checkpoints(**args)
            scan_queue.put(("ok", generation, candidates))
        except Exception as error:      # 扫描失败不应影响界面
            scan_queue.put(("error", generation, str(error)))

    app._resume_scan_thread = threading.Thread(target=work, daemon=True, name="resume-scan")
    app._resume_scan_thread.start()
    if getattr(app, "_resume_scan_poll_job", None) is None:
        app._resume_scan_poll_job = app.after(60, lambda: poll_resume_scan(app))


def poll_resume_scan(app):
    app._resume_scan_poll_job = None
    scan_queue = getattr(app, "_resume_scan_queue", None)
    if scan_queue is None:
        return
    try:
        outcome, generation, payload = scan_queue.get_nowait()
    except queue.Empty:
        if getattr(app, "_resume_scan_running", False):
            app._resume_scan_poll_job = app.after(60, lambda: poll_resume_scan(app))
        return
    app._resume_scan_running = False
    button = getattr(app, "resume_scan_button", None)
    if button is not None:
        try:
            button.state(["!disabled"])
        except tk.TclError:
            pass
    status_var = getattr(app, "resume_scan_status_var", None)
    if generation == getattr(app, "_resume_scan_generation", generation):
        if outcome == "ok":
            app._resume_candidates = list(payload)
            render_resume_checkpoints(app)
            if payload:
                interrupted = sum(1 for item in payload
                                  if item.priority == scanner.PRIORITY_DOWNLOADER)
                if status_var is not None:
                    status_var.set("找到 %d 个可恢复的断点任务（下载器中断 %d · 历史记录 %d）"
                                   % (len(payload), interrupted, len(payload) - interrupted))
            elif status_var is not None:
                status_var.set("未找到可恢复的断点任务，可用「选择断点文件」手动选择 .tdm.json。")
        elif status_var is not None:
            status_var.set("扫描断点任务失败：%s" % payload)
    if getattr(app, "_resume_scan_pending", False):
        app._resume_scan_pending = False
        start_resume_scan(app, getattr(app, "_resume_scan_loader", None),
                          getattr(app, "_resume_scan_data_dir", None), True)


def render_resume_checkpoints(app):
    """Render scanned candidates into the resume list, refreshing queue flags."""
    frame = getattr(app, "_resume_list_frame", None)
    canvas = getattr(app, "_resume_canvas", None)
    if frame is None:
        return
    for child in frame.winfo_children():
        child.destroy()
    candidates = scanner.mark_queue_status(
        list(getattr(app, "_resume_candidates", ()) or ()),
        getattr(app, "tasks", ()) or ())
    app._resume_candidates = candidates
    if not candidates:
        ttk.Label(frame, text="没有可恢复的断点任务。历史记录与下载目录中的 .tdm.json 会自动出现在这里。",
                  wraplength=500, justify="left", style="Muted.Small.TLabel").pack(
            anchor="w", padx=10, pady=12)
    else:
        for index, candidate in enumerate(candidates):
            if index:
                ttk.Separator(frame, orient="horizontal").pack(fill="x", padx=6)
            _resume_row(app, frame, candidate)
    if canvas is not None:
        height = 64 if not candidates else min(len(candidates) * 62 + 6, 330)
        canvas.configure(height=height)
        frame.update_idletasks()
        canvas.configure(scrollregion=canvas.bbox("all"))


def _resume_row(app, parent, candidate):
    row = ttk.Frame(parent, padding=(10, 7))
    row.pack(fill="x")
    left = ttk.Frame(row)
    left.pack(side="left", fill="x", expand=True)
    head = ttk.Frame(left)
    head.pack(fill="x")
    ttk.Label(head, text=candidate.filename, wraplength=300, justify="left").pack(side="left")
    badge_style = ("BadgePrimary.TLabel" if candidate.priority == scanner.PRIORITY_DOWNLOADER
                   else "BadgeOutline.TLabel")
    ttk.Label(head, text=candidate.source, style=badge_style).pack(side="left", padx=(8, 0))
    if candidate.in_queue:
        ttk.Label(head, text="已在队列中", style="BadgeSuccess.TLabel").pack(
            side="left", padx=(6, 0))
    summary = "已下载 %s / %s · %.1f%% · %s" % (
        human_size(candidate.downloaded_bytes), human_size(candidate.total_bytes),
        candidate.progress_percent,
        time.strftime("%Y-%m-%d %H:%M", time.localtime(candidate.modified_at)))
    ttk.Label(left, text=summary, style="Muted.Small.TLabel").pack(anchor="w", pady=(2, 0))
    ttk.Label(left, text="目录：%s" % candidate.directory, wraplength=410, justify="left",
              style="Muted.Small.TLabel").pack(anchor="w", pady=(1, 0))
    if candidate.in_queue:
        ttk.Button(row, text="定位", style="OutlineSm.TButton",
                   command=lambda item=candidate: app._locate_resume_task(item)).pack(
            side="right", padx=(8, 0))
    else:
        ttk.Button(row, text="恢复", style="PrimarySm.TButton",
                   command=lambda item=candidate: app._restore_resume_checkpoint(item)).pack(
            side="right", padx=(8, 0))


def restore_resume_checkpoint(app, candidate, show_message):
    """把扫描到的断点任务放回队列；已在队列中则定位选中，绝不重复插入。"""
    tasks = getattr(app, "tasks", ()) or ()
    existing = scanner.find_queue_task(tasks, candidate)
    if existing is not None:
        locate_resume_task(app, existing, show_message)
        return existing
    import_file = getattr(app, "_import_checkpoint_file", None)
    if import_file is None:
        return None
    before = len(tasks)
    task = import_file(candidate.path)
    if task is None:
        return None
    if len(getattr(app, "tasks", ()) or ()) == before:
        locate_resume_task(app, task, None)
        return task
    render_resume_checkpoints(app)
    status_var = getattr(app, "resume_scan_status_var", None)
    if status_var is not None:
        status_var.set("已恢复「%s」并放回下载队列；选中后点击“继续”即可从断点接着下载。"
                       % candidate.filename)
    try:
        app._log("已从断点扫描恢复任务: %s；选中后点击“继续”即可恢复。" % candidate.filename)
    except Exception:
        pass
    return task


def locate_resume_task(app, target, show_message=None):
    """在队列中选中目标断点任务并切回队列页。"""
    task = target
    if isinstance(target, scanner.CheckpointCandidate):
        task = scanner.find_queue_task(getattr(app, "tasks", ()) or (), target)
    if task is None:
        if show_message is not None:
            show_message(app, "任务已不存在", "该断点任务已不在当前队列中，请重新扫描。")
        return None
    row = getattr(app, "task_rows", {}).get(id(task))
    tree = getattr(app, "tree", None)
    if row is not None and tree is not None:
        try:
            tree.selection_set(row)
            tree.focus(row)
            tree.see(row)
            app.selected = row
        except Exception:
            pass
    page_switch = getattr(app, "_select_page", None)
    if callable(page_switch):
        page_switch("queue")
    if show_message is not None:
        show_message(app, "任务已存在", "该断点任务已经在队列中，已定位并选中。")
    return task


def page_proxy(app, page):
    from .ui import proxy_settings
    app.advanced_panel = ttk.Frame(page)
    app.advanced_panel.pack(fill="both", expand=True)
    ttk.Label(app.advanced_panel, text="代理（可选）").pack(anchor="w")
    proxy_settings.build_proxy_selector(app, app.advanced_panel)
    ttk.Label(app.advanced_panel, text="续链命令（可选）").pack(anchor="w", pady=(16, 0))
    app.refresh_cmd_var = tk.StringVar(value=refresh_cmd_from_config(app._cfg))
    app._refresh_command = app.refresh_cmd_var.get()
    app.refresh_cmd_hint_var = tk.StringVar(value=refresh_cmd_status(app._refresh_command))
    app.refresh_cmd_var.trace_add("write", lambda *_: _sync_refresh_cmd(app))
    ttk.Entry(app.advanced_panel, textvariable=app.refresh_cmd_var, width=42).pack(fill="x", pady=(6, 4))
    ttk.Label(app.advanced_panel, textvariable=app.refresh_cmd_hint_var, wraplength=480,
              style="Muted.Small.TLabel").pack(anchor="w")
    refresh_actions = ttk.Frame(app.advanced_panel)
    refresh_actions.pack(anchor="w", pady=(4, 0))
    ttk.Button(refresh_actions, text="选择脚本…", style="Outline.TButton",
               command=lambda: pick_refresh_script(app)).pack(side="left")
    ttk.Button(refresh_actions, text="清空", style="Ghost.TButton",
               command=lambda: clear_refresh_cmd_field(app)).pack(side="left", padx=(8, 0))
    app._note(app.advanced_panel, app._refresh_help_text(), font="small",
              style="Muted.Small.TLabel", pady=(8, 0))


def _sync_refresh_cmd(app, *_args):
    command = refresh_cmd_from_config({"refresh_cmd": app.refresh_cmd_var.get()})
    app._refresh_command = command
    hint_var = getattr(app, "refresh_cmd_hint_var", None)
    if hint_var is not None:
        hint_var.set(refresh_cmd_status(command))


def pick_refresh_script(app):
    """打开文件选择器，把选中的脚本拼成续链命令。取消时保留原命令。"""
    selected = filedialog.askopenfilename(
        parent=app,
        title="选择续链脚本",
        filetypes=[
            ("续链脚本", "*.py *.ps1 *.bat *.cmd *.exe"),
            ("Python", "*.py"),
            ("PowerShell", "*.ps1"),
            ("批处理", "*.bat *.cmd"),
            ("可执行文件", "*.exe"),
            ("所有文件", "*.*"),
        ],
    )
    if not selected:
        return ""
    command = build_refresh_command(selected)
    app.refresh_cmd_var.set(command)
    _sync_refresh_cmd(app)
    return command


def clear_refresh_cmd_field(app):
    """清空续链命令输入框。"""
    app.refresh_cmd_var.set("")
    _sync_refresh_cmd(app)
    return ""


def page_mirror(app, page):
    """镜像测速设置页：开关、手动测速、最近一次结果。"""
    app.mirror_auto_var = tk.BooleanVar(value=bool(app._cfg.get("mirror_autotest", True)))
    switch_row(page, "探测失败时自动测速", app.mirror_auto_var, app._save_settings, pady=(0, 0))
    app._note(page, "换源会丢弃已下载内容。", font="small", style="Muted.Small.TLabel", pady=(6, 0))
    actions = ttk.Frame(page)
    actions.pack(anchor="w", pady=(16, 0))
    app.mirror_test_button = ttk.Button(actions, text="立即测速", style="Outline.TButton",
                                        command=app._start_manual_speed_test)
    app.mirror_test_button.pack(side="left")
    ttk.Button(actions, text="清空结果", style="Ghost.TButton",
               command=app._clear_mirror_result).pack(side="left", padx=(8, 0))
    app.mirror_result_var = tk.StringVar(value="")
    ttk.Label(page, textvariable=app.mirror_result_var, wraplength=480, justify="left",
              style="Muted.TLabel").pack(anchor="w", pady=(16, 0))
    app._render_mirror_result()


def page_theme(app, page):
    ttk.Button(page, textvariable=app.theme_label, style="Outline.TButton",
               command=app._toggle_theme).pack(anchor="w")


def page_bridge(app, page):
    switch_row(page, "开启浏览器增强", app.bridge_var, app._on_bridge_toggle, pady=(0, 0))
    ttk.Label(page, textvariable=app.bridge_status_var, wraplength=520,
              style="Muted.Small.TLabel").pack(anchor="w", pady=(6, 0))

    ttk.Separator(page, orient="horizontal").pack(fill="x", pady=(14, 14))
    ttk.Label(page, text="本机启动器（Native Host）自检", style="Section.TLabel").pack(anchor="w")

    app._native_host_rows = {}
    status_box = ttk.Frame(page)
    status_box.pack(fill="x", pady=(8, 0))
    for key, label in (("chrome", "Google Chrome"), ("edge", "Microsoft Edge")):
        row = ttk.Frame(status_box)
        row.pack(fill="x", pady=(0, 6))
        head = ttk.Frame(row)
        head.pack(fill="x")
        ttk.Label(head, text=label).pack(side="left")
        badge_var = tk.StringVar(value="待检测")
        badge = ttk.Label(head, textvariable=badge_var, style="BadgeOutline.TLabel")
        badge.pack(side="right")
        detail_var = tk.StringVar(value="")
        ttk.Label(row, textvariable=detail_var, wraplength=520, justify="left",
                  style="Muted.Small.TLabel").pack(anchor="w", pady=(2, 0))
        app._native_host_rows[key] = {"badge": badge, "badge_var": badge_var, "detail_var": detail_var}

    ttk.Label(page, text="当前扩展目录", style="Muted.Small.TLabel").pack(anchor="w", pady=(8, 2))
    app.ext_dir_var = tk.StringVar(value="")
    ttk.Entry(page, textvariable=app.ext_dir_var, state="readonly", width=56).pack(fill="x")
    app.ext_id_var = tk.StringVar(value="")
    ttk.Label(page, textvariable=app.ext_id_var, wraplength=520,
              style="Muted.Small.TLabel").pack(anchor="w", pady=(6, 0))

    actions = ttk.Frame(page)
    actions.pack(anchor="w", pady=(12, 0))
    ttk.Button(actions, text="一键注册 / 修复启动器", style="Primary.TButton",
               command=app._register_native_host).pack(side="left")
    ttk.Button(actions, text="重新检测", style="Ghost.TButton",
               command=app._refresh_native_host_status).pack(side="left", padx=(8, 0))
    ttk.Button(actions, text="复制扩展目录", style="Outline.TButton",
               command=app._copy_extension_dir).pack(side="left", padx=(8, 0))
    ttk.Button(actions, text="打开扩展目录", style="Outline.TButton",
               command=app._open_extension_dir).pack(side="left", padx=(8, 0))

    app.native_host_feedback_var = tk.StringVar(value="")
    ttk.Label(page, textvariable=app.native_host_feedback_var, wraplength=520, justify="left",
              style="Muted.Small.TLabel").pack(anchor="w", pady=(8, 0))

    ttk.Separator(page, orient="horizontal").pack(fill="x", pady=(12, 12))
    app._note(
        page,
        "Chrome / Edge 快速加载步骤：\n"
        "1. 点上方「复制扩展目录」，再打开 chrome://extensions/ 或 edge://extensions/\n"
        "2. 开启「开发者模式 / 开发人员模式」，点「加载已解压的扩展程序 / 加载解压缩的扩展」\n"
        "3. 粘贴路径并选择整个 browser_ext 文件夹；扩展 ID 已固定，安装目录变更只需点上方一键修复。",
        font="small", width=520, style="Muted.Small.TLabel", pady=(0, 0),
    )
    app._refresh_native_host_status()


def render_native_host_status(app, report):
    """Apply native_host.inspect_registration() report to the bridge settings widgets."""
    if not isinstance(report, dict):
        return
    if hasattr(app, "ext_dir_var"):
        app.ext_dir_var.set(str(report.get("extension_dir") or ""))
    if hasattr(app, "ext_id_var"):
        ext_id = report.get("extension_id") or ""
        tag = "固定扩展 ID" if report.get("extension_id_fixed") else "扩展 ID"
        app.ext_id_var.set("%s：%s" % (tag, ext_id) if ext_id else "")
    rows = getattr(app, "_native_host_rows", None) or {}
    browsers = report.get("browsers") or {}
    style_map = {
        "ok": "BadgeSuccess.TLabel",
        "stale": "BadgeDestructive.TLabel",
        "unregistered": "BadgeOutline.TLabel",
        "unsupported": "Badge.TLabel",
    }
    for key, widgets in rows.items():
        info = browsers.get(key) or {}
        status = info.get("status") or "unregistered"
        widgets["badge_var"].set(info.get("status_text") or "未知")
        widgets["badge"].configure(style=style_map.get(status, "BadgeOutline.TLabel"))
        widgets["detail_var"].set(info.get("detail") or "")


def page_bridge_help(app, page):
    app._note(page, app._bridge_help_text(), width=520, pady=(0, 0))
    actions = ttk.Frame(page)
    actions.pack(anchor="w", pady=(16, 0))
    ttk.Button(actions, text="复制扩展目录", style="Outline.TButton",
               command=app._copy_extension_dir).pack(side="left")
    ttk.Button(actions, text="打开扩展目录", style="Outline.TButton",
               command=app._open_extension_dir).pack(side="left", padx=(8, 0))
    ttk.Button(actions, text="启动器自检与修复", style="Primary.TButton",
               command=lambda: app._open_settings("bridge")).pack(side="left", padx=(8, 0))


def page_tls(app, page):
    switch_row(page, "启用 TLS 指纹伪装", app.tls_var, app._on_tls_toggle, pady=(0, 0))
    ttk.Label(page, textvariable=app.tls_status_var, wraplength=480,
              style="Muted.Small.TLabel").pack(anchor="w", pady=(8, 0))


def page_version(app, page):
    ttk.Label(page, textvariable=app.update_status, wraplength=480,
              style="Muted.TLabel").pack(anchor="w", pady=(0, 16))
    ttk.Button(page, text="检查更新", style="Outline.TButton",
               command=app._check_updates).pack(anchor="w", pady=(0, 20))
    ttk.Label(page, text="更新凭据", style="Section.TLabel").pack(anchor="w")
    app._note(page, "更新优先使用匿名访问。需要认证时，可输入仅限此仓库、Contents 只读权限的 GitHub 令牌。"
              "令牌由 Windows 在本机加密保存。", pady=(8, 12))
    app._token_var = tk.StringVar()
    app._token_error = tk.StringVar()
    ttk.Entry(page, textvariable=app._token_var, show="*", width=42).pack(fill="x")
    ttk.Button(page, text="保存凭据", style="Outline.TButton",
               command=app._save_update_token).pack(anchor="w", pady=(12, 6))
    ttk.Label(page, textvariable=app._token_error, wraplength=480,
              style="Muted.Small.TLabel").pack(anchor="w")


def switch_row(page, text, variable, command, pady=(16, 0)):
    """A settings row: label on the left, switch on the right."""
    row = ttk.Frame(page)
    row.pack(fill="x", pady=pady)
    ttk.Label(row, text=text).pack(side="left")
    ttk.Checkbutton(row, style="Switch.TCheckbutton", variable=variable,
                    command=command).pack(side="right")

