"""Preview multi-line downloads and match them against the desktop queue."""

from dataclasses import dataclass
import os
import re
import sqlite3
import tkinter as tk
from tkinter import filedialog, ttk
from tkinter.font import Font
from urllib.parse import urlsplit

from .downloader import (
    DATA_SUFFIX, META_SUFFIX, PART_SUFFIX,
    hf_source_url, infer_filename, sanitize_filename, unique_filename, valid_download_url,
)
from .ui_theme import FONTS, PALETTES, Scrollbar, _titlebar


@dataclass(frozen=True)
class BatchRow:
    line: int
    url: str
    kind: str = ""
    filename: str = ""
    notices: tuple = ()
    can_add: bool = True


def _link_key(url):
    parts = urlsplit(hf_source_url(url) or url)
    return parts._replace(netloc=parts.netloc.lower(), fragment="").geturl()


def _filename(url, kind):
    if kind == "video":
        return ""
    if kind in ("hls", "dash"):
        stem = os.path.splitext(infer_filename(url, fallback=kind + "_download"))[0]
        return sanitize_filename(stem + ".mp4")
    return infer_filename(url)


def _path_key(path):
    return os.path.normcase(os.path.realpath(path))


def _reserve_name(occupied, name):
    occupied.update((name, name + DATA_SUFFIX, name + META_SUFFIX))
    for suffix in (DATA_SUFFIX, META_SUFFIX):
        if name.endswith(suffix):
            occupied.add(name.removesuffix(suffix))
    # Legacy partial filenames can be present even when their task is absent.
    occupied.add(re.sub(re.escape(PART_SUFFIX) + r"\.\d+$", "", name))


def preview_batch(text, directory, tasks, history, detect_kind):
    """Use local metadata only. Allocate separate names for items that share a folder."""
    folder = _path_key(directory)
    active_links, finished_links, queued_names = set(), set(), set()
    for task in tasks:
        if task.state == "cancelled":
            continue
        links = finished_links if task.state == "done" else active_links
        for url in (task.url, getattr(task, "source_url", None), getattr(task, "_pending_url", None)):
            if valid_download_url(url):
                links.add(_link_key(url))
        if task.state != "done" and _path_key(task.output_dir) == folder:
            filename = task.filename
            if not filename and valid_download_url(task.url):
                filename = _filename(task.url, detect_kind(task.url))
            if not filename:
                continue
            queued_names.add(filename.casefold())

    candidates = []
    for number, raw in enumerate(text.splitlines(), 1):
        if not (url := raw.strip()):
            continue
        if valid_download_url(url):
            kind = detect_kind(url)
            candidates.append(BatchRow(number, url, kind, _filename(url, kind)))
        else:
            candidates.append(BatchRow(number, url, notices=("地址无效",), can_add=False))

    history_names = history.matching_names({row.filename.casefold() for row in candidates if row.filename})
    occupied = set()
    for name in queued_names:
        _reserve_name(occupied, name)
    try:
        with os.scandir(directory) as entries:
            for entry in entries:
                _reserve_name(occupied, entry.name.casefold())
    except FileNotFoundError:
        pass  # The normal download path creates a new directory when the task starts.

    seen_links, seen_names = set(), set()
    rows = []
    for row in candidates:
        if not row.can_add:
            rows.append(row)
            continue
        key, name = _link_key(row.url), row.filename.casefold()
        notices = []
        if key in active_links:
            notices.append("队列已有")
        elif key in finished_links:
            notices.append("队列已完成")
        elif name and name in queued_names:
            notices.append("队列同名")
        repeated = key in seen_links
        if repeated:
            notices.append("本批重复")
        elif name and name in seen_names:
            notices.append("本批同名")
        if name and name in history_names:
            notices.append("历史同名")
        can_add = not repeated and key not in active_links
        filename = row.filename
        if filename and can_add:
            filename = unique_filename(directory, filename, reserved=occupied)
            _reserve_name(occupied, filename.casefold())
            seen_names.add(name)
        seen_links.add(key)
        rows.append(BatchRow(row.line, row.url, row.kind, filename, tuple(notices), can_add))
    return rows


class BatchImportWindow(tk.Toplevel):
    def __init__(self, app, detect_kind):
        super().__init__(app)
        self.app = app
        self.detect_kind = detect_kind
        self.rows = {}
        self.checked = set()
        self.preview_directory = ""
        self._shown_folder = ""
        self._fit_job = None
        self.title("批量导入")
        self.transient(app)
        self.minsize(700, 465)
        self.geometry("940x650+%d+%d" % (app.winfo_rootx() + 48, app.winfo_rooty() + 64))
        self.bind("<Escape>", lambda _event: self.destroy())

        content = ttk.Frame(self, padding=16)
        content.pack(fill="both", expand=True)
        ttk.Label(content, text="下载链接（每行一条）", style="Section.TLabel").pack(anchor="w", pady=(0, 6))
        input_frame = ttk.Frame(content)
        input_frame.pack(fill="x")
        self.links = tk.Text(input_frame, height=5, width=1, font=FONTS["body"],
                             wrap="none", relief="flat", borderwidth=0, padx=8, pady=6,
                             undo=True, highlightthickness=1)
        self.links.pack(side="left", fill="both", expand=True)
        scrollbar = Scrollbar(input_frame, orient="vertical", command=self.links.yview)
        scrollbar.pack(side="right", fill="y")
        self.links.configure(yscrollcommand=scrollbar.set)
        self.set_theme(app.theme_mode)

        folder_row = ttk.Frame(content)
        folder_row.pack(fill="x", pady=(10, 14))
        ttk.Label(folder_row, text="保存位置").pack(side="left", padx=(0, 8))
        self.directory = tk.StringVar(self, value=app._default_download_dir())
        ttk.Entry(folder_row, textvariable=self.directory).pack(side="left", fill="x", expand=True)
        ttk.Button(folder_row, text="浏览…", command=self._choose_directory).pack(side="left", padx=(8, 0))
        self.preview_button = ttk.Button(folder_row, text="预览", command=self._preview)
        self.preview_button.pack(side="left", padx=(8, 0))

        ttk.Label(content, text="文件名按链接预估 · 历史按文件名匹配 · 空格键切换勾选",
                  style="Small.TLabel").pack(anchor="w", pady=(0, 5))
        footer = ttk.Frame(content)
        footer.pack(side="bottom", fill="x", pady=(12, 0))
        self.status = tk.StringVar(self, value="粘贴链接后生成预览。")
        ttk.Label(footer, textvariable=self.status, wraplength=395).pack(side="left", fill="x")
        self.add_button = ttk.Button(footer, text="加入队列", style="Primary.TButton", command=self._submit)
        self.add_button.pack(side="right")
        ttk.Button(footer, text="关闭", command=self.destroy).pack(side="right", padx=(0, 8))
        self.add_button.state(["disabled"])

        table = ttk.Frame(content)
        table.pack(fill="both", expand=True)
        self.tree = ttk.Treeview(table, columns=("checked", "filename", "folder", "notice"),
                                 show="headings", selectmode="browse", style="History.Treeview", height=5)
        self._table_font = Font(self, font=FONTS["body"])
        for column, title, width, minimum, stretch in (
            ("checked", "加入", 54, 54, False),
            ("filename", "文件名", 218, 140, True),
            ("folder", "保存位置", 370, 200, True),
            ("notice", "提示", 216, 192, True),
        ):
            anchor = "center" if column == "checked" else "w"
            self.tree.heading(column, text=title, anchor=anchor)
            self.tree.column(column, width=width, minwidth=minimum, stretch=stretch, anchor=anchor)
        scroll = Scrollbar(table, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right", fill="y")
        self.tree.pack(side="left", fill="both", expand=True)
        self.tree.bind("<Button-1>", self._click_checkbox)
        self.tree.bind("<Configure>", self._schedule_folder_fit)
        self.tree.bind("<ButtonRelease-1>", self._schedule_folder_fit)
        self.tree.bind("<space>", self._toggle_focused)
        self.links.bind("<<Modified>>", self._links_changed)
        self.directory.trace_add("write", self._invalidate)
        self.links.focus_set()

    def destroy(self):
        if self._fit_job is not None:
            self.after_cancel(self._fit_job)
        super().destroy()

    def set_theme(self, mode):
        bg, fg = PALETTES[mode]
        self.configure(bg=bg)
        self.links.configure(bg=bg, fg=fg, insertbackground=fg, highlightbackground=fg,
                             highlightcolor=fg, selectbackground=fg, selectforeground=bg)
        if os.name == "nt":
            self.after_idle(lambda: _titlebar(self, mode))

    def _choose_directory(self):
        directory = filedialog.askdirectory(initialdir=self.directory.get(), parent=self)
        if directory:
            self.directory.set(directory)

    def _links_changed(self, _event):
        if self.links.edit_modified():
            self.links.edit_modified(False)
            self._invalidate()

    def _invalidate(self, *_args):
        self.preview_directory = ""
        self.rows.clear()
        self.checked.clear()
        self.tree.delete(*self.tree.get_children())
        self.add_button.state(["disabled"])
        self.status.set("点击「预览」检查链接和保存位置。")

    def _read_preview(self):
        folder = self.directory.get().strip()
        if not folder:
            raise ValueError("请选择保存位置。")
        folder = os.path.abspath(os.path.expanduser(folder))
        try:
            rows = preview_batch(self.links.get("1.0", "end-1c"), folder, self.app.tasks,
                                 self.app.download_history, self.detect_kind)
        except sqlite3.Error:
            raise ValueError("无法读取下载历史，请稍后重新预览。") from None
        except OSError:
            raise ValueError("无法读取保存位置，请选择其他目录后重试。") from None
        return folder, {str(row.line): row for row in rows}

    def _preview(self):
        try:
            folder, rows = self._read_preview()
        except ValueError as error:
            self._invalidate()
            self.status.set(str(error))
            return
        self._show_rows(folder, rows, {key for key, row in rows.items() if row.can_add and not row.notices})

    def _show_rows(self, folder, rows, checked):
        self.preview_directory, self.rows, self.checked = folder, rows, checked
        self.tree.delete(*self.tree.get_children())
        self._shown_folder = self._compact_folder()
        for key, row in rows.items():
            name = row.filename or ("下载时确定" if row.kind else "第 %d 行" % row.line)
            self.tree.insert("", "end", iid=key, values=(
                self._check_text(key), name, self._shown_folder if row.kind else "", " · ".join(row.notices),
            ))
        self._update_status()

    def _compact_folder(self):
        folder = self.preview_directory
        width = self.tree.column("folder", "width") - 12
        measure = self._table_font.measure
        if measure(folder) <= width:
            return folder
        prefix = os.path.splitdrive(folder)[0] + os.sep + "…"
        start = len(folder)
        while start > 0 and measure(prefix + folder[start - 1:]) <= width:
            start -= 1
        tail = folder[start:]
        _, sep, end = tail.partition(os.sep)
        return prefix + (sep + end if sep else tail)

    def _schedule_folder_fit(self, _event):
        if self._fit_job is None:
            self._fit_job = self.after_idle(self._fit_folder)

    def _fit_folder(self):
        self._fit_job = None
        folder = self._compact_folder()
        if folder != self._shown_folder:
            self._shown_folder = folder
            for key, row in self.rows.items():
                if row.kind:
                    self.tree.set(key, "folder", folder)

    def _check_text(self, key):
        if not self.rows[key].can_add:
            return "—"
        return "■" if key in self.checked else "□"

    def _update_status(self):
        count = len(self.checked)
        self.status.set("已勾选 %d 项 · 共 %d 项" % (count, len(self.rows)) if self.rows else "请输入下载链接。")
        self.add_button.state(["!disabled"] if count else ["disabled"])

    def _click_checkbox(self, event):
        if self.tree.identify_column(event.x) == "#1":
            row = self.tree.identify_row(event.y)
            if row:
                self.tree.focus(row)
                self.tree.selection_set(row)
                self.tree.focus_set()
                return self._toggle_focused()

    def _toggle_focused(self, _event=None):
        key = self.tree.focus()
        if key in self.rows and self.rows[key].can_add:
            if key in self.checked:
                self.checked.remove(key)
            else:
                self.checked.add(key)
            self.tree.set(key, "checked", self._check_text(key))
            self._update_status()
        return "break"

    def _submit(self):
        if not self.checked or not self.preview_directory:
            return
        try:
            folder, rows = self._read_preview()
        except ValueError as error:
            self._invalidate()
            self.status.set(str(error))
            return
        if folder != self.preview_directory or rows != self.rows:
            checked = {key for key in self.checked if folder == self.preview_directory and
                       rows.get(key) == self.rows[key]}
            self._show_rows(folder, rows, checked)
            self.status.set("任务、历史或保存位置有变化，请核对后再加入。")
            return
        items = [{"url": row.url, "kind": row.kind, "filename": row.filename, "output_dir": folder}
                 for key, row in rows.items() if key in self.checked]
        added = self.app._add_external_items(items, source="批量导入")
        if added == len(items):
            self.destroy()
        else:
            self._invalidate()
            self.status.set("已加入 %d 项，%d 项失败。请查看日志后重新预览。" % (added, len(items) - added))
