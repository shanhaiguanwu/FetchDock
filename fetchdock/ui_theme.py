"""FetchDock's two-color Tk theme. Widget behavior stays in ttk."""

import os
from tkinter import PhotoImage, simpledialog, ttk


PALETTES = {
    "dark": ("#242424", "#FFFFF0"),
    "light": ("#FFFFF0", "#242424"),
}
THEME_LABELS = {"dark": "浅黑", "light": "象牙白"}

FONTS = {
    "body": ("Microsoft YaHei UI", 10),
    "small": ("Microsoft YaHei UI", 9),
    "brand": ("Segoe UI", 22, "bold"),
    "heading": ("Microsoft YaHei UI", 17, "bold"),
    "section": ("Microsoft YaHei UI", 12, "bold"),
    "figure": ("Segoe UI", 28, "bold"),
}


def apply_theme(root, mode):
    background, foreground = PALETTES[mode]
    style = ttk.Style(root)
    name = "fetchdock-" + mode
    if name not in style.theme_names():
        style.theme_create(name, parent="clam")
        style.theme_use(name)
        _configure_theme(style, root, background, foreground)
    else:
        style.theme_use(name)
    root.configure(background=background)
    root.option_add("*selectBackground", foreground)
    root.option_add("*selectForeground", background)
    if os.name == "nt":
        root.after_idle(lambda: _titlebar(root, mode))
    return style


def _blend(foreground, background, amount):
    """Mix two #RRGGBB colors. Used for the 45% ivory dim state on 浅黑."""
    def channel(index):
        return round(int(foreground[index:index + 2], 16) * amount
                     + int(background[index:index + 2], 16) * (1 - amount))
    return "#%02x%02x%02x" % (channel(1), channel(3), channel(5))


def _rounded_image(root, width, height, radius, background, fill, border, stroke=1, dashed=False):
    """Draw a two-color, stretchable shape without antialiasing or image libraries."""
    def inside(x, y, inset):
        if not (inset <= x < width - inset and inset <= y < height - inset):
            return False
        dx = max(radius - x - .5, x + .5 - (width - radius), 0)
        dy = max(radius - y - .5, y + .5 - (height - radius), 0)
        return dx * dx + dy * dy <= (radius - inset) ** 2

    pixels = []
    for y in range(height):
        row = []
        for x in range(width):
            if inside(x, y, stroke):
                row.append(fill)
            elif inside(x, y, 0) and not (dashed and (x + y) % 4 >= 2):
                row.append(border)
            else:
                row.append(background)
        pixels.append(row)
    image = PhotoImage(master=root, width=width, height=height)
    image.put(" ".join("{" + " ".join(row) + "}" for row in pixels))
    return image


def _configure_theme(style, root, bg, fg):
    images = root.__dict__.setdefault("_theme_images", [])
    scale = max(1.0, root.winfo_fpixels("1i") / 96)
    radius = round(9 * scale)

    def shape(radius, fill, border, stroke=1, size=None, dashed=False):
        # Tk tiles the middle of each image. Wider tiles avoid per-pixel redraws.
        width, height = size or (2 * radius + 25, 2 * radius + 25)
        image = _rounded_image(root, width, height, radius, bg, fill, border, stroke, dashed)
        images.append(image)
        return image

    outline = shape(radius, bg, fg)
    focus = shape(radius, bg, fg, 2)
    filled = shape(radius, fg, fg)
    dashed = shape(radius, bg, fg, dashed=True)
    inset = shape(radius, fg, bg, 2)

    def element(name, image, *states, border=radius, padding=2, width=None, height=None):
        style.element_create(name, "image", image, *states, border=border,
                             padding=padding, sticky="nsew",
                             width=2 * border + 1 if width is None else width,
                             height=2 * border + 1 if height is None else height)

    element("Button.border", outline, ("disabled", dashed), ("pressed", filled),
            ("active", filled), ("focus", focus))
    # Primary stays ivory when pressed; the label underline is a second style.
    element("Primary.Button.border", filled, ("disabled", dashed), ("focus", inset))
    element("Dim.Button.border", dashed)
    element("Entry.field", outline, ("focus", focus))
    element("Spinbox.field", outline, ("focus", focus), padding=(2, 2, 5, 2))
    panel_radius = round(14 * scale)
    element("Card.border", shape(panel_radius, bg, fg), border=panel_radius)
    style.layout("Card.TFrame", [("Card.border", {"sticky": "nsew"})])

    for prefix in ("", "Primary."):
        style.layout(prefix + "TButton", [
            (prefix + "Button.border", {"sticky": "nsew", "children": [
                ("Button.padding", {"sticky": "nsew", "children": [
                    ("Button.label", {"sticky": "nsew"})]})]})])

    style.configure(".", font=FONTS["body"], background=bg, foreground=fg,
                    bordercolor=bg, lightcolor=bg, darkcolor=bg, arrowcolor=fg,
                    focuscolor=fg, selectbackground=fg, selectforeground=bg,
                    insertcolor=fg, troughcolor=bg)

    for name, font in (("Brand", "brand"), ("Heading", "heading"),
                       ("Section", "section"), ("Figure", "figure"), ("Small", "small")):
        style.configure(name + ".TLabel", font=FONTS[font])
    style.configure("TSeparator", background=fg)
    style.configure("TButton", padding=(12, 6), anchor="center")
    style.map("TButton", foreground=[("disabled", fg), ("pressed", bg), ("active", bg)])
    style.configure("Primary.TButton", padding=(14, 8), foreground=bg,
                    font=("Microsoft YaHei UI", 10, "bold"))
    style.map("Primary.TButton", foreground=[("disabled", fg), ("!disabled", bg)])
    style.configure("PrimaryPressed.TButton", padding=(14, 8), foreground=bg,
                    font=("Microsoft YaHei UI", 10, "bold underline"))
    style.layout("PrimaryPressed.TButton", [
        ("Primary.Button.border", {"sticky": "nsew", "children": [
            ("Button.padding", {"sticky": "nsew", "children": [
                ("Button.label", {"sticky": "nsew"})]})]})])
    style.map("PrimaryPressed.TButton", foreground=[("!disabled", bg)])
    style.configure("Quiet.TButton", padding=(10, 5))
    dim = _blend(fg, bg, 0.45)
    style.configure("Dim.TButton", padding=(10, 5), foreground=dim)
    style.map("Dim.TButton", foreground=[("disabled", dim)])
    style.layout("Dim.TButton", [
        ("Dim.Button.border", {"sticky": "nsew", "children": [
            ("Button.padding", {"sticky": "nsew", "children": [
                ("Button.label", {"sticky": "nsew"})]})]})])
    style.layout("Icon.TButton", [
        ("Button.padding", {"sticky": "nsew", "children": [
            ("Button.label", {"sticky": "nsew"})]})])
    style.configure("Icon.TButton", padding=(5, 4), borderwidth=0)
    style.map("Icon.TButton", background=[("active", bg), ("pressed", bg)])

    browse_hover = shape(4, fg, fg)
    element("Browse.Button.border", shape(4, bg, bg), ("pressed", browse_hover),
            ("active", browse_hover), ("focus", shape(4, bg, fg)), border=4, padding=0)
    style.layout("Browse.TButton", [
        ("Browse.Button.border", {"sticky": "nsew", "children": [
            ("Button.padding", {"sticky": "nsew", "children": [
                ("Button.label", {"sticky": "nsew"})]})]})])
    style.configure("Browse.TButton", padding=(5, 0))

    for name in ("TEntry", "TSpinbox"):
        style.configure(name, padding=(8, 6), fieldbackground=bg, arrowsize=13,
                        insertcolor=fg, selectbackground=fg, selectforeground=bg)
        style.map(name, fieldbackground=[("readonly", bg), ("disabled", bg)],
                  foreground=[("disabled", fg)], background=[("active", bg), ("pressed", bg)],
                  arrowcolor=[("active", fg), ("pressed", fg)])
    style.configure("Path.TEntry", padding=(8, 6, 38, 6))

    check_size = round(15 * scale)
    unchecked = shape(4, bg, fg, size=(check_size, check_size))
    checked = shape(4, fg, fg, size=(check_size, check_size))
    start, bend, end = round(check_size * .22), round(check_size * .43), round(check_size * .77)
    for x in range(start, end + 1):
        y = round(check_size * .63) - abs(x - bend)
        checked.put(bg, to=(x, y, x + 1, y + 2))
    style.element_create("Checkbutton.indicator", "image", unchecked, ("selected", checked),
                         padding=(0, 0, 7, 0))
    style.configure("TCheckbutton", padding=(0, 5), focusthickness=1)
    style.map("TCheckbutton", background=[("active", bg)])

    style.configure("Treeview", fieldbackground=bg, rowheight=round(40 * scale),
                    borderwidth=0, relief="flat")
    # Selected row keeps the surface color. The filename weight and the rule are drawn by the app.
    style.map("Treeview", background=[("selected", bg)], foreground=[("selected", fg)])
    style.map("History.Treeview", background=[("selected", fg)], foreground=[("selected", bg)])
    style.configure("Treeview.Heading", background=bg, foreground=fg,
                    font=("Microsoft YaHei UI", 9, "bold"),
                    padding=(8, 6), relief="flat", borderwidth=0)
    style.map("Treeview.Heading", background=[("active", bg), ("pressed", bg)],
              foreground=[("active", fg), ("pressed", fg)])

    track = shape(4, bg, fg)
    fill = shape(3, fg, fg)
    element("Horizontal.Progressbar.trough", track, border=4, padding=2)
    element("Horizontal.Progressbar.pbar", fill, border=3, padding=0, width=0, height=5)
    for orient in ("Vertical", "Horizontal"):
        prefix = orient + ".Scrollbar."
        vertical = orient == "Vertical"
        size = (9, 41) if vertical else (41, 9)
        element(prefix + "thumb", shape(4, fg, fg, size=size),
                ("disabled", shape(4, bg, bg, size=size)),
                ("active", shape(4, bg, fg, size=size)), border=4, padding=0,
                width=9 if vertical else 17, height=17 if vertical else 9)
        style.layout(orient + ".TScrollbar", [
            (prefix + "trough", {"sticky": "nsew", "children": [
                (prefix + "thumb", {"expand": 1, "sticky": "nsew"})]})])


class Scrollbar(ttk.Scrollbar):
    def set(self, first, last):
        scrollable = float(first) > 0 or float(last) < 1
        if scrollable == self.instate(["disabled"]):
            self.state(["!disabled" if scrollable else "disabled"])
        super().set(first, last)


class TextPrompt(simpledialog.Dialog):
    def __init__(self, title, prompt, *, parent, initialvalue="", show="", alternate=None):
        self.prompt = prompt
        self.initialvalue = initialvalue
        self.show = show
        self.alternate = alternate
        super().__init__(parent, title)

    def body(self, master):
        bg, _ = PALETTES[self.parent.theme_mode]
        self.configure(background=bg)
        master.configure(background=bg)
        if os.name == "nt":
            self.after_idle(lambda: _titlebar(self, self.parent.theme_mode))
        frame = ttk.Frame(master, padding=(15, 12, 15, 0))
        frame.pack(fill="both", expand=True)
        ttk.Label(frame, text=self.prompt, wraplength=480, justify="left").pack(anchor="w")
        self.entry = ttk.Entry(frame, width=54, show=self.show)
        self.entry.pack(fill="x", pady=(10, 0))
        self.entry.insert(0, self.initialvalue)
        self.entry.selection_range(0, "end")
        return self.entry

    def buttonbox(self):
        box = ttk.Frame(self, padding=(20, 6, 20, 16))
        box.pack(fill="x")
        ok = ttk.Button(box, text="确定", style="Primary.TButton", command=self.ok)
        ok.pack(side="right")
        ok.bind("<ButtonPress-1>", lambda e: ok.configure(style="PrimaryPressed.TButton"))
        ok.bind("<ButtonRelease-1>", lambda e: ok.configure(style="Primary.TButton"))
        ttk.Button(box, text="取消", command=self.cancel).pack(side="right", padx=(0, 8))
        if self.alternate:
            label, action = self.alternate

            def choose_alternate():
                self.cancel()
                action()

            ttk.Button(box, text=label, command=choose_alternate).pack(side="left", padx=(0, 8))
        self.bind("<Return>", self.ok)
        self.bind("<Escape>", self.cancel)

    def apply(self):
        self.result = self.entry.get()


def _titlebar(root, mode):
    import ctypes

    def colorref(color):
        return int.from_bytes(bytes.fromhex(color[1:]), "little")

    try:
        handle = ctypes.c_void_p(int(root.wm_frame(), 0))
        background, foreground = PALETTES[mode]
        for attribute, value in ((20, mode == "dark"), (34, colorref(background)),
                                 (35, colorref(background)), (36, colorref(foreground))):
            setting = ctypes.c_uint(value)
            ctypes.windll.dwmapi.DwmSetWindowAttribute(
                handle, attribute, ctypes.byref(setting), ctypes.sizeof(setting))
    except (AttributeError, OSError):
        pass
