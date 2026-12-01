# -*- coding: utf-8 -*-
"""
tkinter 中文图形界面（黑白下载工作台）
================================================
- URL 输入、保存路径选择、线程数（1-64）/限速（KB/s）设置
- 多任务并行任务列表（状态 / 进度 / 速度 / 大小）
- 选中任务的进度条 + 已下载 / 速度 / 剩余时间
- 日志区（所有任务的实时日志）
- 自动识别 URL 类型：.m3u8 -> HLS；.mpd -> DASH；其余 -> HTTP 分段下载
- 下载源过期时：自动执行「续链命令」换新地址；未配置则弹窗粘贴新地址，
  均从断点继续（已下载分片不丢失）

仅使用标准库 tkinter / threading / queue。
"""

import json
import os
import queue
import time
import threading
import urllib.request
import sys
from concurrent.futures import Future
from pathlib import Path
import tkinter as tk
from tkinter import ttk, filedialog, messagebox
import secrets

from .downloader import (DownloadTask, make_command_refresh, http_open,
                        DEFAULT_UA, sanitize_filename)
from .hls_downloader import HlsDownloader
from .dash_downloader import DashDownloader
from .video_downloader import VideoDownloader, is_video_url
from .ui_theme import FONTS, PALETTES, THEME_LABELS, Scrollbar, TextPrompt, apply_theme
from .transfer import normalize_item, redact_log
from .app_version import VERSION
from .paths import APP_ROOT
from . import updater
from . import tls_backend
from .aria2_rpc import Aria2Service

try:
    from .browser_bridge import BrowserBridge
    BRIDGE_AVAILABLE = True
except Exception:            # 桥接模块缺失时 GUI 仍可正常使用
    BrowserBridge = None
    BRIDGE_AVAILABLE = False

STATE_CN = {
    "idle": "空闲", "probing": "探测中", "running": "下载中",
    "paused": "已暂停", "merging": "合并中", "done": "已完成",
    "queued": "排队中", "expired": "源已过期",
    "error": "失败", "cancelled": "已取消",
}


# 界面设置与未完成任务持久化：%APPDATA%/tdm_downloader/
APP_DATA_DIR = os.path.join(os.getenv("APPDATA", os.path.expanduser("~")),
                            "tdm_downloader")
CONFIG_PATH = os.path.join(APP_DATA_DIR, "settings.json")
TASKS_PATH = os.path.join(APP_DATA_DIR, "tasks.json")


def load_config():
    """读取界面设置（下载目录/线程/限速）。文件不存在或损坏时返回空字典。"""
    try:
        with open(CONFIG_PATH, "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def save_config(cfg):
    """保存界面设置到 %APPDATA%/tdm_downloader/settings.json。"""
    try:
        os.makedirs(APP_DATA_DIR, exist_ok=True)
        with open(CONFIG_PATH, "w", encoding="utf-8") as f:
            json.dump(cfg, f, ensure_ascii=False, indent=2)
    except Exception:
        pass


def load_tasks():
    """读取上次退出时尚未完成的任务。损坏的记录不会影响启动。"""
    try:
        with open(TASKS_PATH, "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, list) else []
    except Exception:
        return []


def save_tasks(tasks):
    """原子写入未完成任务，避免程序意外退出时留下半个 JSON 文件。"""
    tmp = TASKS_PATH + ".tmp"
    try:
        os.makedirs(APP_DATA_DIR, exist_ok=True)
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(tasks, f, ensure_ascii=False, indent=2)
        os.replace(tmp, TASKS_PATH)
    except Exception:
        try:
            if os.path.exists(tmp):
                os.remove(tmp)
        except OSError:
            pass


def human_size(n):
    """字节数转人类可读。"""
    try:
        n = float(n)
    except (TypeError, ValueError):
        return "-"
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024 or unit == "TB":
            return "%.1f %s" % (n, unit)
        n /= 1024
    return "-"


def human_eta(sec):
    if sec is None:
        return "-"
    sec = int(sec)
    h, m, s = sec // 3600, (sec % 3600) // 60, sec % 60
    if h:
        return "%d:%02d:%02d" % (h, m, s)
    return "%02d:%02d" % (m, s)


class _PendingTask:
    """aria2.addUri 已返回 GID、但主线程尚未注册任务时的占位（只读展示用）。"""

    def __init__(self, gid, url, name):
        self.id, self.url, self.name = gid, url, name


def detect_kind(url):
    """根据 URL 后缀/域名自动判断下载类型。"""
    low = url.lower().split("#", 1)[0].split("?", 1)[0]
    if low.endswith(".m3u8"):
        return "hls"
    if low.endswith(".mpd"):
        return "dash"
    if is_video_url(url):
        return "video"
    return "http"


class DownloaderApp(tk.Tk):
    BRIDGE_ACTION_TIMEOUT = 8   # 扩展操作等待主线程执行的秒数

    def __init__(self):
        super().__init__()
        self.title("FetchDock")
        icon_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), "assets")
        try:
            self._app_icon = tk.PhotoImage(file=os.path.join(icon_dir, "app-icon.png"))
            self.iconphoto(True, self._app_icon)
            if os.name == "nt":
                self.iconbitmap(default=os.path.join(icon_dir, "app-icon.ico"))
        except tk.TclError:
            pass
        self.geometry("1240x820")
        self.minsize(1040, 740)

        self.log_queue = queue.Queue()
        self.tasks = []            # 所有任务对象（含已完成的）
        self.task_rows = {}        # id(task) -> treeview item id
        self._row_values = {}     # 只重绘实际变化的任务行
        self._detail_snapshot = None
        self._segment_snapshot = None
        self.task_options = {}     # id(task) -> 可恢复的创建参数
        self.selected = None       # 当前选中任务 id
        self._last_tick = time.time()
        self._last_bytes = {}
        self._last_task_save = 0.0
        self.bridge = None           # 浏览器桥接服务（可选）
        self._bridge_queue = queue.Queue()  # 扩展投递的任务（HTTP 线程 → 主线程）
        self._bridge_action_queue = queue.Queue()  # 扩展发起的任务操作（HTTP 线程 → 主线程）
        self._bridge_proxy_cache = ""
        self._bridge_status_cache = {}
        self._bridge_ids = {}         # id(task) -> 桥接任务 ID
        self._bridge_tasks = {}       # 桥接任务 ID -> task
        self._update_lock = threading.Lock()
        self._applying_update = False
        self._update_events = queue.Queue()
        self._update_busy = False
        self._pending_update = None
        self._extension_version = json.loads((APP_ROOT / "browser_ext" / "manifest.json").read_text(encoding="utf-8"))["version"]

        self._cfg = load_config()
        saved_theme = self._cfg.get("theme")
        self.theme_mode = "light" if saved_theme == "light" else "dark"
        if os.environ.get("TDM_BROWSER_START") == "1":
            self._cfg["browser_bridge"] = True
            self._cfg["bridge_port"] = 16788
        try:
            self.max_concurrent = max(1, min(16, int(self._cfg.get("max_tasks", 3))))
        except (TypeError, ValueError):
            self.max_concurrent = 3
        self._build_ui()
        self._restore_tasks()
        self.after(200, self._tick)
        self.protocol("WM_DELETE_WINDOW", self._on_close)
        self._apply_tls_backend()      # 恢复上次的 TLS 指纹开关（依赖缺失时自动关回）
        self._start_bridge()
        self._refresh_proxy_hint()
        self._log_proxy_status()
        if getattr(sys, "frozen", False) and os.environ.get("FETCHDOCK_TEST_NO_UPDATES") != "1":
            self.after(15000, self._auto_update)

    # -------------------- UI 构建 --------------------

    def _build_ui(self):
        apply_theme(self, self.theme_mode)
        bg, fg = PALETTES[self.theme_mode]
        self.columnconfigure(0, weight=1)
        self.rowconfigure(1, weight=1)

        mast = ttk.Frame(self, padding=(24, 14))
        mast.grid(row=0, column=0, sticky="ew")
        ttk.Label(mast, text="FetchDock", style="Brand.TLabel").pack(side="left")
        ttk.Label(mast, text="多线程下载器", style="Small.TLabel").pack(side="left", padx=12)
        self.theme_label = tk.StringVar(value=self._theme_button_text())
        ttk.Button(mast, textvariable=self.theme_label, width=12,
                   command=self._toggle_theme).pack(side="right")

        body = ttk.Frame(self, padding=(24, 0, 24, 0))
        body.grid(row=1, column=0, sticky="nsew")
        body.columnconfigure(1, weight=1)
        body.rowconfigure(0, weight=1)

        # 参数台可独立滚动；小窗口展开高级设置也不会挤掉任务表。
        rail = ttk.Frame(body, style="Card.TFrame", width=300, padding=6)
        rail.grid(row=0, column=0, sticky="ns", padx=(0, 20))
        rail.grid_propagate(False)
        rail.columnconfigure(0, weight=1)
        rail.rowconfigure(0, weight=1)
        self.settings_canvas = tk.Canvas(
            rail, background=bg, highlightthickness=0,
            width=284, borderwidth=0)
        self.settings_canvas.grid(row=0, column=0, sticky="nsew")
        rail_scroll = Scrollbar(rail, orient="vertical",
                                   command=self.settings_canvas.yview)
        rail_scroll.grid(row=0, column=1, sticky="ns")
        self.settings_canvas.configure(yscrollcommand=rail_scroll.set)
        settings = ttk.Frame(self.settings_canvas, padding=(12, 12, 12, 8))
        self._settings_window = self.settings_canvas.create_window((0, 0), window=settings, anchor="nw")
        self._settings_width = None
        self._settings_region = None
        settings.bind("<Configure>", self._update_settings_region)
        self.settings_canvas.bind("<Configure>", self._resize_settings)
        self.bind("<MouseWheel>", self._scroll_settings)
        self.bind("<FocusIn>", self._reveal_setting)

        ttk.Label(settings, text="新建下载", style="Heading.TLabel").pack(anchor="w", pady=(0, 12))
        ttk.Label(settings, text="下载地址").pack(anchor="w")
        self.url_var = tk.StringVar()
        self.url_entry = ttk.Entry(settings, textvariable=self.url_var, width=22)
        self.url_entry.pack(fill="x", pady=(6, 6))
        self.url_entry.bind("<Return>", lambda e: self._add_task())
        ttk.Button(settings, text="添加任务", style="Primary.TButton",
                   command=self._add_task).pack(fill="x")
        ttk.Label(settings, text="自动识别下载类型  /  Enter 添加",
                  style="Small.TLabel").pack(anchor="w", pady=(4, 10))

        ttk.Label(settings, text="保存位置").pack(anchor="w")
        self.dir_var = tk.StringVar(value=self._cfg.get("dir", os.path.join(os.path.expanduser("~"), "Downloads")))
        ttk.Entry(settings, textvariable=self.dir_var, width=22).pack(fill="x", pady=(6, 2))
        directory_actions = ttk.Frame(settings)
        directory_actions.pack(fill="x", pady=(0, 8))
        ttk.Button(directory_actions, text="选择目录",
                   command=self._choose_dir).pack(side="left")
        ttk.Button(directory_actions, text="打开目录",
                   command=self._open_dir).pack(side="right")

        parallel = ttk.Frame(settings)
        parallel.pack(fill="x")
        parallel.columnconfigure((0, 1), weight=1, uniform="parallel")
        ttk.Label(parallel, text="每项线程").grid(row=0, column=0, sticky="w")
        ttk.Label(parallel, text="同时下载").grid(row=0, column=1, sticky="w", padx=(12, 0))
        self.threads_var = tk.IntVar(value=self._cfg.get("threads", 8))
        ttk.Spinbox(parallel, from_=1, to=64, textvariable=self.threads_var,
                    width=4).grid(row=1, column=0, sticky="ew", pady=(6, 10))
        self.max_tasks_var = tk.IntVar(value=self.max_concurrent)
        max_tasks = ttk.Spinbox(parallel, from_=1, to=16, textvariable=self.max_tasks_var,
                               width=4, command=self._on_max_tasks_change)
        max_tasks.grid(row=1, column=1, sticky="ew", padx=(12, 0), pady=(6, 10))
        max_tasks.bind("<FocusOut>", lambda e: self._on_max_tasks_change())
        max_tasks.bind("<Return>", lambda e: self._on_max_tasks_change())
        ttk.Label(settings, text="限速  KB/s").pack(anchor="w")
        self.rate_var = tk.StringVar(value=str(self._cfg.get("rate", 0)))
        ttk.Entry(settings, textvariable=self.rate_var, width=22).pack(fill="x", pady=(8, 4))
        ttk.Label(settings, text="0 表示不限速", style="Small.TLabel").pack(anchor="w")
        self.advanced_button = ttk.Button(rail, text="+  代理与自动续链",
                                          command=self._toggle_advanced)
        self.advanced_button.grid(row=1, column=0, columnspan=2, sticky="ew", padx=16, pady=(6, 0))
        self.advanced_panel = ttk.Frame(settings)
        ttk.Label(self.advanced_panel, text="代理（可选）").pack(anchor="w", pady=(12, 0))
        self.proxy_var = tk.StringVar(value=str(self._cfg.get("proxy", "")))
        ttk.Entry(self.advanced_panel, textvariable=self.proxy_var, width=22).pack(fill="x", pady=(8, 4))
        self.proxy_hint_var = tk.StringVar(value="")
        ttk.Label(self.advanced_panel, textvariable=self.proxy_hint_var, wraplength=225,
                  style="Small.TLabel").pack(anchor="w")
        self.proxy_var.trace_add("write", self._on_proxy_change)
        ttk.Label(self.advanced_panel, text="续链命令（可选）").pack(anchor="w", pady=(16, 0))
        self.refresh_cmd_var = tk.StringVar(value=str(self._cfg.get("refresh_cmd", "")))
        self._refresh_command = self.refresh_cmd_var.get()
        self.refresh_cmd_var.trace_add("write", lambda *_: setattr(
            self, "_refresh_command", self.refresh_cmd_var.get().strip()))
        ttk.Entry(self.advanced_panel, textvariable=self.refresh_cmd_var, width=22).pack(fill="x", pady=(8, 4))
        ttk.Button(self.advanced_panel, text="续链说明",
                   command=self._show_refresh_help).pack(anchor="w")
        self.bridge_panel = ttk.Frame(rail, padding=(16, 8, 16, 12))
        self.bridge_panel.grid(row=2, column=0, columnspan=2, sticky="ew")
        self.bridge_var = tk.BooleanVar(
            value=bool(self._cfg.get("browser_bridge", True)))
        ttk.Checkbutton(self.bridge_panel, text="浏览器增强", variable=self.bridge_var,
                        command=self._on_bridge_toggle).pack(anchor="w")
        self.bridge_status_var = tk.StringVar(value="未启动")
        ttk.Label(self.bridge_panel, textvariable=self.bridge_status_var, wraplength=225,
                  style="Small.TLabel").pack(anchor="w")
        ttk.Button(self.bridge_panel, text="安装说明",
                   command=self._show_bridge_help).pack(anchor="w", pady=(4, 0))
        # 可选 TLS 后端由用户显式启用。
        self.tls_var = tk.BooleanVar(value=bool(self._cfg.get("tls_impersonate", False)))
        ttk.Checkbutton(self.bridge_panel, text="TLS 指纹伪装",
                        variable=self.tls_var,
                        command=self._on_tls_toggle).pack(anchor="w", pady=(6, 0))
        self.tls_status_var = tk.StringVar(value="")
        ttk.Label(self.bridge_panel, textvariable=self.tls_status_var, wraplength=225,
                  style="Small.TLabel").pack(anchor="w")

        workspace = ttk.Frame(body)
        workspace.grid(row=0, column=1, sticky="nsew")
        workspace.columnconfigure(0, weight=1)
        workspace.rowconfigure(1, weight=1)
        queue_header = ttk.Frame(workspace)
        queue_header.grid(row=0, column=0, sticky="ew", pady=(0, 18))
        ttk.Label(queue_header, text="下载队列", style="Heading.TLabel").pack(side="left")
        self.queue_var = tk.StringVar(value="0 个任务")
        ttk.Label(queue_header, textvariable=self.queue_var,
                  style="Small.TLabel").pack(side="left", padx=16)
        ttk.Button(queue_header, text="恢复断点任务", style="Quiet.TButton",
                   command=self._import_resume_meta).pack(side="right")

        mid = ttk.Frame(workspace, style="Card.TFrame", padding=(8, 8, 6, 6))
        mid.grid(row=1, column=0, sticky="nsew")
        mid.columnconfigure(0, weight=1)
        mid.rowconfigure(0, weight=1)
        cols = ("name", "state", "size", "speed", "progress")
        self.tree = ttk.Treeview(mid, columns=cols, show="headings", height=5,
                                 selectmode="browse", takefocus=True)
        self.tree.heading("name", text="文件名")
        self.tree.heading("name", anchor="w")
        self.tree.heading("state", text="状态")
        self.tree.heading("size", text="大小")
        self.tree.heading("speed", text="速度")
        self.tree.heading("progress", text="进度")
        self.tree.column("name", width=270, minwidth=130, anchor="w")
        for col, width in (("state", 80), ("size", 100), ("speed", 105), ("progress", 75)):
            self.tree.column(col, width=width, minwidth=width, stretch=False, anchor="center")
        vsb = Scrollbar(mid, orient="vertical", command=self.tree.yview)
        hsb = Scrollbar(mid, orient="horizontal", command=self.tree.xview)
        self.tree.configure(yscrollcommand=vsb.set, xscrollcommand=hsb.set)
        self.tree.grid(row=0, column=0, sticky="nsew")
        vsb.grid(row=0, column=1, sticky="ns")
        hsb.grid(row=1, column=0, sticky="ew")
        self.tree.bind("<<TreeviewSelect>>", self._on_select)
        self.empty_panel = ttk.Frame(mid, padding=20)
        ttk.Label(self.empty_panel, text="暂无下载任务", style="Section.TLabel").pack(pady=(0, 6))
        ttk.Label(self.empty_panel, text="在左侧粘贴下载地址，或恢复已有断点任务。",
                  style="Small.TLabel").pack()
        self.empty_panel.place(relx=0.5, rely=0.5, anchor="center")

        # 任务控制台：选择、数据与操作处在同一视线内。
        prog = ttk.Frame(workspace, style="Card.TFrame", padding=(16, 12))
        prog.grid(row=2, column=0, sticky="ew", pady=(18, 0))
        prog.columnconfigure(0, weight=1)
        self.detail_name_var = tk.StringVar(value="选择一个任务")
        self.detail_name_label = ttk.Label(prog, textvariable=self.detail_name_var,
                                           style="Section.TLabel", width=1)
        self.detail_name_label.grid(row=0, column=0, sticky="ew")
        self.percent_var = tk.StringVar(value="—")
        ttk.Label(prog, textvariable=self.percent_var, style="Figure.TLabel").grid(
            row=0, column=1, rowspan=2, sticky="e", padx=(12, 0))
        self.info_var = tk.StringVar(value="任务进度与传输状态将在这里显示。")
        self.detail_info_label = ttk.Label(prog, textvariable=self.info_var,
                                           style="Small.TLabel")
        self.detail_info_label.grid(row=1, column=0, sticky="w", pady=(6, 12))
        self.progress_var = tk.DoubleVar(value=0)
        self.progress_bar = ttk.Progressbar(prog, variable=self.progress_var, maximum=1.0)
        self.progress_bar.grid(row=2, column=0, columnspan=2, sticky="ew", pady=(0, 14), ipady=1)
        self.segment_heading_var = tk.StringVar(value="分段进度")
        ttk.Label(prog, textvariable=self.segment_heading_var, style="Small.TLabel").grid(
            row=3, column=0, columnspan=2, sticky="w", pady=(0, 4))
        segments = ttk.Frame(prog)
        segments.grid(row=4, column=0, columnspan=2, sticky="ew", pady=(0, 10))
        segments.columnconfigure(0, weight=1)
        self.segment_canvas = tk.Canvas(
            segments, height=48, background=bg, borderwidth=0,
            highlightthickness=1, highlightbackground=bg,
            highlightcolor=fg, takefocus=True, yscrollincrement=24)
        self.segment_canvas.grid(row=0, column=0, sticky="ew")
        segment_scroll = Scrollbar(segments, orient="vertical", command=self.segment_canvas.yview)
        segment_scroll.grid(row=0, column=1, sticky="ns")
        self.segment_canvas.configure(yscrollcommand=segment_scroll.set)
        self.segment_canvas.bind("<Configure>", lambda e: self._update_segments(self._selected_task()))
        for key, direction in (("<Up>", -1), ("<Down>", 1)):
            self.segment_canvas.bind(key, lambda e, d=direction: self.segment_canvas.yview_scroll(d, "units"))
        self.segment_canvas.bind("<MouseWheel>", lambda e:
                                 self.segment_canvas.yview_scroll(-int(e.delta / 120), "units") or "break")
        ctl = ttk.Frame(prog)
        ctl.grid(row=5, column=0, columnspan=2, sticky="ew")
        self.pause_button = ttk.Button(ctl, text="暂停", command=self._pause)
        self.resume_button = ttk.Button(ctl, text="继续", command=self._resume)
        self.cancel_button = ttk.Button(ctl, text="取消", command=self._cancel)
        self.replace_button = ttk.Button(ctl, text="更换地址", command=self._replace_url)
        for button in (self.pause_button, self.resume_button, self.cancel_button):
            button.pack(side="left", padx=(0, 8))
        self.replace_button.pack(side="right")

        log_header = ttk.Frame(workspace)
        log_header.grid(row=3, column=0, sticky="ew", pady=(10, 0))
        self.log_button = ttk.Button(log_header, text="+  运行日志", style="Quiet.TButton",
                                     command=self._toggle_log)
        self.log_button.pack(side="left")
        ttk.Button(log_header, text="清空日志", style="Quiet.TButton",
                   command=self._clear_log).pack(side="right")
        self.log_panel = ttk.Frame(workspace, style="Card.TFrame", padding=6)
        self.log_text = tk.Text(self.log_panel, height=4, state="disabled", wrap="word",
                                font=FONTS["small"], background=bg,
                                foreground=fg, borderwidth=0,
                                padx=12, pady=10, highlightthickness=1,
                                highlightbackground=bg,
                                highlightcolor=fg, takefocus=True,
                                selectbackground=fg, selectforeground=bg)
        log_vsb = Scrollbar(self.log_panel, orient="vertical", command=self.log_text.yview)
        self.log_text.configure(yscrollcommand=log_vsb.set)
        self.log_text.pack(side="left", fill="both", expand=True)
        log_vsb.pack(side="right", fill="y")
        footer = ttk.Frame(self, padding=(24, 8))
        footer.grid(row=2, column=0, sticky="ew")
        ttk.Label(footer, text="超出并行上限的任务会自动排队。",
                  style="Small.TLabel").pack(side="left")
        if getattr(sys, "frozen", False):
            self.update_status = tk.StringVar(value="%s · 自动更新已开启" % VERSION)
            ttk.Label(footer, textvariable=self.update_status, style="Small.TLabel").pack(side="left", padx=12)
            ttk.Button(footer, text="检查更新", command=self._check_updates).pack(side="left", padx=4)
            ttk.Button(footer, text="更新凭据", command=self._set_update_token).pack(side="left", padx=4)
        self._update_progress(time.time())
        self.after_idle(self.url_entry.focus_set)

    def _theme_button_text(self):
        other = "light" if self.theme_mode == "dark" else "dark"
        return "切换到" + THEME_LABELS[other]

    def _toggle_theme(self):
        self.theme_mode = "light" if self.theme_mode == "dark" else "dark"
        apply_theme(self, self.theme_mode)
        bg, fg = PALETTES[self.theme_mode]
        self.theme_label.set(self._theme_button_text())
        self.settings_canvas.configure(background=bg)
        self.segment_canvas.configure(background=bg, highlightbackground=bg, highlightcolor=fg)
        self.log_text.configure(background=bg, foreground=fg, highlightbackground=bg,
                                highlightcolor=fg, selectbackground=fg, selectforeground=bg)
        self._update_segments(self._selected_task())
        persisted = load_config()
        persisted["theme"] = self.theme_mode
        save_config(persisted)

    def _set_update_token(self):
        value = TextPrompt("GitHub 更新凭据",
            "更新优先使用匿名访问。需要认证时，可输入仅限此仓库、Contents 只读权限的 GitHub 令牌。\n"
            "令牌由 Windows 在本机加密保存。",
            show="*", parent=self).result
        if value:
            try:
                updater.save_token(value)
            except updater.UpdateError as error:
                messagebox.showerror("无法保存更新凭据", str(error), parent=self)
                return
            self._check_updates()

    def _auto_update(self):
        self._check_updates(automatic=True)
        self.after(6 * 60 * 60 * 1000, self._auto_update)

    def _check_updates(self, automatic=False):
        if self._update_busy or self._pending_update:
            return
        self._update_busy = True
        self.update_status.set("正在检查更新…")

        def work():
            try:
                release = updater.check_release()
                if release is None:
                    self._update_events.put(("latest", None))
                    return
                root = Path(sys.executable).resolve().parent
                failed = root / ".updates" / "failed-version.txt"
                if automatic and failed.exists() and failed.read_text(encoding="ascii").strip() == release["version"]:
                    raise updater.UpdateError("此版本上次安装失败，已停止自动重试。请查看安装日志后点击“检查更新”重试。")
                self._update_events.put(("downloading", release["version"]))
                path = updater.download_release(release, root)
                self._update_events.put(("ready", (release, path)))
            except updater.UpdateError as error:
                self._update_events.put(("error", str(error)))
            except Exception:
                self._update_events.put(("error", "更新未完成，请检查网络和更新凭据后重试。"))
        threading.Thread(target=work, daemon=True, name="fetchdock-update").start()

    def _process_updates(self):
        while not self._update_events.empty():
            kind, value = self._update_events.get_nowait()
            if kind == "downloading":
                self.update_status.set("正在下载 %s…" % value)
                continue
            self._update_busy = False
            if kind == "ready":
                self._pending_update = value
            elif kind == "latest":
                self.update_status.set("%s · 已是最新版本" % VERSION)
            else:
                self.update_status.set("更新暂不可用，详见运行日志")
                self._log(value)
        if not self._pending_update or not self._update_lock.acquire(blocking=False):
            return False
        try:
            if (not self._bridge_queue.empty() or any(task.state in
                    ("running", "probing", "merging", "queued") for task in self.tasks)):
                self.update_status.set("新版已下载，等待任务完成后自动更新")
                return False
            self._applying_update = True
        finally:
            self._update_lock.release()
        release, path = self._pending_update
        try:
            updater.launch_installer(path, release, Path(sys.executable).resolve().parent, os.getpid())
        except Exception:
            self._applying_update = False
            self._pending_update = None
            self.update_status.set("自动安装未启动，请重新检查更新")
            self._log("自动安装未启动，现有版本继续运行。")
            return False
        self._on_close()
        return True

    def _toggle_advanced(self):
        if self.advanced_panel.winfo_manager():
            self.advanced_panel.pack_forget()
            self.advanced_button.configure(text="+  代理与自动续链")
            self.settings_canvas.yview_moveto(0)
        else:
            self.advanced_panel.pack(fill="x")
            self.advanced_button.configure(text="−  收起高级设置")
            self.update_idletasks()
            self.settings_canvas.yview_moveto(1)

    def _resize_settings(self, event):
        if event.width != self._settings_width:
            self._settings_width = event.width
            self.settings_canvas.itemconfigure(self._settings_window, width=event.width)

    def _update_settings_region(self, _event):
        region = self.settings_canvas.bbox("all")
        if region != self._settings_region:
            self._settings_region = region
            self.settings_canvas.configure(scrollregion=region)

    def _toggle_log(self):
        if self.log_panel.winfo_manager():
            self.log_panel.grid_remove()
            self.log_button.configure(text="+  运行日志")
        else:
            self.log_panel.grid(row=4, column=0, sticky="ew", pady=(4, 0))
            self.log_button.configure(text="−  收起日志")

    def _scroll_settings(self, event):
        widget = event.widget
        while widget is not None:
            if widget == self.settings_canvas:
                self.settings_canvas.yview_scroll(-int(event.delta / 120), "units")
                return "break"
            widget = getattr(widget, "master", None)

    def _reveal_setting(self, event):
        if event.widget != self.focus_get():
            return
        widget = event.widget
        while widget is not None:
            if widget == self.settings_canvas:
                canvas = self.settings_canvas
                if not canvas.winfo_ismapped() or canvas.winfo_height() < 100:
                    return
                top = canvas.canvasy(0)
                y = top + event.widget.winfo_rooty() - canvas.winfo_rooty()
                bottom = y + event.widget.winfo_height()
                total = max(1, canvas.bbox("all")[3])
                if y < top:
                    canvas.yview_moveto(y / total)
                elif bottom > top + canvas.winfo_height():
                    canvas.yview_moveto((bottom - canvas.winfo_height()) / total)
                return
            widget = getattr(widget, "master", None)

    # -------------------- 事件处理 --------------------

    def _on_proxy_change(self, *_args):
        self._refresh_proxy_hint()

    def _refresh_proxy_hint(self):
        """代理框留空时 urllib 会跟随系统环境变量代理——这里显示实际生效方式。"""
        try:
            if self.proxy_var.get().strip():
                self.proxy_hint_var.set("")
                return
            proxies = urllib.request.getproxies()
            p = proxies.get("https") or proxies.get("http") or ""
            self.proxy_hint_var.set(
                "(跟随系统 %s)" % p if p else "(直连)")
        except Exception:
            self.proxy_hint_var.set("")

    def _log_proxy_status(self):
        """启动时把「实际走不走代理」写进日志，避免代理设置被误解。"""
        try:
            manual = self.proxy_var.get().strip()
            if manual:
                self._log("网络代理：已手动设置 %s" % manual)
                return
            proxies = urllib.request.getproxies()
            p = proxies.get("https") or proxies.get("http") or ""
            if p:
                self._log("网络代理：未填写，正在跟随系统环境变量代理 %s"
                          "（想强制直连，请在代理框填 direct）" % p)
            else:
                self._log("网络代理：直连（未使用代理）")
        except Exception:
            pass

    def _choose_dir(self):
        d = filedialog.askdirectory(initialdir=self.dir_var.get() or os.path.expanduser("~"))
        if d:
            self.dir_var.set(d)
            self._save_settings()

    def _open_dir(self):
        d = self.dir_var.get()
        if d and os.path.isdir(d):
            os.startfile(d)  # noqa

    def _on_select(self, _evt):
        sel = self.tree.selection()
        self.selected = sel[0] if sel else None
        self._update_progress(time.time())

    def _add_task(self):
        url = self.url_var.get().strip()
        if not url:
            messagebox.showwarning("提示", "请输入下载 URL")
            return
        out = self.dir_var.get().strip()
        if not out:
            out = os.path.join(os.path.expanduser("~"), "Downloads")
        try:
            threads = max(1, min(64, int(self.threads_var.get())))
        except (TypeError, ValueError, tk.TclError):
            threads = 8
        try:
            rate = max(0, float(self.rate_var.get()))
        except (TypeError, ValueError):
            rate = 0
        try:
            self.max_concurrent = max(1, min(16, int(self.max_tasks_var.get())))
        except (TypeError, ValueError, tk.TclError):
            self.max_concurrent = 3
        proxy = self.proxy_var.get().strip()

        kind = detect_kind(url)
        task = self._make_task(url, out, threads, rate, kind, proxy=proxy)
        if self._running_count() >= self.max_concurrent:
            task.state = "queued"
            self._register_task(task, kind, rate, proxy, queued=True)
            self._log("已加入队列（并行任务已达上限 %d）: %s [%s]"
                      % (self.max_concurrent, url, kind.upper()))
        else:
            self._register_task(task, kind, rate, proxy)
            self._log("添加任务: %s [%s]" % (url, kind.upper()))
            task.start()
        self._save_pending_tasks()
        self._save_settings()

    def _make_task(self, url, out, threads, rate, kind, filename=None, proxy="",
                   extra_headers=None, source_url=None):
        """按任务类型构造下载器，供新建与恢复共用。"""
        refresh = self._refresh_hook()
        if kind == "hls":
            return HlsDownloader(url, out, filename=filename, max_workers=threads,
                                 proxy=proxy, refresh=refresh,
                                 extra_headers=extra_headers,
                                 on_log=self._enqueue_log, on_state=self._enqueue_state)
        if kind == "dash":
            return DashDownloader(url, out, filename=filename, max_workers=threads,
                                  proxy=proxy, refresh=refresh,
                                  extra_headers=extra_headers,
                                  on_log=self._enqueue_log, on_state=self._enqueue_state)
        if kind == "video":
            return VideoDownloader(url, out, max_workers=threads,
                                   max_rate=rate, proxy=proxy,
                                   extra_headers=extra_headers,
                                   on_log=self._enqueue_log)
        return DownloadTask(url, out, threads=threads, max_rate=rate,
                            filename=filename, on_log=self._enqueue_log,
                            on_state=self._enqueue_state, proxy=proxy,
                            refresh=refresh, extra_headers=extra_headers, source_url=source_url)

    def _register_task(self, task, kind, rate, proxy="", restored=False, queued=False):
        self.tasks.append(task)
        bridge_id = getattr(task, "_bridge_id_hint", None) or secrets.token_hex(6)
        while bridge_id in self._bridge_tasks and not isinstance(self._bridge_tasks[bridge_id], _PendingTask):
            bridge_id = secrets.token_hex(6)
        self._bridge_ids[id(task)] = bridge_id
        self._bridge_tasks[bridge_id] = task      # 替换 addUri 时登记的占位
        label = task.filename or os.path.basename(task.url)
        if restored:
            state = "已暂停"
        elif queued:
            state = "排队中"
        else:
            state = "排队"
        item = self.tree.insert("", "end", values=(label, state, "-", "-", "0%"))
        self.task_rows[id(task)] = item
        self.task_options[id(task)] = {"kind": kind, "rate": rate, "proxy": proxy}
        self.empty_panel.place_forget()
        self.queue_var.set("%d 个任务" % len(self.tasks))
        if not self.tree.selection():
            self.tree.selection_set(item)
            self.tree.focus(item)
            self.selected = item

    def _restore_tasks(self):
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
                task = self._make_task(url, out, threads, rate, kind,
                                       filename=record.get("filename") or None,
                                       proxy=proxy, extra_headers=extra,
                                       source_url=record.get("source_url"))
                if isinstance(task, DownloadTask) and record.get("pending_url"):
                    task.replace_url(record["pending_url"])
                # 新建对象没有工作线程；标为暂停，让 resume() 重建工作线程。
                task.state = "paused"
                task.total = record.get("total")
                task.final_path = (os.path.join(out, task.filename)
                                   if task.filename else None)
                self._register_task(task, kind, rate, proxy=proxy, restored=True)
                restored += 1
            except (KeyError, TypeError, ValueError):
                continue
        if restored:
            self._log("已恢复 %d 个未完成任务；选中后点击“继续”即可断点续传。" % restored)

    def _import_resume_meta(self):
        """从 HTTP 下载器生成的 .tdm.json 元数据导入一项断点任务。"""
        path = filedialog.askopenfilename(
            title="选择断点任务元数据文件",
            initialdir=self.dir_var.get() or os.path.expanduser("~"),
            filetypes=[("TDM 断点任务", "*.tdm.json"), ("JSON 文件", "*.json"),
                       ("所有文件", "*.*")])
        if not path:
            return
        try:
            with open(path, "r", encoding="utf-8") as f:
                meta = json.load(f)
            url = str(meta["url"])
            filename = str(meta["filename"])
            total = int(meta["total"])
            threads = max(1, min(64, int(meta.get("threads", 8))))
            if not url.startswith(("http://", "https://")) or not filename or total <= 0:
                raise ValueError("缺少有效的 URL、文件名或文件大小")
        except (OSError, TypeError, ValueError, KeyError, json.JSONDecodeError) as e:
            messagebox.showerror("无法恢复任务", "这不是有效的 .tdm.json 断点文件：\n%s" % e)
            return

        output_dir = os.path.dirname(path)
        for existing in self.tasks:
            if (existing.url == url and existing.output_dir == output_dir
                    and existing.filename == filename):
                messagebox.showinfo("任务已存在", "该断点任务已经在列表中。")
                return

        proxy = self.proxy_var.get().strip()
        task = self._make_task(url, output_dir, threads, 0, "http", filename=filename,
                               proxy=proxy, source_url=meta.get("source_url"))
        task.total = total
        task.final_path = os.path.join(output_dir, filename)
        task._use_range = bool(meta.get("use_range", True))
        task._degraded = bool(meta.get("degraded", False))
        task.state = "paused"
        self._register_task(task, "http", 0, proxy=proxy, restored=True)
        self._save_pending_tasks()
        self._log("已导入断点任务: %s；选中后点击“继续”即可恢复。" % filename)

    def _save_pending_tasks(self):
        """只保存可继续的任务；已完成或明确取消的任务不在下次启动时恢复。"""
        records = []
        for task in self.tasks:
            if task.state in ("done", "cancelled"):
                continue
            options = self.task_options.get(id(task), {})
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
            if isinstance(task, DownloadTask):
                if task.source_url:
                    rec["source_url"] = task.source_url
                if task._pending_url:
                    rec["pending_url"] = task._pending_url
            records.append(rec)
        save_tasks(records)

    def _running_count(self):
        """占用并行槽位的任务数（含刚启动、状态尚未转换的任务——防并发竞态）。"""
        return sum(1 for t in self.tasks
                   if t.state in ("idle", "probing", "running", "merging"))

    def _try_start_queued(self):
        """按顺序启动排队任务，直到填满并行上限。"""
        for t in self.tasks:
            if t.state != "queued":
                continue
            if self._running_count() >= self.max_concurrent:
                break
            t.state = "idle"
            t.error = None
            t.start()

    def _on_max_tasks_change(self):
        """并行上限变化：立即尝试放行排队任务，并保存设置。"""
        try:
            self.max_concurrent = max(1, min(16, int(self.max_tasks_var.get())))
        except (TypeError, ValueError, tk.TclError):
            self.max_concurrent = 3
        self.max_tasks_var.set(self.max_concurrent)
        self._try_start_queued()
        self._save_settings()

    def _selected_task(self):
        if self.selected is None:
            return None
        for t in self.tasks:
            if self.task_rows.get(id(t)) == self.selected:
                return t
        return None

    def _pause(self):
        t = self._selected_task()
        if t is None:
            return
        if t.state == "queued":
            t.state = "paused"
            self._save_pending_tasks()
        else:
            t.pause()

    def _resume(self):
        t = self._selected_task()
        if t is None:
            return
        if t.state == "queued":
            if self._running_count() >= self.max_concurrent:
                messagebox.showinfo("已达上限",
                                    "并行任务已达上限（%d）；可调大「最大同时任务数」或等待。"
                                    % self.max_concurrent)
                return
            t.state = "idle"
            t.start()
        else:
            t.resume()
        self._save_pending_tasks()

    def _replace_url(self):
        """更新失败/暂停 HTTP 任务的地址，同时保留已有分片。"""
        task = self._selected_task()
        if not isinstance(task, DownloadTask):
            messagebox.showwarning("无法更换地址", "请先选择一个 HTTP/HTTPS 下载任务。")
            return
        if task.state in ("running", "probing", "merging"):
            messagebox.showwarning("请先暂停", "请先暂停该任务，再更换下载地址。")
            return
        url = TextPrompt(
            "更换下载地址", "粘贴新的 HTTP/HTTPS 下载地址：",
            initialvalue=task.url, parent=self).result
        if url is None:
            return
        url = url.strip()
        if not url.startswith(("http://", "https://")):
            messagebox.showerror("地址无效", "请输入以 http:// 或 https:// 开头的下载地址。")
            return
        try:
            task.replace_url(url)
        except ValueError as exc:
            messagebox.showerror("地址无效", str(exc))
            return
        task.error = None
        if task.state in ("error", "expired"):
            task.state = "paused"
        self._save_pending_tasks()
        self._log("已保存候选地址；点击“继续”后校验并恢复，原有分片将保留。")

    def _cancel(self):
        t = self._selected_task()
        if t and t.state in ("queued", "running", "paused", "probing",
                             "error", "expired"):
            t.cancel()

    def _clear_log(self):
        self.log_text.configure(state="normal")
        self.log_text.delete("1.0", "end")
        self.log_text.configure(state="disabled")

    def _enqueue_log(self, msg):
        self.log_queue.put(("log", redact_log(msg)))

    def _enqueue_state(self, state):
        self.log_queue.put(("state", state))

    def _log(self, msg):
        self.log_queue.put(("log", redact_log(msg)))

    def _refresh_hook(self):
        """返回续链回调：过期时执行界面上配置的续链命令。

        命令在调用时才读取（随改随生效），输出最后一行为新的下载地址。
        """
        def _hook(old_url):
            cmd = self._refresh_command
            if not cmd:
                return None
            return make_command_refresh(cmd)(old_url)
        return _hook

    def _show_refresh_help(self):
        messagebox.showinfo(
            "什么是续链命令？",
            "部分下载地址是「临时授权链接」，过一段时间就会失效，"
            "导致大文件下载失败。\n\n"
            "续链命令是一段命令/脚本：下载源过期时本程序自动运行它，"
            "它需要把「新的下载地址」打印在输出的最后一行。\n\n"
            "示例：\n"
            "  python D:/tools/get_new_link.py\n"
            "（旧地址会通过环境变量 TDM_EXPIRED_URL 传入，方便脚本使用）\n\n"
            "留空也可以：过期时会弹窗让你粘贴新地址，直接从断点继续，"
            "已下载内容不会丢失。")

    # -------------------- 浏览器桥接（browser_bridge） --------------------

    def _start_bridge(self):
        """启动本地桥接服务，供浏览器扩展投递下载任务。"""
        if not self.bridge_var.get():
            self.bridge_status_var.set("已关闭")
            return
        if not BRIDGE_AVAILABLE:
            self.bridge_status_var.set("不可用（缺少 browser_bridge.py）")
            return
        if self.bridge is not None:
            return
        try:
            port = self._cfg.get("bridge_port")
            port = int(port) if port else None
        except (TypeError, ValueError):
            port = None
        try:
            rpc_origin = str(self._cfg.get("rpc_origin") or "") if self._cfg.get("rpc_secret") else ""
            self.bridge = BrowserBridge(port=port, on_add=self._bridge_on_add,
                                        on_ping=lambda: {**self._bridge_status_cache, "download_capture": True},
                                        on_tasks=self._bridge_task_list, on_action=self._bridge_on_action,
                                        on_rpc=self._on_rpc, rpc_origin=rpc_origin)
            self.bridge.start()
            self._cfg["bridge_port"] = self.bridge.port
            self.bridge_status_var.set("已开启（端口 %d）" % self.bridge.port)
            self._log("浏览器增强已开启：本机端口 %d。"
                      "安装 browser_ext 扩展后可在浏览器里右键下载。" % self.bridge.port)
        except Exception as e:
            self.bridge = None
            self.bridge_status_var.set("启动失败：%s" % e)
            self._log("浏览器增强启动失败：%s" % e)

    def _stop_bridge(self):
        b = self.bridge
        self.bridge = None
        if b is not None:
            try:
                b.stop()
            except Exception:
                pass

    def _apply_tls_backend(self):
        """在用户启用时准备可选后端，取消勾选后恢复默认后端。"""
        if not self.tls_var.get():
            tls_backend.set_enabled(False)
            self.tls_status_var.set("未启用（使用系统默认 TLS）")
            return
        try:
            if getattr(sys, "frozen", False) and not tls_backend.available():
                self.tls_status_var.set("正在离线安装 TLS 组件…")
                self.update_idletasks()
                tls_backend.install_bundled(Path(APP_DATA_DIR) / "tls-backend")
            if not tls_backend.set_enabled(True):
                raise tls_backend.TlsBackendUnavailable("当前 Python 未安装 curl_cffi")
        except tls_backend.TlsBackendUnavailable as exc:
            tls_backend.set_enabled(False)
            self.tls_var.set(False)
            self.tls_status_var.set(str(exc))
            return
        self.tls_status_var.set("已启用（指纹：%s）" % tls_backend.impersonate())

    def _on_tls_toggle(self):
        self._apply_tls_backend()
        self._save_settings()

    def _on_bridge_toggle(self):
        self._save_settings()
        if self.bridge_var.get():
            self._start_bridge()
        else:
            self._stop_bridge()
            self.bridge_status_var.set("已关闭")
            self._log("浏览器增强已关闭。")

    def _show_bridge_help(self):
        messagebox.showinfo(
            "浏览器增强",
            "开启后，FetchDock 扩展可发送右键下载、网盘和自动接管的任务。\n\n"
            "安装步骤：\n"
            "1. 打开浏览器扩展管理页（Chrome 地址栏输入：chrome://extensions/）\n"
            "2. 打开右上角「开发者模式」开关\n"
            "3. 点「加载已解压的扩展程序」，选择本程序目录下的：\n"
            "   %s\n"
            "4. 在扩展选项开启「自动接管浏览器下载」并授权。\n\n"
            "详细步骤见该目录里的「安装说明.md」。"
            % (APP_ROOT / "browser_ext"))

    # -------------------- 桥接：任务快照与远程操作 --------------------

    def _bridge_task_list(self):
        """GET /tasks 的数据源（HTTP 线程调用）：只读、脱敏的任务快照。

        不返回 URL（直链常带签名）、请求头或 Cookie；只给扩展展示与操作所需的最小字段。
        """
        snapshot = list(self.tasks)
        rows = []
        for bridge_id, pending in list(self._bridge_tasks.items()):
            if isinstance(pending, _PendingTask):
                rows.append({"id": bridge_id, "name": pending.name or os.path.basename(pending.url),
                             "state": "queued", "kind": "http", "dir": "",
                             "downloaded": 0, "total": None, "progress": 0.0, "speed": 0, "eta": None,
                             "error": ""})
        for task in snapshot:
            bridge_id = self._bridge_ids.get(id(task))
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
                "kind": self.task_options.get(id(task), {}).get("kind", "http"),
                "dir": getattr(task, "output_dir", ""),
                "downloaded": st.get("downloaded"),
                "total": st.get("total"),
                "progress": round(st.get("progress") or 0.0, 4),
                "speed": st.get("speed"),
                "eta": st.get("eta"),
                "error": redact_log(st.get("error") or "") if st.get("error") else "",
            })
        return rows

    # -------------------- aria2 兼容入口 --------------------

    def _default_download_dir(self):
        """仅主线程调用：读取界面上的下载目录。"""
        out = self.dir_var.get().strip()
        return out or os.path.join(os.path.expanduser("~"), "Downloads")

    def _download_dir_for_bridge(self):
        """任意线程调用：返回主线程最近一次 tick 缓存的下载目录。"""
        return getattr(self, "_bridge_default_dir", None) or os.path.join(os.path.expanduser("~"), "Downloads")

    def _rpc_service(self):
        """懒构造 aria2 兼容服务；secret 变化时重建。"""
        secret = str(self._cfg.get("rpc_secret") or "")
        service = getattr(self, "_rpc", None)
        if service is not None and service.secret == secret:
            return service
        service = Aria2Service(add_task=self._rpc_add_task, tasks=self._bridge_task_list,
                               action=self._bridge_on_action,   # 投递到主线程执行并等待结果，不碰 Tk
                               options=lambda: {},
                               default_dir=self._download_dir_for_bridge(), secret=secret)
        self._rpc = service
        return service

    def _on_rpc(self, raw):
        """POST /jsonrpc（HTTP 线程调用）。查询/控制只需读快照或在主线程执行动作。"""
        service = self._rpc_service()
        return service.handle(raw)

    def _rpc_add_task(self, url, headers, relative_dir, name):
        """aria2.addUri：预分配任务 ID，投递到主线程，立即返回 GID。"""
        if self._applying_update:
            return None
        target = self._download_dir_for_bridge()
        if relative_dir:
            candidate = os.path.normpath(os.path.join(target, *relative_dir))
            base = os.path.normpath(target)
            if not (candidate + os.sep).startswith(base + os.sep) or candidate == base:
                return None
            target = candidate
        gid = secrets.token_hex(6)
        while gid in self._bridge_tasks:
            gid = secrets.token_hex(6)
        # 先登记占位：aria2 语义要求 addUri 返回的 GID 立即可查，而任务要等主线程 tick 才真正注册
        self._bridge_tasks[gid] = _PendingTask(gid, url, name or "")
        item = normalize_item({"url": url, "filename": name or "", "headers": headers or {}, "kind": "http"})
        item["output_dir"] = target
        item["bridge_id"] = gid
        with self._update_lock:
            self._bridge_queue.put(item)
        return gid

    def _bridge_on_action(self, task_id, action):
        """POST /action（HTTP 线程调用）：投递到主线程执行并等待结果。

        Tk 对象只能在主线程触碰，所以这里只入队；主线程 _process_bridge_actions
        执行后把结果放进 Future。超时或主线程繁忙时返回失败而不阻塞桥接线程。
        """
        if self._applying_update:
            return {"ok": False, "error": "下载器正在更新，请稍后重试。"}
        acknowledged = Future()
        self._bridge_action_queue.put((task_id, action, acknowledged))
        try:
            return acknowledged.result(timeout=self.BRIDGE_ACTION_TIMEOUT)
        except TimeoutError:
            acknowledged.cancel()
            return {"ok": False, "error": "桌面端繁忙，操作未在 %d 秒内完成" % self.BRIDGE_ACTION_TIMEOUT}
        except Exception as exc:
            return {"ok": False, "error": "操作失败：%s" % redact_log(str(exc))}

    def _process_bridge_actions(self):
        """主线程：执行扩展发起的任务操作。"""
        action_queue = getattr(self, "_bridge_action_queue", None)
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
                acknowledged.set_result(self._apply_bridge_action(task_id, action))
            except Exception as exc:
                try:
                    acknowledged.set_result({"ok": False, "error": "操作失败：%s" % redact_log(str(exc))})
                except Exception:
                    pass

    def _apply_bridge_action(self, task_id, action):
        task = self._bridge_tasks.get(task_id)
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
            self._save_pending_tasks()
            return {"ok": True, "message": "已暂停"}
        if action == "resume":
            if state == "queued":
                if self._running_count() >= self.max_concurrent:
                    return {"ok": False, "error": "并行任务已达上限"}
                task.state = "idle"
                task.start()
            elif state in ("paused", "error", "expired"):
                task.resume()
            else:
                return {"ok": False, "error": "任务当前状态不能继续"}
            self._save_pending_tasks()
            return {"ok": True, "message": "已继续"}
        if action == "cancel":
            if state not in ("queued", "running", "paused", "probing", "error", "expired"):
                return {"ok": False, "error": "任务当前状态不能取消"}
            task.cancel()
            self._save_pending_tasks()
            return {"ok": True, "message": "已取消"}
        if action == "open":
            path = getattr(task, "final_path", None)
            if state != "done" or not path or not os.path.exists(path):
                return {"ok": False, "error": "文件尚未生成"}
            os.startfile(path)  # noqa
            return {"ok": True, "message": "已打开"}
        return {"ok": False, "error": "unsupported action"}

    def _bridge_on_add(self, payload):
        if payload.get("source") == "browser-auto-capture":
            return self._bridge_capture(payload)
        with self._update_lock:
            if self._applying_update:
                return {"ok": False, "added": 0, "results": [], "error": "下载器正在更新，请稍后重试。"}
            return self._bridge_accept(payload)

    def _bridge_capture(self, payload):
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
        ok, _ = self._bridge_precheck(item["url"], item["extra_headers"], expected=(size, mime))
        if not ok:
            return declined
        acknowledged = Future()
        with self._update_lock:
            if self._applying_update or time.monotonic() >= deadline:
                return declined
            self._bridge_queue.put(dict(item, capture_ack=acknowledged))
        try:
            if acknowledged.result(timeout=max(0, deadline - time.monotonic())):
                return {"ok": True, "added": 1, "results": [{"ok": True}]}
        except TimeoutError:
            acknowledged.cancel()
        return declined

    def _bridge_accept(self, payload):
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
                ok, info = self._bridge_precheck(url, extra)
                if not ok:
                    results.append(info)
                    continue
            self._bridge_queue.put(normalized)
            results.append({"url": url, "ok": True, "reason": "",
                            "size": info.get("size"),
                            "message": "已提交下载"})
        added = sum(1 for r in results if r.get("ok"))
        return {"ok": True, "added": added, "results": results}

    def _bridge_precheck(self, url, extra_headers, expected=None):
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
            resp = http_open(req, timeout=3 if expected else 6,
                             proxy=self._bridge_proxy_cache or None)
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

    def _add_external_items(self, items):
        """把浏览器扩展投递的任务加入列表（主线程执行）。"""
        out = self.dir_var.get().strip()
        if not out:
            out = os.path.join(os.path.expanduser("~"), "Downloads")
        try:
            threads = max(1, min(64, int(self.threads_var.get())))
        except (TypeError, ValueError, tk.TclError):
            threads = 8
        try:
            rate = max(0, float(self.rate_var.get()))
        except (TypeError, ValueError):
            rate = 0
        proxy = self.proxy_var.get().strip()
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
                task = self._make_task(url, target, threads, rate, kind,
                                       filename=sanitize_filename(it.get("filename")) or None,
                                       proxy=proxy,
                                       extra_headers=it.get("extra_headers"))
                if it.get("bridge_id"):
                    task._bridge_id_hint = it["bridge_id"]
                if self._running_count() >= self.max_concurrent:
                    task.state = "queued"
                    self._register_task(task, kind, rate, proxy, queued=True)
                else:
                    self._register_task(task, kind, rate, proxy)
                    task.start()
                self._log("来自浏览器：已添加 %s [%s]" % (url, kind.upper()))
                added += 1
                if capture is not None:
                    accepted_captures.append(capture)
            except Exception as e:
                if capture is not None:
                    capture.set_result(False)
                if isinstance(it, dict) and it.get("bridge_id"):
                    self._bridge_tasks.pop(it["bridge_id"], None)   # 拒绝的任务不留占位
                self._log("来自浏览器的任务添加失败：%s（%s）"
                          % (it.get("url") if isinstance(it, dict) else it, e))
        if added:
            self._save_pending_tasks()
        for capture in accepted_captures:
            capture.set_result(True)

    def _process_bridge_queue(self):
        """处理扩展投递的任务/操作队列 + 刷新桥接状态缓存（主线程）。"""
        self._process_bridge_actions()
        try:
            self._bridge_proxy_cache = self.proxy_var.get().strip()
            # Tk 变量只能在主线程读取；HTTP 线程（桥接 / addUri）只能用这里缓存的值
            self._bridge_default_dir = self._default_download_dir()
            self._bridge_status_cache = {
                "tasks_total": len(self.tasks),
                "tasks_running": self._running_count(),
                "desktop_version": VERSION,
                "extension_version": self._extension_version,
            }
        except Exception:
            pass
        pending = []
        try:
            while True:
                pending.append(self._bridge_queue.get_nowait())
        except queue.Empty:
            pass
        if pending:
            self._add_external_items(pending)

    def _handle_expired_tasks(self):
        """轮询发现「源已过期」的任务时弹一次换址提示（不重复打扰）。"""
        for t in self.tasks:
            if t.state == "expired":
                if not getattr(t, "_expired_prompted", False):
                    t._expired_prompted = True
                    self._prompt_new_url(t)
            else:
                t._expired_prompted = False

    def _prompt_new_url(self, task):
        """弹窗让用户粘贴新的下载地址（可被测试替换）。"""
        label = task.filename or os.path.basename(task.url) or task.url
        url = TextPrompt(
            "下载源已过期",
            "任务「%s」的下载源已过期：\n%s\n\n"
            "已下载的内容不会丢失。\n"
            "粘贴新的下载地址后将自动从断点继续：\n"
            "（点“取消”可稍后通过“更换下载地址...”手动处理）"
            % (label, task.error or ""),
            parent=self).result
        if url:
            self._supply_new_url(task, url.strip())

    def _supply_new_url(self, task, url):
        """把新地址交给任务并（受并行上限约束地）恢复下载。"""
        if not url.startswith(("http://", "https://")):
            messagebox.showerror("地址无效", "请输入以 http:// 或 https:// 开头的下载地址。")
            return
        if isinstance(task, DownloadTask):
            try:
                task.replace_url(url)
            except ValueError as exc:
                messagebox.showerror("地址无效", str(exc))
                return
        else:
            task.url = url
        task.error = None
        pe = getattr(task, "_pause_evt", None)
        if pe is not None:
            pe.set()
        ce = getattr(task, "_cancel_evt", None)
        if ce is not None:
            ce.clear()
        self._log("已提供新的下载地址，将从断点继续: %s" % url)
        if self._running_count() >= self.max_concurrent:
            task.state = "queued"
            self._log("并行任务已达上限（%d），该任务将排队等待。" % self.max_concurrent)
        else:
            task.state = "idle"
            task.start()
        self._save_pending_tasks()

    # -------------------- 定时刷新 --------------------

    def _tick(self):
        self._drain_logs()
        self._process_bridge_queue()
        if self._process_updates():
            return
        self._handle_expired_tasks()
        self._try_start_queued()
        now = time.time()
        for task in self.tasks:
            item = self.task_rows.get(id(task))
            if not item:
                continue
            st = task.get_stats()
            name = st["filename"] or os.path.basename(st["url"] or task.url)
            state_cn = STATE_CN.get(st["state"], st["state"])
            size = human_size(st["total"]) if st["total"] else human_size(st["downloaded"])
            speed = human_size(st["speed"]) + "/s" if st["speed"] else "-"
            pct = "%.1f%%" % (st["progress"] * 100) if st["total"] else "-"
            values = (name, state_cn, size, speed, pct)
            if self._row_values.get(item) != values:
                self.tree.item(item, values=values)
                self._row_values[item] = values
        summary = "%d 个任务 / %d 项进行中" % (len(self.tasks), self._running_count())
        if self.queue_var.get() != summary:
            self.queue_var.set(summary)
        self._update_progress(now)
        # 任务开始探测后才会得到真实文件名；定期更新恢复记录即可，
        # 无需每 200ms 写磁盘一次。
        if now - self._last_task_save >= 2:
            self._save_pending_tasks()
            self._last_task_save = now
        self.after(200, self._tick)

    def _update_progress(self, now):
        t = self._selected_task()
        self._update_segments(t)
        state = t.state if t else None
        if t is None:
            detail = (0, "选择一个任务", "—", "任务进度与传输状态将在这里显示。")
        else:
            st = t.get_stats()
            detail = (
                st["progress"],
                st["filename"] or os.path.basename(st["url"] or t.url),
                "%.1f%%" % (st["progress"] * 100) if st["total"] else "—",
                "%s   /   %s / %s\n%s/s   /   剩余 %s"
                % (STATE_CN.get(st["state"], st["state"]), human_size(st["downloaded"]),
                   human_size(st["total"]) if st["total"] else "未知",
                   human_size(st["speed"]), human_eta(st["eta"])),
            )
        snapshot = (self.selected, state, detail)
        if snapshot == self._detail_snapshot:
            return
        self._detail_snapshot = snapshot
        for variable, value in zip((self.progress_var, self.detail_name_var,
                                    self.percent_var, self.info_var), detail):
            variable.set(value)
        for button, enabled in (
            (self.pause_button, state in ("queued", "running", "probing")),
            (self.resume_button, state in ("paused", "queued", "error", "expired")
             or (isinstance(t, VideoDownloader) and state == "cancelled")),
            (self.cancel_button, state in ("queued", "running", "paused", "probing", "error", "expired")),
            (self.replace_button, isinstance(t, DownloadTask) and state not in ("running", "probing", "merging")),
        ):
            button.state(["!disabled"] if enabled else ["disabled"])

    def _update_segments(self, task):
        getter = getattr(task, "get_segments", None)
        entries = tuple(getter()) if getter else ()
        if task is None:
            message = "选择任务后显示每段进度。"
        elif getter:
            message = "开始或继续下载后显示分段数据。"
        else:
            message = "此下载方式由外部工具管理，未提供分段数据。"
        width = max(1, self.segment_canvas.winfo_width())
        snapshot = (self.selected, entries, message, width, self.theme_mode)
        if snapshot == self._segment_snapshot:
            return
        changed_task = self._segment_snapshot is None or self._segment_snapshot[0] != self.selected
        self._segment_snapshot = snapshot
        canvas = self.segment_canvas
        canvas.delete("all")
        bg, fg = PALETTES[self.theme_mode]
        if not entries:
            self.segment_heading_var.set("分段进度")
            canvas.create_text(8, 14, text=message, anchor="w", fill=fg, font=FONTS["small"])
            canvas.configure(scrollregion=(0, 0, width, 48))
        else:
            complete = sum(1 for _, done, total, _ in entries if total and done >= total)
            self.segment_heading_var.set("分段 / 分片进度    %d / %d 项已完成" % (complete, len(entries)))
            columns = min(8, len(entries))
            cell_width = (width - 2) / columns
            for index, (name, done, total, unit) in enumerate(entries):
                x = 4 + index % columns * cell_width
                y = 2 + index // columns * 24
                progress = min(1.0, max(0.0, done / total)) if total else 0
                percent = "%.0f%%" % (progress * 100) if total else "—"
                label = "%s  %s" % (name, percent)
                if unit == "片":
                    label = "%s  %d / %d 片  %s" % (name, done, total, percent)
                canvas.create_text(x, y, text=label, anchor="nw", fill=fg, font=FONTS["small"])
                end = x + cell_width - 9
                canvas.create_rectangle(x, y + 17, end, y + 21, fill=bg, outline=fg)
                if progress:
                    canvas.create_rectangle(x, y + 17, x + (end - x) * progress,
                                            y + 21, fill=fg, outline="")
            canvas.configure(scrollregion=(0, 0, width, max(48, ((len(entries) + columns - 1) // columns) * 24)))
        if changed_task:
            canvas.yview_moveto(0)

    def _drain_logs(self):
        messages = []
        # 每轮有界处理，日志持续涌入时仍给缩放、拖动和按钮事件留出时间。
        for _ in range(200):
            try:
                kind, payload = self.log_queue.get_nowait()
            except queue.Empty:
                break
            if kind == "log":
                messages.append(payload)
        if messages:
            self._append_log("\n".join(messages))

    def _append_log(self, msg):
        msg = redact_log(msg)
        self.log_text.configure(state="normal")
        self.log_text.insert("end", msg + "\n")
        self.log_text.see("end")
        self.log_text.configure(state="disabled")

    def _save_settings(self):
        """保存界面设置（目录/线程/限速/代理/并行上限），下次启动自动恢复。"""
        for variable, default, upper in ((self.threads_var, 8, 64),
                                          (self.max_tasks_var, 3, 16)):
            try:
                value = max(1, min(upper, int(variable.get())))
            except (TypeError, ValueError, tk.TclError):
                value = default
            variable.set(value)
        save_config({
            **{key: self._cfg[key] for key in ("rpc_origin", "rpc_secret") if key in self._cfg},
            "theme": self.theme_mode,
            "dir": self.dir_var.get().strip(),
            "threads": self.threads_var.get(),
            "rate": self.rate_var.get().strip(),
            "proxy": self.proxy_var.get().strip(),
            "max_tasks": self.max_tasks_var.get(),
            "refresh_cmd": self.refresh_cmd_var.get().strip(),
            "browser_bridge": bool(self.bridge_var.get()),
            "tls_impersonate": bool(self.tls_var.get()),
            "bridge_port": (self.bridge.port if self.bridge
                            else self._cfg.get("bridge_port")),
        })

    def _on_close(self):
        self._save_settings()
        self._stop_bridge()
        # 先记录任务，再通知下载线程停止，确保“关闭时正在下载”的任务会恢复。
        self._save_pending_tasks()
        for t in self.tasks:
            try:
                if t.state in ("running", "probing", "merging", "paused", "queued"):
                    try:
                        t.cancel(keep_parts=True)
                    except TypeError:
                        t.cancel()
            except Exception:
                pass
        self.destroy()


def run_gui():
    from .native_host import windows_mutex
    lock = windows_mutex(r"Local\TdmDownloaderApp", timeout=0)
    try:
        lock.__enter__()
    except RuntimeError:
        # A browser request must not create a second GUI when the first has its bridge disabled.
        return
    try:
        app = DownloaderApp()
        app.mainloop()
    finally:
        lock.__exit__(None, None, None)


if __name__ == "__main__":
    run_gui()
