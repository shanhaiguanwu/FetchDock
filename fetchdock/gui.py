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
import re
import sqlite3
import subprocess
import time
import threading
import urllib.parse
import urllib.request
import sys
from concurrent.futures import Future
from contextlib import nullcontext
from pathlib import Path
import tkinter as tk
from tkinter import ttk, filedialog
import tkinter.font as tkfont
import secrets

from .downloader import (DownloadTask, make_command_refresh, http_open,
                        DEFAULT_UA, infer_filename, sanitize_filename)
from .diagnostics import DIAGNOSES, failure_kind
from .download_history import DownloadHistory, HistoryWindow
from .batch_import import BatchImportWindow
from .hls_downloader import HlsDownloader
from .dash_downloader import DashDownloader
from .video_downloader import VideoDownloader, is_video_url
from .ui_theme import (FONTS, THEME_LABELS, Scrollbar, TextPrompt, Theme, _titlebar, apply_theme,
                       ask_yes_no, draw_progress, image_from_rows, rounded_rows, show_message,
                       style_tree, sync_titlebar, wrap_text)
from .icons import icon_image
from .raster import clear_shapes, scaled
from .window_frame import extend_caption, set_caption_layout
from .queue_table import QueueOverlay
from .transfer import normalize_item, redact_log
from .app_version import VERSION
from .paths import APP_ROOT
from . import updater
from . import tls_backend
from . import mirror_source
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
_CANCELLABLE_STATES = ("queued", "running", "paused", "probing", "error", "expired")
_LIVE_STYLES = {"running": "BadgePrimary.TLabel", "probing": "BadgePrimary.TLabel",
                 "merging": "BadgePrimary.TLabel", "done": "BadgeSuccess.TLabel",
                 "error": "BadgeDestructive.TLabel", "expired": "BadgeDestructive.TLabel"}
PAGE_TITLES = {"queue": "下载队列", "resume": "恢复断点任务", "proxy": "代理与自动续链",
               "mirror": "镜像测速", "theme": "主题", "bridge": "浏览器增强",
               "bridge_help": "安装说明", "tls": "TLS 指纹伪装", "version": "版本"}


def state_label(state):
    return STATE_CN.get(state, state)


def in_progress(state):
    """进行中：正在传输（含探测与合并），不含排队。"""
    return state in ("probing", "running", "merging")


def _download_limit(value, fallback, upper):
    try:
        return max(1, min(upper, int(value)))
    except (TypeError, ValueError, OverflowError):
        return fallback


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
        self.geometry("1320x900")
        self.minsize(1180, 760)

        self.log_queue = queue.Queue()
        self.tasks = []            # 所有任务对象（含已完成的）
        self._removed_http_tasks = []
        self.task_rows = {}        # id(task) -> treeview item id
        self._row_values = {}     # 只重绘实际变化的任务行
        self._detail_snapshot = None
        self._segment_snapshot = None
        self.task_options = {}     # id(task) -> 可恢复的创建参数
        self.download_history = DownloadHistory(Path(APP_DATA_DIR) / "history.sqlite3")
        self._pending_history = []
        self._history_save_failed = False
        self._history_window = None
        self._batch_import_window = None
        self.selected = None       # 当前选中任务 id
        self._last_tick = time.time()
        self._last_bytes = {}
        self._last_task_save = 0.0
        self.bridge = None           # 浏览器桥接服务（可选）
        self._bridge_queue = queue.Queue()  # 扩展投递的任务（HTTP 线程 → 主线程）
        self._bridge_folder_items = {}
        self._bridge_folder_choices = {}
        self._bridge_action_queue = queue.Queue()  # 扩展发起的任务操作（HTTP 线程 → 主线程）
        self._bridge_proxy_cache = ""
        self._bridge_status_cache = {}
        self._browser_reconnect = None
        self._reconnect_token = None
        self._bridge_ids = {}         # id(task) -> 桥接任务 ID
        self._bridge_tasks = {}       # 桥接任务 ID -> task
        self._update_lock = threading.Lock()
        self._applying_update = False
        self._update_events = queue.Queue()
        self._update_busy = False
        self._pending_update = None
        # 镜像测速：探测失败后由后台线程测速，主线程只负责弹窗
        self._mirror_queue = queue.Queue()
        self._mirror_prompted = set()        # id(task)，每个任务只弹一次
        self._mirror_dialog = None
        self._mirror_measuring = False       # 手动测速进行中
        self._mirror_result = None           # 最近一次手动测速结果（由 _cfg 恢复）
        self._extension_version = json.loads((APP_ROOT / "browser_ext" / "manifest.json").read_text(encoding="utf-8"))["version"]

        self._cfg = load_config()
        self._mirror_auto = bool(self._cfg.get("mirror_autotest", True))
        saved = self._cfg.get("mirror_last_result")
        self._mirror_result = saved if isinstance(saved, dict) else None
        saved_theme = self._cfg.get("theme")
        self.theme_mode = "light" if saved_theme == "light" else "dark"
        if os.environ.get("TDM_BROWSER_START") == "1":
            self._cfg["browser_bridge"] = True
            self._cfg["bridge_port"] = 16788
        self.threads_per_task = _download_limit(self._cfg.get("threads"), 8, 64)
        self.max_concurrent = _download_limit(self._cfg.get("max_tasks"), 3, 16)
        self._build_ui()
        self._restore_tasks()
        self.threads_var.trace_add("write", self._on_download_limits_change)
        self.max_tasks_var.trace_add("write", self._on_download_limits_change)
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
        t = self._theme = Theme(self.theme_mode)
        self._bg, self._fg = t.background, t.foreground
        self._last_error_line = None
        self._hover_item = None
        self._rate_wrapped = False
        self._full_name = "选择一个任务"
        self._error_text = ""
        self._error_state = None
        self._glyphs = {}
        self._icons = {}
        self._fonts = {}
        self._nav_rows = {}
        self._nav_key = "queue"
        self._pages = {}
        self._page_key = "queue"
        self._sidebar_collapsed = bool(self._cfg.get("sidebar_collapsed", False))
        self._sidebar_anim = None
        self._queue_filter = "all"
        self._queue_compact = False
        self._queue_density_job = None
        self._filter_states = None
        self._row_meta = {}
        self._row_actions_job = None
        self._painted = []
        self.theme_label = tk.StringVar(value=self._theme_button_text())
        self.bridge_var = tk.BooleanVar(value=bool(self._cfg.get("browser_bridge", True)))
        self.bridge_status_var = tk.StringVar(value="未启动")
        self.tls_var = tk.BooleanVar(value=bool(self._cfg.get("tls_impersonate", False)))
        self.tls_status_var = tk.StringVar(value="")
        if getattr(sys, "frozen", False):
            self.update_status = tk.StringVar(value="%s · 自动更新已开启" % VERSION)
        self.bridge_status_var.trace_add("write", lambda *_: self._sync_status())
        self.tls_status_var.trace_add("write", lambda *_: self._sync_status())
        if hasattr(self, "update_status"):
            self.update_status.trace_add("write", lambda *_: self._sync_status())
        self.columnconfigure(0, weight=1)
        self.rowconfigure(0, weight=1)
        body = self._paint(tk.Frame(self, highlightthickness=0, bd=0), "page")
        body.grid(row=0, column=0, sticky="nsew", padx=8, pady=8)
        self._build_sidebar(body)
        self._build_main(body)
        self._build_pages()
        self._select_page("queue")
        self._rebuild_glyphs()
        self._refresh_copy_button()
        self._update_progress(time.time())
        self.after_idle(self.url_entry.focus_set)
        sync_titlebar(self, self.theme_mode)
        if os.name == "nt":
            self.bind("<Map>", lambda event: self._extend_sidebar_into_caption(body)
                      if event.widget is self else None, add="+")
            self.after_idle(self._extend_sidebar_into_caption, body)
        self.bind("<Control-b>", lambda _event: self._toggle_sidebar())

    def _extend_sidebar_into_caption(self, body):
        if hasattr(self, "_window_controls") or not extend_caption(self, body):
            return
        # A child of the window, not of the padded body: Windows clips a child to
        # its parent, and the close button's fill has to reach the window's
        # top-right corner the way the system caption does.
        controls = self._window_controls = ttk.Frame(self, style="Page.TFrame")
        style = "PageIcon.TButton"
        close = ttk.Button(controls, style="PageCloseIcon.TButton", command=self._on_close)
        self._window_buttons = (
            ttk.Button(controls, style=style, command=self.iconify),
            ttk.Button(controls, style=style, command=self._toggle_maximize),
            close,
        )
        for button in self._window_buttons:
            # Each button is 40px wide with a 36px plate, so the padding is what
            # opens the gap between the three plates (12px with padx=4). The close
            # button fills its whole cell on hover, so it reaches the window edge.
            button.pack(side="left", padx=(6, 0) if button is close else 4)
        self._close_hovered = False
        close.bind("<Enter>", lambda _event: self._set_close_hovered(True), add="+")
        close.bind("<Leave>", lambda _event: self._set_close_hovered(False), add="+")
        close.bind("<ButtonRelease-1>", lambda _event: self._paint_window_buttons(), add="+")
        self._paint_window_buttons()

        def place_controls(event):
            height = event.height
            self._main.place_configure(y=height, height=-height)
            set_caption_layout(self._sidebar.winfo_width(), height, event.width)

        controls.bind("<Configure>", place_controls)
        controls.place(relx=1, y=0, anchor="ne")
        self.bind("<Configure>", self._paint_window_buttons, add="+")

    def _set_close_hovered(self, hovered):
        self._close_hovered = hovered
        self._paint_window_buttons()

    def _paint_window_buttons(self, event=None):
        if (event is not None and event.widget is not self) or not hasattr(self, "_window_buttons"):
            return
        expand = "restore" if self.state() == "zoomed" else "maximize"
        t = self._theme
        # White on the red fill; the same muted grey as the other two otherwise.
        close = self._window_buttons[2]
        on_red = getattr(self, "_close_hovered", False) or close.instate(["pressed"])
        close_color = t.primary_foreground if on_red else t.muted_foreground
        colors = (t.muted_foreground, t.muted_foreground, close_color)
        for button, icon, color in zip(self._window_buttons, ("minimize", expand, "close"), colors):
            image = self._icon(icon, color)
            if self.tk.splitlist(button.cget("image")) != (str(image),):
                button.configure(image=image)

    def _toggle_maximize(self):
        self.state("normal" if self.state() == "zoomed" else "zoomed")

    def _paint(self, widget, role):
        """Register a plain Tk widget so a theme switch can repaint it."""
        self._painted.append((widget, role))
        self._apply_paint(widget, role)
        return widget

    def _apply_paint(self, widget, role):
        t = self._theme
        color = {"page": t.background, "caption": t.background, "card": t.card,
                 "sidebar": t.sidebar, "popover": t.popover}.get(role, t.background)
        try:
            if role == "text":
                widget.configure(background=t.card, foreground=t.foreground,
                                 selectbackground=t.primary, selectforeground=t.primary_foreground,
                                 insertbackground=t.foreground)
            elif role == "label":
                widget.configure(bg=color, fg=t.foreground)
            elif role == "muted-label":
                widget.configure(bg=color, fg=t.muted_foreground)
            else:
                widget.configure(bg=color)
        except tk.TclError:
            pass

    def _wrap(self, text, width=480, font="body"):
        """Wrap a paragraph so no line starts with closing punctuation."""
        if font not in self._fonts:
            self._fonts[font] = tkfont.Font(self, font=FONTS[font])
        return wrap_text(text, width, self._fonts[font].measure)

    def _note(self, parent, text, *, font="body", width=480, style="Muted.TLabel", **pack):
        """A wrapped paragraph under a title."""
        label = ttk.Label(parent, text=self._wrap(text, width, font), justify="left", style=style)
        label.pack(anchor="w", **pack)
        return label

    def _icon(self, kind, color):
        key = (kind, color)
        if key not in self._icons:
            self._icons[key] = icon_image(self, kind, color)
        return self._icons[key]

    # ------------------------------------------------------------- 侧边栏

    SIDEBAR_WIDTH = 264
    SIDEBAR_ICON_WIDTH = 64
    SIDEBAR_GAP = 8
    SIDEBAR_ANIMATION_SECONDS = 0.18

    def _build_sidebar(self, parent):
        width = self.SIDEBAR_ICON_WIDTH if self._sidebar_collapsed else self.SIDEBAR_WIDTH
        side = ttk.Frame(parent, style="Panel.TFrame", padding=(12, 14, 12, 12),
                         width=width)
        side.place(x=0, y=0, width=width, relheight=1)
        side.pack_propagate(False)
        side.bind("<Configure>", lambda event: self._fit_sidebar_controls(event.width))
        side.bind("<Destroy>", self._cancel_sidebar_animation)
        self._sidebar = side
        self._sidebar_compact = None
        self._sidebar_caps = self._make_sidebar_caps()

        brand = ttk.Frame(side, style="Sidebar.TFrame")
        brand.pack(fill="x", pady=(0, 12))
        self._sidebar_button = ttk.Button(brand, style="SidebarIcon.TButton",
                                          image=self._icon("panel", self._theme.muted_foreground),
                                          command=self._toggle_sidebar)
        self._sidebar_button.pack(side="right")
        self._tip_bind(self._sidebar_button, "收起或展开侧边栏（Ctrl+B）")
        mark = self._sidebar_brand = ttk.Frame(brand, style="Sidebar.TFrame")
        logo = ttk.Label(mark, image=self._brand_image(), style="Sidebar.TLabel")
        logo.pack(side="left")
        wordmark = ttk.Label(mark, text="FetchDock", style="Sidebar.Brand.TLabel")
        wordmark.pack(side="left", padx=(8, 0))
        version = ttk.Label(mark, text=VERSION, style="Sidebar.Muted.Small.TLabel")

        def fit_brand(event):
            width = logo.winfo_reqwidth() + wordmark.winfo_reqwidth() + version.winfo_reqwidth() + 16
            if event.width >= width:
                version.pack(side="left", padx=(8, 0))
            else:
                version.pack_forget()

        mark.bind("<Configure>", fit_brand)

        self._quick_button = ttk.Button(side, style="SidebarPrimary.TButton", compound="left",
                                        image=self._icon("plus", self._theme.primary_foreground),
                                        command=self._focus_new_task)
        self._quick_button.pack(fill="x", pady=(0, 10))
        self._tip_bind(self._quick_button, "新建下载")
        self._nav_row(side, "queue", "list", "下载队列", lambda: self._select_page("queue"))
        self._nav_row(side, "history", "clock", "下载历史", self._open_history)
        self._nav_row(side, "batch", "files", "批量导入", self._open_batch_import)
        self._sidebar_group_label = ttk.Label(side, text="设置", style="Sidebar.Muted.Small.TLabel")
        self._sidebar_group_label.pack(anchor="w", padx=10, pady=(14, 4))
        for key, kind, text in (("resume", "download", "恢复断点任务"),
                                ("proxy", "globe", "代理与自动续链"),
                                ("mirror", "activity", "镜像测速"),
                                ("theme", "theme", "主题"),
                                ("bridge", "link", "浏览器增强"),
                                ("bridge_help", "help", "安装说明"),
                                ("tls", "shield", "TLS 指纹伪装")):
            self._nav_row(side, key, kind, text, lambda name=key: self._open_settings(name))
        if getattr(sys, "frozen", False):
            self._nav_row(side, "version", "info", "版本", lambda: self._open_settings("version"))
        self._status_row = self._nav_row(side, "status", "link", "", lambda: self._open_settings("bridge"))
        self._status_row.pack_configure(side="bottom", pady=(6, 0))
        ttk.Separator(side, orient="horizontal").pack(side="bottom", fill="x", pady=(10, 0))
        self._fit_sidebar_controls(width)

    def _fit_sidebar_controls(self, width):
        if hasattr(self, "_window_controls"):
            set_caption_layout(width, self._window_controls.winfo_height(), self._window_controls.winfo_width())
        # Keep the widget tree and row positions stable during the resize.
        compact = width < 128
        if compact == self._sidebar_compact:
            return
        self._sidebar_compact = compact
        if compact:
            self._sidebar_brand.pack_forget()
        else:
            self._sidebar_brand.pack(side="left", fill="x", expand=True)
        self._sidebar_group_label.configure(text=" " if compact else "设置")
        self._quick_button.configure(text="" if compact else "新建下载")

    def _brand_image(self):
        if getattr(self, "_brand_mark", None) is None:
            path = Path(__file__).with_name("assets") / "brand-marks.png"
            sizes = range(24, 97, 6)
            size = min(sizes, key=lambda candidate: abs(candidate - scaled(self, 24)))
            offset = sum(range(24, size, 6))
            try:
                source = tk.PhotoImage(master=self, file=str(path))
                self._brand_mark = tk.PhotoImage(master=self, width=size, height=size)
                self.tk.call(str(self._brand_mark), "copy", str(source),
                             "-from", 0, offset, size, offset + size)
            except tk.TclError:
                self._brand_mark = self._icon("download", self._theme.foreground)
        return self._brand_mark

    def _toggle_sidebar(self):
        self._cancel_sidebar_animation()
        self._hide_tip()
        start = self._sidebar.winfo_width()
        self._sidebar_collapsed = not self._sidebar_collapsed
        target = self.SIDEBAR_ICON_WIDTH if self._sidebar_collapsed else self.SIDEBAR_WIDTH
        distance = abs(target - start)
        span = self.SIDEBAR_WIDTH - self.SIDEBAR_ICON_WIDTH
        duration = self.SIDEBAR_ANIMATION_SECONDS * min(1, distance / span)
        # Keep the main area at its current width while moving it alongside the
        # sidebar. Tk can then reflow the table and cards once, at the final width.
        if duration:
            self._main.place_configure(relwidth=0, width=self._main.winfo_width())
        self._animate_sidebar(start, target, time.perf_counter(), duration)

    def _cancel_sidebar_animation(self, _event=None):
        if self._sidebar_anim is not None:
            self.after_cancel(self._sidebar_anim)
            self._sidebar_anim = None

    def _animate_sidebar(self, start, target, started, duration):
        elapsed = time.perf_counter() - started
        if elapsed >= duration:
            self._sidebar_anim = None
            self._sidebar.place_configure(width=target)
            inset = target + self.SIDEBAR_GAP
            self._main.place_configure(x=inset, relwidth=1, width=-inset)
            persisted = load_config()
            persisted["sidebar_collapsed"] = self._sidebar_collapsed
            save_config(persisted)
            return
        progress = elapsed / duration
        eased = progress * progress * (3 - 2 * progress)
        width = round(start + (target - start) * eased)
        self._sidebar.place_configure(width=width)
        self._main.place_configure(x=width + self.SIDEBAR_GAP)
        self._sidebar_anim = self.after(15, self._animate_sidebar, start, target, started, duration)

    def _make_sidebar_caps(self):
        t = self._theme
        # Keep the rounded ends and stretch the middle as the row clips to the rail.
        rows = rounded_rows(16, 32, 8, t.sidebar_accent, outside=t.sidebar)
        return (image_from_rows(self, [row[:8] for row in rows]),
                image_from_rows(self, [row[8:] for row in rows]))

    def _nav_row(self, parent, key, kind, text, command):
        canvas = tk.Canvas(parent, height=32, highlightthickness=0, bd=0, cursor="hand2")
        canvas.pack(fill="x", pady=1)
        left = canvas.create_image(0, 0, anchor="nw")
        middle = canvas.create_rectangle(0, 0, 0, 32, outline="")
        right = canvas.create_image(0, 0, anchor="nw")
        icon = (canvas.create_oval(0, 0, 0, 0, outline="") if key == "status"
                else canvas.create_image(0, 0, anchor="nw"))
        label = canvas.create_text(34, 16, anchor="w")

        def enter(_event):
            self._paint_nav_row(key, hover=True)
            if text and self._sidebar_collapsed and self._sidebar_anim is None:
                self._show_tip(canvas, text)

        def leave(_event):
            self._paint_nav_row(key, hover=False)
            self._hide_tip()

        canvas.bind("<Button-1>", lambda _event: command())
        canvas.bind("<Enter>", enter)
        canvas.bind("<Leave>", leave)
        canvas.bind("<Configure>", lambda event: self._position_nav_row(key, event.width))
        self._nav_rows[key] = {"canvas": canvas, "kind": kind, "text": text, "hover": False,
                               "plate": (left, middle, right), "icon": icon, "label": label}
        self._paint(canvas, "sidebar")
        self._paint_nav_row(key)
        return canvas

    def _position_nav_row(self, key, width):
        row = self._nav_rows[key]
        canvas = row["canvas"]
        inset = min(4, max(0, (56 - width) // 4))
        if key == self._nav_key or row["hover"]:
            left, middle, right = row["plate"]
            edge = max(inset + 16, width - inset)
            canvas.coords(left, inset, 0)
            canvas.coords(middle, inset + 8, 0, edge - 8, 32)
            canvas.coords(right, edge - 8, 0)
        if key == "status":
            x = 13 + inset
            canvas.coords(row["icon"], x, 13, x + 6, 19)
        else:
            size = scaled(self, 16)
            canvas.coords(row["icon"], 10 + inset // 2 + (16 - size) // 2, (32 - size) // 2)
        canvas.itemconfigure(row["label"], state="normal" if width >= 54 else "hidden")

    def _paint_nav_row(self, key, hover=None):
        row = self._nav_rows[key]
        t = self._theme
        if hover is not None:
            row["hover"] = hover
        canvas = row["canvas"]
        active = key == self._nav_key
        state = "normal" if active or row["hover"] else "hidden"
        left, middle, right = row["plate"]
        canvas.itemconfigure(left, image=self._sidebar_caps[0], state=state)
        canvas.itemconfigure(middle, fill=t.sidebar_accent, state=state)
        canvas.itemconfigure(right, image=self._sidebar_caps[1], state=state)
        self._position_nav_row(key, canvas.winfo_width())
        if key == "status":
            status = self.bridge_status_var.get()
            online = status.startswith("已开启") or status.startswith("已启用")
            canvas.itemconfigure(row["icon"], fill=t.success if online else t.muted_foreground)
            text = status.split("（")[0] if online else (status or "未启动")
            canvas.itemconfigure(row["label"], text="浏览器增强 · " + text,
                                 fill=t.muted_foreground, font=FONTS["small"])
            return
        kind = ("sun" if self.theme_mode == "light" else "moon") if row["kind"] == "theme" else row["kind"]
        color = t.foreground if active else t.muted_foreground
        canvas.itemconfigure(row["icon"], image=self._icon(kind, color))
        canvas.itemconfigure(row["label"], text=row["text"], fill=t.foreground,
                             font=(FONTS["body"][0], FONTS["body"][1], "bold" if active else "normal"))

    def _sync_status(self):
        if "status" in self._nav_rows:
            self._paint_nav_row("status")

    # --------------------------------------------------------------- 主区域

    def _build_main(self, parent):
        main = self._main = ttk.Frame(parent, style="Page.TFrame")
        inset = int(self._sidebar.place_info()["width"]) + self.SIDEBAR_GAP
        main.place(x=inset, y=0, relwidth=1, width=-inset, relheight=1)
        main.columnconfigure(0, weight=1)
        main.rowconfigure(2, weight=1)
        self._build_header(main)
        ttk.Separator(main, orient="horizontal").grid(row=1, column=0, sticky="ew")
        self._page_host = ttk.Frame(main, style="Page.TFrame", padding=(24, 16, 24, 16))
        self._page_host.grid(row=2, column=0, sticky="nsew")
        self._page_host.columnconfigure(0, weight=1)
        self._page_host.rowconfigure(0, weight=1)
        self._build_queue_page(self._page_host)

    def _build_header(self, parent):
        """The site header: breadcrumb on the left, actions on the right."""
        header = ttk.Frame(parent, style="Page.TFrame", padding=(24, 0, 24, 0))
        header.grid(row=0, column=0, sticky="ew")
        crumb = ttk.Frame(header, style="Page.TFrame")
        crumb.pack(side="left", pady=13)
        ttk.Label(crumb, text="FetchDock", style="Page.Muted.TLabel").pack(side="left")
        ttk.Label(crumb, text="/", style="Page.Muted.TLabel").pack(side="left", padx=8)
        self._crumb_label = ttk.Label(crumb, text=PAGE_TITLES["queue"], style="Page.Section.TLabel")
        self._crumb_label.pack(side="left")
        actions = ttk.Frame(header, style="Page.TFrame")
        actions.pack(side="right", pady=6)
        self._theme_button = ttk.Button(actions, style="PageIcon.TButton", command=self._toggle_theme)
        self._theme_button.pack(side="right")
        self._tip_bind(self._theme_button, self._theme_button_text)

    def _build_queue_page(self, host):
        page = ttk.Frame(host, style="Page.TFrame")
        page.grid(row=0, column=0, sticky="nsew")
        page.columnconfigure(0, weight=1)
        page.rowconfigure(2, weight=1)
        self._queue_page = page
        self._pages["queue"] = page
        self._build_stats(page)
        self._build_cards(page)
        self._build_queue(page)
        self._build_log(page)
        page.bind("<Configure>", self._on_queue_page_configure)

    def _build_stats(self, page):
        row = self._stats_row = ttk.Frame(page, style="Page.TFrame")
        row.grid(row=0, column=0, sticky="ew", pady=(0, 12))
        self._stat_vars = {}
        notes = (("total", "全部任务", "超出并行上限的任务会自动排队。"),
                 ("running", "进行中", "含探测与合并中的任务。"),
                 ("done", "已完成", "可在下载历史中查看。"),
                 ("attention", "需处理", "选中任务查看诊断并更换地址。"))
        for index, (key, label, note) in enumerate(notes):
            row.columnconfigure(index, weight=1, uniform="stat")
            card = ttk.Frame(row, style="Card.TFrame", padding=(16, 12, 16, 12))
            card.grid(row=0, column=index, sticky="nsew", padx=(0, 12) if index < 3 else 0)
            head = ttk.Frame(card)
            head.pack(fill="x")
            ttk.Label(head, text=label, style="Muted.Small.TLabel").pack(side="left")
            badge = tk.StringVar(value="")
            ttk.Label(head, textvariable=badge, style="BadgeOutline.TLabel").pack(side="right")
            number = tk.StringVar(value="0")
            ttk.Label(card, textvariable=number, style="Figure.TLabel").pack(anchor="w", pady=(4, 4))
            ttk.Label(card, text=note, style="Muted.Small.TLabel").pack(anchor="w")
            self._stat_vars[key] = (number, badge)

    def _build_cards(self, page):
        row = self._cards_row = ttk.Frame(page, style="Page.TFrame")
        row.grid(row=1, column=0, sticky="ew", pady=(0, 12))
        row.columnconfigure(0, weight=3)
        row.columnconfigure(1, weight=2)
        self._build_new_card(row)
        self._build_file_card(row)
        row.bind("<Configure>", self._on_queue_cards_configure)

    def _build_new_card(self, top):
        card = ttk.Frame(top, style="Card.TFrame", padding=16)
        card.grid(row=0, column=0, sticky="nsew", padx=(0, 12))
        self.new_card = card
        heading = self._new_heading = ttk.Frame(card)
        heading.pack(fill="x", pady=(0, 10))
        ttk.Label(heading, text="新建下载", style="Section.TLabel").pack(side="left")
        self.batch_button = ttk.Button(heading, text="批量导入", style="OutlineSm.TButton",
                                       command=self._open_batch_import)
        self.batch_button.pack(side="right")
        url_head = ttk.Frame(card)
        url_head.pack(fill="x")
        ttk.Label(url_head, text="下载地址").pack(side="left")
        ttk.Label(url_head, text="自动识别类型 · Enter 添加",
                  style="Muted.Small.TLabel").pack(side="right")
        url_row = self._url_row = ttk.Frame(card)
        url_row.pack(fill="x", pady=(4, 10))
        self.url_var = tk.StringVar()
        self.url_entry = ttk.Entry(url_row, textvariable=self.url_var)
        self.url_entry.pack(side="left", fill="x", expand=True)
        self.url_entry.bind("<Return>", lambda e: self._add_task())
        add = ttk.Button(url_row, text="添加任务", style="Primary.TButton", command=self._add_task)
        add.pack(side="left", padx=(8, 0))
        ttk.Label(card, text="保存位置").pack(anchor="w")
        self._path_row = ttk.Frame(card)
        self._path_row.pack(fill="x", pady=(4, 0))
        self.dir_var = tk.StringVar(value=self._cfg.get("dir", os.path.join(os.path.expanduser("~"), "Downloads")))
        self._download_dir = self.dir_var.get()
        self._updating_task_directory = False
        self.dir_var.trace_add("write", self._remember_download_dir)
        path_host = ttk.Frame(self._path_row)
        path_host.pack(side="left", fill="x", expand=True)
        self.dir_entry = ttk.Entry(path_host, textvariable=self.dir_var, style="Path.TEntry")
        self.dir_entry.pack(fill="x")
        self._dir_button = ttk.Button(path_host, style="PathIcon.TButton", cursor="hand2",
                                      command=self._choose_dir)
        self._dir_button.place(relx=1, rely=0.5, x=-scaled(self, 8), anchor="e")
        self._tip_bind(self._dir_button, "选择保存目录")
        self._open_dir_button = ttk.Button(self._path_row, text="打开目录", command=self._open_dir)
        self._open_dir_button.pack(side="left", padx=(8, 0))
        self._rate_group = ttk.Frame(card)
        self._rate_group.pack(in_=self._path_row, side="left", padx=(8, 0))
        ttk.Label(self._rate_group, text="每项线程").pack(side="left")
        self.threads_var = tk.IntVar(value=self.threads_per_task)
        threads = ttk.Spinbox(self._rate_group, from_=1, to=64, textvariable=self.threads_var,
                              width=3, command=self._on_download_limits_change)
        threads.pack(side="left", padx=(8, 12))
        threads.bind("<FocusOut>", self._commit_download_limits)
        threads.bind("<Return>", self._commit_download_limits)
        self._tip_bind(threads, "分段下载实时调整；使用 yt-dlp 的任务在下次启动或继续时应用")
        ttk.Label(self._rate_group, text="限速 KB/s").pack(side="left")
        self.rate_var = tk.StringVar(value=str(self._cfg.get("rate", 0)))
        ttk.Entry(self._rate_group, textvariable=self.rate_var, width=6).pack(side="left", padx=(8, 8))
        ttk.Label(self._rate_group, text="0 表示不限速", style="Muted.Small.TLabel").pack(side="left")
        card.bind("<Configure>", self._reflow_path)

    def _build_file_card(self, top):
        t = self._theme
        card = ttk.Frame(top, style="Card.TFrame", padding=16)
        card.grid(row=0, column=1, sticky="nsew")
        self.file_card = card
        head = ttk.Frame(card)
        head.pack(fill="x")
        title = ttk.Frame(head)
        title.pack(side="left", fill="x", expand=True)
        self.detail_name_var = tk.StringVar(value="选择一个任务")
        self.detail_name_label = ttk.Label(title, textvariable=self.detail_name_var, style="Section.TLabel")
        self.detail_name_label.pack(anchor="w")
        self.live_var = tk.StringVar(value="未选")
        self.live_badge = ttk.Label(title, textvariable=self.live_var, style="BadgeOutline.TLabel")
        self.live_badge.pack(anchor="w", pady=(6, 0))
        tail = ttk.Frame(head)
        tail.pack(side="right")
        self.percent_var = tk.StringVar(value="—")
        ttk.Label(tail, textvariable=self.percent_var, style="Figure.TLabel").pack(anchor="e")
        self.info_var = tk.StringVar(value="任务进度与传输状态将在这里显示。")
        self.detail_info_label = ttk.Label(card, textvariable=self.info_var, style="Muted.Small.TLabel",
                                           justify="left")
        self.detail_info_label.pack(anchor="w", pady=(10, 10))
        self.progress_var = tk.DoubleVar(value=0)
        self.progress_canvas = self._paint(
            tk.Canvas(card, height=scaled(self, 8), highlightthickness=0, bd=0), "card")
        self.progress_canvas.pack(fill="x", pady=(0, 12))
        self.progress_canvas.bind("<Configure>", lambda e: self._draw_progress(getattr(self, "_progress_state", None)))
        self.diagnostic_panel = ttk.Frame(card, style="Alert.TFrame", padding=(12, 10, 12, 10))
        self.diagnostic_reason = ttk.Label(self.diagnostic_panel, style="AlertTitle.TLabel")
        self.diagnostic_reason.pack(anchor="w", pady=(0, 4))
        self.diagnostic_hint = ttk.Label(self.diagnostic_panel, style="Muted.TLabel", justify="left")
        self.diagnostic_hint.pack(fill="x", pady=(0, 8))
        self.diagnostic_panel.bind("<Configure>", self._fit_diagnostic)
        diagnostic_actions = ttk.Frame(self.diagnostic_panel)
        diagnostic_actions.pack(fill="x")
        self.diagnostic_action = ttk.Button(diagnostic_actions, style="PrimarySm.TButton")
        self.diagnostic_action.pack(side="left")
        self.diagnostic_copy = ttk.Button(diagnostic_actions, text="复制诊断", style="OutlineSm.TButton")
        self.diagnostic_copy.pack(side="left", padx=(8, 0))
        self.segment_heading_var = tk.StringVar(value="分段进度")
        self.segment_heading = ttk.Label(card, textvariable=self.segment_heading_var,
                                         style="Muted.Small.TLabel")
        self.segment_heading.pack(anchor="w", pady=(0, 6))
        segments = self._segments_frame = ttk.Frame(card)
        segments.pack(fill="x")
        segments.columnconfigure(0, weight=1)
        self.segment_canvas = self._paint(
            tk.Canvas(segments, height=56, borderwidth=0, highlightthickness=0, takefocus=True,
                      yscrollincrement=24), "card")
        self.segment_canvas.grid(row=0, column=0, sticky="ew")
        segment_scroll = Scrollbar(segments, orient="vertical", command=self.segment_canvas.yview)
        segment_scroll.grid(row=0, column=1, sticky="ns")
        self.segment_canvas.configure(yscrollcommand=segment_scroll.set)
        self.segment_canvas.bind("<Configure>", lambda e: self._update_segments(self._selected_task()))
        for key, direction in (("<Up>", -1), ("<Down>", 1)):
            self.segment_canvas.bind(key, lambda e, d=direction: self.segment_canvas.yview_scroll(d, "units"))
        self.segment_canvas.bind("<MouseWheel>", lambda e:
                                 self.segment_canvas.yview_scroll(-int(e.delta / 120), "units") or "break")
        actions = self._detail_actions = ttk.Frame(card)
        actions.pack(fill="x", pady=(12, 0))
        self.detail_transfer_button = ttk.Button(actions, text="暂停", style="OutlineSm.TButton",
                                                 command=self._detail_transfer)
        self.detail_transfer_button.pack(side="left")
        self.detail_cancel_button = ttk.Button(actions, text="取消", style="DestructiveSm.TButton",
                                               command=self._cancel)
        self.detail_cancel_button.pack(side="left", padx=(8, 0))
        self.detail_folder_button = ttk.Button(actions, text="打开文件位置", style="OutlineSm.TButton",
                                               command=self._reveal_task_folder)
        self.detail_folder_button.pack(side="left", padx=(8, 0))
        self.detail_folder_button.pack_forget()
        self.detail_replace_button = ttk.Button(actions, text="更换地址", style="Link.TButton",
                                                command=self._replace_url)
        self.detail_replace_button.pack(side="right")
        card.bind("<Configure>", self._fit_filename)

    def _build_queue(self, page):
        t = self._theme
        section = ttk.Frame(page, style="Page.TFrame")
        section.grid(row=2, column=0, sticky="nsew")
        section.columnconfigure(0, weight=1)
        section.rowconfigure(1, weight=1)
        toolbar = ttk.Frame(section, style="Page.TFrame")
        toolbar.grid(row=0, column=0, sticky="ew", pady=(0, 8))
        tabs = ttk.Frame(toolbar, style="TabsList.TFrame", padding=scaled(self, 4))
        tabs.pack(side="left")
        self._tab_buttons = {}
        for key, text in (("all", "全部"), ("running", "进行中"), ("done", "已完成"), ("attention", "需处理")):
            button = ttk.Button(tabs, text=text, command=lambda name=key: self._set_queue_filter(name),
                                style="TabActive.TButton" if key == "all" else "Tab.TButton")
            button.pack(side="left")
            self._tab_buttons[key] = button
        self.max_tasks_var = tk.IntVar(value=self.max_concurrent)
        self._max_tasks_spinbox = ttk.Spinbox(toolbar, from_=1, to=16, textvariable=self.max_tasks_var,
                                              style="Page.TSpinbox", width=3,
                                              command=self._on_download_limits_change)
        self._max_tasks_spinbox.pack(side="right")
        self._max_tasks_spinbox.bind("<FocusOut>", self._commit_download_limits)
        self._max_tasks_spinbox.bind("<Return>", self._commit_download_limits)
        ttk.Label(toolbar, text="同时下载", style="Page.Muted.TLabel").pack(side="right", padx=(0, 8))
        self._history_button = ttk.Button(toolbar, text="下载历史", style="PageOutlineSm.TButton",
                                          command=self._open_history)
        self._history_button.pack(side="right", padx=(0, 16))

        table = ttk.Frame(section, style="Table.TFrame", padding=scaled(self, 4))
        table.grid(row=1, column=0, sticky="nsew")
        table.columnconfigure(0, weight=1)
        table.rowconfigure(0, weight=1)
        cols = ("name", "state", "size", "speed", "progress", "actions")
        self.tree = ttk.Treeview(table, columns=cols, show="headings", selectmode="browse")
        self.tree.heading("name", text="文件名", anchor="w")
        self.tree.heading("state", text="状态", anchor="w")
        self.tree.heading("size", text="大小", anchor="w")
        self.tree.heading("speed", text="速度", anchor="w")
        self.tree.heading("progress", text="进度", anchor="w")
        self.tree.heading("actions", text="操作", anchor="w")
        self.tree.column("name", width=270, minwidth=130, anchor="w")
        for col, width in (("state", 112), ("size", 96), ("speed", 104), ("progress", 150), ("actions", 132)):
            self.tree.column(col, width=width, minwidth=width, stretch=False, anchor="w")
        vsb = Scrollbar(table, orient="vertical", command=self.tree.yview)
        hsb = Scrollbar(table, orient="horizontal", command=self.tree.xview)
        self.tree.configure(yscrollcommand=self._tree_scrolled(vsb), xscrollcommand=self._tree_scrolled(hsb))
        self.tree.grid(row=0, column=0, sticky="nsew")
        vsb.grid(row=0, column=1, sticky="ns")
        hsb.grid(row=1, column=0, sticky="ew")
        style_tree(self.tree, t)
        self._queue_overlay = QueueOverlay(
            self.tree, theme=t, row_meta=lambda item: self._row_meta.get(item),
            columns=[("name", "text", "w"), ("state", "state", "w"), ("size", "text", "w"),
                     ("speed", "text", "w"), ("progress", "progress", "w"), ("actions", "none", "w")],
            hover=lambda: self._hover_item)
        self._queue_drag_origin = None
        self._queue_drag_point = None
        self._queue_drag_timer = None
        self._queue_drop_line = tk.Frame(self.tree, bg=t.primary, bd=0, highlightthickness=0)
        self.tree.bind("<<TreeviewSelect>>", self._on_select)
        self.tree.bind("<ButtonPress-1>", self._on_queue_drag_start)
        self.tree.bind("<B1-Motion>", self._on_queue_drag_motion)
        self.tree.bind("<ButtonRelease-1>", self._on_queue_drag_release)
        self.tree.bind("<Escape>", self._cancel_queue_drag)
        self.tree.bind("<Control-Up>", lambda _event: self._nudge_queue_row(-1))
        self.tree.bind("<Control-Down>", lambda _event: self._nudge_queue_row(1))
        self.tree.bind("<Motion>", self._on_tree_motion)
        self.tree.bind("<Leave>", self._on_tree_leave)
        self.tree.bind("<Configure>", lambda _event: self._place_row_actions())
        self.tree.bind("<FocusIn>", self._sync_row_actions)
        self.tree.bind("<FocusOut>", self._sync_row_actions)
        self.tree.bind("<FocusOut>", self._cancel_queue_drag, add="+")
        self.empty_panel = ttk.Frame(table)
        ttk.Label(self.empty_panel, text="暂无下载任务", style="Section.TLabel").pack(pady=(0, 6))
        ttk.Label(self.empty_panel,
                  text="在上方的新建下载里粘贴下载地址，或从侧边栏选择「恢复断点任务」。",
                  style="Muted.Small.TLabel").pack()
        self.empty_panel.place(relx=0.5, rely=0.5, anchor="center")
        self._row_actions = tk.Frame(self.tree, bg=t.card, highlightthickness=0, bd=0)
        self.transfer_button = self._row_button("继续此任务")
        self.transfer_button.configure(
            command=lambda: self._invoke_row(self._toggle_download, self.transfer_button._action))
        self.cancel_button = self._row_button("取消此任务", self._cancel)
        self.replace_button = self._row_button("更换下载地址", self._replace_url)
        self.remove_button = self._row_button("从队列删除", self._remove_task)
        self.folder_button = self._row_button("打开文件位置", self._reveal_task_folder)
        self.folder_button.pack_forget()
        for overlay in (self._row_actions, self._queue_drop_line):
            overlay.lift()

        footer = ttk.Frame(section, style="Page.TFrame")
        footer.grid(row=2, column=0, sticky="ew", pady=(8, 0))
        self.queue_var = tk.StringVar(value="0 个任务 / 0 项进行中")
        ttk.Label(footer, textvariable=self.queue_var, style="Page.Muted.Small.TLabel").pack(side="left")
        ttk.Label(footer, text="拖动任务可调整启动顺序。", style="Page.Muted.Small.TLabel").pack(side="right")

    def _row_button(self, tip, method=None):
        button = ttk.Button(self._row_actions, style="RowIcon.TButton", takefocus=False)
        if method is not None:
            button.configure(command=lambda: self._invoke_row(method))
        button.pack(side="left", padx=2)
        self._tip_bind(button, tip)
        button._tip = tip
        return button

    def _build_log(self, page):
        t = self._theme
        section = self._log_section = ttk.Frame(page, style="Page.TFrame")
        section.grid(row=3, column=0, sticky="ew", pady=(10, 0))
        header = ttk.Frame(section, style="Page.TFrame")
        header.pack(fill="x")
        self.log_button = ttk.Button(header, text="运行日志", style="PageGhostSm.TButton", compound="left",
                                     command=self._toggle_log)
        self.log_button.pack(side="left")
        ttk.Button(header, text="清空日志", style="PageGhostSm.TButton",
                   command=self._clear_log).pack(side="left", padx=(4, 0))
        self.copy_button = ttk.Button(header, text="复制报错", style="PageGhostSm.TButton",
                                      command=self._copy_error)
        self.copy_button.pack(side="left", padx=(4, 0))
        self.log_panel = ttk.Frame(section, style="Table.TFrame", padding=scaled(self, 4))
        self.log_text = self._paint(
            tk.Text(self.log_panel, height=5, state="disabled", wrap="word", font=FONTS["mono"],
                    borderwidth=0, padx=10, pady=8, highlightthickness=0, takefocus=True), "text")
        log_vsb = Scrollbar(self.log_panel, orient="vertical", command=self.log_text.yview)
        self.log_text.configure(yscrollcommand=log_vsb.set)
        self.log_text.pack(side="left", fill="both", expand=True)
        log_vsb.pack(side="right", fill="y")
        section.bind("<Configure>", self._on_log_section_configure)

    # ----------------------------------------------------- 队列页高度适配

    QUEUE_MIN_VISIBLE_ROWS = 3

    def _schedule_queue_density(self):
        if not hasattr(self, "_queue_page"):
            return
        if self._queue_density_job is not None:
            self.after_cancel(self._queue_density_job)
        self._queue_density_job = self.after_idle(self._queue_density_check)

    def _on_queue_page_configure(self, event):
        if event.widget is self._queue_page:
            self._schedule_queue_density()

    def _on_queue_cards_configure(self, event):
        if event.widget is self._cards_row:
            self._schedule_queue_density()

    def _on_log_section_configure(self, event):
        if event.widget is self._log_section:
            self._schedule_queue_density()

    def _queue_layout_overhead(self):
        """Page height lost to everything except the table's data rows."""
        tree_req = self.tree.winfo_reqheight()
        if tree_req <= 1:
            return None
        return (self._queue_page.winfo_reqheight() - tree_req
                + self._queue_overlay._heading_height())

    def _queue_full_overhead_from_compact(self, overhead):
        """Height the current content would take in the full layout, from the compact one."""
        stats = self._stats_row.winfo_reqheight() + 12       # grid pady below the stat row
        new_card = self.new_card.winfo_reqheight() + 18      # padding 8 + heading 4 + URL row 6
        # The compact file card drops padding, progress/actions gaps and the segment strip;
        # while a diagnostic panel is open it also drops the info line to keep the queue readable.
        file_card = self.file_card.winfo_reqheight() + 16    # padding 8 + progress 4 + actions 4
        if self.detail_info_label.winfo_manager():
            file_card += 8                                   # info pady 6+6 -> 10+10
        else:
            file_card += self.detail_info_label.winfo_reqheight() + 20
        file_card += self.segment_heading.winfo_reqheight() + 6 + self._segments_frame.winfo_reqheight()
        cards = max(new_card, file_card) - self._cards_row.winfo_reqheight()
        full_overhead = overhead + stats + cards
        if self.log_panel.winfo_ismapped():
            line = tkfont.Font(self, font=FONTS["mono"]).metrics("linespace")
            full_overhead += 2 * line                        # compact log text is 3 lines, full is 5
        return full_overhead

    def _queue_density_check(self):
        """Keep the queue table readable by switching to a compact header when short."""
        self._queue_density_job = None
        page = self._queue_page
        if not self.winfo_exists() or not page.winfo_ismapped() or page.winfo_height() <= 1:
            return
        overhead = self._queue_layout_overhead()
        if overhead is None:
            return
        row_height = int(float(ttk.Style(self).lookup("Treeview", "rowheight") or 0)) or scaled(self, 36)
        target = row_height * self.QUEUE_MIN_VISIBLE_ROWS
        if not self._queue_compact:
            if page.winfo_height() - overhead < target:
                self._set_queue_compact(True)
        else:
            full_overhead = self._queue_full_overhead_from_compact(overhead)
            # Restoring the full layout also restores the 16px page padding (8px less height).
            if page.winfo_height() - 8 - full_overhead > target + scaled(self, 24):
                self._set_queue_compact(False)
                self._schedule_queue_density()

    def _set_queue_compact(self, compact):
        if compact == self._queue_compact:
            return
        self._queue_compact = compact
        if compact:
            self._stats_row.grid_remove()
            self._page_host.configure(padding=(24, 12, 24, 12))
            self.new_card.configure(padding=12)
            self.file_card.configure(padding=12)
            self._new_heading.pack_configure(pady=(0, 6))
            self._url_row.pack_configure(pady=(2, 6))
            self.progress_canvas.pack_configure(pady=(0, 8))
            self._detail_actions.pack_configure(pady=(8, 0))
            self.log_text.configure(height=3)
        else:
            self._stats_row.grid()
            self._page_host.configure(padding=(24, 16, 24, 16))
            self.new_card.configure(padding=16)
            self.file_card.configure(padding=16)
            self._new_heading.pack_configure(pady=(0, 10))
            self._url_row.pack_configure(pady=(4, 10))
            self.progress_canvas.pack_configure(pady=(0, 12))
            self._detail_actions.pack_configure(pady=(12, 0))
            self.log_text.configure(height=5)
        self._sync_compact_details()
        self.after_idle(self._refresh_queue_canvas)

    def _sync_compact_details(self):
        """Fit the file card around the queue: compact drops the segment strip and, while a
        diagnostic panel is open, the info line so the queue keeps its rows."""
        compact = self._queue_compact
        diagnostic = bool(self.diagnostic_panel.winfo_manager())
        if compact and diagnostic:
            self.detail_info_label.pack_forget()
        elif not self.detail_info_label.winfo_manager():
            self.detail_info_label.pack(anchor="w", pady=(6, 6) if compact else (10, 10),
                                        before=self.progress_canvas)
        else:
            self.detail_info_label.pack_configure(pady=(6, 6) if compact else (10, 10))
        if compact:
            self.segment_heading.pack_forget()
            self._segments_frame.pack_forget()
        else:
            if not self.segment_heading.winfo_manager():
                self.segment_heading.pack(anchor="w", pady=(0, 6), before=self._detail_actions)
            if not self._segments_frame.winfo_manager():
                self._segments_frame.pack(fill="x", before=self._detail_actions)

    def _refresh_queue_canvas(self):
        if not self.winfo_exists():
            return
        self._queue_overlay.redraw()
        self._place_row_actions()

    # ------------------------------------------------------------- 设置页面

    def _build_pages(self):
        """Settings pages live in the main area; the sidebar switches between them."""
        specs = [
            ("resume", "恢复断点任务",
             "把以前保存的 .tdm.json 断点任务放回队列，选中后点“继续”即从断点接着下。", self._page_resume),
            ("proxy", "代理与自动续链", "设置下载代理，以及下载源过期时自动换取新地址的命令。", self._page_proxy),
            ("mirror", "镜像测速",
             "下载源探测失败时，自动对直连和可用镜像测速，并在有更快来源时询问是否换源。", self._page_mirror),
            ("theme", "主题", "窗口有深色和浅色两套主题，切换后立即生效。", self._page_theme),
            ("bridge", "浏览器增强", "开启后，FetchDock 扩展可发送右键下载、网盘和自动接管的任务。",
             self._page_bridge),
            ("bridge_help", "安装说明", "在 Edge / Chrome 中加载扩展，并连接到本机下载器。",
             self._page_bridge_help),
            ("tls", "TLS 指纹伪装", "启用后使用 curl_cffi 模拟浏览器 TLS 指纹；组件不可用时会自动关闭。",
             self._page_tls),
        ]
        if getattr(sys, "frozen", False):
            specs.append(("version", "版本", "检查更新，并管理更新凭据。", self._page_version))
        for key, title, description, build in specs:
            page = ttk.Frame(self._page_host, style="Page.TFrame")
            page.grid(row=0, column=0, sticky="nsew")
            page.columnconfigure(0, minsize=608)      # one content measure for every page
            head = ttk.Frame(page, style="Page.TFrame")
            head.grid(row=0, column=0, sticky="w", pady=(0, 16))
            ttk.Label(head, text=title, style="Page.Heading.TLabel").pack(anchor="w")
            self._note(head, description, width=560, style="Page.Muted.TLabel", pady=(6, 0))
            card = ttk.Frame(page, style="Card.TFrame", padding=24)
            card.grid(row=1, column=0, sticky="ew")
            build(card)
            self._pages[key] = page

    def _select_page(self, key):
        if key in ("update", "token"):
            key = "version"
        if key not in self._pages:
            key = "queue"
        self._page_key = self._nav_key = key
        self._pages[key].tkraise()
        title = PAGE_TITLES.get(key, PAGE_TITLES["queue"])
        self._crumb_label.configure(text=title)
        # The caption would repeat the breadcrumb, so it stays empty; the taskbar
        # then falls back to the program name.
        self.title("")
        for name in self._nav_rows:
            self._paint_nav_row(name)
        if key == "queue":
            self._schedule_queue_density()

    def _open_settings(self, key):
        self._select_page(key)

    def _focus_new_task(self):
        self._select_page("queue")
        self.url_entry.focus_set()

    def _page_resume(self, page):
        ttk.Button(page, text="选择断点文件", style="Outline.TButton",
                   command=self._import_resume_meta).pack(anchor="w")

    def _page_proxy(self, page):
        self.advanced_panel = ttk.Frame(page)
        self.advanced_panel.pack(fill="both", expand=True)
        ttk.Label(self.advanced_panel, text="代理（可选）").pack(anchor="w")
        self.proxy_var = tk.StringVar(value=str(self._cfg.get("proxy", "")))
        ttk.Entry(self.advanced_panel, textvariable=self.proxy_var, width=42).pack(fill="x", pady=(6, 4))
        self.proxy_hint_var = tk.StringVar(value="")
        ttk.Label(self.advanced_panel, textvariable=self.proxy_hint_var, wraplength=480,
                  style="Muted.Small.TLabel").pack(anchor="w")
        self.proxy_var.trace_add("write", self._on_proxy_change)
        ttk.Label(self.advanced_panel, text="续链命令（可选）").pack(anchor="w", pady=(16, 0))
        self.refresh_cmd_var = tk.StringVar(value=str(self._cfg.get("refresh_cmd", "")))
        self._refresh_command = self.refresh_cmd_var.get()
        self.refresh_cmd_var.trace_add("write", lambda *_: setattr(
            self, "_refresh_command", self.refresh_cmd_var.get().strip()))
        ttk.Entry(self.advanced_panel, textvariable=self.refresh_cmd_var, width=42).pack(fill="x", pady=(6, 4))
        self._note(self.advanced_panel, self._refresh_help_text(), font="small",
                   style="Muted.Small.TLabel", pady=(8, 0))

    def _page_mirror(self, page):
        """镜像测速设置页：开关、手动测速、最近一次结果。"""
        self.mirror_auto_var = tk.BooleanVar(value=bool(self._cfg.get("mirror_autotest", True)))
        self._switch_row(page, "探测失败时自动测速", self.mirror_auto_var, self._save_settings, pady=(0, 0))
        self._note(page, "换源会丢弃已下载内容。", font="small", style="Muted.Small.TLabel", pady=(6, 0))
        actions = ttk.Frame(page)
        actions.pack(anchor="w", pady=(16, 0))
        self.mirror_test_button = ttk.Button(actions, text="立即测速", style="Outline.TButton",
                                             command=self._start_manual_speed_test)
        self.mirror_test_button.pack(side="left")
        ttk.Button(actions, text="清空结果", style="Ghost.TButton",
                   command=self._clear_mirror_result).pack(side="left", padx=(8, 0))
        self.mirror_result_var = tk.StringVar(value="")
        ttk.Label(page, textvariable=self.mirror_result_var, wraplength=480, justify="left",
                  style="Muted.TLabel").pack(anchor="w", pady=(16, 0))
        self._render_mirror_result()

    def _page_theme(self, page):
        ttk.Button(page, textvariable=self.theme_label, style="Outline.TButton",
                   command=self._toggle_theme).pack(anchor="w")

    def _page_bridge(self, page):
        self._switch_row(page, "开启浏览器增强", self.bridge_var, self._on_bridge_toggle, pady=(0, 0))
        ttk.Label(page, textvariable=self.bridge_status_var, wraplength=480,
                  style="Muted.Small.TLabel").pack(anchor="w", pady=(8, 0))

    def _page_bridge_help(self, page):
        self._note(page, self._bridge_help_text(), pady=(0, 0))

    def _page_tls(self, page):
        self._switch_row(page, "启用 TLS 指纹伪装", self.tls_var, self._on_tls_toggle, pady=(0, 0))
        ttk.Label(page, textvariable=self.tls_status_var, wraplength=480,
                  style="Muted.Small.TLabel").pack(anchor="w", pady=(8, 0))

    def _page_version(self, page):
        ttk.Label(page, textvariable=self.update_status, wraplength=480,
                  style="Muted.TLabel").pack(anchor="w", pady=(0, 16))
        ttk.Button(page, text="检查更新", style="Outline.TButton",
                   command=self._check_updates).pack(anchor="w", pady=(0, 20))
        ttk.Label(page, text="更新凭据", style="Section.TLabel").pack(anchor="w")
        self._note(page, "更新优先使用匿名访问。需要认证时，可输入仅限此仓库、Contents 只读权限的 GitHub 令牌。"
                        "令牌由 Windows 在本机加密保存。", pady=(8, 12))
        self._token_var = tk.StringVar()
        self._token_error = tk.StringVar()
        ttk.Entry(page, textvariable=self._token_var, show="*", width=42).pack(fill="x")
        ttk.Button(page, text="保存凭据", style="Outline.TButton",
                   command=self._save_update_token).pack(anchor="w", pady=(12, 6))
        ttk.Label(page, textvariable=self._token_error, wraplength=480,
                  style="Muted.Small.TLabel").pack(anchor="w")

    def _switch_row(self, page, text, variable, command, pady=(16, 0)):
        """A settings row: label on the left, switch on the right."""
        row = ttk.Frame(page)
        row.pack(fill="x", pady=pady)
        ttk.Label(row, text=text).pack(side="left")
        ttk.Checkbutton(row, style="Switch.TCheckbutton", variable=variable,
                        command=command).pack(side="right")

    # ------------------------------------------------------------- 队列筛选

    def _set_queue_filter(self, key):
        self._queue_filter = key
        for name, button in self._tab_buttons.items():
            button.configure(style="TabActive.TButton" if name == key else "Tab.TButton")
        self._apply_queue_filter()

    def _filter_matches(self, task):
        state = task.state
        if self._queue_filter == "running":
            return in_progress(state)
        if self._queue_filter == "done":
            return state == "done"
        if self._queue_filter == "attention":
            return state in ("error", "expired")
        return True

    def _apply_queue_filter(self):
        previous = self.selected
        index = 0
        for task in self.tasks:
            item = self.task_rows.get(id(task))
            if not item or not self.tree.exists(item):
                continue
            if self._filter_matches(task):
                self.tree.reattach(item, "", index)
                index += 1
            else:
                self.tree.detach(item)
        visible = self.tree.get_children()
        # detach() clears the selection without an event, so compare with what was selected.
        if previous and previous not in visible:
            if visible:
                self.tree.selection_set(visible[0])
                self.tree.focus(visible[0])
            else:
                self.tree.selection_remove(*self.tree.selection())
            self._on_select(None)
            return
        if previous and previous in visible and self.tree.selection() != (previous,):
            self.tree.selection_set(previous)
            self.tree.focus(previous)
        self._sync_row_actions()

    # --------------------------------------------------------- 小部件与主题

    def _text_link(self, parent, text, command):
        label = ttk.Label(parent, text=text, cursor="hand2", style="Link.TLabel")
        label.bind("<Button-1>", lambda e, fn=command: self._run_link(fn))
        label.bind("<Enter>", lambda e, w=label: w.configure(
            font=(FONTS["body"][0], FONTS["body"][1], "underline")))
        label.bind("<Leave>", lambda e, w=label: w.configure(font=FONTS["body"]))
        return label

    def _run_link(self, command):
        command()

    def _tip_bind(self, widget, text=None):
        widget.bind("<Enter>", lambda _event: self._show_tip(widget, text or widget.cget("text")))
        widget.bind("<Leave>", lambda e: self._hide_tip())

    def _theme_button_text(self):
        other = "light" if self.theme_mode == "dark" else "dark"
        return "切换到" + THEME_LABELS[other]

    def _toggle_theme(self):
        self.theme_mode = "light" if self.theme_mode == "dark" else "dark"
        apply_theme(self, self.theme_mode)
        sync_titlebar(self, self.theme_mode)
        self.theme_label.set(self._theme_button_text())
        self._recolor()
        self._update_segments(self._selected_task())
        persisted = load_config()
        persisted["theme"] = self.theme_mode
        save_config(persisted)

    def _set_update_token(self):
        self._open_settings("token")

    def _save_update_token(self):
        value = self._token_var.get().strip()
        self._token_error.set("")
        if not value:
            self._token_error.set("请输入令牌。")
            return
        try:
            updater.save_token(value)
        except updater.UpdateError as error:
            self._token_error.set(str(error))
            return
        self._token_var.set("")
        self._token_error.set("已保存。")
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
            if (not self._bridge_queue.empty() or self._bridge_folder_items
                    or any(task.has_live_worker() for task in self._removed_http_tasks) or any(task.state in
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

    def _refresh_help_text(self):
        return (
            "部分下载地址是临时授权链接，过一段时间就会失效。\n"
            "续链命令在下载源过期时自动运行，并把新的下载地址打印在输出的最后一行。\n"
            "示例：python D:/tools/get_new_link.py\n"
            "旧地址通过环境变量 TDM_EXPIRED_URL 传入。留空时，过期会在这里提示你粘贴新地址。"
        )

    def _bridge_help_text(self):
        return (
            "开启后，FetchDock 扩展可发送右键下载、网盘和自动接管的任务。\n\n"
            "1. 打开浏览器扩展管理页（Chrome 地址栏输入 chrome://extensions/）\n"
            "2. 打开右上角「开发者模式」开关\n"
            "3. 点「加载已解压的扩展程序」，选择本程序目录下的：\n"
            "   %s\n"
            "4. 在扩展选项开启「自动接管浏览器下载」并授权。\n\n"
            "详细步骤见该目录里的「安装说明.md」。"
            % (APP_ROOT / "browser_ext")
        )

    def _toggle_log(self):
        t = self._theme
        if self.log_panel.winfo_ismapped():
            self.log_panel.pack_forget()
            self.log_button.configure(text="运行日志",
                                      image=self._icon("chevron-right", t.muted_foreground))
        else:
            self.log_panel.pack(fill="x", pady=(6, 0))
            self.log_button.configure(text="收起日志",
                                      image=self._icon("chevron-down", t.muted_foreground))
        self._schedule_queue_density()

    def _reflow_path(self, _event=None):
        width = self.new_card.winfo_width()
        if width < 2:
            return
        need = 220 + self._open_dir_button.winfo_reqwidth() + self._rate_group.winfo_reqwidth() + 48
        wrap = width < need
        if wrap == self._rate_wrapped:
            return
        self._rate_wrapped = wrap
        self._rate_group.pack_forget()
        if wrap:
            self._rate_group.pack(in_=self.new_card, anchor="w", pady=(12, 0))
        else:
            self._rate_group.pack(in_=self._path_row, side="left", padx=(8, 0))

    def _tree_scrolled(self, scrollbar):
        def scrolled(*args):
            scrollbar.set(*args)
            self._queue_overlay.redraw()
            self._place_row_actions()
            if self._queue_drag_point is not None:
                self._place_queue_drop_line()
        return scrolled

    def _on_queue_drag_start(self, event):
        self._cancel_queue_drag()
        if len(self.tasks) > 1 and self.tree.identify_region(event.x, event.y) == "cell":
            column = self.tree.identify_column(event.x)
            if self.tree.column(column, "id") != "actions":
                self._queue_drag_origin = (self.tree.identify_row(event.y), event.y)

    def _on_queue_drag_motion(self, event):
        if self._queue_drag_origin is None:
            return
        starting = self._queue_drag_point is None
        if starting and abs(event.y - self._queue_drag_origin[1]) < 5:
            return
        self._queue_drag_point = (event.x, event.y)
        if starting:
            self.tree.configure(cursor="fleur")
            self._hover_item = None
            self._sync_row_actions()
        self._place_queue_drop_line()
        if self._queue_drag_timer is None and self._queue_drag_scroll_direction():
            self._queue_drag_timer = self.after(75, self._scroll_queue_during_drag)
        return "break"

    def _queue_drop_slot(self, x, y):
        if not (0 <= x < self.tree.winfo_width() and 0 <= y < self.tree.winfo_height()):
            return None
        row = self.tree.identify_row(y)
        if row and (box := self.tree.bbox(row)):
            _left, top, _width, height = box
            after = y >= top + height / 2
            return self.tree.index(row) + int(after), top + (height if after else 0)
        rows = self.tree.get_children()
        if rows and (box := self.tree.bbox(rows[-1])) and y >= box[1] + box[3]:
            return len(rows), box[1] + box[3]
        return None

    def _place_queue_drop_line(self):
        slot = self._queue_drop_slot(*self._queue_drag_point)
        if slot is None:
            self._queue_drop_line.place_forget()
            return
        y = min(slot[1] - 1, self.tree.winfo_height() - 2)
        self._queue_drop_line.place(x=1, y=y, relwidth=1, width=-2, height=2)
        self._queue_drop_line.lift()

    def _queue_drag_scroll_direction(self):
        x, y = self._queue_drag_point
        if not 0 <= x < self.tree.winfo_width():
            return 0
        start, end = self.tree.yview()
        if end < 1 and y >= self.tree.winfo_height() - 24:
            return 1
        if start > 0:
            rows = self.tree.get_children()
            first_visible = self.tree.bbox(rows[round(start * len(rows))])
            if first_visible and y < first_visible[1] + first_visible[3] / 2:
                return -1
        return 0

    def _scroll_queue_during_drag(self):
        self._queue_drag_timer = None
        if self._queue_drag_point is not None and (direction := self._queue_drag_scroll_direction()):
            self.tree.yview_scroll(direction, "units")
            self._place_queue_drop_line()
            self._queue_drag_timer = self.after(75, self._scroll_queue_during_drag)

    def _cancel_queue_drag(self, _event=None):
        self._queue_drag_origin = None
        if self._queue_drag_point is not None:
            self._queue_drag_point = None
            if self._queue_drag_timer is not None:
                self.after_cancel(self._queue_drag_timer)
                self._queue_drag_timer = None
            self._queue_drop_line.place_forget()
            self.tree.configure(cursor="")
            self._sync_row_actions()
            return "break"

    def _on_queue_drag_release(self, event):
        origin = self._queue_drag_origin
        if self._queue_drag_point is None:
            self._queue_drag_origin = None
            return
        slot = self._queue_drop_slot(event.x, event.y)
        self._cancel_queue_drag()
        if slot is not None and self.tree.exists(origin[0]):
            row = origin[0]
            self._move_queue_row(row, slot[0] - int(self.tree.index(row) < slot[0]))

    def _nudge_queue_row(self, offset):
        if self._queue_drag_point is None and self.selected:
            rows = self.tree.get_children()
            if self.selected in rows:
                new_index = max(0, min(len(rows) - 1, rows.index(self.selected) + offset))
                self._move_queue_row(self.selected, new_index)
        return "break"

    def _move_queue_row(self, row, new_index):
        """Move a row to a visible slot. Works with a filter hiding other rows."""
        visible = self.tree.get_children()
        positions = {self.task_rows[id(task)]: index for index, task in enumerate(self.tasks)}
        old_index = positions.get(row)
        if row not in visible or old_index is None:
            return
        if new_index < len(visible):
            target = positions[visible[new_index]]
        else:
            target = positions[visible[-1]] + 1
        if target == old_index:
            return
        reordered = self.tasks.copy()
        reordered.insert(target, reordered.pop(old_index))
        self.tree.move(row, "", min(new_index, len(visible) - 1))
        self.tasks[:] = reordered
        self.tree.selection_set(row)
        self.tree.focus(row)
        self.tree.see(row)
        self._on_select(None)
        self._save_pending_tasks()

    def _on_tree_motion(self, event):
        row = self.tree.identify_row(event.y)
        if row != self._hover_item:
            self._hover_item = row or None
            self._sync_row_actions()

    def _on_tree_leave(self, _event):
        x, y = self.winfo_pointerxy()
        widget = self.winfo_containing(x, y)
        while widget is not None:
            if widget == self._row_actions:
                return
            widget = getattr(widget, "master", None)
        self._hover_item = None
        self._sync_row_actions()

    def _row_action_item(self):
        if self._queue_drag_point is not None:
            return None
        if self._hover_item:
            return self._hover_item
        if self.selected:
            return self.selected
        if self.focus_get() == self.tree:
            return self.tree.focus()
        return None

    def _sync_row_actions(self, _event=None):
        item = self._row_action_item()
        self._queue_overlay.redraw()
        if not item:
            self._row_actions.place_forget()
            self._hide_tip()
            self._apply_action_states(self._selected_task())
            return
        self._apply_action_states(self._task_for_row(item))
        self._place_row_actions(item)
        if self._row_actions_job is None:
            # The tree's layout can still be settling (first map, resize).
            self._row_actions_job = self.after(150, self._recheck_row_actions)

    def _recheck_row_actions(self):
        self._row_actions_job = None
        item = self._row_action_item()
        if item:
            self._place_row_actions(item)

    def _place_row_actions(self, item=None):
        item = item or self._row_action_item()
        if not item:
            return
        box = self.tree.bbox(item, "actions")
        if not box:
            self._row_actions.place_forget()
            return
        t = self._theme
        self._row_actions.configure(bg=t.muted if item == self.selected else t.row_hover)
        style = "RowIconMuted.TButton" if item == self.selected else "RowIconHover.TButton"
        for button in (self.transfer_button, self.cancel_button, self.replace_button,
                       self.remove_button, self.folder_button):
            button.configure(style=style)
        self._row_actions.update_idletasks()
        height = self._row_actions.winfo_reqheight()
        self._row_actions.place(x=max(0, box[0] + 4),
                                y=box[1] + max(0, (box[3] - height) // 2))
        self._row_actions.lift()

    def _task_for_row(self, item):
        for task in self.tasks:
            if self.task_rows.get(id(task)) == item:
                return task
        return None

    def _invoke_row(self, method, *args):
        item = self._row_action_item() or self.selected
        if item and item != self.selected:
            self.tree.selection_set(item)
            self._on_select(None)
        method(*args)

    @staticmethod
    def _download_action(task, state):
        if state in ("queued", "running", "probing"):
            return "pause"
        if state in ("paused", "error", "expired") or (state == "cancelled" and isinstance(task, VideoDownloader)):
            return "play"
        return None

    def _apply_action_states(self, task):
        state = task.state if task else None
        self._row_action_state = state
        action = self._download_action(task, state)
        tip = "暂停此任务" if action == "pause" else "继续此任务"
        self.transfer_button._action = action
        rules = (
            (self.transfer_button, action is not None, action or "play"),
            (self.cancel_button, state in _CANCELLABLE_STATES, "close"),
            (self.replace_button, isinstance(task, DownloadTask) and state not in ("running", "probing", "merging"), "pencil"),
            (self.remove_button, task is not None and state != "merging", "trash"),
        )
        for button, enabled, kind in rules:
            button.state(["!disabled"] if enabled else ["disabled"])
            images = self._glyphs.get(kind)
            if images:
                button.configure(image=images[0 if enabled else 1])
        if self.transfer_button._tip != tip:
            self.transfer_button._tip = tip
            if getattr(self, "_tip_widget", None) is self.transfer_button and self._tip.winfo_viewable():
                self._show_tip(self.transfer_button, tip)
        done = task is not None and state == "done"
        if done:
            self.folder_button.pack(side="left", padx=2)
            self.folder_button.state(["!disabled"])
            image = self._glyphs.get("folder")
            if image:
                self.folder_button.configure(image=image[0])
        else:
            self.folder_button.pack_forget()

    def _apply_detail_actions(self, task):
        """The detail card always acts on the selected task, never on the hovered row."""
        state = task.state if task else None
        action = self._download_action(task, state)
        self.detail_transfer_button.configure(text="暂停" if action == "pause" else "继续")
        self.detail_transfer_button.state(["!disabled"] if action is not None else ["disabled"])
        self.detail_cancel_button.state(["!disabled"] if state in _CANCELLABLE_STATES else ["disabled"])
        can_replace = isinstance(task, DownloadTask) and state not in ("running", "probing", "merging")
        self.detail_replace_button.state(["!disabled"] if can_replace else ["disabled"])
        if task is not None and state == "done":
            self.detail_folder_button.pack(side="left", padx=(8, 0))
            self.detail_folder_button.state(["!disabled"])
        else:
            self.detail_folder_button.pack_forget()

    def _detail_transfer(self):
        task = self._selected_task()
        self._toggle_download(self._download_action(task, task.state if task else None))

    def _reveal_task_folder(self):
        task = self._selected_task()
        if task is not None and task.state == "done":
            self._reveal_file_location(getattr(task, "final_path", None), task.output_dir)

    def _reveal_file_location(self, path, folder):
        if os.name == "nt" and path and os.path.isfile(path):
            try:
                self._select_in_explorer(os.path.abspath(path))
                return True
            except OSError:
                pass
        return bool(folder and os.path.isdir(folder) and self._open_path(folder))

    @staticmethod
    def _select_in_explorer(path):
        import ctypes

        shell = ctypes.OleDLL("shell32")
        ole = ctypes.WinDLL("ole32")
        pointer = ctypes.c_void_p
        shell.SHParseDisplayName.argtypes = [ctypes.c_wchar_p, pointer, ctypes.POINTER(pointer), ctypes.c_ulong, pointer]
        shell.SHOpenFolderAndSelectItems.argtypes = [pointer, ctypes.c_uint, pointer, ctypes.c_ulong]
        ole.CoTaskMemFree.argtypes = [pointer]
        ole.CoTaskMemFree.restype = None
        ole.CoUninitialize.restype = None
        if ole.CoInitialize(None) < 0:
            raise OSError("Unable to initialize the Windows shell")
        item = pointer()
        try:
            if shell.SHParseDisplayName(path, None, ctypes.byref(item), 0, None) < 0:
                raise OSError("Unable to locate the file in Windows Explorer")
            if shell.SHOpenFolderAndSelectItems(item, 0, None, 0) < 0:
                raise OSError("Unable to select the file in Windows Explorer")
        finally:
            ole.CoTaskMemFree(item)
            ole.CoUninitialize()

    def _open_path(self, path):
        try:
            if os.name == "nt":
                os.startfile(path)  # noqa: on Windows this is the shell open
            elif sys.platform == "darwin":
                subprocess.Popen(["open", path])
            else:
                subprocess.Popen(["xdg-open", path], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except OSError:
            return False
        return True

    def _open_history(self):
        self._save_pending_tasks()
        if self._history_window is None or not self._history_window.winfo_exists():
            self._history_window = HistoryWindow(self)
        self._history_window.lift()
        self._history_window.search_entry.focus_set()

    def _open_batch_import(self):
        if self._batch_import_window is None or not self._batch_import_window.winfo_exists():
            self._batch_import_window = BatchImportWindow(self, detect_kind)
        self._batch_import_window.lift()
        self._batch_import_window.links.focus_set()

    def _fit_filename(self, _event=None):
        text = getattr(self, "_full_name", "") or ""
        width = self.file_card.winfo_width() - 160
        shown = text
        if width > 40 and text:
            font = tkfont.Font(font=FONTS["section"])
            if font.measure(shown) > width:
                while shown and font.measure(shown + "…") > width:
                    shown = shown[:-1]
                shown += "…"
        if self.detail_name_var.get() != shown:
            self.detail_name_var.set(shown)

    def _draw_progress(self, state=None):
        t = self._theme
        canvas = self.progress_canvas
        height = scaled(self, 8)
        width = canvas.winfo_width()
        canvas.configure(bg=t.card, height=height)
        try:
            frac = max(0.0, min(1.0, float(self.progress_var.get())))
        except (TypeError, ValueError, tk.TclError):
            frac = 0
        clear_shapes(canvas)
        draw_progress(canvas, 0, 0, width, height, frac, t.muted,
                      t.destructive if state in ("error", "expired") else t.primary)

    def _diagnose_task(self, task, state, error):
        if task is None or state not in ("error", "expired"):
            return None
        kind = "source" if state == "expired" else (getattr(task, "failure_kind", None) or failure_kind(error))
        reason, hint, action = DIAGNOSES[kind]
        if action == "link":
            if isinstance(task, DownloadTask):
                action = "reconnect" if self.bridge is not None else "replace"
            else:
                hint = "确认原地址仍可访问，再重试。也可以重新添加有效链接。"
                action = "retry"
        return reason, hint, action

    def _fit_diagnostic(self, event):
        for label in (self.diagnostic_reason, self.diagnostic_hint):
            label.configure(wraplength=max(1, event.width))

    def _show_task_diagnostic(self, task, diagnosis):
        if diagnosis is None:
            self.diagnostic_panel.pack_forget()
            self._sync_compact_details()
            return
        reason, hint, action = diagnosis
        label = {
            "retry": "重试",
            "folder": "打开保存目录",
            "reconnect": "从浏览器重新取链",
            "replace": "更换下载地址",
            "proxy": "查看代理设置",
        }[action]
        self.diagnostic_reason.configure(text=reason)
        self.diagnostic_hint.configure(text=hint)
        self.diagnostic_action.configure(text=label, command=lambda: self._run_diagnostic_action(task, action))
        self.diagnostic_copy.configure(text="复制诊断", command=lambda: self._copy_diagnostic(task, diagnosis))
        if not self.diagnostic_panel.winfo_manager():
            before = self._detail_actions if self._queue_compact else self.segment_heading
            self.diagnostic_panel.pack(fill="x", pady=(0, 12), before=before)
        self._sync_compact_details()

    def _run_diagnostic_action(self, task, action):
        if task is not self._selected_task():
            return
        diagnosis = self._diagnose_task(task, task.state, task.error)
        if diagnosis is None or diagnosis[2] != action:
            return
        if action == "retry":
            self._toggle_download("play")
        elif action == "reconnect":
            self._begin_browser_reconnect(task)
        elif action == "replace":
            self._replace_url()
        elif action == "proxy":
            self._open_settings("proxy")
        elif not self._reveal_file_location(None, task.output_dir):
            show_message(self, "无法打开保存目录", "请检查原保存目录是否仍可访问。")

    def _copy_diagnostic(self, task, diagnosis):
        if task is not self._selected_task() or task.state not in ("error", "expired"):
            return
        error = redact_log(task.error or "", getattr(task, "extra_headers", None))
        self.clipboard_clear()
        self.clipboard_append("\n".join(filter(None, (diagnosis[0], diagnosis[1], error))))
        self.diagnostic_copy.configure(text="已复制")

    def _rebuild_glyphs(self):
        t = self._theme
        self._icons.clear()
        self._paint_window_buttons()
        for kind in ("pause", "play", "close", "link", "pencil", "trash", "folder"):
            self._glyphs[kind] = (self._icon(kind, t.foreground), self._icon(kind, t.disabled_text))
        self._dir_button.configure(image=self._glyphs["folder"][0])
        self._theme_button.configure(image=self._icon(
            "sun" if self.theme_mode == "light" else "moon", t.foreground))
        self._sidebar_button.configure(image=self._icon("panel", t.muted_foreground))
        self._quick_button.configure(image=self._icon("plus", t.primary_foreground))
        self.log_button.configure(image=self._icon("chevron-right", t.muted_foreground))
        item = self._row_action_item()
        self._apply_action_states(self._task_for_row(item) if item else self._selected_task())
        self._row_actions.configure(bg=t.card)
        if getattr(self, "_tip", None) is not None:
            self._tip.configure(bg=t.foreground)
            self._tip_label.configure(bg=t.foreground, fg=t.background)
        for name in self._nav_rows:
            self._paint_nav_row(name)
        self._sync_status()

    def _show_tip(self, widget, text):
        if callable(text):
            text = text()
        t = self._theme
        if getattr(self, "_tip", None) is None:
            tip = tk.Toplevel(self)
            tip.overrideredirect(True)
            tip.withdraw()
            label = tk.Label(tip, font=FONTS["small"], padx=8, pady=4, bd=0)
            label.pack()
            self._tip = tip
            self._tip_label = label
        self._tip_widget = widget
        self._tip.configure(bg=t.foreground)
        self._tip_label.configure(text=text, bg=t.foreground, fg=t.background)
        self._tip.update_idletasks()
        x = widget.winfo_rootx() + widget.winfo_width() // 2 - self._tip.winfo_reqwidth() // 2
        y = widget.winfo_rooty() - self._tip.winfo_reqheight() - 6
        self._tip.geometry("+%d+%d" % (max(0, x), max(0, y)))
        self._tip.deiconify()
        self._tip.lift()

    def _hide_tip(self):
        tip = getattr(self, "_tip", None)
        if tip is not None:
            tip.withdraw()

    def _recolor(self):
        t = self._theme = Theme(self.theme_mode)
        self._bg, self._fg = t.background, t.foreground
        self._sidebar_caps = self._make_sidebar_caps()
        for widget, role in self._painted:
            self._apply_paint(widget, role)
        for window in (self._history_window, self._batch_import_window):
            if window is not None and window.winfo_exists():
                window.set_theme(self.theme_mode)
        self._rebuild_glyphs()
        self._queue_overlay.theme = t
        self._queue_overlay.redraw()
        self._queue_drop_line.configure(bg=t.primary)
        self._segment_snapshot = None
        task = self._selected_task()
        self._draw_progress(task.state if task else None)
        self._update_segments(task)
        self._refresh_copy_button()

    def _refresh_copy_button(self):
        self.copy_button.state(["!disabled"] if self._last_error_line else ["disabled"])

    def _remember_error(self, msg):
        known = [task.error for task in self.tasks if getattr(task, "error", None)]
        hit = None
        for line in str(msg).splitlines():
            if "失败" in line or "异常" in line or any(err and err in line for err in known):
                hit = line
        if hit:
            # 日志正文保持原有写法；剪贴板带上时间，方便对上「时间和原文」。
            if len(hit) >= 8 and hit[2] == ":" and hit[5] == ":":
                self._last_error_line = hit
            else:
                self._last_error_line = "%s  %s" % (time.strftime("%H:%M:%S"), hit)
            self._refresh_copy_button()

    def _copy_error(self):
        if not self._last_error_line:
            return
        self.clipboard_clear()
        self.clipboard_append(self._last_error_line)
        self.update_idletasks()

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

    def _remember_download_dir(self, *_args):
        if not self._updating_task_directory:
            self._download_dir = self.dir_var.get()

    def _choose_dir(self):
        d = filedialog.askdirectory(parent=self, title="选择保存目录",
                                     initialdir=self.dir_var.get() or os.path.expanduser("~"))
        if d:
            self.dir_var.set(d)
            self._save_settings()

    def _open_dir(self):
        d = self.dir_var.get()
        if d and os.path.isdir(d):
            self._open_path(d)

    def _on_select(self, _evt):
        sel = self.tree.selection()
        self.selected = sel[0] if sel else None
        if task := self._selected_task():
            self.url_var.set(task.url)
            self._updating_task_directory = True
            try:
                self.dir_var.set(task.output_dir)
            finally:
                self._updating_task_directory = False
        else:
            self.dir_var.set(self._download_dir)
        self._update_progress(time.time())
        self._sync_row_actions()

    def _add_task(self):
        url = self.url_var.get().strip()
        if not url:
            show_message(self, "提示", "请输入下载地址。")
            return
        out = self.dir_var.get().strip()
        if not out:
            out = os.path.join(os.path.expanduser("~"), "Downloads")
        try:
            rate = max(0, float(self.rate_var.get()))
        except (TypeError, ValueError):
            rate = 0
        proxy = self.proxy_var.get().strip()

        kind = detect_kind(url)
        task = self._make_task(url, out, self.threads_per_task, rate, kind, proxy=proxy)
        if self._should_queue_task(task):
            task.state = "queued"
            self._register_task(task, kind, rate, proxy, queued=True)
            self._log("已加入队列: %s [%s]" % (url, kind.upper()))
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
                            refresh=refresh, extra_headers=extra_headers, source_url=source_url,
                            on_probe_failed=self._on_probe_failed)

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
        self._row_meta[item] = ("", 0.0)
        self._row_values.pop(item, None)
        self.task_options[id(task)] = {"kind": kind, "rate": rate, "proxy": proxy}
        self.empty_panel.place_forget()
        self.queue_var.set("%d 个任务 / %d 项进行中" % (len(self.tasks), self._in_progress_count()))
        if self._queue_filter != "all":
            self._apply_queue_filter()
        if not self.tree.selection():
            self.tree.selection_set(item)
            self.tree.focus(item)
            self.selected = item
        self._queue_overlay.redraw()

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
            show_message(self, "无法恢复任务", "这不是有效的 .tdm.json 断点文件：\n%s" % e)
            return

        output_dir = os.path.dirname(path)
        for existing in self.tasks:
            if (existing.url == url and existing.output_dir == output_dir
                    and existing.filename == filename):
                show_message(self, "任务已存在", "该断点任务已经在列表中。")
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

    def _remember_completed_task(self, task):
        if task.state != "done":
            return
        options = self.task_options[id(task)]
        if options.get("history_added"):
            return
        completed_at = time.time()
        for output in getattr(task, "output_files", ()) or (task.final_path,):
            path = os.path.abspath(output) if output else None
            folder = os.path.dirname(path) if path else os.path.abspath(task.output_dir)
            name = os.path.basename(path) if path else task.filename or infer_filename(task.url)
            self._pending_history.append((name, folder, path, completed_at))
        options["history_added"] = True

    def _save_completed_history(self):
        pending = self.__dict__.get("_pending_history")
        if not pending:
            return
        try:
            self.download_history.add(pending)
        except (OSError, sqlite3.Error) as error:
            if not self._history_save_failed:
                self._log("无法保存下载历史，将重试：%s" % error)
            self._history_save_failed = True
            return
        pending.clear()
        self._history_save_failed = False
        if self._history_window is not None and self._history_window.winfo_exists():
            self._history_window.refresh()

    def _save_pending_tasks(self):
        """保存可继续的任务，并把已完成的任务写入下载历史。"""
        records = []
        for task in self.tasks:
            is_http = isinstance(task, DownloadTask)
            # HTTP 换源同时修改地址和请求头，保存时必须读取同一份状态。
            with task._lock if is_http else nullcontext():
                if task.state == "done":
                    self._remember_completed_task(task)
                    continue
                if task.state == "cancelled":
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
                if is_http:
                    rec["threads"] = task.thread_limit
                    if task.reject_webpage:
                        rec["reject_webpage"] = True
                    if task.source_url:
                        rec["source_url"] = task.source_url
                    if task._pending_url:
                        rec["pending_url"] = task._pending_url
                        if task._pending_browser_headers is not None:
                            rec["pending_browser_headers"] = dict(task._pending_browser_headers)
                    if task._pending_mirror_url:
                        rec["pending_mirror_url"] = task._pending_mirror_url
            records.append(rec)
        self._save_completed_history()
        save_tasks(records)

    def _in_progress_count(self):
        return sum(1 for task in self.tasks if in_progress(task.state))

    def _running_count(self):
        """占用并行槽位的任务数（含刚启动、状态尚未转换的任务——防并发竞态）。"""
        return sum(1 for t in self.tasks
                   if t.state in ("idle", "probing", "running", "merging"))

    def _waiting_for_removed_http_task(self, task):
        if not isinstance(task, DownloadTask):
            return False
        directory = os.path.normcase(os.path.abspath(task.output_dir))
        urls = {task.url, task.source_url} - {None}
        for previous in self._removed_http_tasks:
            if (not previous.has_live_worker()
                    or os.path.normcase(os.path.abspath(previous.output_dir)) != directory):
                continue
            if urls.intersection((previous.url, previous.source_url)):
                return True
            if task.filename and task.filename.casefold() == previous.filename.casefold():
                return True
        return False

    def _should_queue_task(self, task):
        return (self._queue_drag_point is not None or self._running_count() >= self.max_concurrent
                or any(previous.state == "queued" for previous in self.tasks)
                or self._waiting_for_removed_http_task(task))

    def _try_start_queued(self):
        """按顺序启动排队任务，直到填满并行上限。"""
        self._removed_http_tasks[:] = [task for task in self._removed_http_tasks if task.has_live_worker()]
        if self._queue_drag_point is not None:
            return
        for t in self.tasks:
            if t.state != "queued":
                continue
            if self._running_count() >= self.max_concurrent or self._waiting_for_removed_http_task(t):
                break
            t.state = "idle"
            t.error = None
            t.start()

    def _on_download_limits_change(self, *_trace_args):
        try:
            thread_input = self.getvar(str(self.threads_var))
            task_input = self.getvar(str(self.max_tasks_var))
        except tk.TclError:
            return
        threads = _download_limit(thread_input, self.threads_per_task, 64)
        max_tasks = _download_limit(task_input, self.max_concurrent, 16)
        threads_changed = threads != self.threads_per_task
        max_changed = max_tasks != self.max_concurrent
        self.threads_per_task = threads
        self.max_concurrent = max_tasks
        if threads_changed:
            for task in self.tasks:
                if task.state != "done":
                    task.set_thread_limit(threads)
            self._save_pending_tasks()
        if max_changed:
            self._try_start_queued()
        if threads_changed or max_changed:
            self._save_settings()

    def _commit_download_limits(self, event=None):
        edited = str(event.widget.cget("textvariable")) if event is not None else None
        for variable, value in ((self.threads_var, self.threads_per_task),
                                (self.max_tasks_var, self.max_concurrent)):
            name = str(variable)
            if (edited is None or edited == name) and str(self.getvar(name)) != str(value):
                variable.set(value)

    def _selected_task(self):
        if self.selected is None:
            return None
        for t in self.tasks:
            if self.task_rows.get(id(t)) == self.selected:
                return t
        return None

    def _toggle_download(self, action):
        task = self._selected_task()
        state = task.state if task else None
        if action and action == self._download_action(task, state):
            if action == "play":
                if self._waiting_for_removed_http_task(task):
                    show_message(self, "正在保存断点", "请等上一项下载停止后再继续。")
                    return
                if self._running_count() >= self.max_concurrent:
                    show_message(self, "已达并行上限", "请等待正在进行的任务结束，或调高「同时下载」。")
                    return
                task.resume()
            elif state == "queued":
                task.state = "paused"
            else:
                task.pause()
            self._save_pending_tasks()
        self._sync_row_actions()

    def _replace_url(self):
        """更新失败/暂停 HTTP 任务的地址，同时保留已有分片。"""
        task = self._selected_task()
        if not isinstance(task, DownloadTask):
            show_message(self, "无法更换地址", "请先选择一个 HTTP/HTTPS 下载任务。")
            return
        if task.state in ("running", "probing", "merging"):
            show_message(self, "请先暂停", "请先暂停该任务，再更换下载地址。")
            return
        url = TextPrompt(
            "更换下载地址", "粘贴新的 HTTP/HTTPS 下载地址：",
            initialvalue=task.url, parent=self,
            alternate=self._browser_reconnect_action(task)).result
        if url is None:
            return
        url = url.strip()
        if not url.startswith(("http://", "https://")):
            show_message(self, "地址无效", "请输入以 http:// 或 https:// 开头的下载地址。")
            return
        try:
            task.replace_url(url)
        except ValueError as exc:
            show_message(self, "地址无效", str(exc))
            return
        task.error = None
        if task.state in ("error", "expired"):
            task.state = "paused"
        self._save_pending_tasks()
        self._log("已保存候选地址；点击“继续”后校验并恢复，原有分片将保留。")

    def _browser_reconnect_action(self, task):
        if isinstance(task, DownloadTask) and task.state in ("paused", "expired", "error"):
            return "从浏览器重新取链", lambda: self._begin_browser_reconnect(task)
        return None

    def _begin_browser_reconnect(self, task):
        if self.bridge is None:
            show_message(self, "浏览器增强未开启", "请在侧边栏「浏览器增强」开启连接后再取链。")
            return
        if self._browser_reconnect is not None:
            self._browser_reconnect[0].lift()
            return

        attempt = (task._worker, task.url)

        def available():
            return (task in self.tasks and task.state in ("paused", "expired", "error")
                    and (task._worker, task.url) == attempt)

        if not available():
            return
        dialog = tk.Toplevel(self)
        dialog.title("从浏览器重新取链")
        dialog.transient(self)
        self._paint(dialog, "popover")
        dialog.minsize(460, 172)
        dialog.resizable(False, False)
        if os.name == "nt":
            dialog.after_idle(lambda: _titlebar(dialog, self.theme_mode))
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
            self._save_pending_tasks()
            dialog.destroy()
            self._log("已收到浏览器的新地址，将先校验文件，再从断点继续。")
            self._try_start_queued()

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
                self._reconnect_token = None
                return False
            candidate = item
            self._reconnect_token = None
            filename = item["filename"] or infer_filename(item["url"])
            host = urllib.parse.urlsplit(item["url"]).hostname
            status.set("浏览器已推送「%s」\n来源 %s\n确认后，FetchDock 会先核对新链接和已有分片。" % (filename, host))
            accept.state(["!disabled"])
            dialog.lift()
            return True

        def closed(event):
            if event.widget is dialog:
                self._browser_reconnect = self._reconnect_token = None

        dialog.bind("<Destroy>", closed)
        self._browser_reconnect = (dialog, receive)
        self._reconnect_token = secrets.token_hex(16)

    def _confirm_queue_action(self, title, message):
        self._hide_tip()
        return ask_yes_no(self, title, message, ok="确认", cancel="取消", destructive=True)

    def _cancel(self):
        task = self._selected_task()
        if task is None or task.state not in _CANCELLABLE_STATES:
            return
        label = self.tree.set(self.task_rows[id(task)], "name")
        message = "取消「%s」的下载？\n\n任务会保留在队列中。" % label
        if isinstance(task, DownloadTask):
            message += "\n未完成的下载数据和断点记录将被清除。"
        if not self._confirm_queue_action("取消下载", message):
            return
        if id(task) in self.task_rows and task.state in _CANCELLABLE_STATES:
            task.cancel()
            self._save_pending_tasks()
            self._sync_row_actions()

    def _remove_task(self):
        task = self._selected_task()
        if task is None or task.state == "merging":
            return
        row = self.task_rows[id(task)]
        label = self.tree.set(row, "name")
        if not self._confirm_queue_action(
            "删除下载任务",
            "从下载队列删除「%s」？\n\n仍在下载的任务将停止，已保存的文件会保留。" % label,
        ):
            return
        task_id = id(task)
        if task_id not in self.task_rows:
            return
        if task.state == "merging":
            show_message(self, "正在合并", "请在文件合并完成后删除此任务。")
            return
        if task.state not in ("done", "cancelled"):
            if isinstance(task, DownloadTask):
                task.cancel(keep_parts=True)
            else:
                task.cancel()
        if isinstance(task, DownloadTask) and task.has_live_worker():
            self._removed_http_tasks.append(task)

        next_row = self.tree.next(row) or self.tree.prev(row)
        if self._hover_item == row:
            self._hover_item = None
        self._remember_completed_task(task)
        self.tasks.remove(task)
        self.task_rows.pop(task_id)
        self.task_options.pop(task_id)
        self._row_values.pop(row, None)
        self._row_meta.pop(row, None)
        self._bridge_tasks.pop(self._bridge_ids.pop(task_id, None), None)
        self.tree.delete(row)
        if next_row and not self.tree.selection():
            self.tree.selection_set(next_row)
            self.tree.focus(next_row)
        if not self.tasks:
            self.empty_panel.place(relx=0.5, rely=0.5, anchor="center")
        self._save_pending_tasks()
        self._on_select(None)
        self._queue_overlay.redraw()

    def _clear_log(self):
        self.log_text.configure(state="normal")
        self.log_text.delete("1.0", "end")
        self.log_text.configure(state="disabled")
        self._last_error_line = None
        self._refresh_copy_button()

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
        self._open_settings("proxy")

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
                                        on_ping=lambda: {**self._bridge_status_cache, "download_capture": True,
                                                         "choose_directory": True,
                                                         "reconnect_token": self._reconnect_token},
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
        reconnect = self.__dict__.get("_browser_reconnect")
        if reconnect is not None:
            reconnect[0].destroy()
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
        self._open_settings("bridge_help")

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
        """仅主线程调用：获取用户配置的默认下载目录。"""
        out = self._download_dir.strip()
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
            if state not in ("queued", "paused", "error", "expired"):
                return {"ok": False, "error": "任务当前状态不能继续"}
            if self._waiting_for_removed_http_task(task):
                return {"ok": False, "error": "请等上一项下载停止后再继续"}
            if self._running_count() >= self.max_concurrent:
                return {"ok": False, "error": "并行任务已达上限"}
            if state == "queued":
                task.state = "idle"
                task.start()
            else:
                task.resume()
            self._save_pending_tasks()
            return {"ok": True, "message": "已继续"}
        if action == "cancel":
            if state not in _CANCELLABLE_STATES:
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
        if "reconnect_token" in payload:
            return self._bridge_reconnect(payload)
        folder_request = payload.get("directory_request")
        if folder_request is not None and (
            not isinstance(folder_request, str) or not re.fullmatch(r"[0-9a-f]{32}", folder_request)
        ):
            return {"ok": False, "added": 0, "results": [], "error": "无效的目录选择请求"}
        if payload.get("source") == "browser-auto-capture":
            return self._bridge_capture(payload, folder_request)
        with self._update_lock:
            if self._applying_update:
                return {"ok": False, "added": 0, "results": [], "error": "下载器正在更新，请稍后重试。"}
            return self._bridge_accept(payload, folder_request)

    def _bridge_reconnect(self, payload):
        """Transfer one explicitly paired browser item to the desktop review window."""
        token, items = payload["reconnect_token"], payload.get("items")

        def response(accepted, message):
            return {"ok": True, "added": int(accepted),
                    "results": [{"ok": accepted, "message": message}]}

        if (not isinstance(token, str) or not token or token != self._reconnect_token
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
        with self._update_lock:
            if self._applying_update:
                return response(False, "下载器正在更新，请稍后重试。")
            self._bridge_queue.put(dict(item, reconnect_token=token, reconnect_ack=acknowledged))
        try:
            if acknowledged.result(timeout=5):
                return {**response(True, "请在 FetchDock 确认回接旧任务。"), "awaiting_reconnect": True}
        except TimeoutError:
            acknowledged.cancel()
        return response(False, "桌面端未接收回接，请返回旧任务重新取链。")

    def _bridge_capture(self, payload, folder_request=None):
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
            self._bridge_queue.put(dict(item, capture_ack=acknowledged, directory_request=folder_request))
        try:
            if acknowledged.result(timeout=max(0, deadline - time.monotonic())):
                return {"ok": True, "added": 1, "results": [{"ok": True}]}
        except TimeoutError:
            acknowledged.cancel()
        return declined

    def _bridge_accept(self, payload, folder_request=None):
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
                    ok, info = self._bridge_precheck(url, extra)
                    if not ok:
                        results.append(info)
                        continue
            if folder_request:
                normalized["directory_request"] = folder_request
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

    def _add_external_items(self, items, *, source="来自浏览器"):
        """在主线程把已准备好的任务加入下载队列。"""
        out = self._default_download_dir()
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
                task = self._make_task(url, target, self.threads_per_task, rate, kind,
                                       filename=sanitize_filename(it.get("filename")) or None,
                                       proxy=proxy,
                                       extra_headers=it.get("extra_headers"))
                if isinstance(task, DownloadTask):
                    task.reject_webpage = it.get("reject_webpage") is True
                if it.get("bridge_id"):
                    task._bridge_id_hint = it["bridge_id"]
                if self._should_queue_task(task):
                    task.state = "queued"
                    self._register_task(task, kind, rate, proxy, queued=True)
                else:
                    self._register_task(task, kind, rate, proxy)
                    task.start()
                self._log("%s：已添加 %s [%s]" % (source, url, kind.upper()))
                added += 1
                if capture is not None:
                    accepted_captures.append(capture)
            except Exception as e:
                if capture is not None:
                    capture.set_result(False)
                if isinstance(it, dict) and it.get("bridge_id"):
                    self._bridge_tasks.pop(it["bridge_id"], None)   # 拒绝的任务不留占位
                self._log("%s的任务添加失败：%s（%s）"
                          % (source, it.get("url") if isinstance(it, dict) else it, e))
        if added:
            self._save_pending_tasks()
        for capture in accepted_captures:
            capture.set_result(True)
        return added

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
        ready = []
        schedule_picker = not self._bridge_folder_items
        for item in pending:
            if (ack := item.pop("reconnect_ack", None)) is not None:
                if ack.set_running_or_notify_cancel():
                    token = item.pop("reconnect_token")
                    accepted = bool(token == self._reconnect_token and self._browser_reconnect
                                    and self._browser_reconnect[1](item))
                    ack.set_result(accepted)
                continue
            request = item.pop("directory_request", None)
            if not request:
                ready.append(item)
                continue
            if request in self._bridge_folder_choices:
                target = self._bridge_folder_choices[request]
                if target:
                    item["output_dir"] = target
                    ready.append(item)
                elif (capture := item.get("capture_ack")) is not None and capture.set_running_or_notify_cancel():
                    capture.set_result(False)
                continue
            capture = item.pop("capture_ack", None)
            if capture is not None and not capture.set_running_or_notify_cancel():
                continue
            self._bridge_folder_items.setdefault(request, []).append(item)
            if capture is not None:
                capture.set_result(True)
        if ready:
            self._add_external_items(ready)
        if schedule_picker and self._bridge_folder_items:
            self.after(0, self._choose_bridge_folder)

    def _choose_bridge_folder(self):
        request = next(iter(self._bridge_folder_items))
        self.deiconify()
        self.lift()
        target = filedialog.askdirectory(parent=self, title="选择下载保存目录", mustexist=True,
                                         initialdir=self._default_download_dir())
        items = self._bridge_folder_items.pop(request)
        # A submission can arrive in several HTTP batches while the chooser is open.
        if len(self._bridge_folder_choices) >= 128:
            self._bridge_folder_choices.pop(next(iter(self._bridge_folder_choices)))
        self._bridge_folder_choices[request] = target
        if target:
            for item in items:
                item["output_dir"] = target
            self._add_external_items(items)
        else:
            self._log("未选择目录，已取消这批浏览器下载。")
        if self._bridge_folder_items:
            self.after(0, self._choose_bridge_folder)

    # -------------------- 镜像测速与换源 --------------------

    def _auto_mirror_enabled(self):
        # tk.Tk.__getattr__ 在未初始化实例上会无限递归，而本方法可能从下载线程
        # 在界面尚未建好时调用，因此必须绕过它直接取实例字典。
        var = self.__dict__.get("mirror_auto_var")
        if var is None:
            return True
        try:
            return bool(var.get())
        except Exception:
            return True                  # 读不到就按默认开启，不阻断下载

    def _current_proxy(self):
        """读取手动测速使用的代理设置。"""
        var = self.__dict__.get("proxy_var")
        if var is None:
            return None
        try:
            return var.get().strip() or None
        except Exception:
            return None

    def _on_probe_failed(self, task, exc):
        """探测失败钩子（下载线程调用）：后台测速，结果投递给主线程弹窗。"""
        if not self._mirror_auto or id(task) in self._mirror_prompted:
            return
        attempt = (task._worker, task.url)
        targets = mirror_source.candidates_for(task.source_url or task.url, task.extra_headers)
        if len(targets) < 2:
            return                        # 无镜像候选：不测速、不弹窗
        self._mirror_prompted.add(id(task))
        proxy = task.proxy

        def work():
            try:
                rows = mirror_source.measure_all(targets, proxy=proxy)
                best = mirror_source.recommend(rows)
                if best:
                    self._mirror_queue.put((task, attempt, rows, best))
            except Exception as err:      # 测速异常静默忽略，不影响下载
                self._enqueue_log("镜像测速失败：%s" % err)

        threading.Thread(target=work, daemon=True, name="mirror-probe").start()

    def _handle_mirror_prompts(self):
        """主线程消费测速结果并弹窗（一次只弹一个，避免窗口叠加）。"""
        if self._mirror_dialog is not None:
            return
        try:
            task, attempt, rows, best = self._mirror_queue.get_nowait()
        except queue.Empty:
            return
        if self._can_switch_mirror(task, attempt):
            self._prompt_mirror(task, rows, best)

    def _can_switch_mirror(self, task, attempt):
        return (task in self.tasks and task.state in ("error", "expired")
                and (task._worker, task.url) == attempt)

    def _prompt_mirror(self, task, rows, best):
        """弹窗展示测速结果，让用户选择镜像或直连。"""
        label = task.filename or os.path.basename(urllib.parse.urlsplit(task.url).path) or "下载任务"
        attempt = (task._worker, task.url)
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
        elif task._has_parts():
            lines.append("换源说明：换到镜像后将从头下载，已有断点文件会被清除，字节数未知。")
        else:
            lines.append("换源说明：当前尚无已下载内容，换源无损失。")
        lines.append("镜像文件可能比原站旧（镜像同步有延迟）。")

        def choose(choice):
            if choice == "mirror" and self._can_switch_mirror(task, attempt):
                self._switch_to_mirror(task, best["url"])

        self._ask_mirror_choice("\n".join(lines), choose)

    def _ask_mirror_choice(self, text, choose):
        """弹窗使用回调，保持队列与浏览器桥接的定时处理。"""
        dialog = tk.Toplevel(self)
        self._mirror_dialog = dialog
        dialog.title("网络质量检测")
        dialog.transient(self)
        self._paint(dialog, "popover")
        dialog.resizable(False, False)
        frame = ttk.Frame(dialog, padding=(18, 14))
        frame.pack(fill="both", expand=True)
        self._note(frame, text, width=520)
        box = ttk.Frame(frame)
        box.pack(fill="x", pady=(14, 0))

        def pick(value):
            dialog.destroy()
            choose(value)

        def closed(event):
            if event.widget is dialog:
                self._mirror_dialog = None

        ttk.Button(box, text="使用镜像（重下）", style="Primary.TButton",
                   command=lambda: pick("mirror")).pack(side="right")
        ttk.Button(box, text="保持直连",
                   command=lambda: pick("direct")).pack(side="right", padx=(0, 8))
        ttk.Button(box, text="取消",
                   command=lambda: pick("cancel")).pack(side="right", padx=(0, 8))
        dialog.protocol("WM_DELETE_WINDOW", lambda: pick("cancel"))
        dialog.bind("<Destroy>", closed)

    def _switch_to_mirror(self, task, url):
        """将待校验的换源请求交给普通队列调度。"""
        try:
            task.switch_source(url)
        except (ValueError, RuntimeError) as exc:
            show_message(self, "无法换源", str(exc))
            return
        self._log("已选择镜像，将在校验通过后重新下载：%s" % redact_log(url))
        task.state = "queued"
        self._save_pending_tasks()
        self._try_start_queued()

    # -------------------- 手动测速与结果展示 --------------------

    def _start_manual_speed_test(self):
        """对内置镜像入口与当前直连各测一次（与具体任务无关）。"""
        if self._mirror_measuring:
            return
        self._mirror_measuring = True
        self.mirror_test_button.configure(state="disabled", text="测速中…")
        self.mirror_result_var.set("正在测速，请稍候…")
        proxy = self._current_proxy()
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
                self.after(0, lambda: self._finish_manual_speed_test(rows))
            except Exception as err:
                self.after(0, lambda: self._finish_manual_speed_test(
                    [], error=str(err)))

        threading.Thread(target=work, daemon=True, name="mirror-manual").start()

    def _finish_manual_speed_test(self, rows, error=""):
        self._mirror_measuring = False
        button = getattr(self, "mirror_test_button", None)
        if button is not None:
            button.configure(state="normal", text="立即测速")
        if error:
            self.mirror_result_var.set("测速失败：%s" % error)
            return
        self._mirror_result = {
            "time": time.strftime("%Y-%m-%d %H:%M"),
            "rows": [{"name": row.get("name", ""),
                      "ok": bool(row.get("ok")),
                      "ttfb_ms": int(row.get("ttfb_ms") or 0),
                      "speed": float(row.get("speed") or 0.0),
                      "error": str(row.get("error") or "")[:80]}
                     for row in rows],
        }
        self._render_mirror_result()
        self._save_settings()

    def _render_mirror_result(self):
        """把最近一次测速结果渲染成文本（不含任何用户链接或凭据）。"""
        var = getattr(self, "mirror_result_var", None)
        if var is None:
            return
        data = self._mirror_result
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

    def _clear_mirror_result(self):
        self._mirror_result = None
        self._render_mirror_result()
        self._save_settings()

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
            "点“取消”可稍后把指针移到该行，点“更换地址”手动处理"
            % (label, task.error or ""),
            parent=self, alternate=self._browser_reconnect_action(task)).result
        if url and task in self.tasks:
            self._supply_new_url(task, url.strip())

    def _supply_new_url(self, task, url):
        """把新地址交给任务并（受并行上限约束地）恢复下载。"""
        if not url.startswith(("http://", "https://")):
            show_message(self, "地址无效", "请输入以 http:// 或 https:// 开头的下载地址。")
            return
        if isinstance(task, DownloadTask):
            try:
                task.replace_url(url)
            except ValueError as exc:
                show_message(self, "地址无效", str(exc))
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
        if not self._bridge_folder_items:
            self._handle_mirror_prompts()
            self._handle_expired_tasks()
        self._try_start_queued()
        now = time.time()
        action_item = self._row_action_item()
        changed = False
        states = []
        running = done = attention = 0
        speed = 0.0
        for task in self.tasks:
            item = self.task_rows.get(id(task))
            if not item:
                continue
            st = task.get_stats()
            state = st["state"]
            states.append(state)
            if state == "done":
                self._remember_completed_task(task)
                done += 1
            elif state in ("error", "expired"):
                attention += 1
            if in_progress(state):
                running += 1
                speed += st["speed"] or 0
            name = st["filename"] or os.path.basename(st["url"] or task.url)
            state_cn = state_label(state)
            size = human_size(st["total"]) if st["total"] else human_size(st["downloaded"])
            speed_text = human_size(st["speed"]) + "/s" if st["speed"] else "-"
            pct = "%.1f%%" % (st["progress"] * 100) if st["total"] else "-"
            values = (name, state_cn, size, speed_text, pct)
            fraction = st["progress"] if st["total"] else 0.0
            if self._row_values.get(item) != (values, state, fraction):
                self.tree.item(item, values=values)
                self._row_meta[item] = (state, fraction)
                self._row_values[item] = (values, state, fraction)
                changed = True
            if item == action_item and state != self._row_action_state:
                self._sync_row_actions()
        states = tuple(states)
        if self._queue_filter != "all" and states != self._filter_states:
            self._apply_queue_filter()
        self._filter_states = states
        if changed:
            self._queue_overlay.redraw()
        self._update_stats(len(self.tasks), running, done, attention, speed)
        if not self._history_save_failed:
            self._save_completed_history()
        summary = "%d 个任务 / %d 项进行中" % (len(self.tasks), self._in_progress_count())
        if self.queue_var.get() != summary:
            self.queue_var.set(summary)
        self._update_progress(now)
        if self._row_actions.winfo_manager():
            self._place_row_actions()
        # 任务开始探测后才会得到真实文件名；定期更新恢复记录即可，
        # 无需每 200ms 写磁盘一次。
        if now - self._last_task_save >= 2:
            self._save_pending_tasks()
            self._last_task_save = now
        self.after(200, self._tick)

    def _update_stats(self, total, running, done, attention, speed):
        values = {
            "total": (str(total), "并行上限 %d" % self.max_concurrent),
            "running": (str(running), (human_size(speed) + "/s") if speed else "空闲"),
            "done": (str(done), "本次会话"),
            "attention": (str(attention), "失败 / 过期"),
        }
        for key, (number, badge) in values.items():
            number_var, badge_var = self._stat_vars[key]
            if number_var.get() != number:
                number_var.set(number)
            if badge_var.get() != badge:
                badge_var.set(badge)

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
        if t is None:
            live, live_style = "未选", "BadgeOutline.TLabel"
        else:
            live = STATE_CN.get(state, state)
            live_style = _LIVE_STYLES.get(state, "BadgeOutline.TLabel")
        err = getattr(t, "error", None)
        diagnosis = self._diagnose_task(t, state, err)
        snapshot = (self.selected, state, detail, live, live_style, err, diagnosis)
        if snapshot == self._detail_snapshot:
            return
        self._detail_snapshot = snapshot
        self.progress_var.set(detail[0])
        self._full_name = detail[1]
        self._fit_filename()
        self.percent_var.set(detail[2])
        self.info_var.set(detail[3])
        self.live_var.set(live)
        self.live_badge.configure(style=live_style)
        self._progress_state = state
        self._draw_progress(state)
        self._show_task_diagnostic(t, diagnosis)
        self._apply_detail_actions(t)
        self._apply_action_states(self._task_for_row(self._hover_item) if self._hover_item else t)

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
        canvas, t = self.segment_canvas, self._theme
        clear_shapes(canvas)
        canvas.configure(bg=t.card)
        if not entries:
            self.segment_heading_var.set("分段进度")
            canvas.create_text(2, 8, text=message, anchor="w", fill=t.muted_foreground,
                               font=FONTS["small"])
            canvas.configure(scrollregion=(0, 0, width, 40))
        else:
            complete = sum(1 for _, done, total, _ in entries if total and done >= total)
            self.segment_heading_var.set("分段 / 分片进度    %d / %d 项已完成" % (complete, len(entries)))
            columns = max(2, min(8, width // 96, len(entries)))
            cell_width = (width - 8) / columns
            for index, (name, done, total, unit) in enumerate(entries):
                x = 2 + index % columns * cell_width
                y = 2 + index // columns * 26
                progress = min(1.0, max(0.0, done / total)) if total else 0
                percent = "%.0f%%" % (progress * 100) if total else "—"
                label = "%s  %s" % (name, percent)
                if unit == "片":
                    label = "%s  %d / %d 片  %s" % (name, done, total, percent)
                canvas.create_text(x, y, text=label, anchor="nw", fill=t.muted_foreground,
                                   font=FONTS["small"])
                draw_progress(canvas, x, y + 19, cell_width - 12, scaled(self, 4), progress, t.muted, t.primary)
            rows = (len(entries) + columns - 1) // columns
            canvas.configure(scrollregion=(0, 0, width, max(40, rows * 26 + 4)))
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
        self._remember_error(msg)

    def _save_settings(self):
        """保存界面设置（目录/线程/限速/代理/并行上限），下次启动自动恢复。"""
        self._mirror_auto = self._auto_mirror_enabled()
        save_config({
            **{key: self._cfg[key] for key in ("rpc_origin", "rpc_secret") if key in self._cfg},
            "theme": self.theme_mode,
            "sidebar_collapsed": self._sidebar_collapsed,
            "dir": self._download_dir.strip(),
            "threads": self.threads_per_task,
            "rate": self.rate_var.get().strip(),
            "proxy": self.proxy_var.get().strip(),
            "max_tasks": self.max_concurrent,
            "refresh_cmd": self.refresh_cmd_var.get().strip(),
            "browser_bridge": bool(self.bridge_var.get()),
            "tls_impersonate": bool(self.tls_var.get()),
            "mirror_autotest": self._mirror_auto,
            "mirror_last_result": self._mirror_result,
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
            self._remember_completed_task(t)
        self._save_completed_history()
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
