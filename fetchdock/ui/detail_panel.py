"""Detail card widgets, diagnostics, tooltips and file actions for DownloaderApp."""
import os
import subprocess
import sys
import time

import tkinter as tk
import tkinter.font as tkfont

from ..batch_import import BatchImportWindow
from ..diagnostics import DIAGNOSES, failure_kind
from ..download_history import HistoryWindow
from ..downloader import DownloadTask
from ..raster import clear_shapes, scaled
from ..transfer import redact_log
from .shapes import draw_progress
from .theme_tokens import FONTS, Theme


def _detail_transfer(app):
    task = app._selected_task()
    app._toggle_download(app._download_action(task, task.state if task else None))


def _reveal_task_folder(app):
    task = app._selected_task()
    if task is not None and task.state == "done":
        app._reveal_file_location(getattr(task, "final_path", None), task.output_dir)


def _reveal_file_location(app, path, folder):
    if os.name == "nt" and path and os.path.isfile(path):
        try:
            app._select_in_explorer(os.path.abspath(path))
            return True
        except OSError:
            pass
    return bool(folder and os.path.isdir(folder) and app._open_path(folder))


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


def _open_path(app, path):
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


def _open_history(app):
    app._save_pending_tasks()
    if app._history_window is None or not app._history_window.winfo_exists():
        app._history_window = HistoryWindow(app)
    app._history_window.lift()
    app._history_window.search_entry.focus_set()


def _open_batch_import(app, detect_kind):
    if app._batch_import_window is None or not app._batch_import_window.winfo_exists():
        app._batch_import_window = BatchImportWindow(app, detect_kind)
    app._batch_import_window.lift()
    app._batch_import_window.links.focus_set()


def _fit_filename(app, _event=None):
    text = getattr(app, "_full_name", "") or ""
    width = app.file_card.winfo_width() - 160
    shown = text
    if width > 40 and text:
        font = tkfont.Font(font=FONTS["section"])
        if font.measure(shown) > width:
            while shown and font.measure(shown + "…") > width:
                shown = shown[:-1]
            shown += "…"
    if app.detail_name_var.get() != shown:
        app.detail_name_var.set(shown)


def _draw_progress(app, state=None):
    t = app._theme
    canvas = app.progress_canvas
    height = scaled(app, 8)
    width = canvas.winfo_width()
    canvas.configure(bg=t.card, height=height)
    try:
        frac = max(0.0, min(1.0, float(app.progress_var.get())))
    except (TypeError, ValueError, tk.TclError):
        frac = 0
    clear_shapes(canvas)
    draw_progress(canvas, 0, 0, width, height, frac, t.muted,
                  t.destructive if state in ("error", "expired") else t.primary)


def _diagnose_task(app, task, state, error):
    if task is None or state not in ("error", "expired"):
        return None
    kind = "source" if state == "expired" else (getattr(task, "failure_kind", None) or failure_kind(error))
    reason, hint, action = DIAGNOSES[kind]
    if action == "link":
        if isinstance(task, DownloadTask):
            action = "reconnect" if app.bridge is not None else "replace"
        else:
            hint = "确认原地址仍可访问，再重试。也可以重新添加有效链接。"
            action = "retry"
    return reason, hint, action


def _fit_diagnostic(app, event):
    for label in (app.diagnostic_reason, app.diagnostic_hint):
        label.configure(wraplength=max(1, event.width))


def _show_task_diagnostic(app, task, diagnosis):
    if diagnosis is None:
        app.diagnostic_panel.pack_forget()
        app._sync_compact_details()
        return
    reason, hint, action = diagnosis
    label = {
        "retry": "重试",
        "folder": "打开保存目录",
        "reconnect": "从浏览器重新取链",
        "replace": "更换下载地址",
        "proxy": "查看代理设置",
    }[action]
    app.diagnostic_reason.configure(text=reason)
    app.diagnostic_hint.configure(text=hint)
    app.diagnostic_action.configure(text=label, command=lambda: app._run_diagnostic_action(task, action))
    app.diagnostic_copy.configure(text="复制诊断", command=lambda: app._copy_diagnostic(task, diagnosis))
    if not app.diagnostic_panel.winfo_manager():
        before = app._detail_actions if app._queue_compact else app.segment_heading
        app.diagnostic_panel.pack(fill="x", pady=(0, 12), before=before)
    app._sync_compact_details()


def _run_diagnostic_action(app, show_message, task, action):
    if task is not app._selected_task():
        return
    diagnosis = app._diagnose_task(task, task.state, task.error)
    if diagnosis is None or diagnosis[2] != action:
        return
    if action == "retry":
        app._toggle_download("play")
    elif action == "reconnect":
        app._begin_browser_reconnect(task)
    elif action == "replace":
        app._replace_url()
    elif action == "proxy":
        app._open_settings("proxy")
    elif not app._reveal_file_location(None, task.output_dir):
        show_message(app, "无法打开保存目录", "请检查原保存目录是否仍可访问。")


def _copy_diagnostic(app, task, diagnosis):
    if task is not app._selected_task() or task.state not in ("error", "expired"):
        return
    error = redact_log(task.error or "", getattr(task, "extra_headers", None))
    app.clipboard_clear()
    app.clipboard_append("\n".join(filter(None, (diagnosis[0], diagnosis[1], error))))
    app.diagnostic_copy.configure(text="已复制")


def _rebuild_glyphs(app):
    t = app._theme
    app._icons.clear()
    app._paint_window_buttons()
    for kind in ("pause", "play", "close", "link", "pencil", "trash", "folder"):
        app._glyphs[kind] = (app._icon(kind, t.foreground), app._icon(kind, t.disabled_text))
    app._dir_button.configure(image=app._glyphs["folder"][0])
    app._theme_button.configure(image=app._icon(
        "sun" if app.theme_mode == "light" else "moon", t.foreground))
    app._sidebar_button.configure(image=app._icon("panel", t.muted_foreground))
    app._quick_button.configure(image=app._icon("plus", t.primary_foreground))
    app.log_button.configure(image=app._icon("chevron-right", t.muted_foreground))
    item = app._row_action_item()
    app._apply_action_states(app._task_for_row(item) if item else app._selected_task())
    app._row_actions.configure(bg=t.card)
    if getattr(app, "_tip", None) is not None:
        app._tip.configure(bg=t.foreground)
        app._tip_label.configure(bg=t.foreground, fg=t.background)
    for name in app._nav_rows:
        app._paint_nav_row(name)
    app._sync_status()


def _show_tip(app, widget, text):
    if callable(text):
        text = text()
    t = app._theme
    if getattr(app, "_tip", None) is None:
        tip = tk.Toplevel(app)
        tip.overrideredirect(True)
        tip.withdraw()
        label = tk.Label(tip, font=FONTS["small"], padx=8, pady=4, bd=0)
        label.pack()
        app._tip = tip
        app._tip_label = label
    app._tip_widget = widget
    app._tip.configure(bg=t.foreground)
    app._tip_label.configure(text=text, bg=t.foreground, fg=t.background)
    app._tip.update_idletasks()
    x = widget.winfo_rootx() + widget.winfo_width() // 2 - app._tip.winfo_reqwidth() // 2
    y = widget.winfo_rooty() - app._tip.winfo_reqheight() - 6
    app._tip.geometry("+%d+%d" % (max(0, x), max(0, y)))
    app._tip.deiconify()
    app._tip.lift()


def _hide_tip(app):
    tip = getattr(app, "_tip", None)
    if tip is not None:
        tip.withdraw()


def _recolor(app):
    t = app._theme = Theme(app.theme_mode)
    app._bg, app._fg = t.background, t.foreground
    app._sidebar_caps = app._make_sidebar_caps()
    for widget, role in app._painted:
        app._apply_paint(widget, role)
    for window in (app._history_window, app._batch_import_window):
        if window is not None and window.winfo_exists():
            window.set_theme(app.theme_mode)
    app._rebuild_glyphs()
    app._queue_overlay.theme = t
    app._queue_overlay.redraw()
    app._queue_drop_line.configure(bg=t.primary)
    app._segment_snapshot = None
    task = app._selected_task()
    app._draw_progress(task.state if task else None)
    app._update_segments(task)
    app._refresh_copy_button()


def _refresh_copy_button(app):
    app.copy_button.state(["!disabled"] if app._last_error_line else ["disabled"])


def _remember_error(app, msg):
    known = [task.error for task in app.tasks if getattr(task, "error", None)]
    hit = None
    for line in str(msg).splitlines():
        if "失败" in line or "异常" in line or any(err and err in line for err in known):
            hit = line
    if hit:
        # 日志正文保持原有写法；剪贴板带上时间，方便对上「时间和原文」。
        if len(hit) >= 8 and hit[2] == ":" and hit[5] == ":":
            app._last_error_line = hit
        else:
            app._last_error_line = "%s  %s" % (time.strftime("%H:%M:%S"), hit)
        app._refresh_copy_button()


def _copy_error(app):
    if not app._last_error_line:
        return
    app.clipboard_clear()
    app.clipboard_append(app._last_error_line)
    app.update_idletasks()
