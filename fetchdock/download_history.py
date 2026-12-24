"""Persist completed downloads and browse them from the desktop queue."""

from contextlib import closing
import os
import sqlite3
import time
import tkinter as tk
from tkinter import ttk

from .queue_table import QueueOverlay
from .raster import scaled
from .ui_theme import Scrollbar, Theme, style_tree, sync_titlebar


class DownloadHistory:
    def __init__(self, path):
        self.path = path

    def add(self, completed):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(self.path, timeout=0.2)) as db, db:
            db.execute("""
                CREATE TABLE IF NOT EXISTS history (
                    id INTEGER PRIMARY KEY,
                    filename TEXT NOT NULL,
                    folder TEXT NOT NULL,
                    path TEXT,
                    completed_at REAL NOT NULL
                )
            """)
            db.executemany(
                "INSERT INTO history (filename, folder, path, completed_at) VALUES (?, ?, ?, ?)",
                completed,
            )

    def search(self, filename):
        if not self.path.exists():
            return []
        with closing(sqlite3.connect(self.path, timeout=0.2)) as db:
            db.create_function("casefold", 1, str.casefold)
            return db.execute("""
                SELECT id, filename, folder, path, completed_at
                FROM history
                WHERE instr(casefold(filename), ?) > 0
                ORDER BY completed_at DESC, id DESC
            """, (filename.strip().casefold(),)).fetchall()

    def matching_names(self, names):
        if not names or not self.path.exists():
            return set()
        with closing(sqlite3.connect(self.path, timeout=0.2)) as db:
            db.create_function("matches", 1, lambda filename: filename.casefold() in names)
            return {filename.casefold() for (filename,) in db.execute(
                "SELECT filename FROM history WHERE matches(filename)"
            )}


class HistoryWindow(tk.Toplevel):
    def __init__(self, app):
        super().__init__(app)
        self.app = app
        self.title("下载历史")
        self.transient(app)
        self.minsize(640, 340)
        self.geometry("900x520+%d+%d" % (app.winfo_rootx() + 48, app.winfo_rooty() + 72))
        self._hover_item = None
        self.bind("<Escape>", lambda _event: self.destroy())

        page = ttk.Frame(self, style="Page.TFrame", padding=20)
        page.pack(fill="both", expand=True)
        card = ttk.Frame(page, style="Card.TFrame", padding=16)
        card.pack(anchor="nw")
        card.columnconfigure(0, weight=1)

        header = ttk.Frame(card)
        header.grid(row=0, column=0, sticky="ew", pady=(0, 12))
        ttk.Label(header, text="下载历史", style="Section.TLabel").pack(anchor="w")
        ttk.Label(header, text="搜索已完成的下载，双击可打开文件。",
                  style="Muted.Small.TLabel").pack(anchor="w", pady=(4, 0))

        search_row = ttk.Frame(card)
        search_row.grid(row=1, column=0, sticky="ew", pady=(0, 12))
        ttk.Label(search_row, text="搜索文件名").pack(side="left", padx=(0, 8))
        self.query = tk.StringVar(self)
        self.search_entry = ttk.Entry(search_row, textvariable=self.query)
        self.search_entry.pack(side="left", fill="x", expand=True)

        results = ttk.Frame(card, style="TableInCard.TFrame", padding=scaled(card, 4))
        results.grid(row=2, column=0, sticky="ew")
        results.columnconfigure(0, weight=1)
        results.rowconfigure(0, weight=1)
        columns = ("filename", "folder", "completed")
        self.tree = ttk.Treeview(results, columns=columns, show="headings", selectmode="browse")
        self.tree.heading("filename", text="文件名", anchor="w")
        self.tree.heading("folder", text="保存目录", anchor="w")
        self.tree.heading("completed", text="完成时间", anchor="w")
        self.tree.column("filename", width=310, minwidth=140)
        self.tree.column("folder", width=340, minwidth=140)
        self.tree.column("completed", width=168, minwidth=168, stretch=False)
        scrollbar = Scrollbar(results, orient="vertical", command=self.tree.yview)
        self.tree.grid(row=0, column=0, sticky="nsew")
        scrollbar.grid(row=0, column=1, sticky="ns")
        self.overlay = QueueOverlay(
            self.tree, theme=Theme(app.theme_mode), row_meta=lambda _item: None,
            columns=[("filename", "text", "w"), ("folder", "text", "w"), ("completed", "text", "w")],
            hover=lambda: self._hover_item)
        self.tree.configure(yscrollcommand=self._scrolled(scrollbar))

        footer = ttk.Frame(card)
        footer.grid(row=3, column=0, sticky="ew", pady=(12, 0))
        self.status = tk.StringVar(self)
        ttk.Label(footer, textvariable=self.status, style="Muted.Small.TLabel").pack(
            side="left", padx=(0, 8))
        self.folder_button = ttk.Button(footer, text="定位到保存目录", style="OutlineSm.TButton",
                                        command=self._reveal_folder)
        self.folder_button.pack(side="right")
        self.file_button = ttk.Button(footer, text="打开文件", style="OutlineSm.TButton",
                                      command=self._open_file)
        self.file_button.pack(side="right", padx=(0, 8))
        self.tree.bind("<<TreeviewSelect>>", self._update_actions)
        self.tree.bind("<Return>", self._open_file)
        self.tree.bind("<Double-Button-1>", self._open_clicked_file)
        # QueueOverlay forwards <Double-Button-1> with event_generate, which Tk
        # rejects for the Double modifier, so the canvas handles it directly.
        self.overlay.canvas.unbind("<Double-Button-1>")
        self.overlay.canvas.bind("<Double-Button-1>",
                                 lambda event: self._open_row_at(self.overlay.tree_y(event)))
        self.tree.bind("<Motion>", self._on_motion)
        self.tree.bind("<Leave>", self._on_leave)
        self._query_trace = self.query.trace_add("write", self.refresh)
        self.set_theme(app.theme_mode)
        self.refresh()

    def _scrolled(self, scrollbar):
        def scrolled(*args):
            scrollbar.set(*args)
            self.overlay.redraw()
        return scrolled

    def _on_motion(self, event):
        row = self.tree.identify_row(event.y)
        if row != self._hover_item:
            self._hover_item = row or None
            self.overlay.redraw()

    def _on_leave(self, _event):
        if self._hover_item is not None:
            self._hover_item = None
            self.overlay.redraw()

    def destroy(self):
        self.query.trace_remove("write", self._query_trace)
        super().destroy()

    def set_theme(self, mode):
        t = self._theme = Theme(mode)
        self.configure(bg=t.background)
        style_tree(self.tree, t)
        self.overlay.theme = t
        self.overlay.redraw()
        sync_titlebar(self, mode)

    def refresh(self, *_args):
        selected = self.tree.selection()
        self.tree.delete(*self.tree.get_children())
        self._locations = {}
        query = self.query.get().strip()
        try:
            records = self.app.download_history.search(query)
        except (OSError, sqlite3.Error):
            records = []
            self.status.set("无法读取下载历史，请稍后重试。")
        else:
            empty_message = "没有匹配的文件。" if query else "完成的下载会显示在这里。"
            self.status.set("" if records else empty_message)
        for record_id, name, folder, path, completed_at in records:
            row = str(record_id)
            displayed_time = time.strftime("%Y-%m-%d %H:%M", time.localtime(completed_at))
            self.tree.insert("", "end", iid=row, values=(name, folder, displayed_time))
            self._locations[row] = (path, folder)
        self.tree.configure(height=max(1, min(len(records), 8)))
        if records:
            row = selected[0] if selected and selected[0] in self._locations else str(records[0][0])
            self.tree.selection_set(row)
            self.tree.focus(row)
            self.tree.see(row)
        self._update_actions()

    def _selected_location(self):
        selected = self.tree.selection()
        return self._locations.get(selected[0], (None, None)) if selected else (None, None)

    def _update_actions(self, _event=None):
        path, folder = self._selected_location()
        self.file_button.state(["!disabled"] if path else ["disabled"])
        self.folder_button.state(["!disabled"] if folder else ["disabled"])
        if folder:
            self.status.set("")
        self.overlay.redraw()

    def _open_clicked_file(self, event):
        self._open_row_at(event.y)

    def _open_row_at(self, y):
        row = self.tree.identify_row(y)
        if row:
            self.tree.selection_set(row)
            self._open_file()

    def _open_file(self, _event=None):
        path, _folder = self._selected_location()
        if path:
            if not os.path.isfile(path):
                self.status.set("文件已移动或删除，可尝试打开保存目录。")
            elif not self.app._open_path(path):
                self.status.set("无法打开文件，请检查默认应用。")
            else:
                self.status.set("")

    def _reveal_folder(self):
        path, folder = self._selected_location()
        if folder:
            if not os.path.isdir(folder):
                self.status.set("原保存目录已不存在。")
            elif not self.app._reveal_file_location(path, folder):
                self.status.set("无法打开保存目录。")
            else:
                self.status.set("")
