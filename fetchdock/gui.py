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

import ctypes
import json
import os
import queue
import subprocess
import time
import threading
import urllib.request
import sys
from concurrent.futures import Future
from pathlib import Path
import tkinter as tk
from tkinter import ttk, filedialog, messagebox
import tkinter.font as tkfont
import secrets

from .downloader import (DownloadTask, make_command_refresh, http_open,
                        DEFAULT_UA, sanitize_filename)
from .hls_downloader import HlsDownloader
from .dash_downloader import DashDownloader
from .video_downloader import VideoDownloader, is_video_url
from .ui_theme import FONTS, PALETTES, THEME_LABELS, Scrollbar, TextPrompt, _titlebar, apply_theme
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
# 状态不用第二种颜色，只用象牙标记的形状。失败的虚线下划线无法只画在表格的一格里。
_STATE_MARK = {"probing": "● ", "running": "● ", "merging": "● ", "done": "■ ", "expired": "○ "}


def state_label(state):
    return _STATE_MARK.get(state, "") + STATE_CN.get(state, state)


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


def without_native_caption(style):
    """Clear WS_CAPTION and leave resize, minimize, maximize, and the system menu."""
    return int(style) & 0xFFFFFFFF & ~0x00C00000


# WM_NCLBUTTONDOWN / HTCAPTION: the system move loop. Tk geometry moves leave a trail.
WM_NCLBUTTONDOWN = 0x00A1
HTCAPTION = 2
WM_NCCALCSIZE = 0x0083


class _RECT(ctypes.Structure):
    _fields_ = [("left", ctypes.c_long), ("top", ctypes.c_long),
                ("right", ctypes.c_long), ("bottom", ctypes.c_long)]


class _POINT(ctypes.Structure):
    _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]


def caption_drag_lparam(x, y):
    """Screen point packed into the lParam of a non-client button message."""
    return ((int(y) & 0xFFFF) << 16) | (int(x) & 0xFFFF)


def restored_client_top(proposed_top, default_top, zoomed):
    """Restored windows keep the client flush with the top. Zoomed windows keep the frame inset."""
    if zoomed:
        return default_top
    return proposed_top


def progress_bar_rows(width, height, fraction, background, foreground, dashed=False):
    """One stadium, height px tall, radius half the height.

    The outline is only the outer edge. A full circle at the end would close
    a dark center into the cap; that dot is not part of the bar.
    """
    width = max(int(width), int(height), 1)
    height = max(int(height), 1)
    radius = height / 2.0
    try:
        fraction = max(0.0, min(1.0, float(fraction)))
    except (TypeError, ValueError):
        fraction = 0.0
    left = radius
    right = width - radius
    fill_right = None
    if fraction > 0:
        span = max(float(height), min(float(width), fraction * width))
        fill_right = min(right, span - radius)
    outer_r2 = radius * radius
    inner_r2 = (radius - 1) * (radius - 1)

    def dist2(px, py, limit):
        cx = left if px < left else (limit if px > limit else px)
        dx = px - cx
        dy = py - radius
        return dx * dx + dy * dy

    rows = []
    for y in range(height):
        py = y + 0.5
        row = []
        for x in range(width):
            px = x + 0.5
            if fill_right is not None and dist2(px, py, fill_right) <= outer_r2:
                row.append(foreground)
                continue
            edge = dist2(px, py, right)
            on_border = inner_r2 < edge <= outer_r2
            if on_border and not (dashed and (x + y) % 4 >= 2):
                row.append(foreground)
            else:
                row.append(background)
        rows.append(row)
    return rows


def _clear_native_caption(hwnd):
    """Clear the caption and the white top band on a Tk wrapper HWND."""
    import ctypes

    user32 = _user32()
    handle = ctypes.c_void_p(hwnd)
    ctypes.set_last_error(0)
    style = user32.GetWindowLongPtrW(handle, -16)  # GWL_STYLE
    if style or not ctypes.get_last_error():
        updated = without_native_caption(style)
        if updated != style:
            user32.SetWindowLongPtrW(handle, -16, updated)
    _install_client_top(hwnd)
    # SWP_NOSIZE | SWP_NOMOVE | SWP_NOZORDER | SWP_NOACTIVATE | SWP_FRAMECHANGED
    user32.SetWindowPos(handle, None, 0, 0, 0, 0, 0x0037)


_user32_dll = None
# hwnd -> (callback, previous wndproc). The callback must stay alive.
_frame_procs = {}


def _user32():
    """user32 with pointer-sized prototypes. Cached so the frame proc does not rebuild them."""
    global _user32_dll
    if _user32_dll is not None:
        return _user32_dll
    import ctypes

    dll = ctypes.WinDLL("user32", use_last_error=True)
    get_long = getattr(dll, "GetWindowLongPtrW", None) or dll.GetWindowLongW
    set_long = getattr(dll, "SetWindowLongPtrW", None) or dll.SetWindowLongW
    get_long.argtypes = [ctypes.c_void_p, ctypes.c_int]
    get_long.restype = ctypes.c_ssize_t
    set_long.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_ssize_t]
    set_long.restype = ctypes.c_ssize_t
    dll.GetWindowLongPtrW = get_long
    dll.SetWindowLongPtrW = set_long
    dll.SetWindowPos.argtypes = [
        ctypes.c_void_p, ctypes.c_void_p,
        ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_uint]
    dll.SetWindowPos.restype = ctypes.c_int
    dll.CallWindowProcW.argtypes = [
        ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint, ctypes.c_ssize_t, ctypes.c_ssize_t]
    dll.CallWindowProcW.restype = ctypes.c_ssize_t
    dll.DefWindowProcW.argtypes = [
        ctypes.c_void_p, ctypes.c_uint, ctypes.c_ssize_t, ctypes.c_ssize_t]
    dll.DefWindowProcW.restype = ctypes.c_ssize_t
    dll.IsZoomed.argtypes = [ctypes.c_void_p]
    dll.IsZoomed.restype = ctypes.c_int
    dll.ReleaseCapture.argtypes = []
    dll.ReleaseCapture.restype = ctypes.c_int
    dll.GetCursorPos.argtypes = [ctypes.POINTER(_POINT)]
    dll.GetCursorPos.restype = ctypes.c_int
    # Post, never Send: SendMessage runs the move loop inside the Tk click and aborts.
    dll.PostMessageW.argtypes = [ctypes.c_void_p, ctypes.c_uint, ctypes.c_ssize_t, ctypes.c_ssize_t]
    dll.PostMessageW.restype = ctypes.c_int
    _user32_dll = dll
    return dll


def _hwnd_key(hwnd):
    import ctypes
    bits = ctypes.sizeof(ctypes.c_void_p) * 8
    return int(hwnd) & ((1 << bits) - 1)


def _install_client_top(hwnd):
    """Extend the client over the top frame so the white band is not drawn above the bar."""
    import ctypes

    key = _hwnd_key(hwnd)
    if key in _frame_procs:
        return
    user32 = _user32()
    previous = _hwnd_key(user32.GetWindowLongPtrW(ctypes.c_void_p(hwnd), -4))  # GWLP_WNDPROC
    if not previous:
        return
    callback = ctypes.WINFUNCTYPE(
        ctypes.c_ssize_t, ctypes.c_void_p, ctypes.c_uint, ctypes.c_ssize_t, ctypes.c_ssize_t
    )(_on_frame_message)
    address = ctypes.cast(callback, ctypes.c_void_p).value
    if not address:
        return
    _frame_procs[key] = (callback, previous)
    user32.SetWindowLongPtrW(ctypes.c_void_p(hwnd), -4, address)


def _on_frame_message(hwnd, msg, wparam, lparam):
    try:
        return _adjust_frame(hwnd, msg, wparam, lparam)
    except Exception:
        return _call_previous_frame(hwnd, msg, wparam, lparam)


def _adjust_frame(hwnd, msg, wparam, lparam):
    import ctypes

    if msg == WM_NCCALCSIZE and wparam and lparam:
        user32 = _user32()
        # The first field of NCCALCSIZE_PARAMS is the window rect, then the client rect.
        rect = _RECT.from_address(_hwnd_key(lparam))
        proposed_top = rect.top
        _call_previous_frame(hwnd, msg, wparam, lparam)
        rect.top = restored_client_top(
            proposed_top, rect.top, bool(user32.IsZoomed(ctypes.c_void_p(hwnd))))
        return 0
    return _call_previous_frame(hwnd, msg, wparam, lparam)


def _call_previous_frame(hwnd, msg, wparam, lparam):
    import ctypes

    user32 = _user32()
    previous = _frame_procs.get(_hwnd_key(hwnd), (None, None))[1]
    handle = ctypes.c_void_p(hwnd)
    if previous:
        return user32.CallWindowProcW(ctypes.c_void_p(previous), handle, msg, wparam, lparam)
    return user32.DefWindowProcW(handle, msg, wparam, lparam)


def _native_drag(app):
    """Queue a system move. It must not run inside this Tk click handler."""
    import ctypes

    try:
        hwnd = int(app.wm_frame(), 0)
    except (tk.TclError, ValueError, AttributeError):
        return False
    if not hwnd:
        return False
    try:
        user32 = _user32()
        user32.ReleaseCapture()
        point = _POINT()
        if not user32.GetCursorPos(ctypes.byref(point)):
            return False
        return bool(user32.PostMessageW(
            ctypes.c_void_p(hwnd), WM_NCLBUTTONDOWN, HTCAPTION,
            caption_drag_lparam(point.x, point.y)))
    except (OSError, AttributeError):
        return False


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
        self.geometry("1280x840")
        self.minsize(1120, 740)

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
        self._bg, self._fg = PALETTES[self.theme_mode]
        self._open_menu = None
        self._last_error_line = None
        self._hover_item = None
        self._rate_wrapped = False
        self._full_name = "选择一个任务"
        self._error_text = ""
        self._error_state = None
        self._glyphs = {}
        self._glyph_holders = []
        self._status_dots = []
        self.columnconfigure(0, weight=1)
        self.rowconfigure(2, weight=1)

        self._build_titlebar()
        self._menu_rule = tk.Frame(self, height=1, bg=self._fg, bd=0, highlightthickness=0)
        self._menu_rule.grid(row=1, column=0, sticky="ew")
        content = ttk.Frame(self, padding=(20, 12, 20, 12))
        content.grid(row=2, column=0, sticky="nsew")
        content.columnconfigure(0, weight=1)
        content.rowconfigure(1, weight=1)
        content.rowconfigure(0, minsize=176)

        top = ttk.Frame(content)
        top.grid(row=0, column=0, sticky="ew", pady=(0, 12))
        top.columnconfigure(0, weight=3)
        top.columnconfigure(1, weight=2)
        self._build_new_card(top)
        self._build_file_card(top)
        self._build_queue(content)
        self._build_log(content)
        self._build_menus()
        self._rebuild_glyphs()
        self._refresh_copy_button()
        self.bind_all("<Button-1>", self._maybe_close_menu, add="+")
        self.bind_all("<Escape>", self._on_escape, add="+")
        self._update_progress(time.time())
        self.after_idle(self.url_entry.focus_set)
        self._caption_job = None
        if os.name == "nt":
            # Tk builds the wrapper, caption included, when the window is mapped.
            self.bind("<Map>", self._drop_native_caption, add="+")
            self.after_idle(self._drop_native_caption)

    def _build_titlebar(self):
        bar = tk.Frame(self, height=40, bg=self._bg, highlightthickness=0, bd=0)
        bar.pack_propagate(False)
        bar.grid(row=0, column=0, sticky="ew")
        self.titlebar = bar
        left = tk.Frame(bar, bg=self._bg, highlightthickness=0, bd=0)
        left.pack(side="left", fill="y", padx=(12, 0))
        self._title_left = left
        self._mark = ttk.Label(left)
        self._mark.pack(side="left", pady=12)
        if getattr(self, "_app_icon", None) is not None:
            self._mark_image = self._app_icon.subsample(max(1, self._app_icon.width() // 16))
            self._mark.configure(image=self._mark_image)
        self._back = self._chrome_glyph(left, "back", "后退", (16, 0))
        self._forward = self._chrome_glyph(left, "forward", "前进", (10, 0))
        menus = tk.Frame(left, bg=self._bg, highlightthickness=0, bd=0)
        menus.pack(side="left", padx=(16, 0))
        self._menu_buttons = {}
        for name in ("文件", "编辑", "视图", "帮助"):
            label = ttk.Label(menus, text=name, cursor="hand2")
            label.pack(side="left", padx=(0, 16), pady=10)
            label.bind("<Button-1>", lambda e, n=name, w=label: self._toggle_menu(n, w))
            self._menu_buttons[name] = label
        right = tk.Frame(bar, bg=self._bg, highlightthickness=0, bd=0)
        right.pack(side="right", fill="y", padx=(0, 8))
        self._title_right = right
        self._close_glyph = self._chrome_glyph(right, "close", "关闭窗口", (0, 0), "right", self._on_close)
        self._zoom_glyph = self._chrome_glyph(right, "max", "最大化或还原", (0, 14), "right", self._toggle_zoom)
        self._min_glyph = self._chrome_glyph(right, "min", "最小化", (0, 14), "right", self.iconify)
        for widget in (bar, left, right, self._mark):
            widget.bind("<ButtonPress-1>", self._begin_drag)
            widget.bind("<B1-Motion>", self._drag_window)
            widget.bind("<ButtonRelease-1>", lambda e: setattr(self, "_drag_origin", None))

    def _chrome_glyph(self, parent, kind, tip, padx, side="left", command=None):
        canvas = tk.Canvas(parent, width=16, height=16, highlightthickness=0, bd=0, bg=self._bg)
        canvas.pack(side=side, padx=padx, pady=12)
        canvas._glyph = kind
        canvas.bind("<Enter>", lambda e, w=canvas, text=tip: self._show_tip(w, text))
        canvas.bind("<Leave>", lambda e: self._hide_tip())
        if command is not None:
            canvas.bind("<Button-1>", lambda e, fn=command: fn())
        self._glyph_holders.append(canvas)
        return canvas

    def _build_new_card(self, top):
        card = ttk.Frame(top, style="Card.TFrame", padding=12)
        card.grid(row=0, column=0, sticky="nsew", padx=(0, 12))
        self.new_card = card
        ttk.Label(card, text="新建下载", style="Section.TLabel").pack(anchor="w", pady=(0, 8))
        ttk.Label(card, text="下载地址").pack(anchor="w")
        url_row = ttk.Frame(card)
        url_row.pack(fill="x", pady=(4, 0))
        self.url_var = tk.StringVar()
        self.url_entry = ttk.Entry(url_row, textvariable=self.url_var)
        self.url_entry.pack(side="left", fill="x", expand=True)
        self.url_entry.bind("<Return>", lambda e: self._add_task())
        add = ttk.Button(url_row, text="添加任务", style="Primary.TButton", command=self._add_task)
        add.pack(side="left", padx=(8, 0))
        add.bind("<ButtonPress-1>", lambda e: add.configure(style="PrimaryPressed.TButton"))
        add.bind("<ButtonRelease-1>", lambda e: add.configure(style="Primary.TButton"))
        ttk.Label(card, text="自动识别下载类型  /  Enter 添加",
                  style="Small.TLabel").pack(anchor="w", pady=(4, 8))
        ttk.Label(card, text="保存位置").pack(anchor="w")
        self._path_row = ttk.Frame(card)
        self._path_row.pack(fill="x", pady=(4, 0))
        self.dir_var = tk.StringVar(value=self._cfg.get("dir", os.path.join(os.path.expanduser("~"), "Downloads")))
        path_host = ttk.Frame(self._path_row)
        path_host.pack(side="left", fill="x", expand=True)
        self.dir_entry = ttk.Entry(path_host, textvariable=self.dir_var, style="Path.TEntry")
        self.dir_entry.pack(fill="x")
        self._dir_icon = ttk.Label(path_host, cursor="hand2")
        self._dir_icon.place(relx=1, x=-8, rely=0.5, anchor="e")
        self._dir_icon.bind("<Button-1>", lambda e: self._choose_dir())
        self._tip_bind(self._dir_icon, "选择保存目录")
        self._open_dir_button = ttk.Button(self._path_row, text="打开目录", command=self._open_dir)
        self._open_dir_button.pack(side="left", padx=(8, 0))
        self._rate_group = ttk.Frame(card)
        self._rate_group.pack(in_=self._path_row, side="left", padx=(8, 0))
        ttk.Label(self._rate_group, text="每项线程").pack(side="left")
        self.threads_var = tk.IntVar(value=self._cfg.get("threads", 8))
        ttk.Spinbox(self._rate_group, from_=1, to=64, textvariable=self.threads_var,
                    width=4).pack(side="left", padx=(8, 12))
        ttk.Label(self._rate_group, text="限速 KB/s").pack(side="left")
        self.rate_var = tk.StringVar(value=str(self._cfg.get("rate", 0)))
        ttk.Entry(self._rate_group, textvariable=self.rate_var, width=6).pack(side="left", padx=(8, 0))
        ttk.Label(self._rate_group, text="0 表示不限速", style="Small.TLabel").pack(side="left", padx=(8, 0))
        card.bind("<Configure>", self._reflow_path)

    def _build_file_card(self, top):
        card = ttk.Frame(top, style="Card.TFrame", padding=12)
        card.grid(row=0, column=1, sticky="nsew")
        self.file_card = card
        head = ttk.Frame(card)
        head.pack(fill="x")
        self.detail_name_var = tk.StringVar(value="选择一个任务")
        self.detail_name_label = ttk.Label(head, textvariable=self.detail_name_var, style="Section.TLabel")
        self.detail_name_label.pack(side="left", fill="x", expand=True)
        tail = ttk.Frame(head)
        tail.pack(side="right")
        self.percent_var = tk.StringVar(value="—")
        ttk.Label(tail, textvariable=self.percent_var, style="Figure.TLabel").pack(side="left", anchor="s")
        self.live_var = tk.StringVar(value="未选")
        ttk.Label(tail, textvariable=self.live_var, style="Small.TLabel").pack(side="left", anchor="s", padx=(8, 0))
        self.info_var = tk.StringVar(value="任务进度与传输状态将在这里显示。")
        self.detail_info_label = ttk.Label(card, textvariable=self.info_var, style="Small.TLabel", justify="left")
        self.detail_info_label.pack(anchor="w", pady=(6, 8))
        self.progress_var = tk.DoubleVar(value=0)
        self.progress_canvas = tk.Canvas(card, height=8, highlightthickness=0, bd=0, bg=self._bg)
        self.progress_canvas.pack(fill="x", pady=(0, 8))
        self.progress_canvas.bind("<Configure>", lambda e: self._draw_progress(getattr(self, "_progress_state", None)))
        self.segment_heading_var = tk.StringVar(value="分段进度")
        ttk.Label(card, textvariable=self.segment_heading_var, style="Small.TLabel").pack(anchor="w", pady=(0, 4))
        segments = ttk.Frame(card)
        segments.pack(fill="x")
        segments.columnconfigure(0, weight=1)
        self.segment_canvas = tk.Canvas(
            segments, height=72, background=self._bg, borderwidth=0,
            highlightthickness=0, takefocus=True, yscrollincrement=24)
        self.segment_canvas.grid(row=0, column=0, sticky="ew")
        segment_scroll = Scrollbar(segments, orient="vertical", command=self.segment_canvas.yview)
        segment_scroll.grid(row=0, column=1, sticky="ns")
        self.segment_canvas.configure(yscrollcommand=segment_scroll.set)
        self.segment_canvas.bind("<Configure>", lambda e: self._update_segments(self._selected_task()))
        for key, direction in (("<Up>", -1), ("<Down>", 1)):
            self.segment_canvas.bind(key, lambda e, d=direction: self.segment_canvas.yview_scroll(d, "units"))
        self.segment_canvas.bind("<MouseWheel>", lambda e:
                                 self.segment_canvas.yview_scroll(-int(e.delta / 120), "units") or "break")
        self.error_canvas = tk.Canvas(card, height=1, highlightthickness=0, bd=0, bg=self._bg)
        self.error_canvas.bind("<Configure>", lambda e: self._draw_error())
        card.bind("<Configure>", self._fit_filename)

    def _build_queue(self, content):
        card = ttk.Frame(content, style="Card.TFrame", padding=(12, 12, 16, 12))
        card.grid(row=1, column=0, sticky="nsew", pady=(0, 12))
        card.columnconfigure(0, weight=1)
        card.rowconfigure(1, weight=1)
        header = ttk.Frame(card)
        header.grid(row=0, column=0, sticky="ew", pady=(0, 8))
        ttk.Label(header, text="下载队列", style="Section.TLabel").pack(side="left")
        self.queue_var = tk.StringVar(value="0 个任务 / 0 项进行中")
        ttk.Label(header, textvariable=self.queue_var, style="Small.TLabel").pack(side="left", padx=(12, 0))
        ttk.Label(header, text="超出并行上限的任务会自动排队。").pack(side="right")
        self.max_tasks_var = tk.IntVar(value=self.max_concurrent)
        max_tasks = ttk.Spinbox(header, from_=1, to=16, textvariable=self.max_tasks_var,
                               width=4, command=self._on_max_tasks_change)
        max_tasks.pack(side="right", padx=(0, 8))
        max_tasks.bind("<FocusOut>", lambda e: self._on_max_tasks_change())
        max_tasks.bind("<Return>", lambda e: self._on_max_tasks_change())
        ttk.Label(header, text="同时下载").pack(side="right", padx=(0, 8))

        mid = ttk.Frame(card)
        mid.grid(row=1, column=0, sticky="nsew")
        mid.columnconfigure(0, weight=1)
        mid.rowconfigure(0, weight=1)
        cols = ("name", "state", "size", "speed", "progress")
        self.tree = ttk.Treeview(mid, columns=cols, show="headings", selectmode="browse")
        self.tree.heading("name", text="文件名", anchor="w")
        self.tree.heading("state", text="状态")
        self.tree.heading("size", text="大小")
        self.tree.heading("speed", text="速度")
        self.tree.heading("progress", text="进度")
        self.tree.column("name", width=270, minwidth=130, anchor="w")
        for col, width in (("state", 88), ("size", 100), ("speed", 105), ("progress", 80)):
            self.tree.column(col, width=width, minwidth=width, stretch=False, anchor="center")
        vsb = Scrollbar(mid, orient="vertical", command=self.tree.yview)
        hsb = Scrollbar(mid, orient="horizontal", command=self.tree.xview)
        self.tree.configure(yscrollcommand=self._tree_scrolled(vsb), xscrollcommand=hsb.set)
        self.tree.grid(row=0, column=0, sticky="nsew")
        vsb.grid(row=0, column=1, sticky="ns")
        hsb.grid(row=1, column=0, sticky="ew")
        self.tree.bind("<<TreeviewSelect>>", self._on_select)
        self.tree.bind("<Motion>", self._on_tree_motion)
        self.tree.bind("<Leave>", self._on_tree_leave)
        self.tree.bind("<FocusIn>", self._sync_row_actions)
        self.tree.bind("<FocusOut>", self._sync_row_actions)
        self.tree.tag_configure("current", font=("Microsoft YaHei UI", 10, "bold"))
        self._select_line = tk.Frame(self.tree, height=1, bg=self._fg, bd=0, highlightthickness=0)
        self.empty_panel = ttk.Frame(mid)
        ttk.Label(self.empty_panel, text="暂无下载任务", style="Section.TLabel").pack(pady=(0, 6))
        ttk.Label(self.empty_panel,
                  text="在左上方的新建下载里粘贴下载地址，或从标题栏「文件」选择「恢复断点任务」。",
                  style="Small.TLabel").pack()
        self.empty_panel.place(relx=0.5, rely=0.5, anchor="center")
        self._row_actions = tk.Frame(self.tree, bg=self._bg, highlightthickness=0, bd=0)
        self.pause_button = self._row_button("pause", "暂停此任务", self._pause)
        self.resume_button = self._row_button("play", "继续此任务", self._resume)
        self.cancel_button = self._row_button("cancel", "取消此任务", self._cancel)
        self.replace_button = self._row_button("link", "更换下载地址", self._replace_url)
        self.folder_button = self._row_button("folder", "打开所在文件夹", self._reveal_task_folder)
        self.folder_button.pack_forget()

    def _row_button(self, kind, tip, method):
        button = ttk.Button(self._row_actions, style="Icon.TButton", takefocus=False,
                            command=lambda m=method: self._invoke_row(m))
        button.pack(side="left", padx=(0, 16))
        button._glyph = kind
        self._tip_bind(button, tip)
        return button

    def _build_log(self, content):
        card = ttk.Frame(content, style="Card.TFrame", padding=(12, 4, 12, 4))
        card.grid(row=2, column=0, sticky="ew")
        card.columnconfigure(0, weight=1)
        header = ttk.Frame(card)
        header.grid(row=0, column=0, sticky="w", pady=(0, 4))
        self.log_button = ttk.Button(header, text="−  收起日志", style="Quiet.TButton",
                                     command=self._toggle_log)
        self.log_button.pack(side="left")
        ttk.Button(header, text="清空日志", style="Quiet.TButton",
                   command=self._clear_log).pack(side="left", padx=(8, 0))
        self.copy_button = ttk.Button(header, text="复制报错", style="Dim.TButton",
                                     command=self._copy_error)
        self.copy_button.pack(side="left", padx=(8, 0))
        self.log_panel = ttk.Frame(card)
        self.log_panel.grid(row=1, column=0, sticky="ew", pady=(0, 4))
        self.log_text = tk.Text(self.log_panel, height=4, state="disabled", wrap="word",
                                font=FONTS["small"], background=self._bg, foreground=self._fg,
                                borderwidth=0, padx=8, pady=6, highlightthickness=1,
                                highlightbackground=self._fg, highlightcolor=self._fg,
                                takefocus=True, selectbackground=self._fg, selectforeground=self._bg)
        log_vsb = Scrollbar(self.log_panel, orient="vertical", command=self.log_text.yview)
        self.log_text.configure(yscrollcommand=log_vsb.set)
        self.log_text.pack(side="left", fill="both", expand=True)
        log_vsb.pack(side="right", fill="y")

    def _build_menus(self):
        self.file_menu = self._menu_shell(280)
        inner = self.file_menu._inner
        ttk.Button(inner, text="恢复断点任务", command=self._import_from_menu).pack(anchor="w", fill="x")
        self.advanced_button = ttk.Button(inner, text="+  代理与自动续链", command=self._toggle_advanced)
        self.advanced_button.pack(anchor="w", fill="x", pady=(4, 0))
        self.advanced_panel = ttk.Frame(inner)
        ttk.Label(self.advanced_panel, text="代理（可选）").pack(anchor="w", pady=(8, 0))
        self.proxy_var = tk.StringVar(value=str(self._cfg.get("proxy", "")))
        ttk.Entry(self.advanced_panel, textvariable=self.proxy_var).pack(fill="x", pady=(4, 2))
        self.proxy_hint_var = tk.StringVar(value="")
        ttk.Label(self.advanced_panel, textvariable=self.proxy_hint_var, wraplength=250,
                  style="Small.TLabel").pack(anchor="w")
        self.proxy_var.trace_add("write", self._on_proxy_change)
        ttk.Label(self.advanced_panel, text="续链命令（可选）").pack(anchor="w", pady=(8, 0))
        self.refresh_cmd_var = tk.StringVar(value=str(self._cfg.get("refresh_cmd", "")))
        self._refresh_command = self.refresh_cmd_var.get()
        self.refresh_cmd_var.trace_add("write", lambda *_: setattr(
            self, "_refresh_command", self.refresh_cmd_var.get().strip()))
        ttk.Entry(self.advanced_panel, textvariable=self.refresh_cmd_var).pack(fill="x", pady=(4, 2))
        self._text_link(self.advanced_panel, "续链说明", self._show_refresh_help).pack(anchor="w", pady=(2, 0))

        self.edit_menu = self._menu_shell(160)
        ttk.Frame(self.edit_menu._inner, height=8).pack()

        self.view_menu = self._menu_shell(320)
        view = self.view_menu._inner
        self.theme_label = tk.StringVar(value=self._theme_button_text())
        ttk.Button(view, textvariable=self.theme_label, command=self._toggle_theme).pack(anchor="w", fill="x")
        self.bridge_var = tk.BooleanVar(value=bool(self._cfg.get("browser_bridge", True)))
        ttk.Checkbutton(view, text="浏览器增强", variable=self.bridge_var,
                        command=self._on_bridge_toggle).pack(anchor="w", pady=(8, 0))
        self.bridge_status_var = tk.StringVar(value="未启动")
        self._status_row(view, self.bridge_status_var)
        self._text_link(view, "安装说明", self._show_bridge_help).pack(anchor="w", padx=(22, 0), pady=(2, 0))
        self.tls_var = tk.BooleanVar(value=bool(self._cfg.get("tls_impersonate", False)))
        ttk.Checkbutton(view, text="TLS 指纹伪装", variable=self.tls_var,
                        command=self._on_tls_toggle).pack(anchor="w", pady=(8, 0))
        self.tls_status_var = tk.StringVar(value="")
        self._status_row(view, self.tls_status_var)
        self.bridge_status_var.trace_add("write", lambda *_: self._sync_dots())
        self.tls_status_var.trace_add("write", lambda *_: self._sync_dots())

        self.help_menu = self._menu_shell(320)
        if getattr(sys, "frozen", False):
            self.update_status = tk.StringVar(value="%s · 自动更新已开启" % VERSION)
            ttk.Label(self.help_menu._inner, textvariable=self.update_status,
                      style="Small.TLabel", wraplength=290).pack(anchor="w")
            ttk.Button(self.help_menu._inner, text="检查更新",
                       command=self._check_updates).pack(anchor="w", fill="x", pady=(8, 0))
            ttk.Button(self.help_menu._inner, text="更新凭据",
                       command=self._set_update_token).pack(anchor="w", fill="x", pady=(4, 0))
        else:
            ttk.Frame(self.help_menu._inner, height=8).pack()
        self._menus = {"文件": self.file_menu, "编辑": self.edit_menu,
                       "视图": self.view_menu, "帮助": self.help_menu}

    def _menu_shell(self, width):
        menu = tk.Toplevel(self)
        menu.overrideredirect(True)
        menu.withdraw()
        shell = tk.Frame(menu, bg=self._fg, highlightthickness=0, bd=0)
        shell.pack(fill="both", expand=True)
        inner = ttk.Frame(shell, padding=8)
        inner.pack(fill="both", expand=True, padx=1, pady=1)
        menu._shell = shell
        menu._inner = inner
        menu._width = width
        return menu

    def _status_row(self, parent, variable):
        row = ttk.Frame(parent)
        row.pack(anchor="w", fill="x", padx=(16, 0))
        dot = tk.Canvas(row, width=6, height=6, highlightthickness=0, bd=0, bg=self._bg)
        dot.pack(side="left", padx=(0, 6), pady=6)
        ttk.Label(row, textvariable=variable, style="Small.TLabel", wraplength=260,
                  justify="left").pack(side="left", fill="x")
        self._status_dots.append((dot, variable))

    def _text_link(self, parent, text, command):
        label = ttk.Label(parent, text=text, cursor="hand2")
        label.bind("<Button-1>", lambda e, fn=command: self._run_link(fn))
        label.bind("<Enter>", lambda e, w=label: w.configure(
            font=(FONTS["body"][0], FONTS["body"][1], "underline")))
        label.bind("<Leave>", lambda e, w=label: w.configure(font=FONTS["body"]))
        return label

    def _run_link(self, command):
        self._close_menu()
        command()

    def _tip_bind(self, widget, text):
        widget.bind("<Enter>", lambda e, w=widget, tip=text: self._show_tip(w, tip))
        widget.bind("<Leave>", lambda e: self._hide_tip())

    def _theme_button_text(self):
        other = "light" if self.theme_mode == "dark" else "dark"
        return "切换到" + THEME_LABELS[other]

    def _toggle_theme(self):
        self.theme_mode = "light" if self.theme_mode == "dark" else "dark"
        apply_theme(self, self.theme_mode)
        self.theme_label.set(self._theme_button_text())
        self._recolor()
        self._segment_snapshot = None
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
        else:
            self.advanced_panel.pack(fill="x", pady=(4, 0))
            self.advanced_button.configure(text="−  收起高级设置")
        if self._open_menu == "文件":
            self._place_menu(self.file_menu, self._menu_buttons["文件"])

    def _toggle_log(self):
        if self.log_panel.winfo_ismapped():
            self.log_panel.grid_remove()
            self.log_button.configure(text="+  运行日志")
        else:
            self.log_panel.grid(row=1, column=0, sticky="ew", pady=(0, 4))
            self.log_button.configure(text="−  收起日志")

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
            self._rate_group.pack(in_=self.new_card, anchor="w", pady=(8, 0))
        else:
            self._rate_group.pack(in_=self._path_row, side="left", padx=(8, 0))

    def _toggle_menu(self, name, anchor):
        if self._open_menu == name:
            self._close_menu()
            return
        self._close_menu()
        menu = self._menus[name]
        self._open_menu = name
        menu.deiconify()
        self._place_menu(menu, anchor)
        menu.lift()

    def _place_menu(self, menu, anchor):
        menu.update_idletasks()
        x = anchor.winfo_rootx()
        y = anchor.winfo_rooty() + anchor.winfo_height()
        menu.geometry("%dx%d+%d+%d" % (menu._width, menu.winfo_reqheight(), x, y))

    def _close_menu(self):
        if self._open_menu is None:
            return
        self._menus[self._open_menu].withdraw()
        self._open_menu = None
        self._hide_tip()

    def _maybe_close_menu(self, event):
        if self._open_menu is None:
            return
        widget = event.widget
        if widget in self._menu_buttons.values():
            return
        top = widget.winfo_toplevel()
        if top == self._menus.get(self._open_menu):
            return
        self._close_menu()

    def _on_escape(self, _event):
        if self._open_menu is not None:
            self._close_menu()
            return "break"

    def _import_from_menu(self):
        self._close_menu()
        self._import_resume_meta()

    def _begin_drag(self, event):
        if os.name == "nt":
            # Drop any geometry drag before the system move, or motion events trail the window.
            self._drag_origin = None
            if _native_drag(self):
                return "break"
        self._drag_origin = (event.x_root, event.y_root, self.winfo_x(), self.winfo_y())

    def _drag_window(self, event):
        # Windows motion is the system move. Geometry here repaints a trail.
        if os.name == "nt" and not getattr(self, "_drag_origin", None):
            return
        origin = getattr(self, "_drag_origin", None)
        if not origin:
            return
        x0, y0, wx, wy = origin
        self.geometry("+%d+%d" % (wx + event.x_root - x0, wy + event.y_root - y0))

    def _toggle_zoom(self):
        zoomed = self._is_zoomed()
        if zoomed:
            try:
                self.state("normal")
            except tk.TclError:
                pass
            try:
                self.attributes("-zoomed", False)
            except tk.TclError:
                pass
        else:
            try:
                self.state("zoomed")
            except tk.TclError:
                try:
                    self.attributes("-zoomed", True)
                except tk.TclError:
                    pass
        self._drop_native_caption()
        self._rebuild_glyphs()

    def _is_zoomed(self):
        try:
            if str(self.state()) == "zoomed":
                return True
        except tk.TclError:
            pass
        try:
            return bool(self.attributes("-zoomed"))
        except tk.TclError:
            return False

    def _drop_native_caption(self, _event=None):
        """Schedule caption removal after Tk has created the wrapper window."""
        if os.name != "nt" or self._caption_job:
            return
        self._caption_job = self.after_idle(self._strip_native_caption)

    def _strip_native_caption(self):
        """Remove the native title bar so the designed row is the only chrome."""
        self._caption_job = None
        try:
            if not self.winfo_exists():
                return
            hwnd = int(self.wm_frame(), 0)
        except (tk.TclError, ValueError):
            return
        if hwnd:
            try:
                _clear_native_caption(hwnd)
            except (OSError, AttributeError):
                return
            _titlebar(self, self.theme_mode)

    def _tree_scrolled(self, scrollbar):
        def scrolled(*args):
            scrollbar.set(*args)
            self._place_select_line()
            self._place_row_actions()
        return scrolled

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

    def _sync_row_actions(self, _event=None):
        item = self._hover_item
        if item is None and self.focus_get() == self.tree:
            item = self.tree.focus()
        if not item:
            self._row_actions.place_forget()
            self._hide_tip()
            self._apply_action_states(self._selected_task())
            self._place_select_line()
            return
        self._apply_action_states(self._task_for_row(item))
        self._place_row_actions(item)
        self._place_select_line()

    def _place_row_actions(self, item=None):
        item = item or self._hover_item
        if item is None and self.focus_get() == self.tree:
            item = self.tree.focus()
        if not item or not self._row_actions.winfo_manager() and self._hover_item is None and self.focus_get() != self.tree:
            return
        box = self.tree.bbox(item) if item else None
        if not box:
            self._row_actions.place_forget()
            return
        self._row_actions.update_idletasks()
        width = self._row_actions.winfo_reqwidth()
        height = self._row_actions.winfo_reqheight()
        self._row_actions.place(x=max(0, box[0] + box[2] - width - 4),
                               y=box[1] + max(0, (box[3] - height) // 2))

    def _task_for_row(self, item):
        for task in self.tasks:
            if self.task_rows.get(id(task)) == item:
                return task
        return None

    def _invoke_row(self, method):
        item = self._hover_item or self.selected
        if item and item != self.selected:
            self.tree.selection_set(item)
        method()

    def _apply_action_states(self, task):
        state = task.state if task else None
        rules = (
            (self.pause_button, state in ("queued", "running", "probing"), "pause"),
            (self.resume_button, state in ("paused", "queued", "error", "expired")
             or (isinstance(task, VideoDownloader) and state == "cancelled"), "play"),
            (self.cancel_button, state in ("queued", "running", "paused", "probing", "error", "expired"), "cancel"),
            (self.replace_button, isinstance(task, DownloadTask) and state not in ("running", "probing", "merging"), "link"),
        )
        for button, enabled, kind in rules:
            button.state(["!disabled"] if enabled else ["disabled"])
            images = self._glyphs.get(kind)
            if images:
                button.configure(image=images[0 if enabled else 1])
        if task is not None and state == "done":
            self.folder_button.pack(side="left", padx=(0, 16))
            image = self._glyphs.get("folder")
            if image:
                self.folder_button.configure(image=image[0])
            self.folder_button.state(["!disabled"])
        else:
            self.folder_button.pack_forget()

    def _reveal_task_folder(self):
        task = self._selected_task()
        folder = getattr(task, "output_dir", "") if task else ""
        if folder and os.path.isdir(folder):
            self._open_path(folder)

    def _open_path(self, path):
        try:
            if os.name == "nt":
                os.startfile(path)  # noqa: on Windows this is the shell open
            elif sys.platform == "darwin":
                subprocess.Popen(["open", path])
            else:
                subprocess.Popen(["xdg-open", path], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except OSError:
            pass

    def _mark_current_row(self):
        previous = getattr(self, "_tagged_row", None)
        if previous and previous != self.selected:
            try:
                self.tree.item(previous, tags=())
            except tk.TclError:
                pass
        self._tagged_row = self.selected
        if self.selected:
            try:
                self.tree.item(self.selected, tags=("current",))
            except tk.TclError:
                pass
        self._place_select_line()

    def _place_select_line(self):
        line = getattr(self, "_select_line", None)
        if line is None:
            return
        if not self.selected:
            line.place_forget()
            return
        box = self.tree.bbox(self.selected)
        if not box:
            line.place_forget()
            return
        line.configure(bg=self._fg)
        line.place(x=0, y=box[1] + box[3] - 1, width=box[2], height=1)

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
        canvas = self.progress_canvas
        width = max(int(canvas.winfo_width()), 8)
        height = 8
        canvas.configure(bg=self._bg, height=height)
        try:
            frac = max(0.0, min(1.0, float(self.progress_var.get())))
        except (TypeError, ValueError, tk.TclError):
            frac = 0
        rows = progress_bar_rows(width, height, frac, self._bg, self._fg,
                                 state in ("error", "expired"))
        image = tk.PhotoImage(master=canvas, width=width, height=height)
        image.put(" ".join("{" + " ".join(row) + "}" for row in rows))
        self._progress_photo = image
        canvas.delete("all")
        canvas.create_image(0, 0, image=image, anchor="nw")

    def _show_task_error(self, text, state):
        self._error_text = text or ""
        self._error_state = state
        if not self._error_text:
            if self.error_canvas.winfo_manager():
                self.error_canvas.pack_forget()
            return
        if not self.error_canvas.winfo_manager():
            self.error_canvas.pack(fill="x", pady=(8, 0))
        self._draw_error()

    def _draw_error(self):
        text = getattr(self, "_error_text", "")
        if not text or not self.error_canvas.winfo_manager():
            return
        canvas = self.error_canvas
        width = max(canvas.winfo_width(), 40)
        canvas.delete("all")
        canvas.configure(bg=self._bg)
        x = 20 if self._error_state == "expired" else 8
        if self._error_state == "expired":
            canvas.create_oval(8, 10, 14, 16, outline=self._fg)
        item = canvas.create_text(x, 8, text=text, anchor="nw", fill=self._fg, font=FONTS["small"],
                                  width=max(20, width - x - 8))
        box = canvas.bbox(item)
        if not box:
            return
        bottom = box[3] + 8
        if self._error_state == "error":
            canvas.create_line(x, box[3] + 2, box[2], box[3] + 2, fill=self._fg, dash=(2, 2))
            bottom += 4
        canvas.configure(height=bottom + 4)
        canvas.create_rectangle(1, 1, width - 2, bottom + 2, outline=self._fg, dash=(3, 2))

    def _rebuild_glyphs(self):
        dim = self._mix(self._fg, self._bg, 0.45)
        kinds = ("back", "forward", "min", "max", "restore", "close", "pause", "play",
                 "cancel", "link", "folder", "file")
        for kind in kinds:
            self._glyphs[kind] = (
                self._glyph_image(kind, self._fg, False),
                self._glyph_image(kind, self._fg, True),
            )
        self._glyphs["back-dim"] = self._glyph_image("back", dim, True)
        self._glyphs["forward-dim"] = self._glyph_image("forward", dim, True)
        zoomed = self._is_zoomed()
        for canvas, kind in ((self._back, "back-dim"), (self._forward, "forward-dim"),
                             (self._min_glyph, "min"), (self._close_glyph, "close"),
                             (self._zoom_glyph, "restore" if zoomed else "max")):
            self._paint_canvas_glyph(canvas, kind, dim if kind.endswith("-dim") else self._fg, kind.endswith("-dim"))
        file_image = self._glyphs["file"][0]
        self._dir_icon.configure(image=file_image)
        self._dir_icon._image = file_image
        self._apply_action_states(self._task_for_row(self._hover_item) if self._hover_item else self._selected_task())
        for frame in (self.titlebar, self._title_left, self._title_right):
            frame.configure(bg=self._bg)
        for canvas in self._glyph_holders:
            canvas.configure(bg=self._bg)
        self._row_actions.configure(bg=self._bg)
        if getattr(self, "_tip", None) is not None:
            self._tip.configure(bg=self._fg)
            self._tip_label.configure(bg=self._bg, fg=self._fg)
        for menu in getattr(self, "_menus", {}).values():
            menu._shell.configure(bg=self._fg)
        self._sync_dots()

    def _paint_canvas_glyph(self, canvas, kind, color, dashed):
        image = self._glyphs.get(kind)
        if isinstance(image, tuple):
            image = image[1 if dashed else 0]
        canvas.delete("all")
        canvas.create_image(8, 8, image=image)
        canvas._image = image
        canvas.configure(bg=self._bg)

    def _glyph_image(self, kind, color, dashed):
        pixels = [[self._bg for _ in range(16)] for _ in range(16)]

        def dot(x, y):
            if 0 <= int(x) < 16 and 0 <= int(y) < 16 and not (dashed and (int(x) + int(y)) % 2):
                pixels[int(y)][int(x)] = color

        if kind in ("back", "forward"):
            for i in range(6):
                x = (10 - i) if kind == "back" else (5 + i)
                dot(x, 3 + i)
                dot(x, 13 - i)
                dot(x + (1 if kind == "back" else -1), 3 + i)
                dot(x + (1 if kind == "back" else -1), 13 - i)
        elif kind == "pause":
            for y in range(3, 13):
                dot(4, y)
                dot(5, y)
                dot(10, y)
                dot(11, y)
        elif kind == "play":
            for y in range(3, 13):
                reach = y - 3 if y <= 7 else 12 - y
                for x in range(5, 6 + reach):
                    dot(x, y)
        elif kind in ("cancel", "close"):
            for i in range(9):
                dot(3 + i, 3 + i)
                dot(3 + i, 4 + i)
                dot(12 - i, 3 + i)
                dot(11 - i, 3 + i)
        elif kind == "min":
            for x in range(3, 13):
                dot(x, 11)
                dot(x, 12)
        elif kind == "max":
            for x in range(3, 13):
                dot(x, 3)
                dot(x, 12)
            for y in range(3, 13):
                dot(3, y)
                dot(12, y)
        elif kind == "restore":
            for x in range(5, 13):
                dot(x, 3)
                dot(x, 9)
            for y in range(3, 10):
                dot(5, y)
                dot(12, y)
            for x in range(3, 10):
                dot(x, 6)
                dot(x, 12)
            for y in range(6, 13):
                dot(3, y)
                dot(9, y)
        elif kind == "link":
            for cx, cy in ((5, 8), (10, 8)):
                for y in range(16):
                    for x in range(16):
                        dist = (x - cx) ** 2 + (y - cy) ** 2
                        if 5 <= dist <= 10:
                            dot(x, y)
        elif kind == "folder":
            for x in range(2, 14):
                dot(x, 6)
                dot(x, 13)
            for y in range(6, 14):
                dot(2, y)
                dot(13, y)
            for x in range(2, 8):
                dot(x, 4)
            dot(7, 5)
            dot(8, 5)
        elif kind == "file":
            for x in range(4, 12):
                dot(x, 2)
                dot(x, 13)
            for y in range(2, 14):
                dot(4, y)
                dot(11, y)
            dot(12, 3)
            dot(12, 4)
            dot(10, 4)
            dot(11, 4)
        image = tk.PhotoImage(master=self, width=16, height=16)
        image.put(" ".join("{" + " ".join(row) + "}" for row in pixels))
        return image

    def _mix(self, foreground, background, amount):
        def channel(index):
            return round(int(foreground[index:index + 2], 16) * amount
                         + int(background[index:index + 2], 16) * (1 - amount))
        return "#%02x%02x%02x" % (channel(1), channel(3), channel(5))

    def _sync_dots(self):
        for canvas, variable in self._status_dots:
            canvas.configure(bg=self._bg)
            canvas.delete("all")
            text = variable.get()
            if text.startswith("已开启") or text.startswith("已启用"):
                canvas.create_oval(0, 0, 6, 6, fill=self._fg, outline=self._fg)

    def _show_tip(self, widget, text):
        if getattr(self, "_tip", None) is None:
            tip = tk.Toplevel(self)
            tip.overrideredirect(True)
            tip.withdraw()
            label = tk.Label(tip, font=FONTS["small"], padx=8, pady=4, bd=0)
            label.pack(padx=1, pady=1)
            self._tip = tip
            self._tip_label = label
        self._tip.configure(bg=self._fg)
        self._tip_label.configure(text=text, bg=self._bg, fg=self._fg)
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
        self._bg, self._fg = PALETTES[self.theme_mode]
        self._menu_rule.configure(bg=self._fg)
        self.segment_canvas.configure(background=self._bg)
        self.log_text.configure(background=self._bg, foreground=self._fg, highlightbackground=self._fg,
                                highlightcolor=self._fg, selectbackground=self._fg, selectforeground=self._bg)
        self._rebuild_glyphs()
        task = self._selected_task()
        self._draw_progress(task.state if task else None)
        self._draw_error()
        self._place_select_line()
        self._refresh_copy_button()

    def _refresh_copy_button(self):
        if self._last_error_line:
            self.copy_button.configure(style="TButton")
            self.copy_button.state(["!disabled"])
        else:
            self.copy_button.configure(style="Dim.TButton")
            self.copy_button.state(["disabled"])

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

    def _choose_dir(self):
        d = filedialog.askdirectory(initialdir=self.dir_var.get() or os.path.expanduser("~"))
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
        self._mark_current_row()
        self._update_progress(time.time())
        self._sync_row_actions()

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
        self.queue_var.set("%d 个任务 / %d 项进行中" % (len(self.tasks), self._running_count()))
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
                                    "并行任务已达上限（%d）；可调大下载队列标题右侧的「同时下载」或等待。"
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
            "点“取消”可稍后把指针移到该行，点“更换地址”手动处理"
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
            state_cn = state_label(st["state"])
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
        if t is None:
            live = "未选"
        elif state in ("idle", "probing", "running", "merging"):
            live = "在途"
        else:
            live = STATE_CN.get(state, "")
        err = ""
        if t is not None and state in ("error", "expired") and getattr(t, "error", None):
            err = str(t.error)
        snapshot = (self.selected, state, detail, live, err)
        if snapshot == self._detail_snapshot:
            return
        self._detail_snapshot = snapshot
        self.progress_var.set(detail[0])
        self._full_name = detail[1]
        self._fit_filename()
        self.percent_var.set(detail[2])
        self.info_var.set(detail[3])
        self.live_var.set(live)
        self._progress_state = state
        self._draw_progress(state)
        self._show_task_error(err, state)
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
        self._remember_error(msg)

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
