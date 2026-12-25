"""Themed dialogs and title bar helpers for FetchDock."""
import os
import tkinter as tk
from tkinter import simpledialog, ttk
import tkinter.font as tkfont

from .shapes import wrap_text
from .theme_tokens import FONTS, Theme

class TextPrompt(simpledialog.Dialog):
    """A shadcn dialog: popover surface, bordered input, footer with the actions."""

    def __init__(self, title, prompt, *, parent, initialvalue="", show="", alternate=None):
        self.prompt = prompt
        self.initialvalue = initialvalue
        self.show = show
        self.alternate = alternate
        super().__init__(parent, title)

    def body(self, master):
        t = Theme(self.parent.theme_mode)
        self.configure(background=t.popover)
        master.configure(background=t.popover)
        sync_titlebar(self, self.parent.theme_mode)
        frame = tk.Frame(master, bg=t.popover, highlightthickness=0, bd=0)
        frame.pack(fill="both", expand=True, padx=20, pady=(18, 0))
        font = tkfont.Font(master, font=FONTS["body"])
        ttk.Label(frame, text=wrap_text(self.prompt, 480, font.measure), justify="left",
                  style="Muted.TLabel").pack(anchor="w")
        self.entry = ttk.Entry(frame, width=54, show=self.show)
        self.entry.pack(fill="x", pady=(12, 0))
        self.entry.insert(0, self.initialvalue)
        self.entry.selection_range(0, "end")
        return self.entry

    def buttonbox(self):
        t = Theme(self.parent.theme_mode)
        tk.Frame(self, bg=t.border, height=1, highlightthickness=0, bd=0).pack(fill="x")
        box = tk.Frame(self, bg=t.popover, highlightthickness=0, bd=0)
        box.pack(fill="x")
        inner = tk.Frame(box, bg=t.popover, highlightthickness=0, bd=0)
        inner.pack(fill="x", padx=20, pady=(12, 16))
        ok = ttk.Button(inner, text="确定", style="Primary.TButton", command=self.ok)
        ok.pack(side="right")
        ttk.Button(inner, text="取消", command=self.cancel).pack(side="right", padx=(0, 8))
        if self.alternate:
            label, action = self.alternate

            def choose_alternate():
                self.cancel()
                action()

            ttk.Button(inner, text=label, style="Ghost.TButton", command=choose_alternate).pack(side="left")
        self.bind("<Return>", self.ok)
        self.bind("<Escape>", self.cancel)

    def apply(self):
        self.result = self.entry.get()


class AlertDialog(simpledialog.Dialog):
    """A shadcn alert dialog: title, description, and one or two actions."""

    def __init__(self, title, message, *, parent, ok="确定", cancel="取消", destructive=False):
        self.dialog_title = title
        self.message = message
        self.ok_label = ok
        self.cancel_label = cancel
        self.destructive = destructive
        super().__init__(parent, title)

    def body(self, master):
        t = Theme(self.parent.theme_mode)
        self.configure(background=t.popover)
        master.configure(background=t.popover)
        sync_titlebar(self, self.parent.theme_mode)
        frame = tk.Frame(master, bg=t.popover, highlightthickness=0, bd=0)
        frame.pack(fill="both", expand=True, padx=20, pady=(18, 0))
        ttk.Label(frame, text=self.dialog_title, style="Section.TLabel").pack(anchor="w")
        font = tkfont.Font(master, font=FONTS["body"])
        ttk.Label(frame, text=wrap_text(self.message, 420, font.measure), justify="left",
                  style="Muted.TLabel").pack(anchor="w", pady=(8, 0))
        return None

    def buttonbox(self):
        t = Theme(self.parent.theme_mode)
        tk.Frame(self, bg=t.border, height=1, highlightthickness=0, bd=0).pack(fill="x")
        box = tk.Frame(self, bg=t.popover, highlightthickness=0, bd=0)
        box.pack(fill="x")
        inner = tk.Frame(box, bg=t.popover, highlightthickness=0, bd=0)
        inner.pack(fill="x", padx=20, pady=(12, 16))
        ok = ttk.Button(inner, text=self.ok_label,
                        style="Destructive.TButton" if self.destructive else "Primary.TButton",
                        command=self.ok)
        ok.pack(side="right")
        if self.cancel_label:
            ttk.Button(inner, text=self.cancel_label, command=self.cancel).pack(side="right", padx=(0, 8))
        self.bind("<Return>", self.ok)
        self.bind("<Escape>", self.cancel)

    def apply(self):
        self.result = True


def ask_yes_no(parent, title, message, *, ok="确定", cancel="取消", destructive=False):
    """A modal question. Returns True only when the confirming action is chosen."""
    return bool(AlertDialog(title, message, parent=parent, ok=ok, cancel=cancel,
                            destructive=destructive).result)


def show_message(parent, title, message):
    """A modal notice with a single acknowledging action."""
    AlertDialog(title, message, parent=parent, ok="知道了", cancel=None)


def sync_titlebar(window, mode):
    """Apply the caption attributes now and again once the frame is shown.

    DWM ignores them until the window frame exists, which can be later
    than the first idle callback.
    """
    if os.name != "nt":
        return
    _titlebar(window, mode)
    if not getattr(window, "_titlebar_bound", False):
        window._titlebar_bound = True
        window.bind("<Map>", lambda event: _titlebar(window, mode) if event.widget is window else None, add="+")
        window.after(400, lambda: _titlebar(window, mode))
        window.after(1500, lambda: _titlebar(window, mode))


def _titlebar(root, mode):
    import ctypes

    def colorref(color):
        return int.from_bytes(bytes.fromhex(color[1:]), "little")

    try:
        handle = ctypes.c_void_p(int(root.wm_frame(), 0))
        t = Theme(mode)
        for attribute, value in ((20, t.dark), (34, colorref(t.background)),
                                 (35, colorref(t.background)), (36, colorref(t.foreground))):
            setting = ctypes.c_uint(value)
            ctypes.windll.dwmapi.DwmSetWindowAttribute(
                handle, attribute, ctypes.byref(setting), ctypes.sizeof(setting))
    except (AttributeError, OSError, tk.TclError):
        pass
