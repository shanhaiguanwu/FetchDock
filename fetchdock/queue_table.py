"""A shadcn table drawn over a ttk.Treeview.

The Treeview keeps the model, selection, scrolling and keyboard handling. A
canvas over its rows paints what ttk cannot draw: row separators, status badges
and inline progress bars. Mouse events on the canvas are forwarded to the tree,
so selection, drag reorder and hover keep working unchanged.
"""

import tkinter as tk
import tkinter.font as tkfont

from .icons import icon_image
from .raster import clear_shapes, place_shape, scaled
from .ui_theme import FONTS, HEADING_HEIGHT, draw_pill, draw_progress

TONES = {
    "probing": "primary", "running": "primary", "merging": "primary",
    "done": "success", "expired": "destructive", "error": "destructive",
    "queued": "outline",
}
BADGE_HEIGHT = 20
FORWARDED = ("<ButtonPress-1>", "<B1-Motion>", "<ButtonRelease-1>", "<Motion>", "<Leave>",
             "<MouseWheel>", "<Button-3>")


class QueueOverlay:
    """Paints the rows. ``row_meta(iid)`` returns ``(state, fraction)`` and
    ``checked(iid)`` returns ``True``, ``False`` or ``None`` for a row that
    cannot be checked."""

    def __init__(self, tree, *, theme, columns, row_meta, hover=None, checked=None):
        self.tree = tree
        self.theme = theme
        self.columns = columns
        self.row_meta = row_meta
        self.hover = hover or (lambda: None)
        self.checked = checked or (lambda _iid: None)
        self._heading = 0
        self._fonts = {name: tkfont.Font(tree, font=FONTS[name]) for name in ("body", "small")}
        self.canvas = tk.Canvas(tree, highlightthickness=0, bd=0, takefocus=0, bg=theme.card)
        for sequence in FORWARDED:
            self.canvas.bind(sequence, lambda event, s=sequence: self._forward(s, event))
        tree.bind("<Configure>", lambda _event: self.redraw(), add="+")

    # ------------------------------------------------------------- painting
    def redraw(self):
        tree, t = self.tree, self.theme
        width, height = tree.winfo_width(), tree.winfo_height()
        if width <= 1 or height <= 1:
            return
        heading = self._heading_height()
        self._heading = heading
        self.canvas.place(x=0, y=heading, relwidth=1, relheight=1, height=-heading)
        self.canvas.configure(bg=t.card)
        canvas = self.canvas
        clear_shapes(canvas)
        canvas.create_rectangle(0, 0, width, 1, fill=t.border, outline="")
        selected = set(tree.selection())
        hover = self.hover()
        for iid in tree.get_children():
            box = tree.bbox(iid)
            if not box:
                continue
            x, y, row_width, row_height = box
            top = y - heading
            if top + row_height <= 0 or top >= height - heading:
                continue
            if iid in selected:
                background = t.muted
            elif iid == hover:
                background = t.row_hover
            else:
                background = t.card
            canvas.create_rectangle(x, top, x + row_width, top + row_height, fill=background, outline="")
            canvas.create_rectangle(x, top + row_height - 1, x + row_width, top + row_height,
                                    fill=t.border, outline="")
            self._paint_row(iid, top, row_height, background)

    def _paint_row(self, iid, top, height, background):
        tree, t, canvas = self.tree, self.theme, self.canvas
        values = tree.item(iid, "values")
        meta = self.row_meta(iid) or ("", 0.0)
        state, fraction = meta
        tone = TONES.get(state, "muted")
        middle = top + height / 2
        for index, (column, kind, anchor) in enumerate(self.columns):
            cell = tree.bbox(iid, column)
            if not cell or kind == "none" or index >= len(values):
                continue
            x, _y, width, _h = cell
            text = str(values[index])
            if kind == "check":
                self._paint_check(x + 8, middle, self.checked(iid), background)
            elif kind == "notice":
                canvas.create_text(x + 8, middle, text=self._fit(text, self._fonts["body"], width - 16),
                                   anchor="w", fill=t.destructive if text else t.muted_foreground,
                                   font=self._fonts["body"])
            elif kind == "state":
                self._paint_badge(x + 8, middle, text, tone, background)
            elif kind == "progress":
                bar = max(36, width - 76)
                fill = {"primary": t.primary, "success": t.success,
                        "destructive": t.destructive}.get(tone, t.muted_foreground)
                height_px = scaled(canvas, 4)
                draw_progress(canvas, x + 8, middle - height_px / 2, bar, height_px, fraction,
                              t.muted, fill, background=background)
                canvas.create_text(x + width - 8, middle, text=text, anchor="e",
                                   fill=t.foreground, font=self._fonts["body"])
            else:
                color = t.muted_foreground if text in ("-", "—") else t.foreground
                font = self._fonts["body"]
                shown = self._fit(text, font, width - 16)
                canvas.create_text(x + 8, middle, text=shown, anchor="w", fill=color, font=font)

    def _paint_check(self, x, middle, checked, background):
        t, canvas = self.theme, self.canvas
        if checked is None:
            canvas.create_line(x + 3, middle, x + 11, middle, fill=t.muted_foreground, width=1)
            return
        size = scaled(canvas, 16)
        top = middle - size / 2
        fill, outline = (t.primary, None) if checked else (t.input_fill, t.input)
        draw_pill(canvas, x, top, size, size, fill, outline,
                  radius=scaled(canvas, 4), background=background)
        if checked:
            place_shape(canvas, x, top, ("check", size, t.primary_foreground),
                        lambda: icon_image(canvas, "check", t.primary_foreground))

    def _paint_badge(self, x, middle, text, tone, background):
        t, canvas = self.theme, self.canvas
        font = self._fonts["small"]
        width = font.measure(text) + 16 + 12
        top = middle - BADGE_HEIGHT / 2
        if tone == "primary":
            fill, color, outline, dot = t.primary_soft, t.primary, None, t.primary
        elif tone == "success":
            fill, color, outline, dot = t.success_soft, t.success, None, t.success
        elif tone == "destructive":
            fill, color, outline, dot = t.destructive_soft, t.destructive, None, t.destructive
        elif tone == "outline":
            fill, color, outline, dot = background, t.foreground, t.border, t.muted_foreground
        else:
            fill, color, outline, dot = t.secondary, t.muted_foreground, None, t.muted_foreground
        draw_pill(canvas, x, top, width, BADGE_HEIGHT, fill, outline, background=background)
        draw_pill(canvas, x + 8, middle - 3, 6, 6, dot, background=fill)
        canvas.create_text(x + 20, middle, text=text, anchor="w", fill=color, font=font)

    def _fit(self, text, font, width):
        if font.measure(text) <= width:
            return text
        while text and font.measure(text + "…") > width:
            text = text[:-1]
        return text + "…" if text else ""

    def _heading_height(self):
        """Where the rows start. Treeview exposes no heading box, so probe it.

        A theme whose probe never reports "heading" falls back to the
        heading height the style asks for, so the canvas cannot cover the
        column headers.
        """
        scale = max(1.0, self.tree.winfo_fpixels("1i") / 96)
        for y in range(min(self.tree.winfo_height(), 96)):
            if self.tree.identify_region(1, y) != "heading":
                return y or round(HEADING_HEIGHT * scale)
        return 0

    # --------------------------------------------------------------- events
    def _forward(self, sequence, event):
        tree = self.tree
        y = self.tree_y(event)
        if sequence == "<ButtonPress-1>":
            tree.focus_set()
        try:
            if sequence == "<MouseWheel>":
                tree.event_generate(sequence, delta=event.delta, x=event.x, y=y, state=event.state)
            else:
                tree.event_generate(sequence, x=event.x, y=y, rootx=event.x_root,
                                    rooty=event.y_root, state=event.state)
        except tk.TclError:
            return "break"
        try:
            self.canvas.configure(cursor=tree.cget("cursor"))
        except tk.TclError:
            pass
        return "break"

    def tree_y(self, event):
        """A canvas event's y in tree coordinates, for handlers bound on the canvas."""
        return event.y + self._heading
