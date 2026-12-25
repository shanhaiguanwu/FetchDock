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
import sys
import threading  # 兼容测试对 fetchdock.gui.threading 的 patch
import time
from pathlib import Path

import tkinter as tk
import tkinter.font as tkfont
from tkinter import ttk

from . import app_config
from . import updater  # 兼容测试对 fetchdock.gui.updater 的 patch
from .app_version import VERSION
from .download_history import DownloadHistory
from .formatting import STATE_CN, human_eta, human_size, in_progress, state_label
from .icons import icon_image
from .paths import APP_ROOT
from . import settings_pages as _settings_pages
from .settings_pages import (build_pages as _build_settings_pages,
                             render_native_host_status as _render_native_host_status)
from .task_factory import detect_kind
from .ui import (bridge_coordinator, detail_panel, mirror_panel, presenter,
                 queue_interactions, queue_page, sidebar, task_queue, update_controller)
from .ui.bridge_coordinator import BRIDGE_AVAILABLE, BrowserBridge
from .ui.common import download_limit as _download_limit
from .ui_theme import (FONTS, THEME_LABELS, Theme, apply_theme, ask_yes_no,
                       show_message, sync_titlebar, wrap_text)
from .window_frame import extend_caption, set_caption_layout

PAGE_TITLES = {"queue": "下载队列", "resume": "恢复断点任务", "proxy": "代理与自动续链",
               "mirror": "镜像测速", "theme": "主题", "bridge": "浏览器增强",
               "bridge_help": "安装说明", "tls": "TLS 指纹伪装", "version": "版本"}


# 界面设置与未完成任务持久化（由 app_config 处理；保留模块级路径供测试/调用方覆盖）
APP_DATA_DIR = app_config.APP_DATA_DIR
CONFIG_PATH = app_config.CONFIG_PATH
TASKS_PATH = app_config.TASKS_PATH


def load_config():
    return app_config.load_config(CONFIG_PATH)


def save_config(cfg):
    app_config.save_config(cfg, CONFIG_PATH, APP_DATA_DIR)


def load_tasks():
    return app_config.load_tasks(TASKS_PATH)


def save_tasks(tasks):
    app_config.save_tasks(tasks, TASKS_PATH, APP_DATA_DIR)


__all__ = [
    "APP_DATA_DIR", "CONFIG_PATH", "TASKS_PATH", "PAGE_TITLES",
    "DownloaderApp", "detect_kind", "load_config", "save_config",
    "load_tasks", "save_tasks", "run_gui",
    "STATE_CN", "human_size", "human_eta", "state_label", "in_progress",
    "show_message", "ask_yes_no", "BRIDGE_AVAILABLE", "BrowserBridge",
]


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
        self._update_state = update_controller.UpdateState()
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
        return sidebar._build_sidebar(self, parent)

    def _fit_sidebar_controls(self, width):
        return sidebar._fit_sidebar_controls(self, width)

    def _brand_image(self):
        return sidebar._brand_image(self)

    def _toggle_sidebar(self):
        return sidebar._toggle_sidebar(self)

    def _cancel_sidebar_animation(self, _event=None):
        return sidebar._cancel_sidebar_animation(self, _event)

    def _animate_sidebar(self, start, target, started, duration):
        return sidebar._animate_sidebar(self, load_config, save_config, start, target, started, duration)

    def _make_sidebar_caps(self):
        return sidebar._make_sidebar_caps(self)

    def _nav_row(self, parent, key, kind, text, command):
        return sidebar._nav_row(self, parent, key, kind, text, command)

    def _position_nav_row(self, key, width):
        return sidebar._position_nav_row(self, key, width)

    def _paint_nav_row(self, key, hover=None):
        return sidebar._paint_nav_row(self, key, hover)

    def _sync_status(self):
        return sidebar._sync_status(self)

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
        return queue_page._build_queue_page(self, host)

    def _build_stats(self, page):
        return queue_page._build_stats(self, page)

    def _build_cards(self, page):
        return queue_page._build_cards(self, page)

    def _build_new_card(self, top):
        return queue_page._build_new_card(self, top)

    def _build_file_card(self, top):
        return queue_page._build_file_card(self, top)

    def _build_queue(self, page):
        return queue_page._build_queue(self, page)

    def _row_button(self, tip, method=None):
        return queue_page._row_button(self, tip, method)

    def _build_log(self, page):
        return queue_page._build_log(self, page)

    # ----------------------------------------------------- 队列页高度适配

    QUEUE_MIN_VISIBLE_ROWS = 3

    def _schedule_queue_density(self):
        return queue_page._schedule_queue_density(self)

    def _on_queue_page_configure(self, event):
        return queue_page._on_queue_page_configure(self, event)

    def _on_queue_cards_configure(self, event):
        return queue_page._on_queue_cards_configure(self, event)

    def _on_log_section_configure(self, event):
        return queue_page._on_log_section_configure(self, event)

    def _queue_layout_overhead(self):
        return queue_page._queue_layout_overhead(self)

    def _queue_full_overhead_from_compact(self, overhead):
        return queue_page._queue_full_overhead_from_compact(self, overhead)

    def _queue_density_check(self):
        return queue_page._queue_density_check(self)

    def _set_queue_compact(self, compact):
        return queue_page._set_queue_compact(self, compact)

    def _sync_compact_details(self):
        return queue_page._sync_compact_details(self)

    def _refresh_queue_canvas(self):
        return queue_page._refresh_queue_canvas(self)

    # ------------------------------------------------------------- 设置页面

    def _build_pages(self):
        """由 settings_pages 模块创建设置子页并登记到 _pages。"""
        _build_settings_pages(self)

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
        elif key == "resume":
            self._scan_resume_checkpoints()
        elif key == "bridge":
            self._refresh_native_host_status()

    def _open_settings(self, key):
        self._select_page(key)

    def _focus_new_task(self):
        self._select_page("queue")
        self.url_entry.focus_set()

    # ------------------------------------------------------------- 队列筛选

    def _set_queue_filter(self, key):
        return queue_interactions._set_queue_filter(self, key)

    def _filter_matches(self, task):
        return queue_interactions._filter_matches(self, task)

    def _apply_queue_filter(self):
        return queue_interactions._apply_queue_filter(self)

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

    # -------------------- 自动更新（兼容委托） --------------------

    @property
    def _update_busy(self):
        return self._update_state_data().busy

    @_update_busy.setter
    def _update_busy(self, value):
        self._update_state_data().busy = bool(value)

    @property
    def _pending_update(self):
        return self._update_state_data().pending

    @_pending_update.setter
    def _pending_update(self, value):
        self._update_state_data().pending = value

    @property
    def _update_events(self):
        return self._update_state_data().events

    @_update_events.setter
    def _update_events(self, value):
        self._update_state_data().events = value

    @property
    def _update_lock(self):
        return self._update_state_data().lock

    @_update_lock.setter
    def _update_lock(self, value):
        self._update_state_data().lock = value

    @property
    def _applying_update(self):
        return self._update_state_data().applying

    @_applying_update.setter
    def _applying_update(self, value):
        self._update_state_data().applying = bool(value)

    def _update_state_data(self):
        state = self.__dict__.get("_update_state")
        if state is None:
            state = update_controller.UpdateState()
            self.__dict__["_update_state"] = state
        return state

    def _update_proxy_setting(self):
        var = self.__dict__.get("proxy_var")
        return var.get() if var is not None else ""

    def _update_collaborator(self):
        controller = self.__dict__.get("_update_collab")
        if controller is None:
            controller = update_controller.UpdateController(
                state=self._update_state_data(),
                set_status=lambda text: self.update_status.set(text),
                log=lambda text: self._log(text),
                install_blocked=lambda: self._update_install_blocked(),
                on_close=lambda: self._on_close(),
                schedule_after=lambda delay, _callback: self.after(delay, self._auto_update),
                version=VERSION,
                proxy_getter=self._update_proxy_setting)
            self.__dict__["_update_collab"] = controller
        return controller

    def _update_install_blocked(self):
        return update_controller.installation_blocked(
            tasks=self.tasks, removed_tasks=self._removed_http_tasks,
            bridge_queue=self._bridge_queue, bridge_folders=self._bridge_folder_items)

    def _set_update_token(self):
        return self._open_settings("token")

    def _save_update_token(self):
        return self._update_collaborator().save_token(
            self._token_var.get(), error=self._token_error.set,
            clear_input=lambda: self._token_var.set(""))

    def _auto_update(self):
        return self._update_collaborator().auto_update()

    def _check_updates(self, automatic=False):
        return self._update_collaborator().check(automatic=automatic)

    def _process_updates(self):
        return self._update_collaborator().process()

    def _refresh_help_text(self):
        return (
            "部分下载地址是临时授权链接，过一段时间就会失效。\n"
            "续链命令在下载源过期时自动运行，并把新的下载地址打印在输出的最后一行。\n"
            "示例：python D:/tools/get_new_link.py\n"
            "旧地址通过环境变量 TDM_EXPIRED_URL 传入。留空时，过期会在这里提示你粘贴新地址。"
        )

    def _bridge_help_text(self):
        from . import native_host
        ext_dir = native_host.extension_dir(APP_ROOT)
        ext_id = native_host.primary_extension_id(APP_ROOT)
        return (
            "开启「浏览器增强」后，FetchDock 扩展可发送右键下载、网盘和自动接管的任务。\n\n"
            "1. 打开浏览器扩展管理页：\n"
            "   • Google Chrome：地址栏输入 chrome://extensions/\n"
            "   • Microsoft Edge：地址栏输入 edge://extensions/\n"
            "2. 打开「开发者模式」（Edge 为「开发人员模式」）开关。\n"
            "3. 点击「加载已解压的扩展程序」（Edge 为「加载解压缩的扩展」），选择整个文件夹：\n"
            "   %s\n"
            "4. 扩展 ID 已固定为：%s（更换安装目录后 ID 保持不变）。\n"
            "5. 在本程序「浏览器增强」页点击「一键注册 / 修复启动器」，再于扩展选项开启「自动接管浏览器下载」并授权。\n\n"
            "详细说明见扩展目录内的「安装说明.md」。"
            % (ext_dir, ext_id)
        )

    def _toggle_log(self):
        return queue_page._toggle_log(self)

    def _reflow_path(self, _event=None):
        return queue_page._reflow_path(self, _event)

    def _tree_scrolled(self, scrollbar):
        return queue_page._tree_scrolled(self, scrollbar)

    def _on_queue_drag_start(self, event):
        return queue_interactions._on_queue_drag_start(self, event)

    def _on_queue_drag_motion(self, event):
        return queue_interactions._on_queue_drag_motion(self, event)

    def _queue_drop_slot(self, x, y):
        return queue_interactions._queue_drop_slot(self, x, y)

    def _place_queue_drop_line(self):
        return queue_interactions._place_queue_drop_line(self)

    def _queue_drag_scroll_direction(self):
        return queue_interactions._queue_drag_scroll_direction(self)

    def _scroll_queue_during_drag(self):
        return queue_interactions._scroll_queue_during_drag(self)

    def _cancel_queue_drag(self, _event=None):
        return queue_interactions._cancel_queue_drag(self, _event)

    def _on_queue_drag_release(self, event):
        return queue_interactions._on_queue_drag_release(self, event)

    def _nudge_queue_row(self, offset):
        return queue_interactions._nudge_queue_row(self, offset)

    def _move_queue_row(self, row, new_index):
        return queue_interactions._move_queue_row(self, row, new_index)

    def _on_tree_motion(self, event):
        return queue_interactions._on_tree_motion(self, event)

    def _on_tree_leave(self, _event):
        return queue_interactions._on_tree_leave(self, _event)

    def _row_action_item(self):
        return queue_interactions._row_action_item(self)

    def _sync_row_actions(self, _event=None):
        return queue_interactions._sync_row_actions(self, _event)

    def _recheck_row_actions(self):
        return queue_interactions._recheck_row_actions(self)

    def _place_row_actions(self, item=None):
        return queue_interactions._place_row_actions(self, item)

    def _task_for_row(self, item):
        return queue_interactions._task_for_row(self, item)

    def _invoke_row(self, method, *args):
        return queue_interactions._invoke_row(self, method, *args)

    @staticmethod
    def _download_action(task, state):
        return queue_interactions._download_action(task, state)

    def _apply_action_states(self, task):
        return queue_interactions._apply_action_states(self, task)

    def _apply_detail_actions(self, task):
        return queue_interactions._apply_detail_actions(self, task)

    def _detail_transfer(self):
        return detail_panel._detail_transfer(self)

    def _reveal_task_folder(self):
        return detail_panel._reveal_task_folder(self)

    def _reveal_file_location(self, path, folder):
        return detail_panel._reveal_file_location(self, path, folder)

    @staticmethod
    def _select_in_explorer(path):
        return detail_panel._select_in_explorer(path)

    def _open_path(self, path):
        return detail_panel._open_path(self, path)

    def _open_history(self):
        return detail_panel._open_history(self)

    def _open_batch_import(self):
        return detail_panel._open_batch_import(self, detect_kind)

    def _fit_filename(self, _event=None):
        return detail_panel._fit_filename(self, _event)

    def _draw_progress(self, state=None):
        return detail_panel._draw_progress(self, state)

    def _diagnose_task(self, task, state, error):
        return detail_panel._diagnose_task(self, task, state, error)

    def _fit_diagnostic(self, event):
        return detail_panel._fit_diagnostic(self, event)

    def _show_task_diagnostic(self, task, diagnosis):
        return detail_panel._show_task_diagnostic(self, task, diagnosis)

    def _run_diagnostic_action(self, task, action):
        return detail_panel._run_diagnostic_action(self, show_message, task, action)

    def _copy_diagnostic(self, task, diagnosis):
        return detail_panel._copy_diagnostic(self, task, diagnosis)

    def _rebuild_glyphs(self):
        return detail_panel._rebuild_glyphs(self)

    def _show_tip(self, widget, text):
        return detail_panel._show_tip(self, widget, text)

    def _hide_tip(self):
        return detail_panel._hide_tip(self)

    def _recolor(self):
        return detail_panel._recolor(self)

    def _refresh_copy_button(self):
        return detail_panel._refresh_copy_button(self)

    def _remember_error(self, msg):
        return detail_panel._remember_error(self, msg)

    def _copy_error(self):
        return detail_panel._copy_error(self)

    # -------------------- 事件处理 --------------------

    def _on_proxy_change(self, *_args):
        return task_queue._on_proxy_change(self, *_args)

    def _refresh_proxy_hint(self):
        return task_queue._refresh_proxy_hint(self)

    def _log_proxy_status(self):
        return task_queue._log_proxy_status(self)

    def _remember_download_dir(self, *_args):
        return task_queue._remember_download_dir(self, *_args)

    def _choose_dir(self):
        return task_queue._choose_dir(self)

    def _open_dir(self):
        return task_queue._open_dir(self)

    def _on_select(self, _evt):
        return queue_interactions._on_select(self, _evt)

    def _add_task(self):
        return task_queue._add_task(self, show_message, detect_kind)

    def _make_task(self, url, out, threads, rate, kind, filename=None, proxy='', extra_headers=None, source_url=None):
        return task_queue._make_task(self, url, out, threads, rate, kind, filename, proxy, extra_headers, source_url)

    def _register_task(self, task, kind, rate, proxy='', restored=False, queued=False):
        return task_queue._register_task(self, task, kind, rate, proxy, restored, queued)

    def _restore_tasks(self):
        return task_queue._restore_tasks(self, load_tasks, detect_kind)

    def _import_resume_meta(self):
        return task_queue._import_resume_meta(self, show_message)

    def _import_checkpoint_file(self, path):
        return task_queue._import_checkpoint_file(self, show_message, path)

    def _scan_resume_checkpoints(self, manual=False):
        return _settings_pages.start_resume_scan(self, load_tasks, APP_DATA_DIR, manual)

    def _poll_resume_scan(self):
        return _settings_pages.poll_resume_scan(self)

    def _restore_resume_checkpoint(self, candidate):
        return _settings_pages.restore_resume_checkpoint(self, candidate, show_message)

    def _locate_resume_task(self, target):
        return _settings_pages.locate_resume_task(self, target, show_message)

    def _remember_completed_task(self, task):
        return task_queue._remember_completed_task(self, task)

    def _save_completed_history(self):
        return task_queue._save_completed_history(self)

    def _save_pending_tasks(self):
        return task_queue._save_pending_tasks(self, save_tasks, detect_kind)

    def _in_progress_count(self):
        return task_queue._in_progress_count(self)

    def _running_count(self):
        return task_queue._running_count(self)

    def _waiting_for_removed_http_task(self, task):
        return task_queue._waiting_for_removed_http_task(self, task)

    def _should_queue_task(self, task):
        return task_queue._should_queue_task(self, task)

    def _try_start_queued(self):
        return task_queue._try_start_queued(self)

    def _on_download_limits_change(self, *_trace_args):
        return task_queue._on_download_limits_change(self, *_trace_args)

    def _commit_download_limits(self, event=None):
        return task_queue._commit_download_limits(self, event)

    def _selected_task(self):
        return task_queue._selected_task(self)

    def _toggle_download(self, action):
        return task_queue._toggle_download(self, show_message, action)

    def _replace_url(self):
        return task_queue._replace_url(self, show_message)

    def _browser_reconnect_action(self, task):
        return task_queue._browser_reconnect_action(self, task)

    def _begin_browser_reconnect(self, task):
        return task_queue._begin_browser_reconnect(self, show_message, task)

    def _confirm_queue_action(self, title, message):
        return task_queue._confirm_queue_action(self, ask_yes_no, title, message)

    def _cancel(self):
        return task_queue._cancel(self)

    def _remove_task(self):
        return task_queue._remove_task(self, show_message)

    def _clear_log(self):
        return presenter._clear_log(self)

    def _enqueue_log(self, msg):
        return presenter._enqueue_log(self, msg)

    def _enqueue_state(self, state):
        return presenter._enqueue_state(self, state)

    def _log(self, msg):
        return presenter._log(self, msg)

    def _refresh_hook(self):
        return task_queue._refresh_hook(self)

    def _show_refresh_help(self):
        return task_queue._show_refresh_help(self)

    # -------------------- 浏览器桥接（browser_bridge） --------------------

    def _start_bridge(self):
        return bridge_coordinator._start_bridge(self)

    def _stop_bridge(self):
        return bridge_coordinator._stop_bridge(self)

    def _apply_tls_backend(self):
        return bridge_coordinator._apply_tls_backend(self, APP_DATA_DIR)

    def _on_tls_toggle(self):
        return bridge_coordinator._on_tls_toggle(self)

    def _on_bridge_toggle(self):
        return bridge_coordinator._on_bridge_toggle(self)

    def _show_bridge_help(self):
        return bridge_coordinator._show_bridge_help(self)

    def _refresh_native_host_status(self):
        report = bridge_coordinator._inspect_native_host(self)
        _render_native_host_status(self, report)
        return report

    def _register_native_host(self, browser=None):
        ok, message = bridge_coordinator._register_native_host(self, browser=browser)
        if hasattr(self, "native_host_feedback_var"):
            self.native_host_feedback_var.set(message)
        self._log("本机启动器注册：%s" % message)
        self._refresh_native_host_status()
        if not ok:
            show_message(self, "启动器注册失败", message)
        return ok

    def _copy_extension_dir(self):
        path = (self.ext_dir_var.get().strip() if hasattr(self, "ext_dir_var")
                else "") or str(APP_ROOT / "browser_ext")
        self.clipboard_clear()
        self.clipboard_append(path)
        self.update_idletasks()
        if hasattr(self, "native_host_feedback_var"):
            self.native_host_feedback_var.set("已复制扩展目录路径：%s" % path)

    def _open_extension_dir(self):
        path = (self.ext_dir_var.get().strip() if hasattr(self, "ext_dir_var")
                else "") or str(APP_ROOT / "browser_ext")
        if not os.path.isdir(path) or not self._open_path(path):
            show_message(self, "无法打开扩展目录", "未找到扩展目录：%s" % path)
            return False
        if hasattr(self, "native_host_feedback_var"):
            self.native_host_feedback_var.set("已在资源管理器中打开扩展目录。")
        return True

    # -------------------- 桥接：任务快照与远程操作 --------------------

    def _bridge_task_list(self):
        return bridge_coordinator._bridge_task_list(self)

    # -------------------- aria2 兼容入口 --------------------

    def _default_download_dir(self):
        return bridge_coordinator._default_download_dir(self)

    def _download_dir_for_bridge(self):
        return bridge_coordinator._download_dir_for_bridge(self)

    def _rpc_service(self):
        return bridge_coordinator._rpc_service(self)

    def _on_rpc(self, raw):
        return bridge_coordinator._on_rpc(self, raw)

    def _rpc_add_task(self, url, headers, relative_dir, name):
        return bridge_coordinator._rpc_add_task(self, url, headers, relative_dir, name)

    def _bridge_on_action(self, task_id, action):
        return bridge_coordinator._bridge_on_action(self, task_id, action)

    def _process_bridge_actions(self):
        return bridge_coordinator._process_bridge_actions(self)

    def _apply_bridge_action(self, task_id, action):
        return bridge_coordinator._apply_bridge_action(self, task_id, action)

    def _bridge_on_add(self, payload):
        return bridge_coordinator._bridge_on_add(self, payload)

    def _bridge_reconnect(self, payload):
        return bridge_coordinator._bridge_reconnect(self, detect_kind, payload)

    def _bridge_capture(self, payload, folder_request=None):
        return bridge_coordinator._bridge_capture(self, payload, folder_request)

    def _bridge_accept(self, payload, folder_request=None):
        return bridge_coordinator._bridge_accept(self, detect_kind, payload, folder_request)

    def _bridge_precheck(self, url, extra_headers, expected=None):
        return bridge_coordinator._bridge_precheck(self, url, extra_headers, expected)

    def _add_external_items(self, items, *, source='来自浏览器'):
        return bridge_coordinator._add_external_items(self, detect_kind, items, source=source)

    def _process_bridge_queue(self):
        return bridge_coordinator._process_bridge_queue(self)

    def _choose_bridge_folder(self):
        return bridge_coordinator._choose_bridge_folder(self)

    # -------------------- 镜像测速与换源 --------------------

    def _auto_mirror_enabled(self):
        return mirror_panel._auto_mirror_enabled(self)

    def _current_proxy(self):
        return mirror_panel._current_proxy(self)

    def _on_probe_failed(self, task, exc):
        return mirror_panel._on_probe_failed(self, task, exc)

    def _handle_mirror_prompts(self):
        return mirror_panel._handle_mirror_prompts(self)

    def _can_switch_mirror(self, task, attempt):
        return mirror_panel._can_switch_mirror(self, task, attempt)

    def _prompt_mirror(self, task, rows, best):
        return mirror_panel._prompt_mirror(self, task, rows, best)

    def _ask_mirror_choice(self, text, choose):
        return mirror_panel._ask_mirror_choice(self, text, choose)

    def _switch_to_mirror(self, task, url):
        return mirror_panel._switch_to_mirror(self, show_message, task, url)

    # -------------------- 手动测速与结果展示 --------------------

    def _start_manual_speed_test(self):
        return mirror_panel._start_manual_speed_test(self)

    def _finish_manual_speed_test(self, rows, error=''):
        return mirror_panel._finish_manual_speed_test(self, rows, error)

    def _render_mirror_result(self):
        return mirror_panel._render_mirror_result(self)

    def _clear_mirror_result(self):
        return mirror_panel._clear_mirror_result(self)

    def _handle_expired_tasks(self):
        return mirror_panel._handle_expired_tasks(self)

    def _prompt_new_url(self, task):
        return mirror_panel._prompt_new_url(self, task)

    def _supply_new_url(self, task, url):
        return mirror_panel._supply_new_url(self, show_message, task, url)

    # -------------------- 定时刷新 --------------------

    def _tick(self):
        return presenter._tick(self)

    def _update_stats(self, total, running, done, attention, speed):
        return presenter._update_stats(self, total, running, done, attention, speed)

    def _update_progress(self, now):
        return presenter._update_progress(self, now)

    def _update_segments(self, task):
        return presenter._update_segments(self, task)

    def _drain_logs(self):
        return presenter._drain_logs(self)

    def _append_log(self, msg):
        return presenter._append_log(self, msg)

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
