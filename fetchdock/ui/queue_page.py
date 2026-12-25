"""Queue page construction, table/log widgets and compact height adaptation for DownloaderApp."""
import os

import tkinter as tk
from tkinter import ttk
import tkinter.font as tkfont

from ..queue_table import QueueOverlay
from ..raster import scaled
from .theme_tokens import FONTS
from .widgets import Scrollbar, style_tree


def _build_queue_page(app, host):
    page = ttk.Frame(host, style="Page.TFrame")
    page.grid(row=0, column=0, sticky="nsew")
    page.columnconfigure(0, weight=1)
    page.rowconfigure(2, weight=1)
    app._queue_page = page
    app._pages["queue"] = page
    app._build_stats(page)
    app._build_cards(page)
    app._build_queue(page)
    app._build_log(page)
    page.bind("<Configure>", app._on_queue_page_configure)


def _build_stats(app, page):
    row = app._stats_row = ttk.Frame(page, style="Page.TFrame")
    row.grid(row=0, column=0, sticky="ew", pady=(0, 12))
    app._stat_vars = {}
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
        app._stat_vars[key] = (number, badge)


def _build_cards(app, page):
    row = app._cards_row = ttk.Frame(page, style="Page.TFrame")
    row.grid(row=1, column=0, sticky="ew", pady=(0, 12))
    row.columnconfigure(0, weight=3)
    row.columnconfigure(1, weight=2)
    app._build_new_card(row)
    app._build_file_card(row)
    row.bind("<Configure>", app._on_queue_cards_configure)


def _build_new_card(app, top):
    card = ttk.Frame(top, style="Card.TFrame", padding=16)
    card.grid(row=0, column=0, sticky="nsew", padx=(0, 12))
    app.new_card = card
    heading = app._new_heading = ttk.Frame(card)
    heading.pack(fill="x", pady=(0, 10))
    ttk.Label(heading, text="新建下载", style="Section.TLabel").pack(side="left")
    app.batch_button = ttk.Button(heading, text="批量导入", style="OutlineSm.TButton",
                                   command=app._open_batch_import)
    app.batch_button.pack(side="right")
    url_head = ttk.Frame(card)
    url_head.pack(fill="x")
    ttk.Label(url_head, text="下载地址").pack(side="left")
    ttk.Label(url_head, text="自动识别类型 · Enter 添加",
              style="Muted.Small.TLabel").pack(side="right")
    url_row = app._url_row = ttk.Frame(card)
    url_row.pack(fill="x", pady=(4, 10))
    app.url_var = tk.StringVar()
    app.url_entry = ttk.Entry(url_row, textvariable=app.url_var)
    app.url_entry.pack(side="left", fill="x", expand=True)
    app.url_entry.bind("<Return>", lambda e: app._add_task())
    add = ttk.Button(url_row, text="添加任务", style="Primary.TButton", command=app._add_task)
    add.pack(side="left", padx=(8, 0))
    ttk.Label(card, text="保存位置").pack(anchor="w")
    app._path_row = ttk.Frame(card)
    app._path_row.pack(fill="x", pady=(4, 0))
    app.dir_var = tk.StringVar(value=app._cfg.get("dir", os.path.join(os.path.expanduser("~"), "Downloads")))
    app._download_dir = app.dir_var.get()
    app._updating_task_directory = False
    app.dir_var.trace_add("write", app._remember_download_dir)
    path_host = ttk.Frame(app._path_row)
    path_host.pack(side="left", fill="x", expand=True)
    app.dir_entry = ttk.Entry(path_host, textvariable=app.dir_var, style="Path.TEntry")
    app.dir_entry.pack(fill="x")
    app._dir_button = ttk.Button(path_host, style="PathIcon.TButton", cursor="hand2",
                                  command=app._choose_dir)
    app._dir_button.place(relx=1, rely=0.5, x=-scaled(app, 8), anchor="e")
    app._tip_bind(app._dir_button, "选择保存目录")
    app._open_dir_button = ttk.Button(app._path_row, text="打开目录", command=app._open_dir)
    app._open_dir_button.pack(side="left", padx=(8, 0))
    app._rate_group = ttk.Frame(card)
    app._rate_group.pack(in_=app._path_row, side="left", padx=(8, 0))
    ttk.Label(app._rate_group, text="每项线程").pack(side="left")
    app.threads_var = tk.IntVar(value=app.threads_per_task)
    threads = ttk.Spinbox(app._rate_group, from_=1, to=64, textvariable=app.threads_var,
                          width=3, command=app._on_download_limits_change)
    threads.pack(side="left", padx=(8, 12))
    threads.bind("<FocusOut>", app._commit_download_limits)
    threads.bind("<Return>", app._commit_download_limits)
    app._tip_bind(threads, "分段下载实时调整；使用 yt-dlp 的任务在下次启动或继续时应用")
    ttk.Label(app._rate_group, text="限速 KB/s").pack(side="left")
    app.rate_var = tk.StringVar(value=str(app._cfg.get("rate", 0)))
    ttk.Entry(app._rate_group, textvariable=app.rate_var, width=6).pack(side="left", padx=(8, 8))
    ttk.Label(app._rate_group, text="0 表示不限速", style="Muted.Small.TLabel").pack(side="left")
    card.bind("<Configure>", app._reflow_path)


def _build_file_card(app, top):
    t = app._theme
    card = ttk.Frame(top, style="Card.TFrame", padding=16)
    card.grid(row=0, column=1, sticky="nsew")
    app.file_card = card
    head = ttk.Frame(card)
    head.pack(fill="x")
    title = ttk.Frame(head)
    title.pack(side="left", fill="x", expand=True)
    app.detail_name_var = tk.StringVar(value="选择一个任务")
    app.detail_name_label = ttk.Label(title, textvariable=app.detail_name_var, style="Section.TLabel")
    app.detail_name_label.pack(anchor="w")
    app.live_var = tk.StringVar(value="未选")
    app.live_badge = ttk.Label(title, textvariable=app.live_var, style="BadgeOutline.TLabel")
    app.live_badge.pack(anchor="w", pady=(6, 0))
    tail = ttk.Frame(head)
    tail.pack(side="right")
    app.percent_var = tk.StringVar(value="—")
    ttk.Label(tail, textvariable=app.percent_var, style="Figure.TLabel").pack(anchor="e")
    app.info_var = tk.StringVar(value="任务进度与传输状态将在这里显示。")
    app.detail_info_label = ttk.Label(card, textvariable=app.info_var, style="Muted.Small.TLabel",
                                       justify="left")
    app.detail_info_label.pack(anchor="w", pady=(10, 10))
    app.progress_var = tk.DoubleVar(value=0)
    app.progress_canvas = app._paint(
        tk.Canvas(card, height=scaled(app, 8), highlightthickness=0, bd=0), "card")
    app.progress_canvas.pack(fill="x", pady=(0, 12))
    app.progress_canvas.bind("<Configure>", lambda e: app._draw_progress(getattr(app, "_progress_state", None)))
    app.diagnostic_panel = ttk.Frame(card, style="Alert.TFrame", padding=(12, 10, 12, 10))
    app.diagnostic_reason = ttk.Label(app.diagnostic_panel, style="AlertTitle.TLabel")
    app.diagnostic_reason.pack(anchor="w", pady=(0, 4))
    app.diagnostic_hint = ttk.Label(app.diagnostic_panel, style="Muted.TLabel", justify="left")
    app.diagnostic_hint.pack(fill="x", pady=(0, 8))
    app.diagnostic_panel.bind("<Configure>", app._fit_diagnostic)
    diagnostic_actions = ttk.Frame(app.diagnostic_panel)
    diagnostic_actions.pack(fill="x")
    app.diagnostic_action = ttk.Button(diagnostic_actions, style="PrimarySm.TButton")
    app.diagnostic_action.pack(side="left")
    app.diagnostic_copy = ttk.Button(diagnostic_actions, text="复制诊断", style="OutlineSm.TButton")
    app.diagnostic_copy.pack(side="left", padx=(8, 0))
    app.segment_heading_var = tk.StringVar(value="分段进度")
    app.segment_heading = ttk.Label(card, textvariable=app.segment_heading_var,
                                     style="Muted.Small.TLabel")
    app.segment_heading.pack(anchor="w", pady=(0, 6))
    segments = app._segments_frame = ttk.Frame(card)
    segments.pack(fill="x")
    segments.columnconfigure(0, weight=1)
    app.segment_canvas = app._paint(
        tk.Canvas(segments, height=56, borderwidth=0, highlightthickness=0, takefocus=True,
                  yscrollincrement=24), "card")
    app.segment_canvas.grid(row=0, column=0, sticky="ew")
    segment_scroll = Scrollbar(segments, orient="vertical", command=app.segment_canvas.yview)
    segment_scroll.grid(row=0, column=1, sticky="ns")
    app.segment_canvas.configure(yscrollcommand=segment_scroll.set)
    app.segment_canvas.bind("<Configure>", lambda e: app._update_segments(app._selected_task()))
    for key, direction in (("<Up>", -1), ("<Down>", 1)):
        app.segment_canvas.bind(key, lambda e, d=direction: app.segment_canvas.yview_scroll(d, "units"))
    app.segment_canvas.bind("<MouseWheel>", lambda e:
                             app.segment_canvas.yview_scroll(-int(e.delta / 120), "units") or "break")
    actions = app._detail_actions = ttk.Frame(card)
    actions.pack(fill="x", pady=(12, 0))
    app.detail_transfer_button = ttk.Button(actions, text="暂停", style="OutlineSm.TButton",
                                             command=app._detail_transfer)
    app.detail_transfer_button.pack(side="left")
    app.detail_cancel_button = ttk.Button(actions, text="取消", style="DestructiveSm.TButton",
                                           command=app._cancel)
    app.detail_cancel_button.pack(side="left", padx=(8, 0))
    app.detail_folder_button = ttk.Button(actions, text="打开文件位置", style="OutlineSm.TButton",
                                           command=app._reveal_task_folder)
    app.detail_folder_button.pack(side="left", padx=(8, 0))
    app.detail_folder_button.pack_forget()
    app.detail_replace_button = ttk.Button(actions, text="更换地址", style="Link.TButton",
                                            command=app._replace_url)
    app.detail_replace_button.pack(side="right")
    card.bind("<Configure>", app._fit_filename)


def _build_queue(app, page):
    t = app._theme
    section = ttk.Frame(page, style="Page.TFrame")
    section.grid(row=2, column=0, sticky="nsew")
    section.columnconfigure(0, weight=1)
    section.rowconfigure(1, weight=1)
    toolbar = ttk.Frame(section, style="Page.TFrame")
    toolbar.grid(row=0, column=0, sticky="ew", pady=(0, 8))
    tabs = ttk.Frame(toolbar, style="TabsList.TFrame", padding=scaled(app, 4))
    tabs.pack(side="left")
    app._tab_buttons = {}
    for key, text in (("all", "全部"), ("running", "进行中"), ("done", "已完成"), ("attention", "需处理")):
        button = ttk.Button(tabs, text=text, command=lambda name=key: app._set_queue_filter(name),
                            style="TabActive.TButton" if key == "all" else "Tab.TButton")
        button.pack(side="left")
        app._tab_buttons[key] = button
    app.max_tasks_var = tk.IntVar(value=app.max_concurrent)
    app._max_tasks_spinbox = ttk.Spinbox(toolbar, from_=1, to=16, textvariable=app.max_tasks_var,
                                          style="Page.TSpinbox", width=3,
                                          command=app._on_download_limits_change)
    app._max_tasks_spinbox.pack(side="right")
    app._max_tasks_spinbox.bind("<FocusOut>", app._commit_download_limits)
    app._max_tasks_spinbox.bind("<Return>", app._commit_download_limits)
    ttk.Label(toolbar, text="同时下载", style="Page.Muted.TLabel").pack(side="right", padx=(0, 8))
    app._history_button = ttk.Button(toolbar, text="下载历史", style="PageOutlineSm.TButton",
                                      command=app._open_history)
    app._history_button.pack(side="right", padx=(0, 16))

    table = ttk.Frame(section, style="Table.TFrame", padding=scaled(app, 4))
    table.grid(row=1, column=0, sticky="nsew")
    table.columnconfigure(0, weight=1)
    table.rowconfigure(0, weight=1)
    cols = ("name", "state", "size", "speed", "progress", "actions")
    app.tree = ttk.Treeview(table, columns=cols, show="headings", selectmode="browse")
    app.tree.heading("name", text="文件名", anchor="w")
    app.tree.heading("state", text="状态", anchor="w")
    app.tree.heading("size", text="大小", anchor="w")
    app.tree.heading("speed", text="速度", anchor="w")
    app.tree.heading("progress", text="进度", anchor="w")
    app.tree.heading("actions", text="操作", anchor="w")
    app.tree.column("name", width=270, minwidth=130, anchor="w")
    for col, width in (("state", 112), ("size", 96), ("speed", 104), ("progress", 150), ("actions", 132)):
        app.tree.column(col, width=width, minwidth=width, stretch=False, anchor="w")
    vsb = Scrollbar(table, orient="vertical", command=app.tree.yview)
    hsb = Scrollbar(table, orient="horizontal", command=app.tree.xview)
    app.tree.configure(yscrollcommand=app._tree_scrolled(vsb), xscrollcommand=app._tree_scrolled(hsb))
    app.tree.grid(row=0, column=0, sticky="nsew")
    vsb.grid(row=0, column=1, sticky="ns")
    hsb.grid(row=1, column=0, sticky="ew")
    style_tree(app.tree, t)
    app._queue_overlay = QueueOverlay(
        app.tree, theme=t, row_meta=lambda item: app._row_meta.get(item),
        columns=[("name", "text", "w"), ("state", "state", "w"), ("size", "text", "w"),
                 ("speed", "text", "w"), ("progress", "progress", "w"), ("actions", "none", "w")],
        hover=lambda: app._hover_item)
    app._queue_drag_origin = None
    app._queue_drag_point = None
    app._queue_drag_timer = None
    app._queue_drop_line = tk.Frame(app.tree, bg=t.primary, bd=0, highlightthickness=0)
    app.tree.bind("<<TreeviewSelect>>", app._on_select)
    app.tree.bind("<ButtonPress-1>", app._on_queue_drag_start)
    app.tree.bind("<B1-Motion>", app._on_queue_drag_motion)
    app.tree.bind("<ButtonRelease-1>", app._on_queue_drag_release)
    app.tree.bind("<Escape>", app._cancel_queue_drag)
    app.tree.bind("<Control-Up>", lambda _event: app._nudge_queue_row(-1))
    app.tree.bind("<Control-Down>", lambda _event: app._nudge_queue_row(1))
    app.tree.bind("<Motion>", app._on_tree_motion)
    app.tree.bind("<Leave>", app._on_tree_leave)
    app.tree.bind("<Configure>", lambda _event: app._place_row_actions())
    app.tree.bind("<FocusIn>", app._sync_row_actions)
    app.tree.bind("<FocusOut>", app._sync_row_actions)
    app.tree.bind("<FocusOut>", app._cancel_queue_drag, add="+")
    app.empty_panel = ttk.Frame(table)
    ttk.Label(app.empty_panel, text="暂无下载任务", style="Section.TLabel").pack(pady=(0, 6))
    ttk.Label(app.empty_panel,
              text="在上方的新建下载里粘贴下载地址，或从侧边栏选择「恢复断点任务」。",
              style="Muted.Small.TLabel").pack()
    app.empty_panel.place(relx=0.5, rely=0.5, anchor="center")
    app._row_actions = tk.Frame(app.tree, bg=t.card, highlightthickness=0, bd=0)
    app.transfer_button = app._row_button("继续此任务")
    app.transfer_button.configure(
        command=lambda: app._invoke_row(app._toggle_download, app.transfer_button._action))
    app.cancel_button = app._row_button("取消此任务", app._cancel)
    app.replace_button = app._row_button("更换下载地址", app._replace_url)
    app.remove_button = app._row_button("从队列删除", app._remove_task)
    app.folder_button = app._row_button("打开文件位置", app._reveal_task_folder)
    app.folder_button.pack_forget()
    for overlay in (app._row_actions, app._queue_drop_line):
        overlay.lift()

    footer = ttk.Frame(section, style="Page.TFrame")
    footer.grid(row=2, column=0, sticky="ew", pady=(8, 0))
    app.queue_var = tk.StringVar(value="0 个任务 / 0 项进行中")
    ttk.Label(footer, textvariable=app.queue_var, style="Page.Muted.Small.TLabel").pack(side="left")
    ttk.Label(footer, text="拖动任务可调整启动顺序。", style="Page.Muted.Small.TLabel").pack(side="right")


def _row_button(app, tip, method=None):
    button = ttk.Button(app._row_actions, style="RowIcon.TButton", takefocus=False)
    if method is not None:
        button.configure(command=lambda: app._invoke_row(method))
    button.pack(side="left", padx=2)
    app._tip_bind(button, tip)
    button._tip = tip
    return button


def _build_log(app, page):
    t = app._theme
    section = app._log_section = ttk.Frame(page, style="Page.TFrame")
    section.grid(row=3, column=0, sticky="ew", pady=(10, 0))
    header = ttk.Frame(section, style="Page.TFrame")
    header.pack(fill="x")
    app.log_button = ttk.Button(header, text="运行日志", style="PageGhostSm.TButton", compound="left",
                                 command=app._toggle_log)
    app.log_button.pack(side="left")
    ttk.Button(header, text="清空日志", style="PageGhostSm.TButton",
               command=app._clear_log).pack(side="left", padx=(4, 0))
    app.copy_button = ttk.Button(header, text="复制报错", style="PageGhostSm.TButton",
                                  command=app._copy_error)
    app.copy_button.pack(side="left", padx=(4, 0))
    app.log_panel = ttk.Frame(section, style="Table.TFrame", padding=scaled(app, 4))
    app.log_text = app._paint(
        tk.Text(app.log_panel, height=5, state="disabled", wrap="word", font=FONTS["mono"],
                borderwidth=0, padx=10, pady=8, highlightthickness=0, takefocus=True), "text")
    log_vsb = Scrollbar(app.log_panel, orient="vertical", command=app.log_text.yview)
    app.log_text.configure(yscrollcommand=log_vsb.set)
    app.log_text.pack(side="left", fill="both", expand=True)
    log_vsb.pack(side="right", fill="y")
    section.bind("<Configure>", app._on_log_section_configure)


def _schedule_queue_density(app):
    if not hasattr(app, "_queue_page"):
        return
    if app._queue_density_job is not None:
        app.after_cancel(app._queue_density_job)
    app._queue_density_job = app.after_idle(app._queue_density_check)


def _on_queue_page_configure(app, event):
    if event.widget is app._queue_page:
        app._schedule_queue_density()


def _on_queue_cards_configure(app, event):
    if event.widget is app._cards_row:
        app._schedule_queue_density()


def _on_log_section_configure(app, event):
    if event.widget is app._log_section:
        app._schedule_queue_density()


def _queue_layout_overhead(app):
    """Page height lost to everything except the table's data rows."""
    tree_req = app.tree.winfo_reqheight()
    if tree_req <= 1:
        return None
    return (app._queue_page.winfo_reqheight() - tree_req
            + app._queue_overlay._heading_height())


def _queue_full_overhead_from_compact(app, overhead):
    """Height the current content would take in the full layout, from the compact one."""
    stats = app._stats_row.winfo_reqheight() + 12       # grid pady below the stat row
    new_card = app.new_card.winfo_reqheight() + 18      # padding 8 + heading 4 + URL row 6
    # The compact file card drops padding, progress/actions gaps and the segment strip;
    # while a diagnostic panel is open it also drops the info line to keep the queue readable.
    file_card = app.file_card.winfo_reqheight() + 16    # padding 8 + progress 4 + actions 4
    if app.detail_info_label.winfo_manager():
        file_card += 8                                   # info pady 6+6 -> 10+10
    else:
        file_card += app.detail_info_label.winfo_reqheight() + 20
    file_card += app.segment_heading.winfo_reqheight() + 6 + app._segments_frame.winfo_reqheight()
    cards = max(new_card, file_card) - app._cards_row.winfo_reqheight()
    full_overhead = overhead + stats + cards
    if app.log_panel.winfo_ismapped():
        line = tkfont.Font(app, font=FONTS["mono"]).metrics("linespace")
        full_overhead += 2 * line                        # compact log text is 3 lines, full is 5
    return full_overhead


def _queue_density_check(app):
    """Keep the queue table readable by switching to a compact header when short."""
    app._queue_density_job = None
    page = app._queue_page
    if not app.winfo_exists() or not page.winfo_ismapped() or page.winfo_height() <= 1:
        return
    overhead = app._queue_layout_overhead()
    if overhead is None:
        return
    row_height = int(float(ttk.Style(app).lookup("Treeview", "rowheight") or 0)) or scaled(app, 36)
    target = row_height * app.QUEUE_MIN_VISIBLE_ROWS
    if not app._queue_compact:
        if page.winfo_height() - overhead < target:
            app._set_queue_compact(True)
    else:
        full_overhead = app._queue_full_overhead_from_compact(overhead)
        # Restoring the full layout also restores the 16px page padding (8px less height).
        if page.winfo_height() - 8 - full_overhead > target + scaled(app, 24):
            app._set_queue_compact(False)
            app._schedule_queue_density()


def _set_queue_compact(app, compact):
    if compact == app._queue_compact:
        return
    app._queue_compact = compact
    if compact:
        app._stats_row.grid_remove()
        app._page_host.configure(padding=(24, 12, 24, 12))
        app.new_card.configure(padding=12)
        app.file_card.configure(padding=12)
        app._new_heading.pack_configure(pady=(0, 6))
        app._url_row.pack_configure(pady=(2, 6))
        app.progress_canvas.pack_configure(pady=(0, 8))
        app._detail_actions.pack_configure(pady=(8, 0))
        app.log_text.configure(height=3)
    else:
        app._stats_row.grid()
        app._page_host.configure(padding=(24, 16, 24, 16))
        app.new_card.configure(padding=16)
        app.file_card.configure(padding=16)
        app._new_heading.pack_configure(pady=(0, 10))
        app._url_row.pack_configure(pady=(4, 10))
        app.progress_canvas.pack_configure(pady=(0, 12))
        app._detail_actions.pack_configure(pady=(12, 0))
        app.log_text.configure(height=5)
    app._sync_compact_details()
    app.after_idle(app._refresh_queue_canvas)


def _sync_compact_details(app):
    """Fit the file card around the queue: compact drops the segment strip and, while a
    diagnostic panel is open, the info line so the queue keeps its rows."""
    compact = app._queue_compact
    diagnostic = bool(app.diagnostic_panel.winfo_manager())
    if compact and diagnostic:
        app.detail_info_label.pack_forget()
    elif not app.detail_info_label.winfo_manager():
        app.detail_info_label.pack(anchor="w", pady=(6, 6) if compact else (10, 10),
                                    before=app.progress_canvas)
    else:
        app.detail_info_label.pack_configure(pady=(6, 6) if compact else (10, 10))
    if compact:
        app.segment_heading.pack_forget()
        app._segments_frame.pack_forget()
    else:
        if not app.segment_heading.winfo_manager():
            app.segment_heading.pack(anchor="w", pady=(0, 6), before=app._detail_actions)
        if not app._segments_frame.winfo_manager():
            app._segments_frame.pack(fill="x", before=app._detail_actions)


def _refresh_queue_canvas(app):
    if not app.winfo_exists():
        return
    app._queue_overlay.redraw()
    app._place_row_actions()


def _toggle_log(app):
    t = app._theme
    if app.log_panel.winfo_ismapped():
        app.log_panel.pack_forget()
        app.log_button.configure(text="运行日志",
                                  image=app._icon("chevron-right", t.muted_foreground))
    else:
        app.log_panel.pack(fill="x", pady=(6, 0))
        app.log_button.configure(text="收起日志",
                                  image=app._icon("chevron-down", t.muted_foreground))
    app._schedule_queue_density()


def _reflow_path(app, _event=None):
    width = app.new_card.winfo_width()
    if width < 2:
        return
    need = 220 + app._open_dir_button.winfo_reqwidth() + app._rate_group.winfo_reqwidth() + 48
    wrap = width < need
    if wrap == app._rate_wrapped:
        return
    app._rate_wrapped = wrap
    app._rate_group.pack_forget()
    if wrap:
        app._rate_group.pack(in_=app.new_card, anchor="w", pady=(12, 0))
    else:
        app._rate_group.pack(in_=app._path_row, side="left", padx=(8, 0))


def _tree_scrolled(app, scrollbar):
    def scrolled(*args):
        scrollbar.set(*args)
        app._queue_overlay.redraw()
        app._place_row_actions()
        if app._queue_drag_point is not None:
            app._place_queue_drop_line()
    return scrolled
