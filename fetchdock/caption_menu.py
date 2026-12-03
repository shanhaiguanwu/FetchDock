"""Rounded caption menus in the window's two colors.

Windows draws tk.Menu as a square system menu, and attaching one with
``configure(menu=)`` adds a second white bar under the caption. These popups
stay on the caption row and use the same 浅黑 / 象牙白 pair as the window.
"""

import os
import tkinter as tk
import tkinter.font as tkfont

from .native_chrome import monitor_work_area
from .ui_theme import FONTS, PALETTES

# Keyed out on Windows so the rectangular popup reads as a rounded plate.
MENU_CHROMA = "#010101"


def menu_plate_rows(width, height, radius, fill, border, outside, stroke=1):
    """Rounded plate. Pixels outside the curve are ``outside``."""
    width = max(int(width), 1)
    height = max(int(height), 1)
    radius = max(0, min(int(round(radius)), width // 2, height // 2))
    stroke = max(1, int(stroke))

    def inside(x, y, inset):
        if not (inset <= x < width - inset and inset <= y < height - inset):
            return False
        dx = max(radius - x - .5, x + .5 - (width - radius), 0)
        dy = max(radius - y - .5, y + .5 - (height - radius), 0)
        limit = radius - inset
        return dx * dx + dy * dy <= limit * limit

    rows = []
    for y in range(height):
        row = []
        for x in range(width):
            if inside(x, y, stroke):
                row.append(fill)
            elif inside(x, y, 0):
                row.append(border)
            else:
                row.append(outside)
        rows.append(row)
    return rows


def _stamp_check(image, size, color):
    """Ivory check on the 浅黑 box. A dark tick disappears into the menu."""
    start = round(size * .20)
    bend = round(size * .42)
    end = round(size * .78)
    for x in range(start, end + 1):
        y = round(size * .62) - abs(x - bend)
        image.put(color, to=(x, max(0, y - 1), min(size, x + 2), min(size, y + 3)))


class CaptionMenu:
    """Drop-in for the caption popups. Speaks the Menu calls the app already uses."""

    def __init__(self, master, **options):
        background, foreground = PALETTES["dark"]
        self.master = master
        self.entries = []
        self.posted = False
        self._anchor = None
        self._position = (0, 0)
        self._previous_focus = None
        self._win = None
        self._canvas = None
        self._plate = None
        self._images = []
        self._checks = {}
        self._rows = []
        self._row_widgets = []
        self._breaks = set()
        self._hover = None
        self._press_index = None
        self._font = None
        self._pad = 8
        self._box = 0
        self._gap = 0
        self._width = 1
        self._height = 1
        self._radius = 8
        self._options = {
            "background": background,
            "foreground": foreground,
            "activebackground": foreground,
            "activeforeground": background,
            "disabledforeground": foreground,
            "font": FONTS["body"],
        }
        self.configure(**options)

    def cget(self, key):
        if key not in self._options:
            raise tk.TclError("unknown option %r" % (key,))
        return self._options[key]

    def configure(self, cnf=None, **kwargs):
        if isinstance(cnf, dict):
            kwargs = {**cnf, **kwargs}
        self._options.update(kwargs)
        if self.posted:
            self._render()
            self._fit_posted()

    config = configure

    def add_command(self, label="", command=None, state="normal", **kwargs):
        entry = {"type": "command", "label": label, "command": command, "state": state}
        entry.update(kwargs)
        self.entries.append(entry)

    def add_checkbutton(self, label="", variable=None, command=None, state="normal", **kwargs):
        entry = {"type": "checkbutton", "label": label, "variable": variable,
                 "command": command, "state": state}
        entry.update(kwargs)
        self.entries.append(entry)

    def add_separator(self, **kwargs):
        """A thin rule before the next item. Not a command, so entry indexes stay put."""
        if self.entries:
            self._breaks.add(len(self.entries))

    def entrycget(self, index, option):
        try:
            return self.entries[index][option]
        except (IndexError, KeyError) as error:
            raise tk.TclError("bad menu entry") from error

    def entryconfigure(self, index, cnf=None, **kwargs):
        if isinstance(cnf, dict):
            kwargs = {**cnf, **kwargs}
        try:
            entry = self.entries[index]
        except IndexError as error:
            raise tk.TclError("bad menu entry index") from error
        if not kwargs:
            return dict(entry)
        entry.update(kwargs)
        if self.posted:
            self._render()
            self._fit_posted()

    def tk_popup(self, x, y, entry=""):
        previous = getattr(self.master, "_posted_caption_menu", None)
        if previous is not None and previous is not self:
            previous.unpost()
        self._ensure()
        if not self.posted:
            self._previous_focus = self.master.focus_get()
        self.posted = True
        self._position = (int(x), int(y))
        self._hover = None
        self._press_index = None
        self.master._posted_caption_menu = self
        width, height = self._render()
        self._place()
        self._key_corners()
        self._win.deiconify()
        self._win.lift()
        try:
            self._win.attributes("-topmost", True)
        except tk.TclError:
            pass
        self._win.update_idletasks()
        self._clip_round(width, height, self._radius)
        self._grab()
        self._win.focus_set()
        self._paint_anchor(True)

    def unpost(self):
        self.posted = False
        self._hover = None
        self._press_index = None
        if getattr(self.master, "_posted_caption_menu", None) is self:
            self.master._posted_caption_menu = None
        self._paint_anchor(False)
        previous_focus = self._previous_focus
        self._previous_focus = None
        if self._win is None:
            return
        focus = self.master.focus_get()
        restore_focus = (previous_focus is not None and focus is not None and
                         focus.winfo_toplevel() is self._win)
        try:
            self._win.grab_release()
        except tk.TclError:
            pass
        try:
            self._win.attributes("-topmost", False)
        except tk.TclError:
            pass
        try:
            self._win.withdraw()
            if restore_focus and previous_focus.winfo_exists():
                previous_focus.focus_set()
        except tk.TclError:
            pass

    def _ensure(self):
        if self._win is not None and self._win.winfo_exists():
            return
        win = tk.Toplevel(self.master)
        win.withdraw()
        win.overrideredirect(True)
        win.configure(bg=MENU_CHROMA, takefocus=0)
        try:
            win.transient(self.master)
        except tk.TclError:
            pass
        canvas = tk.Canvas(win, highlightthickness=0, bd=0, bg=MENU_CHROMA, takefocus=0)
        canvas.place(x=0, y=0)
        self._win = win
        self._canvas = canvas
        for widget in (win, canvas):
            widget.bind("<Button-1>", self._press)
            widget.bind("<ButtonRelease-1>", self._release)
            widget.bind("<Motion>", self._motion)
            widget.bind("<Escape>", self._escape)
            widget.bind("<Up>", self._up)
            widget.bind("<Down>", self._down)
            widget.bind("<Return>", self._return)
            widget.bind("<KP_Enter>", self._return)
            widget.bind("<space>", self._return)

    def _render(self):
        self._ensure()
        scale = max(1.0, float(self.master.winfo_fpixels("1i")) / 96.0)
        radius = max(12, round(12 * scale))
        pad = radius
        stroke = 1
        self._font = tkfont.Font(master=self.master, font=self._options.get("font") or FONTS["body"])
        row_h = max(self._font.metrics("linespace") + round(12 * scale), round(34 * scale))
        # The reference leaves about half a row of air around each group rule.
        sep_h = max(round(16 * scale), 14)
        visible = []
        for index, entry in enumerate(self.entries):
            label = str(entry.get("label") or "")
            if not label.strip() and entry.get("type") != "checkbutton":
                continue
            visible.append((index, entry))
        has_checks = any(entry.get("type") == "checkbutton" for _, entry in visible)
        box = round(15 * scale) if has_checks else 0
        gap = round(8 * scale) if has_checks else 0
        text_w = 1
        for _, entry in visible:
            text_w = max(text_w, self._font.measure(str(entry.get("label") or "")))
        inner = text_w + (box + gap if has_checks else 0)
        width = max(inner, round(128 * scale)) + pad * 2 + stroke * 2
        breaks = sum(1 for index, _entry in visible if index in self._breaks)
        height = pad * 2 + stroke * 2 + row_h * max(1, len(visible)) + sep_h * breaks
        fill = self._options.get("background", PALETTES["dark"][0])
        border = self._options.get("foreground", PALETTES["dark"][1])
        # Corners stay the key color so the HWND can drop them. The ivory stroke
        # is what reads as the rounded edge against the same-colored window.
        outside = MENU_CHROMA if os.name == "nt" else fill
        plate = tk.PhotoImage(master=self._win, width=width, height=height)
        plate.put(" ".join("{" + " ".join(row) + "}" for row in
                           menu_plate_rows(width, height, radius, fill, border, outside, stroke)))
        self._discard_row_widgets()
        self._canvas.delete("all")
        self._plate = plate
        self._images = [plate]
        self._checks = {}
        self._pad = pad
        self._box = box
        self._gap = gap
        self._width = width
        self._height = height
        self._radius = radius
        self._canvas.configure(width=width, height=height, bg=outside, highlightthickness=0, bd=0)
        self._canvas.place(x=0, y=0, width=width, height=height)
        self._win.configure(bg=outside)
        self._canvas.create_image(0, 0, image=plate, anchor="nw", tags="plate")
        self._rows = []
        self._rule_ys = []
        y = stroke + pad
        for index, entry in visible:
            if index in self._breaks:
                self._rule_ys.append(y + sep_h // 2)
                y += sep_h
            self._rows.append({"index": index, "y0": y, "y1": y + row_h, "entry": entry})
            y += row_h
        for row in self._rows:
            self._draw_row(row["index"])
        rule = self._options.get("foreground", PALETTES["dark"][1])
        inset = max(pad, round(12 * scale))
        for rule_y in self._rule_ys:
            self._canvas.create_rectangle(
                inset, rule_y, width - inset, rule_y + 1,
                outline="", fill=rule, tags="rule")
        return width, height

    def _fit_posted(self):
        if self._win is None or not self.posted:
            return
        self._place()
        self._clip_round(self._width, self._height, self._radius)

    def _place(self):
        x, y = self._clamp(*self._position, self._width, self._height)
        # The leading plus signs keep negative values absolute in Tk geometry.
        self._win.geometry("%dx%d+%d+%d" % (self._width, self._height, x, y))

    def _discard_row_widgets(self, index=None):
        kept = []
        for widget, owner in self._row_widgets:
            if index is None or owner == index:
                try:
                    widget.destroy()
                except tk.TclError:
                    pass
            else:
                kept.append((widget, owner))
        self._row_widgets = kept

    def _draw_row(self, index):
        row = next(item for item in self._rows if item["index"] == index)
        tag = "row-%s" % index
        self._canvas.delete(tag)
        self._discard_row_widgets(index)
        entry = row["entry"]
        enabled = entry.get("state", "normal") != "disabled"
        hot = self._hover == index and enabled
        paper = self._options.get("background", PALETTES["dark"][0])
        ink = self._options.get("foreground", PALETTES["dark"][1])
        if hot:
            paper = self._options.get("activebackground", ink)
            ink = self._options.get("activeforeground", paper)
            self._canvas.create_rectangle(
                1, row["y0"], self._width - 2, row["y1"],
                fill=paper, outline="", tags=tag)
        elif not enabled:
            ink = self._options.get("disabledforeground", ink)
        x = 1 + self._pad
        cy = (row["y0"] + row["y1"]) // 2
        if self._box and entry.get("type") == "checkbutton":
            selected = False
            variable = entry.get("variable")
            if variable is not None:
                try:
                    selected = bool(variable.get())
                except tk.TclError:
                    selected = False
            image = self._check_image(selected, paper)
            self._canvas.create_image(x, cy, image=image, anchor="w", tags=tag)
        text_x = x + (self._box + self._gap if self._box else 0)
        # A real label keeps the words above the hover fill. Canvas text was
        # getting painted over by that bar.
        label = tk.Label(self._canvas, text=str(entry.get("label") or ""),
                         bg=paper, fg=ink, font=self._font, bd=0, padx=0, pady=0,
                         highlightthickness=0, anchor="w")
        self._row_widgets.append((label, index))
        self._canvas.create_window(text_x, cy, window=label, anchor="w", tags=tag)

    def _check_image(self, selected, row_bg):
        """Box stays 浅黑. The tick is always the window's foreground, 象牙白 in the dark theme."""
        background = self._options.get("background", PALETTES["dark"][0])
        foreground = self._options.get("foreground", PALETTES["dark"][1])
        key = (selected, row_bg, background, foreground, self._box)
        cached = self._checks.get(key)
        if cached is not None:
            return cached
        size = max(12, self._box)
        rows = menu_plate_rows(size, size, 3, background, foreground, row_bg, 1)
        image = tk.PhotoImage(master=self._win, width=size, height=size)
        image.put(" ".join("{" + " ".join(row) + "}" for row in rows))
        if selected:
            _stamp_check(image, size, foreground)
        self._checks[key] = image
        self._images.append(image)
        return image

    def _clamp(self, x, y, width, height):
        try:
            anchor = self._anchor
            if anchor is None:
                anchor_top = y
                area = monitor_work_area(x, y)
            else:
                anchor_top = anchor.winfo_rooty()
                area = monitor_work_area(anchor.winfo_rootx() + anchor.winfo_width() // 2,
                                         anchor_top + anchor.winfo_height() // 2)
            if area is None:
                left, top = self.master.winfo_vrootx(), self.master.winfo_vrooty()
                area = (left, top, left + self.master.winfo_vrootwidth(), top + self.master.winfo_vrootheight())
        except tk.TclError:
            return x, y
        left, top, right, bottom = area
        if y + height > bottom and anchor_top - height >= top:
            y = anchor_top - height
        return max(left, min(x, right - width)), max(top, min(y, bottom - height))

    def _key_corners(self):
        if os.name != "nt" or self._win is None:
            return
        try:
            self._win.attributes("-transparentcolor", MENU_CHROMA)
        except tk.TclError:
            pass

    def _clip_round(self, width, height, radius):
        """Clip the popup HWND so the corners are round even before color-keying."""
        if os.name != "nt" or self._win is None:
            return
        try:
            import ctypes
            hwnd = ctypes.c_void_p(int(self._win.winfo_id()))
            gdi32 = ctypes.windll.gdi32
            user32 = ctypes.windll.user32
            gdi32.CreateRoundRectRgn.restype = ctypes.c_void_p
            gdi32.CreateRoundRectRgn.argtypes = [ctypes.c_int] * 6
            user32.SetWindowRgn.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_int]
            user32.SetWindowRgn.restype = ctypes.c_int
            gdi32.DeleteObject.argtypes = [ctypes.c_void_p]
            diameter = max(2, int(radius) * 2)
            region = gdi32.CreateRoundRectRgn(0, 0, int(width), int(height),
                                               diameter, diameter)
            if not region:
                return
            if not user32.SetWindowRgn(hwnd, ctypes.c_void_p(region), True):
                gdi32.DeleteObject(ctypes.c_void_p(region))
        except (OSError, tk.TclError, ValueError, AttributeError):
            return

    def _grab(self):
        try:
            self._win.grab_set_global()
        except tk.TclError:
            try:
                self._win.grab_set()
            except tk.TclError:
                pass

    def _paint_anchor(self, opened):
        widget = self._anchor
        if widget is None:
            return
        try:
            if not int(widget.winfo_exists()):
                return
            if not opened:
                px, py = widget.winfo_pointerxy()
                opened = (widget.winfo_rootx() <= px < widget.winfo_rootx() + widget.winfo_width()
                          and widget.winfo_rooty() <= py < widget.winfo_rooty() + widget.winfo_height())
            if opened:
                widget.configure(bg=self._options.get("activebackground"),
                                 fg=self._options.get("activeforeground"))
            else:
                widget.configure(bg=self._options.get("background"),
                                 fg=self._options.get("foreground"))
        except tk.TclError:
            pass

    def _row_at(self, event):
        if self._win is None:
            return None
        x = event.x_root - self._win.winfo_rootx()
        y = event.y_root - self._win.winfo_rooty()
        if not (0 <= x < self._width and 0 <= y < self._height):
            return None
        for row in self._rows:
            if row["y0"] <= y < row["y1"]:
                return row
        return None

    def _set_hover(self, index):
        if index == self._hover:
            return
        previous = self._hover
        self._hover = index
        if previous is not None:
            self._draw_row(previous)
        if index is not None:
            self._draw_row(index)

    def _motion(self, event):
        if not self.posted:
            return
        row = self._row_at(event)
        if row is not None and row["entry"].get("state", "normal") != "disabled":
            self._set_hover(row["index"])
            self._canvas.configure(cursor="hand2")
        else:
            self._set_hover(None)
            self._canvas.configure(cursor="")

    def _press(self, event):
        if not self.posted:
            return "break"
        row = self._row_at(event)
        if row is None:
            self._press_index = None
            self._close_and_forward(event)
            return "break"
        if row["entry"].get("state", "normal") == "disabled":
            self._press_index = None
            return "break"
        self._press_index = row["index"]
        return "break"

    def _release(self, event):
        if not self.posted:
            return "break"
        row = self._row_at(event)
        index = self._press_index
        self._press_index = None
        if row is not None and row["index"] == index:
            self._activate(row["entry"])
        return "break"

    def _close_and_forward(self, event):
        widget = None
        try:
            widget = self.master.winfo_containing(event.x_root, event.y_root)
        except tk.TclError:
            widget = None
        other = getattr(widget, "_caption_menu", None) if widget is not None else None
        anchor = widget
        self.unpost()
        if other is not None and other is not self and anchor is not None:
            try:
                other._anchor = anchor
                other.tk_popup(anchor.winfo_rootx(), anchor.winfo_rooty() + anchor.winfo_height())
            except tk.TclError:
                pass

    def _activate(self, entry):
        if entry.get("state", "normal") == "disabled":
            return
        variable = entry.get("variable")
        if entry.get("type") == "checkbutton" and variable is not None:
            try:
                variable.set(not bool(variable.get()))
            except tk.TclError:
                pass
        command = entry.get("command")
        self.unpost()
        if command is not None:
            command()

    def _escape(self, _event):
        self.unpost()
        return "break"

    def _move(self, step):
        enabled = [row["index"] for row in self._rows
                   if row["entry"].get("state", "normal") != "disabled"]
        if not enabled:
            return "break"
        if self._hover not in enabled:
            self._set_hover(enabled[0] if step > 0 else enabled[-1])
            return "break"
        position = enabled.index(self._hover)
        self._set_hover(enabled[(position + step) % len(enabled)])
        return "break"

    def _up(self, _event):
        return self._move(-1)

    def _down(self, _event):
        return self._move(1)

    def _return(self, _event):
        for row in self._rows:
            if row["index"] == self._hover:
                self._activate(row["entry"])
                break
        return "break"
