"""Sidebar construction, navigation rows and collapse animation for DownloaderApp."""
import sys
import time
from pathlib import Path

import tkinter as tk
from tkinter import ttk

from ..app_version import VERSION
from ..raster import scaled
from .shapes import image_from_rows, rounded_rows
from .theme_tokens import FONTS
from ..window_frame import set_caption_layout


def _build_sidebar(app, parent):
    width = app.SIDEBAR_ICON_WIDTH if app._sidebar_collapsed else app.SIDEBAR_WIDTH
    side = ttk.Frame(parent, style="Panel.TFrame", padding=(12, 14, 12, 12),
                     width=width)
    side.place(x=0, y=0, width=width, relheight=1)
    side.pack_propagate(False)
    side.bind("<Configure>", lambda event: app._fit_sidebar_controls(event.width))
    side.bind("<Destroy>", app._cancel_sidebar_animation)
    app._sidebar = side
    app._sidebar_compact = None
    app._sidebar_caps = app._make_sidebar_caps()

    brand = ttk.Frame(side, style="Sidebar.TFrame")
    brand.pack(fill="x", pady=(0, 12))
    app._sidebar_button = ttk.Button(brand, style="SidebarIcon.TButton",
                                      image=app._icon("panel", app._theme.muted_foreground),
                                      command=app._toggle_sidebar)
    app._sidebar_button.pack(side="right")
    app._tip_bind(app._sidebar_button, "收起或展开侧边栏（Ctrl+B）")
    mark = app._sidebar_brand = ttk.Frame(brand, style="Sidebar.TFrame")
    logo = ttk.Label(mark, image=app._brand_image(), style="Sidebar.TLabel")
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

    app._quick_button = ttk.Button(side, style="SidebarPrimary.TButton", compound="left",
                                    image=app._icon("plus", app._theme.primary_foreground),
                                    command=app._focus_new_task)
    app._quick_button.pack(fill="x", pady=(0, 10))
    app._tip_bind(app._quick_button, "新建下载")
    app._nav_row(side, "queue", "list", "下载队列", lambda: app._select_page("queue"))
    app._nav_row(side, "history", "clock", "下载历史", app._open_history)
    app._nav_row(side, "batch", "files", "批量导入", app._open_batch_import)
    app._sidebar_group_label = ttk.Label(side, text="设置", style="Sidebar.Muted.Small.TLabel")
    app._sidebar_group_label.pack(anchor="w", padx=10, pady=(14, 4))
    for key, kind, text in (("resume", "download", "恢复断点任务"),
                            ("proxy", "globe", "代理与自动续链"),
                            ("mirror", "activity", "镜像测速"),
                            ("theme", "theme", "主题"),
                            ("bridge", "link", "浏览器增强"),
                            ("bridge_help", "help", "安装说明"),
                            ("tls", "shield", "TLS 指纹伪装")):
        app._nav_row(side, key, kind, text, lambda name=key: app._open_settings(name))
    if getattr(sys, "frozen", False):
        app._nav_row(side, "version", "info", "版本", lambda: app._open_settings("version"))
    app._status_row = app._nav_row(side, "status", "link", "", lambda: app._open_settings("bridge"))
    app._status_row.pack_configure(side="bottom", pady=(6, 0))
    ttk.Separator(side, orient="horizontal").pack(side="bottom", fill="x", pady=(10, 0))
    app._fit_sidebar_controls(width)


def _fit_sidebar_controls(app, width):
    if hasattr(app, "_window_controls"):
        set_caption_layout(width, app._window_controls.winfo_height(), app._window_controls.winfo_width())
    # Keep the widget tree and row positions stable during the resize.
    compact = width < 128
    if compact == app._sidebar_compact:
        return
    app._sidebar_compact = compact
    if compact:
        app._sidebar_brand.pack_forget()
    else:
        app._sidebar_brand.pack(side="left", fill="x", expand=True)
    app._sidebar_group_label.configure(text=" " if compact else "设置")
    app._quick_button.configure(text="" if compact else "新建下载")


def _brand_image(app):
    if getattr(app, "_brand_mark", None) is None:
        path = Path(__file__).resolve().parent.parent / "assets" / "brand-marks.png"
        sizes = range(24, 97, 6)
        size = min(sizes, key=lambda candidate: abs(candidate - scaled(app, 24)))
        offset = sum(range(24, size, 6))
        try:
            source = tk.PhotoImage(master=app, file=str(path))
            app._brand_mark = tk.PhotoImage(master=app, width=size, height=size)
            app.tk.call(str(app._brand_mark), "copy", str(source),
                         "-from", 0, offset, size, offset + size)
        except tk.TclError:
            app._brand_mark = app._icon("download", app._theme.foreground)
    return app._brand_mark


def _toggle_sidebar(app):
    app._cancel_sidebar_animation()
    app._hide_tip()
    start = app._sidebar.winfo_width()
    app._sidebar_collapsed = not app._sidebar_collapsed
    target = app.SIDEBAR_ICON_WIDTH if app._sidebar_collapsed else app.SIDEBAR_WIDTH
    distance = abs(target - start)
    span = app.SIDEBAR_WIDTH - app.SIDEBAR_ICON_WIDTH
    duration = app.SIDEBAR_ANIMATION_SECONDS * min(1, distance / span)
    # Keep the main area at its current width while moving it alongside the
    # sidebar. Tk can then reflow the table and cards once, at the final width.
    if duration:
        app._main.place_configure(relwidth=0, width=app._main.winfo_width())
    app._animate_sidebar(start, target, time.perf_counter(), duration)


def _cancel_sidebar_animation(app, _event=None):
    if app._sidebar_anim is not None:
        app.after_cancel(app._sidebar_anim)
        app._sidebar_anim = None


def _animate_sidebar(app, load_config, save_config, start, target, started, duration):
    elapsed = time.perf_counter() - started
    if elapsed >= duration:
        app._sidebar_anim = None
        app._sidebar.place_configure(width=target)
        inset = target + app.SIDEBAR_GAP
        app._main.place_configure(x=inset, relwidth=1, width=-inset)
        persisted = load_config()
        persisted["sidebar_collapsed"] = app._sidebar_collapsed
        save_config(persisted)
        return
    progress = elapsed / duration
    eased = progress * progress * (3 - 2 * progress)
    width = round(start + (target - start) * eased)
    app._sidebar.place_configure(width=width)
    app._main.place_configure(x=width + app.SIDEBAR_GAP)
    app._sidebar_anim = app.after(15, app._animate_sidebar, start, target, started, duration)


def _make_sidebar_caps(app):
    t = app._theme
    # Keep the rounded ends and stretch the middle as the row clips to the rail.
    rows = rounded_rows(16, 32, 8, t.sidebar_accent, outside=t.sidebar)
    return (image_from_rows(app, [row[:8] for row in rows]),
            image_from_rows(app, [row[8:] for row in rows]))


def _nav_row(app, parent, key, kind, text, command):
    canvas = tk.Canvas(parent, height=32, highlightthickness=0, bd=0, cursor="hand2")
    canvas.pack(fill="x", pady=1)
    left = canvas.create_image(0, 0, anchor="nw")
    middle = canvas.create_rectangle(0, 0, 0, 32, outline="")
    right = canvas.create_image(0, 0, anchor="nw")
    icon = (canvas.create_oval(0, 0, 0, 0, outline="") if key == "status"
            else canvas.create_image(0, 0, anchor="nw"))
    label = canvas.create_text(34, 16, anchor="w")

    def enter(_event):
        app._paint_nav_row(key, hover=True)
        if text and app._sidebar_collapsed and app._sidebar_anim is None:
            app._show_tip(canvas, text)

    def leave(_event):
        app._paint_nav_row(key, hover=False)
        app._hide_tip()

    canvas.bind("<Button-1>", lambda _event: command())
    canvas.bind("<Enter>", enter)
    canvas.bind("<Leave>", leave)
    canvas.bind("<Configure>", lambda event: app._position_nav_row(key, event.width))
    app._nav_rows[key] = {"canvas": canvas, "kind": kind, "text": text, "hover": False,
                           "plate": (left, middle, right), "icon": icon, "label": label}
    app._paint(canvas, "sidebar")
    app._paint_nav_row(key)
    return canvas


def _position_nav_row(app, key, width):
    row = app._nav_rows[key]
    canvas = row["canvas"]
    inset = min(4, max(0, (56 - width) // 4))
    if key == app._nav_key or row["hover"]:
        left, middle, right = row["plate"]
        edge = max(inset + 16, width - inset)
        canvas.coords(left, inset, 0)
        canvas.coords(middle, inset + 8, 0, edge - 8, 32)
        canvas.coords(right, edge - 8, 0)
    if key == "status":
        x = 13 + inset
        canvas.coords(row["icon"], x, 13, x + 6, 19)
    else:
        size = scaled(app, 16)
        canvas.coords(row["icon"], 10 + inset // 2 + (16 - size) // 2, (32 - size) // 2)
    canvas.itemconfigure(row["label"], state="normal" if width >= 54 else "hidden")


def _paint_nav_row(app, key, hover=None):
    row = app._nav_rows[key]
    t = app._theme
    if hover is not None:
        row["hover"] = hover
    canvas = row["canvas"]
    active = key == app._nav_key
    state = "normal" if active or row["hover"] else "hidden"
    left, middle, right = row["plate"]
    canvas.itemconfigure(left, image=app._sidebar_caps[0], state=state)
    canvas.itemconfigure(middle, fill=t.sidebar_accent, state=state)
    canvas.itemconfigure(right, image=app._sidebar_caps[1], state=state)
    app._position_nav_row(key, canvas.winfo_width())
    if key == "status":
        status = app.bridge_status_var.get()
        online = status.startswith("已开启") or status.startswith("已启用")
        canvas.itemconfigure(row["icon"], fill=t.success if online else t.muted_foreground)
        text = status.split("（")[0] if online else (status or "未启动")
        canvas.itemconfigure(row["label"], text="浏览器增强 · " + text,
                             fill=t.muted_foreground, font=FONTS["small"])
        return
    kind = ("sun" if app.theme_mode == "light" else "moon") if row["kind"] == "theme" else row["kind"]
    color = t.foreground if active else t.muted_foreground
    canvas.itemconfigure(row["icon"], image=app._icon(kind, color))
    canvas.itemconfigure(row["label"], text=row["text"], fill=t.foreground,
                         font=(FONTS["body"][0], FONTS["body"][1], "bold" if active else "normal"))


def _sync_status(app):
    if "status" in app._nav_rows:
        app._paint_nav_row("status")
