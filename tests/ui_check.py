"""Native UI checks; isolated settings, no downloads and no browser bridge.

python -m tests.ui_check           # test the UI and save screenshots
python -m tests.ui_check --before  # capture the backed-up original UI
"""

import argparse
import ctypes
from ctypes import wintypes
from importlib import import_module
import importlib.util
import os
from pathlib import Path
import sys
import tempfile
import time
from unittest.mock import patch

from fetchdock import gui
from fetchdock.downloader import DownloadTask
from fetchdock.native_chrome import CAPTION_BUTTONS, HTCAPTION, WM_GETTITLEBARINFOEX, WM_NCHITTEST, _TITLEBARINFOEX
from fetchdock.paths import APP_ROOT
from fetchdock.caption_menu import CaptionMenu
from fetchdock.ui_theme import PALETTES


def capture(app, path):
    # Pillow is optional and only used to capture our test window.
    try:
        from PIL import ImageGrab
    except ImportError:
        print("Screenshot skipped: optional Pillow is not installed")
        return
    app.update()
    if os.name == "nt":
        ImageGrab.grab(window=int(app.wm_frame(), 0)).save(path)
    else:
        app.lift()
        app.attributes("-topmost", True)
        app.update()
        time.sleep(0.15)
        ImageGrab.grab(bbox=(app.winfo_rootx(), app.winfo_rooty(),
                            app.winfo_rootx() + app.winfo_width(),
                            app.winfo_rooty() + app.winfo_height())).save(path)
        app.attributes("-topmost", False)


def check_native_caption(app):
    if os.name != "nt":
        return
    user32 = ctypes.WinDLL("user32")
    user32.WindowFromPoint.argtypes = [wintypes.POINT]
    user32.WindowFromPoint.restype = wintypes.HWND
    user32.SendMessageW.argtypes = [wintypes.HWND, ctypes.c_uint, ctypes.c_size_t, ctypes.c_ssize_t]
    user32.SendMessageW.restype = ctypes.c_ssize_t
    app.attributes("-topmost", True)
    try:
        for state in ("normal", "zoomed"):
            app.state(state)
            app.update()
            caption = app._caption
            x = caption.winfo_rootx() + caption.winfo_width() // 2
            y = caption.winfo_rooty() + caption.winfo_height() // 2
            hwnd = user32.WindowFromPoint(wintypes.POINT(x, y))
            assert hwnd == int(app.wm_frame(), 0), f"{state}: caption drag goes to a Tk child"
            coords = ((y & 0xffff) << 16) | (x & 0xffff)
            assert user32.SendMessageW(hwnd, WM_NCHITTEST, 0, coords) == HTCAPTION
            for label in app._menu_labels:
                center = wintypes.POINT(label.winfo_rootx() + label.winfo_width() // 2,
                                        label.winfo_rooty() + label.winfo_height() // 2)
                assert user32.WindowFromPoint(center) == label.winfo_id(), "Caption menu lost mouse input"
            info = _TITLEBARINFOEX()
            info.cbSize = ctypes.sizeof(info)
            user32.SendMessageW(hwnd, WM_GETTITLEBARINFOEX, 0, ctypes.addressof(info))
            for index, expected in CAPTION_BUTTONS:
                button = info.rgrect[index]
                assert button.left < button.right and button.top < button.bottom
                x, y = (button.left + button.right) // 2, (button.top + button.bottom) // 2
                assert user32.WindowFromPoint(wintypes.POINT(x, y)) == hwnd
                coords = ((y & 0xffff) << 16) | (x & 0xffff)
                hit = user32.SendMessageW(hwnd, WM_NCHITTEST, 0, coords)
                assert hit == expected, f"{state}: system caption button {expected} hit as {hit}"
    finally:
        app.state("normal")
        app.attributes("-topmost", False)
        app.update()
    print("PASS: native drag, caption buttons and menu input in normal and maximized windows")


def check_refresh(app, output_dir):
    """Stable rows must stay untouched; log bursts must yield without data loss."""
    for index in range(len(app.tasks), 200):
        task = DownloadTask("https://example.invalid/%d.bin" % index, output_dir,
                            filename="file-%d.bin" % index)
        task.state = "done"
        app._register_task(task, "http", 0)
    app.update()
    app._tick()
    for timer in app.tk.call("after", "info"):
        app.after_cancel(timer)
    with patch.object(app.tree, "item", wraps=app.tree.item) as item:
        start = time.perf_counter()
        for _ in range(10):
            app._tick()
        elapsed = (time.perf_counter() - start) * 1000
        assert item.call_count == 0, "Unchanged task rows were redrawn"
        app.tasks[-1].filename = "renamed.bin"
        app._tick()
        assert item.call_count == 1, "A changed row was not updated exactly once"
    for timer in app.tk.call("after", "info"):
        app.after_cancel(timer)
    app._clear_log()
    for index in range(2000):
        app._log("burst %d" % index)
    with patch.object(app, "_append_log", wraps=app._append_log) as append:
        start = time.perf_counter()
        app._drain_logs()
        batch_ms = (time.perf_counter() - start) * 1000
        assert append.call_count == 1, "Log batch caused per-message widget writes"
        assert app.log_queue.qsize() == 1800, "Log drain did not yield after 200 events"
    while not app.log_queue.empty():
        app._drain_logs()
    expected = "".join("burst %d\n" % i for i in range(2000))
    assert app.log_text.get("1.0", "end-1c") == expected, "Logs were lost or reordered"
    for index in range(40):
        app.geometry("%dx%d" % (1120 + index * 5, 740 + index * 2))
        app.update()
    assert app.tree.winfo_height() >= 100, "Queue collapsed while resizing"
    print("PASS: 200 unchanged tasks, 10 refreshes: 0 row writes, %.1f ms" % elapsed)
    print("PASS: 2000-log burst: first 200 in %.1f ms; all logs retained in order" % batch_ms)
    print("PASS: 40 resize steps, queue stayed usable")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--before", action="store_true")
    parser.add_argument("--output-dir", type=Path, default=APP_ROOT / ".hallmark")
    args = parser.parse_args()
    args.output_dir.mkdir(parents=True, exist_ok=True)
    module = gui
    if args.before:
        spec = importlib.util.spec_from_file_location("old_gui", APP_ROOT / ".hallmark/before/gui.py")
        module = importlib.util.module_from_spec(spec)
        legacy_modules = ("downloader", "hls_downloader", "dash_downloader", "video_downloader",
                          "ui_theme", "browser_bridge", "transfer", "updater", "tls_backend",
                          "app_version", "aria2_rpc", "native_host")
        aliases = {name: import_module(f"fetchdock.{name}") for name in legacy_modules}
        with patch.dict(sys.modules, aliases):
            spec.loader.exec_module(module)
    with tempfile.TemporaryDirectory(prefix="ui-check-", dir=args.output_dir) as temp:
        module.APP_DATA_DIR = temp
        module.CONFIG_PATH = os.path.join(temp, "settings.json")
        module.TASKS_PATH = os.path.join(temp, "tasks.json")
        module.save_config({"browser_bridge": False, "dir": r"D:\Downloads", "theme": ["invalid"]})
        app = module.DownloaderApp()
        errors = []
        app.report_callback_exception = lambda *error: errors.append(str(error[1]))
        try:
            app.update()
            if args.before:
                capture(app, args.output_dir / "before.png")
                print("Captured original native UI")
                return

            assert app.empty_panel.winfo_ismapped(), "Empty state is missing"
            assert app._app_icon.width() == 256, "Application icon was not loaded"
            assert app.theme_mode == "dark"
            assert app.cget("background") == PALETTES["dark"][0]
            assert app.title() == "FetchDock"
            assert app.cget("menu") == ""
            assert [label.cget("text") for label in app._menu_labels] == ["文件", "视图"]
            assert app._caption.cget("bg") == PALETTES["dark"][0]
            assert app._menu_labels[0].cget("fg") == PALETTES["dark"][1]
            assert isinstance(app.file_menu, CaptionMenu)
            assert app.file_menu.cget("background") == PALETTES["dark"][0]
            assert app.file_menu.cget("foreground") == PALETTES["dark"][1]
            assert app.file_menu.entrycget(0, "label") == "恢复断点任务"
            assert "代理" in app.file_menu.entrycget(1, "label")
            view_labels = [app.view_menu.entrycget(i, "label") for i in range(6)]
            assert view_labels[0].startswith("切换到")
            assert view_labels[1] == "浏览器增强"
            assert view_labels[3] == "安装说明"
            assert view_labels[4] == "TLS 指纹伪装"
            assert app.edit_menu is None and app.help_menu is None
            assert app.log_panel.winfo_ismapped(), "Log starts expanded"
            assert app.pause_button.instate(["disabled"])
            assert app.resume_button.instate(["disabled"])
            check_native_caption(app)
            file_label = app._menu_labels[0]
            app.update()
            assert bool(app.tk.getboolean(file_label.cget("takefocus")))
            file_label.focus_force()
            app.update()
            file_label.event_generate("<KeyPress-Return>")
            app.update()
            assert app.file_menu.posted
            app.focus_get().event_generate("<KeyPress-Escape>")
            app.update()
            assert not app.file_menu.posted and app.focus_get() is file_label
            app.url_entry.focus_set()
            capture(app, args.output_dir / "浅黑-空队列.png")

            # Fixture data is for layout inspection only; no task starts.
            app._try_start_queued = lambda: None
            app._handle_expired_tasks = lambda: None
            states = ("running", "paused", "queued", "done", "error", "expired")
            names = ("Ubuntu_Desktop_amd64.iso", "课程录像_第十二讲.mp4",
                     "设计素材与项目源文件.zip", "产品说明书.pdf",
                     "需要重试的下载.zip", "等待更新地址的文件.bin")
            for index, (state, name) in enumerate(zip(states, names)):
                task = DownloadTask("https://example.invalid/" + name, temp,
                                    filename=name, threads=8)
                task.state = state
                progress = (0.628, 0.32, 0, 1, 0.18, 0.41)[index]
                task.total = 1024 ** 3
                part_size = task.total // 8
                task._segments = [(i, i * part_size, (i + 1) * part_size - 1) for i in range(8)]
                fractions = (0.95, 0.8, 0.68, 0.5, 0.75, 0.45, 0.42, 0.474) if index == 0 else (progress,) * 8
                task._segment_downloaded = {i: int(part_size * p) for i, p in enumerate(fractions)}
                task.get_stats = lambda t=task, p=progress: {
                    "state": t.state, "filename": t.filename, "url": t.url,
                    "downloaded": int(1024 ** 3 * p), "total": 1024 ** 3,
                    "progress": p, "speed": 12.4 * 1024 ** 2 if t.state == "running" else 0,
                    "eta": 31 if t.state == "running" else None,
                    "error": "测试错误" if t.state == "error" else None,
                }
                app._register_task(task, "http", 0)
            app._tick()
            app.update()
            assert not app.empty_panel.winfo_ismapped()
            assert len(app.tree.get_children()) == 6
            assert app.percent_var.get() == "62.8%"
            for state in ("running", "error", "expired", None):
                assert_open_progress(app, state)
            assert app.pause_button.instate(["!disabled"])
            assert app.resume_button.instate(["disabled"])
            assert app.replace_button.instate(["disabled"])
            assert len(app.tasks[0].get_segments()) == 8
            with patch.object(app.segment_canvas, "delete", wraps=app.segment_canvas.delete) as redraw:
                app._update_progress(time.time())
                assert redraw.call_count == 0, "Unchanged segments were redrawn"
                first = app.tasks[0]
                original = first._segment_downloaded[0]
                first._segment_downloaded[0] = part_size
                app._update_progress(time.time())
                assert redraw.call_count == 1, "Segment change was hidden by unchanged overall progress"
                assert "1 / 8" in app.segment_heading_var.get()
                first._segment_downloaded[0] = original
                app._update_progress(time.time())
            capture(app, args.output_dir / "浅黑-下载队列.png")

            typed_url = "https://example.invalid/unsaved.zip"
            app.url_var.set(typed_url)
            selected = app.tree.selection()
            app._toggle_theme()
            app.update()
            light_bg, light_fg = PALETTES["light"]
            assert app.cget("background") == app.segment_canvas.cget("background") == light_bg
            assert app.file_menu.cget("background") == light_bg
            assert app.file_menu.cget("foreground") == light_fg
            assert app.view_menu.entrycget(0, "label") == "切换到浅黑"
            assert app._caption.cget("bg") == light_bg
            assert app._menu_labels[0].cget("fg") == light_fg
            assert app.log_text.cget("foreground") == light_fg
            assert app.segment_canvas.cget("background") == light_bg
            assert app.tree.selection() == selected and app.url_var.get() == typed_url
            assert app.percent_var.get() == "62.8%"
            assert module.load_config()["theme"] == "light"
            assert module.load_config()["dir"] == r"D:\Downloads"
            capture(app, args.output_dir / "象牙白-下载队列.png")
            app._toggle_theme()
            app.update()
            assert app.theme_mode == module.load_config()["theme"] == "dark"

            first = app.tasks[0]
            original_parts = first._segments, first._segment_downloaded
            first._segments = [(i, i * 100, (i + 1) * 100 - 1) for i in range(64)]
            first._segment_downloaded = {i: i for i in range(64)}
            app._update_progress(time.time())
            app.segment_canvas.yview_moveto(1)
            assert app.segment_canvas.yview()[0] > 0, "64 segments cannot scroll"
            first._segments, first._segment_downloaded = original_parts
            app._update_progress(time.time())

            for task in app.tasks:
                app.tree.selection_set(app.task_rows[id(task)])
                app._on_select(None)
                assert app.pause_button.instate(
                    ["!disabled"] if task.state in ("running", "queued") else ["disabled"])
                assert app.resume_button.instate(
                    ["!disabled"] if task.state in ("paused", "queued", "error", "expired") else ["disabled"])
                assert STATE_LABELS[task.state] in app.info_var.get()

            paused_row = app.task_rows[id(app.tasks[1])]
            completed = app.tasks[3]
            completed_row = app.task_rows[id(completed)]
            completed_folder = Path(temp) / "completed"
            completed_folder.mkdir()
            completed.output_dir = str(completed_folder)
            app.tree.selection_set(paused_row)
            app._on_select(None)
            completed.state = "running"
            app._tick()
            app.tree.see(completed_row)
            app.update()
            x, y, _, height = app.tree.bbox(completed_row, "progress")
            app.tree.event_generate("<Motion>", x=x, y=y + height // 2)
            app.update()
            assert not app.folder_button.winfo_ismapped()
            completed.state = "done"
            app._tick()
            app.update()
            assert app.folder_button.winfo_ismapped(), "Folder button missing when a hovered task completes"
            assert app._row_actions.winfo_x() + app._row_actions.winfo_width() <= app.tree.winfo_width()
            final_file = completed_folder / "已完成, 媒体文件.mp4"
            final_file.write_bytes(b"fixture")
            completed.final_path = str(final_file)
            if os.name == "nt":
                with patch.object(app, "_select_in_explorer") as select_file:
                    app.folder_button.invoke()
                    select_file.assert_called_once_with(str(final_file))
            completed.final_path = str(completed_folder / "removed.mp4")
            with patch.object(app, "_open_path") as open_path:
                app.folder_button.invoke()
                open_path.assert_called_once_with(str(completed_folder))
            app._hover_item = None
            app._sync_row_actions()

            disabled_pause = app._glyphs["pause"][1]
            background = disabled_pause.get(0, 0)
            assert all(disabled_pause.get(x, y) != background for x in (4, 5, 10, 11) for y in range(3, 13))
            app.tasks[-1].filename = "一个很长的中文文件名_" * 24 + ".zip"
            app._update_progress(time.time())

            app._open_settings("proxy")
            app.update()
            assert app._settings.winfo_viewable()
            assert app._settings_nav.winfo_ismapped() and app._settings_detail.winfo_ismapped()
            assert "代理" in app._settings_nav_titles["proxy"]
            app._settings.withdraw()
            log_open = True
            for geometry in ("1120x740", "1280x840", "1440x900"):
                app.geometry(geometry)
                for _step in (0, 1):
                    app._toggle_log()
                    log_open = not log_open
                    app.update()
                    assert bool(app.log_panel.winfo_ismapped()) == log_open
                    assert app.tree.winfo_height() >= 100, "Queue collapsed"
                    assert app.log_button.winfo_rooty() + app.log_button.winfo_height() < app.winfo_rooty() + app.winfo_height()
                    for task in (app.tasks[1], app.tasks[3]):  # Paused and completed show different buttons.
                        row = app.task_rows[id(task)]
                        app.tree.see(row)
                        app.update()
                        x, y, width, height = app.tree.bbox(row, "progress")
                        app.tree.event_generate("<Motion>", x=x, y=y + height // 2)
                        app.update()
                        buttons = app._row_actions
                        assert buttons.winfo_ismapped(), "Hovered row has no action buttons"
                        assert x + width <= buttons.winfo_x(), "Row buttons overlap download progress"
                        assert buttons.winfo_x() + buttons.winfo_width() <= app.tree.winfo_width(), "Row buttons are clipped"
                    app._hover_item = None
                    app._sync_row_actions()
                    app.tree.yview_moveto(0)
                    if geometry == "1120x740" and _step == 0:
                        capture(app, args.output_dir / "浅黑-紧凑模式.png")

            app._append_log("界面检查：日志展开与清空。")
            app._clear_log()
            assert app.log_text.get("1.0", "end").strip() == ""
            app.tree.selection_remove(app.tree.selection())
            app._on_select(None)
            assert app.selected is None
            assert app.percent_var.get() == "—"
            app.threads_var.set("")
            app.max_tasks_var.set("")
            app._on_max_tasks_change()
            assert app.threads_var.get() == 8
            assert app.max_tasks_var.get() == 3
            check_refresh(app, temp)
            assert not errors, errors
            print("PASS: empty/populated states, six task states, selection, controls, disclosures,")
            print("      log clearing, long filename, invalid spinboxes, 3 window sizes, no Tk callback errors")
            print("PASS: app icon, 8/64 segment display, independent segment changes, no unchanged-segment redraw")
        finally:
            app.destroy()


def assert_open_progress(app, state):
    """The overall bar is one stadium. Its end is not a closed ring around a dark dot."""
    app._draw_progress(state)
    photo = app._progress_photo
    assert photo.height() == 8
    frac = 0.0
    try:
        frac = max(0.0, min(1.0, float(app.progress_var.get())))
    except (TypeError, ValueError, tk.TclError):
        pass
    expected = gui.progress_bar_rows(
        photo.width(), 8, frac, app._bg, app._fg, state in ("error", "expired"))
    for y, row in enumerate(expected):
        for x, color in enumerate(row):
            assert _rgb(photo.get(x, y)) == _rgb(color), (state, x, y, photo.get(x, y), color)
    if state not in ("error", "expired"):
        assert not _end_dot(expected, app._fg), "Progress bar still closes a dot into the end"


def _rgb(color):
    if isinstance(color, tuple):
        return tuple(int(channel) for channel in color[:3])
    text = str(color).lstrip("#")
    return tuple(int(text[i:i + 2], 16) for i in (0, 2, 4))


def _end_dot(rows, foreground):
    """True when a short background run sits inside the end, between two ivory runs."""
    for row in rows:
        runs = []
        for color in row:
            kind = "f" if color == foreground else "b"
            if not runs or runs[-1][0] != kind:
                runs.append([kind, 1])
            else:
                runs[-1][1] += 1
        while runs and runs[0][0] == "b":
            runs.pop(0)
        while runs and runs[-1][0] == "b":
            runs.pop()
        if any(kind == "b" and length <= len(rows) for kind, length in runs):
            return True
    return False


STATE_LABELS = {"running": "下载中", "paused": "已暂停", "queued": "排队中",
                "done": "已完成", "error": "失败", "expired": "源已过期"}


if __name__ == "__main__":
    main()
