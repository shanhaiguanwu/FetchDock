"""Hallmark · v2.0.0 · theme: pure black by request · scope: app
Pre-emit critique: P4 H5 E4 S4 R5 V4; task controls belong beside the progress.
Native Tk theme: role tokens replace CSS variables; no web fonts or animation.
"""

import os
from tkinter import ttk


COLORS = {
    "paper": "#000000",
    "surface": "#000000",
    "panel": "#000000",
    "ink": "#FFFFFF",
    "secondary": "#BDBDBD",
    "muted": "#A0A0A0",
    "rule": "#303030",
    "input_rule": "#808080",
    "hover": "#181818",
    "selected": "#282828",
    "dark": "#000000",
    "dark_hover": "#181818",
    "dark_rule": "#404040",
    "inverse": "#FFFFFF",
    "inverse_muted": "#BDBDBD",
    "disabled": "#777777",
}

FONTS = {
    "body": ("Microsoft YaHei UI", 10),
    "small": ("Microsoft YaHei UI", 9),
    "heading": ("Microsoft YaHei UI", 18, "bold"),
    "section": ("Microsoft YaHei UI", 12, "bold"),
    "title": ("Microsoft YaHei UI", 15, "bold"),
    "figure": ("Microsoft YaHei UI", 30),
}


def apply_theme(root):
    """Use clam so Windows does not replace our controls with system colours."""
    c = COLORS
    root.configure(background=c["paper"])
    if os.name == "nt":
        root.after_idle(lambda: _dark_titlebar(root))
    root.option_add("*selectBackground", c["ink"])
    root.option_add("*selectForeground", c["paper"])
    style = ttk.Style(root)
    style.theme_use("clam")
    style.configure(".", font=FONTS["body"], background=c["paper"],
                    foreground=c["ink"], bordercolor=c["rule"],
                    lightcolor=c["paper"], darkcolor=c["paper"], arrowcolor=c["ink"])
    for name, bg in (("TFrame", "paper"), ("Surface.TFrame", "surface"),
                     ("Panel.TFrame", "panel"), ("Dark.TFrame", "dark")):
        style.configure(name, background=c[bg])
    style.configure("TLabel", background=c["paper"], foreground=c["ink"])
    for prefix, bg, fg in (("Muted", "paper", "muted"),
                           ("Panel", "panel", "ink"),
                           ("PanelMuted", "panel", "muted"),
                           ("Dark", "dark", "inverse"),
                           ("DarkMuted", "dark", "inverse_muted")):
        style.configure(prefix + ".TLabel", background=c[bg], foreground=c[fg])
    for name, font, bg, fg in (
        ("Heading", "heading", "paper", "ink"),
        ("Section", "section", "paper", "ink"),
        ("PanelTitle", "title", "panel", "ink"),
        ("DetailTitle", "section", "dark", "inverse"),
        ("Figure", "figure", "dark", "inverse"),
    ):
        style.configure(name + ".TLabel", font=FONTS[font],
                        background=c[bg], foreground=c[fg])
    style.configure("TSeparator", background=c["rule"])
    style.configure("TButton", padding=(12, 8), background=c["surface"],
                    foreground=c["ink"], borderwidth=1, relief="flat",
                    focusthickness=2, focuscolor=c["ink"], anchor="center")
    style.map("TButton", background=[("disabled", c["panel"]),
                                    ("pressed", c["selected"]),
                                    ("active", c["hover"])],
              foreground=[("disabled", c["muted"])],
              bordercolor=[("focus", c["ink"])])
    style.configure("Primary.TButton", background=c["paper"],
                    foreground=c["ink"], bordercolor=c["ink"],
                    lightcolor=c["ink"], darkcolor=c["ink"],
                    focuscolor=c["ink"], padding=(16, 10))
    style.map("Primary.TButton", background=[("disabled", c["paper"]),
                                            ("pressed", c["selected"]),
                                            ("active", c["hover"])],
              foreground=[("disabled", c["disabled"])])
    style.configure("Quiet.TButton", background=c["paper"], borderwidth=0)
    style.configure("Panel.TButton", background=c["panel"], borderwidth=0)
    style.configure("Dark.TButton", background=c["dark"],
                    foreground=c["inverse"], bordercolor=c["dark_rule"],
                    lightcolor=c["dark"], darkcolor=c["dark"],
                    focuscolor=c["inverse"])
    style.map("Dark.TButton", background=[("disabled", c["dark"]),
                                         ("pressed", c["selected"]),
                                         ("active", c["dark_hover"])],
              foreground=[("disabled", c["disabled"])],
              bordercolor=[("focus", c["inverse"]),
                           ("disabled", c["dark_hover"])])
    for name in ("TEntry", "TSpinbox"):
        style.configure(name, padding=(9, 8), fieldbackground=c["surface"],
                        foreground=c["ink"], insertcolor=c["ink"],
                        bordercolor=c["input_rule"], lightcolor=c["surface"],
                        darkcolor=c["surface"], arrowsize=14)
        style.map(name, bordercolor=[("focus", c["ink"])],
                  lightcolor=[("focus", c["ink"])],
                  darkcolor=[("focus", c["ink"])])
    style.configure("TCheckbutton", background=c["panel"],
                    indicatorbackground=c["paper"], indicatorforeground=c["ink"],
                    focuscolor=c["ink"], padding=(0, 6))
    style.map("TCheckbutton", background=[("active", c["panel"])],
              indicatorbackground=[("selected", c["ink"])],
              indicatorforeground=[("selected", c["paper"])])
    style.configure("Treeview", background=c["surface"],
                    fieldbackground=c["surface"], foreground=c["ink"],
                    rowheight=48, borderwidth=1, relief="flat")
    style.map("Treeview", background=[("selected", c["selected"])],
              foreground=[("selected", c["ink"])],
              bordercolor=[("focus", c["ink"])])
    style.configure("Treeview.Heading", background=c["panel"],
                    foreground=c["muted"], font=FONTS["small"],
                    padding=(12, 12), relief="flat", borderwidth=0)
    style.map("Treeview.Heading", background=[("active", c["panel"])])
    style.configure("Horizontal.TProgressbar", background=c["inverse"],
                    troughcolor=c["dark_rule"], borderwidth=0,
                    lightcolor=c["inverse"], darkcolor=c["inverse"],
                    bordercolor=c["dark_rule"], arrowsize=4, thickness=4)
    style.configure("TScrollbar", background=c["input_rule"],
                    troughcolor=c["paper"], borderwidth=0, arrowsize=8,
                    lightcolor=c["input_rule"], darkcolor=c["input_rule"])
    style.map("TScrollbar", background=[("pressed", c["ink"]),
                                        ("focus", c["ink"]),
                                        ("active", c["muted"])])
    for orient in ("Vertical", "Horizontal"):
        style.layout(orient + ".TScrollbar", [
            (orient + ".Scrollbar.trough", {"sticky": "nswe", "children": [
                (orient + ".Scrollbar.thumb", {"expand": "1", "sticky": "nswe"})]})])
    return style


def _dark_titlebar(root):
    """Let supported Windows versions draw the native title bar in dark mode."""
    import ctypes
    try:
        handle = ctypes.c_void_p(int(root.wm_frame(), 0))
        enabled = ctypes.c_int(1)
        ctypes.windll.dwmapi.DwmSetWindowAttribute(
            handle, 20, ctypes.byref(enabled), ctypes.sizeof(enabled))
    except (AttributeError, OSError):
        pass
