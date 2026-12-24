"""FetchDock's shadcn/ui theme for Tk. Widget behavior stays in ttk.

Tokens follow shadcn/ui's zinc base with a blue primary (apps/v4, nova style).
Tk needs opaque colors, so the tokens shadcn expresses with opacity (``border``,
``input``, ``ring/50``, the ``*/50`` and ``*/10`` states) are blended against the
surface they sit on. Rounded shapes are 9-slice PhotoImages; every control keeps
a two-pixel band outside its border so a focus ring can be drawn inside the
widget box Tk gives it.
"""

import os
import re
import tkinter as tk
from tkinter import PhotoImage, simpledialog, ttk
import tkinter.font as tkfont

from .raster import FULL, edge_color, place_shape, round_coverage


TOKENS = {
    "light": {
        "background": "#fafafa",
        "foreground": "#09090b",
        "card": "#ffffff",
        "card_foreground": "#09090b",
        "popover": "#ffffff",
        "popover_foreground": "#09090b",
        "primary": "#2563eb",
        "primary_foreground": "#ffffff",
        "secondary": "#f4f4f5",
        "secondary_foreground": "#18181b",
        "muted": "#f4f4f5",
        "muted_foreground": "#71717a",
        "accent": "#f4f4f5",
        "accent_foreground": "#18181b",
        "destructive": "#dc2626",
        "ring": "#a1a1aa",
        "success": "#15803d",
    },
    "dark": {
        "background": "#09090b",
        "foreground": "#fafafa",
        "card": "#18181b",
        "card_foreground": "#fafafa",
        "popover": "#18181b",
        "popover_foreground": "#fafafa",
        "primary": "#2f6df6",
        "primary_foreground": "#ffffff",
        "secondary": "#27272a",
        "secondary_foreground": "#fafafa",
        "muted": "#27272a",
        "muted_foreground": "#a1a1aa",
        "accent": "#27272a",
        "accent_foreground": "#fafafa",
        "destructive": "#f87171",
        "ring": "#71717a",
        "success": "#4ade80",
    },
}
THEME_LABELS = {"dark": "深色", "light": "浅色"}
# Windows' caption close-button hover. Not a theme token: the window controls
# follow the platform, in both modes.
CAPTION_CLOSE = "#e81123"

FONTS = {
    "body": ("Microsoft YaHei UI", 10),
    "small": ("Microsoft YaHei UI", 9),
    "brand": ("Segoe UI", 11, "bold"),
    "heading": ("Microsoft YaHei UI", 13, "bold"),
    "section": ("Microsoft YaHei UI", 12, "bold"),
    "figure": ("Segoe UI", 20, "bold"),
    "mono": ("Consolas", 9),
}

CONTROL_RADIUS = 10     # rounded-lg
CARD_RADIUS = 14        # rounded-xl
CONTROL_HEIGHT = 32     # h-8
SMALL_HEIGHT = 28       # h-7
ROW_HEIGHT = 36         # table row: 8px padding around a 14px line
HEADING_HEIGHT = 40     # table head: h-10


def _rgb(color):
    return int(color[1:3], 16), int(color[3:5], 16), int(color[5:7], 16)


def mix(foreground, background, amount):
    """Blend two #RRGGBB colors. amount 1.0 keeps the foreground."""
    front, back = _rgb(foreground), _rgb(background)
    return "#%02x%02x%02x" % tuple(
        round(front[index] * amount + back[index] * (1 - amount)) for index in range(3))


class Theme:
    """One mode's opaque tokens, including the states shadcn expresses with opacity."""

    def __init__(self, mode):
        self.mode = mode
        self.dark = mode == "dark"
        for key, value in TOKENS[mode].items():
            setattr(self, key, value)
        white, soft = "#ffffff", (0.20 if self.dark else 0.12)
        self.border = mix(self.foreground, self.card, 0.10)          # ring-foreground/10
        self.page_border = mix(self.foreground, self.background, 0.10)
        self.popover_border = mix(self.foreground, self.popover, 0.10)
        self.input = mix(white, self.card, 0.15) if self.dark else self.border
        self.input_fill = mix(white, self.card, 0.05) if self.dark else self.card
        self.input_hover = mix(white, self.card, 0.08) if self.dark else self.muted
        self.ring_soft = mix(self.ring, self.card, 0.5)
        self.primary_hover = mix(self.primary, self.card, 0.8)
        self.primary_soft = mix(self.primary, self.card, soft)
        self.primary_disabled = mix(self.primary, self.card, 0.5)
        self.secondary_hover = mix(self.foreground, self.secondary, 0.05)
        self.row_hover = mix(self.muted, self.card, 0.5)
        self.destructive_soft = mix(self.destructive, self.card, soft)
        self.destructive_soft_hover = mix(self.destructive, self.card, soft + 0.10)
        self.success_soft = mix(self.success, self.card, soft)
        self.disabled_text = mix(self.foreground, self.card, 0.5)
        self.disabled_border = mix(self.input, self.card, 0.5)
        self.scrollbar = mix(self.foreground, self.card, 0.22)
        self.footer = mix(self.muted, self.popover, 0.5)
        self.sidebar = "#18181b" if self.dark else "#fafafa"
        self.sidebar_accent = "#27272a" if self.dark else "#f4f4f5"
        self.sidebar_border = mix(self.foreground, self.sidebar, 0.10)

    @property
    def palette(self):
        return self.background, self.foreground


PALETTES = {mode: (TOKENS[mode]["background"], TOKENS[mode]["foreground"]) for mode in TOKENS}


def theme(mode):
    return Theme(mode)


def rounded_rows(width, height, radius, fill, border=None, outside=None, ring=None, band=0, stroke=1):
    """Pixel rows for a rounded plate.

    ``band`` is the width of a focus ring drawn outside the border; pixels in
    that band take ``ring`` when given and ``outside`` otherwise.
    """
    width, height = max(int(width), 1), max(int(height), 1)
    radius = max(0, min(int(radius), width // 2, height // 2))
    border, outside = border or fill, outside or fill

    rows = []
    for y in range(height):
        row = []
        for x in range(width):
            outer = round_coverage(x, y, width, height, radius)
            if not outer:
                row.append(outside)
                continue
            edge = round_coverage(x, y, width, height, radius, band) if band else outer
            inner = round_coverage(x, y, width, height, radius, band + stroke)
            row.append(edge_color(((outside, FULL - outer), (ring or outside, outer - edge),
                                   (border, edge - inner), (fill, inner))))
        rows.append(row)
    return rows


def progress_rows(width, height, fraction, track, fill, outside=None):
    """Composite the rounded fill and track onto their actual background."""
    width, height = max(int(width), int(height), 1), max(int(height), 1)
    radius = height / 2
    try:
        fraction = max(0.0, min(1.0, float(fraction)))
    except (TypeError, ValueError):
        fraction = 0.0
    span = max(height, round(fraction * width)) if fraction else 0
    rows = []
    for y in range(height):
        row = []
        for x in range(width):
            # Only the caps need coverage sampling. The long middle is solid.
            if height <= x < span - height:
                row.append(fill)
                continue
            if span <= x < width - height and x >= height:
                row.append(track)
                continue
            outer = round_coverage(x, y, width, height, radius)
            inner = min(outer, round_coverage(x, y, span, height, radius)) if x < span else 0
            if not outer:
                row.append(outside)
            else:
                row.append(edge_color(((outside or track, FULL - outer), (track, outer - inner),
                                       (fill, inner))))
        rows.append(row)
    return rows


def image_from_rows(master, rows, background=None):
    """A PhotoImage from pixel rows. ``None`` pixels stay transparent unless a
    ``background`` is given, in which case they take that color."""
    height, width = len(rows), len(rows[0])
    image = PhotoImage(master=master, width=width, height=height)
    if background is not None:
        image.put(background, to=(0, 0, width, height))
    image.put(" ".join("{" + " ".join(color or background or "#000000" for color in row) + "}"
                       for row in rows))
    if background is None:
        for y, row in enumerate(rows):
            for x, color in enumerate(row):
                if color is None:
                    image.transparency_set(x, y, True)
    return image


def draw_pill(canvas, x, y, width, height, fill, outline=None, radius=None, *, background=None, **options):
    width, height = round(width), round(height)
    if width < 1 or height < 1:
        return
    radius = round(height / 2) if radius is None else radius
    outside = background or canvas.cget("bg")
    key = ("pill", width, height, radius, fill, outline, outside)
    return place_shape(canvas, x, y, key, lambda: image_from_rows(
        canvas, rounded_rows(width, height, radius, fill, outline, outside)), **options)


def draw_progress(canvas, x, y, width, height, fraction, track, fill, *, background=None, **options):
    width, height = round(width), round(height)
    if width <= height or height < 1:
        return
    try:
        fraction = max(0.0, min(1.0, float(fraction)))
    except (TypeError, ValueError):
        fraction = 0.0
    span = max(height, round(fraction * width)) if fraction else 0
    outside = background or canvas.cget("bg")
    key = ("progress", width, height, span, track, fill, outside)
    return place_shape(canvas, x, y, key, lambda: image_from_rows(
        canvas, progress_rows(width, height, span / width, track, fill, outside)), **options)


CLOSING_PUNCTUATION = "。，、；：！？）」』】》…"
_TOKEN = re.compile(r"[A-Za-z0-9_./:\\@#%&?=\-+~]+|\s+|.", re.S)


def wrap_text(text, width, measure):
    """Wrap mixed CJK and Latin text by pixel width.

    Latin words stay whole, and a line never starts with closing punctuation.
    ``measure`` is a font's ``measure`` method.
    """
    lines = []
    for paragraph in str(text).split("\n"):
        line = ""
        for token in _TOKEN.findall(paragraph):
            if not line and token.isspace():
                continue
            if line and token not in CLOSING_PUNCTUATION and measure(line + token) > width:
                lines.append(line)
                line = "" if token.isspace() else token
            elif not line and measure(token) > width:
                # A single token wider than the line: break it by character.
                for char in token:
                    if line and measure(line + char) > width:
                        lines.append(line)
                        line = char
                    else:
                        line += char
            else:
                line += token
        lines.append(line)
    return "\n".join(lines)


def _configure(style, root, t):
    from .icons import icon_image

    images = root.__dict__.setdefault("_theme_images", [])
    scale = max(1.0, root.winfo_fpixels("1i") / 96)

    def px(value):
        return max(1, round(value * scale))

    band = px(2)                                   # focus ring, inside the widget box
    control, card = px(CONTROL_RADIUS), px(CARD_RADIUS)
    body = tkfont.Font(root, font=FONTS["body"])
    small = tkfont.Font(root, font=FONTS["small"])
    body_h, small_h = body.metrics("linespace"), small.metrics("linespace")

    plates = {}

    def plate(radius, fill, border=None, ring=None, surface=None, ring_band=band, size=None,
              center_tile=25):
        outer = radius + ring_band
        size = size or (2 * outer + 25, 2 * outer + 25)
        # Many states share one picture; building each once keeps theme creation fast.
        key = (radius, fill, border or fill, ring, surface or t.card, ring_band, size, center_tile)
        if key not in plates:
            rows = rounded_rows(size[0], size[1], outer, fill, border, surface or t.card, ring, ring_band)
            image = image_from_rows(root, rows)
            if center_tile > 25:
                # ttk tiles the image between the corners. Larger tiles reduce
                # the number of native draw calls when wide frames are resized.
                larger = PhotoImage(master=root, width=2 * outer + center_tile, height=2 * outer + center_tile)
                source_x = (0, outer, size[0] - outer, size[0])
                source_y = (0, outer, size[1] - outer, size[1])
                target = (0, outer, outer + center_tile, 2 * outer + center_tile)
                for y in range(3):
                    for x in range(3):
                        root.tk.call(str(larger), "copy", str(image),
                                     "-from", source_x[x], source_y[y], source_x[x + 1], source_y[y + 1],
                                     "-to", target[x], target[y], target[x + 1], target[y + 1])
                image = larger
            images.append(image)
            plates[key] = image
        return plates[key]

    def element(name, normal, states, outer, padding=0):
        spec = [normal] + [(state, image) for state, image in states]
        style.element_create(name, "image", *spec, border=outer, padding=padding,
                             sticky="nsew", width=2 * outer + 1, height=2 * outer + 1)

    def image_states(name, normal, states, **options):
        """An image element whose states may name several states at once."""
        style.element_create(name, "image", normal, *[tuple(item) for item in states], **options)

    # ---------------------------------------------------------------- buttons
    def button(name, normal, hover, focus, disabled, *, text, text_hover=None,
               text_disabled=None, height=CONTROL_HEIGHT, padx=10, font=None, surface=None):
        """One button variant. Each state is (fill, border, ring)."""
        surface = surface or t.card
        outer = control + band

        def image(spec):
            return plate(control, spec[0], spec[1], spec[2], surface=surface)

        element(name + ".border", image(normal), [
            ("disabled", image(disabled)), ("pressed", image(hover)),
            ("active", image(hover)), ("focus", image(focus))], outer)
        style.layout(name, [(name + ".border", {"sticky": "nsew", "children": [
            ("Button.padding", {"sticky": "nsew", "children": [
                ("Button.label", {"sticky": "nsew"})]})]})])
        font = font or FONTS["body"]
        linespace = tkfont.Font(root, font=font).metrics("linespace")
        pady = max(0, (px(height) + 2 * band - linespace) // 2)
        style.configure(name, font=font, foreground=text, background=surface,
                        padding=(px(padx) + band, pady), anchor="center")
        style.map(name, foreground=[("disabled", text_disabled or t.disabled_text),
                                    ("pressed", text_hover or text),
                                    ("active", text_hover or text)])

    def variants(prefix, surface=None):
        """Every button variant in the default and small sizes, on one surface."""
        s = surface or t.card
        soft = 0.20 if t.dark else 0.12
        ring_soft = mix(t.ring, s, 0.5)
        hover_fill = t.sidebar_accent if surface else t.row_hover
        specs = (
            ("Primary", dict(
                normal=(t.primary, t.primary, None),
                hover=(mix(t.primary, s, 0.8), mix(t.primary, s, 0.8), None),
                focus=(t.primary, t.ring, ring_soft),
                disabled=(mix(t.primary, s, 0.5), mix(t.primary, s, 0.5), None),
                text=t.primary_foreground, text_disabled=mix(t.primary_foreground, s, 0.5))),
            ("Outline", dict(
                normal=(t.input_fill, t.input, None), hover=(t.input_hover, t.input, None),
                focus=(t.input_fill, t.ring, ring_soft),
                disabled=(s, mix(t.input, s, 0.5), None), text=t.foreground)),
            ("Secondary", dict(
                normal=(t.secondary, t.secondary, None),
                hover=(mix(t.foreground, t.secondary, 0.05), mix(t.foreground, t.secondary, 0.05), None),
                focus=(t.secondary, t.ring, ring_soft),
                disabled=(mix(t.secondary, s, 0.5), mix(t.secondary, s, 0.5), None),
                text=t.secondary_foreground)),
            ("Ghost", dict(
                normal=(s, s, None), hover=(hover_fill, hover_fill, None),
                focus=(s, s, ring_soft), disabled=(s, s, None), text=t.foreground)),
            ("Destructive", dict(
                normal=(mix(t.destructive, s, soft), mix(t.destructive, s, soft), None),
                hover=(mix(t.destructive, s, soft + 0.10), mix(t.destructive, s, soft + 0.10), None),
                focus=(mix(t.destructive, s, soft), t.ring, ring_soft),
                disabled=(mix(t.destructive, s, soft * 0.5), mix(t.destructive, s, soft * 0.5), None),
                text=t.destructive, text_disabled=mix(t.destructive, s, 0.5))),
        )
        for suffix, height in (("", CONTROL_HEIGHT), ("Sm", SMALL_HEIGHT)):
            for label, spec in specs:
                button(prefix + label + suffix + ".TButton", spec["normal"], spec["hover"],
                       spec["focus"], spec["disabled"], height=height, surface=s, **{
                           key: spec[key] for key in ("text", "text_hover", "text_disabled")
                           if key in spec})

    variants("")
    variants("Sidebar", t.sidebar)
    variants("Page", t.background)
    # The plain name is the outline variant: most secondary actions are.
    for size in ("", "Sm"):
        style.layout("TButton" if not size else "Sm.TButton",
                     style.layout("Outline" + size + ".TButton"))
        for option in ("font", "foreground", "background", "padding", "anchor"):
            style.configure("TButton" if not size else "Sm.TButton", **{
                option: style.lookup("Outline" + size + ".TButton", option)})
        style.map("TButton" if not size else "Sm.TButton",
                  foreground=style.map("Outline" + size + ".TButton", "foreground"))

    # Icon buttons: a square ghost button, no label padding. The row variants
    # paint themselves in the background of the table row they sit on.
    for name, height, surface, band_px in (
            ("Icon.TButton", CONTROL_HEIGHT, t.card, band),
            ("IconSm.TButton", SMALL_HEIGHT, t.card, band),
            ("RowIcon.TButton", SMALL_HEIGHT, t.card, 0),
            ("RowIconHover.TButton", SMALL_HEIGHT, t.row_hover, 0),
            ("RowIconMuted.TButton", SMALL_HEIGHT, t.muted, 0),
            ("SidebarIcon.TButton", CONTROL_HEIGHT, t.sidebar, band),
            ("PageIcon.TButton", CONTROL_HEIGHT, t.background, band)):
        s = surface
        hover_fill = mix(t.foreground, s, 0.06) if not band_px else (
            t.sidebar_accent if s == t.sidebar else t.row_hover)
        outer = control + band_px
        ring = mix(t.ring, s, 0.5) if band_px else None
        element(name[:-len(".TButton")] + ".border", plate(control, s, s, surface=s, ring_band=band_px), [
            ("disabled", plate(control, s, s, surface=s, ring_band=band_px)),
            ("pressed", plate(control, hover_fill, hover_fill, surface=s, ring_band=band_px)),
            ("active", plate(control, hover_fill, hover_fill, surface=s, ring_band=band_px)),
            ("focus", plate(control, s, s, ring, surface=s, ring_band=band_px))], outer)
        style.layout(name, [(name[:-len(".TButton")] + ".border", {"sticky": "nsew", "children": [
            ("Button.padding", {"sticky": "nsew", "children": [
                ("Button.label", {"sticky": "nsew"})]})]})])
        pad = max(0, (px(height) + 2 * band_px - px(16)) // 2)
        style.configure(name, padding=(band_px + pad, band_px + pad), background=s,
                        foreground=t.foreground)
        style.map(name, foreground=[("disabled", mix(t.foreground, s, 0.5))])

    # The window's close button fills its whole cell with the platform's red on
    # hover. A one-pixel border tiles the picture over the full button, and there
    # is no focus band, so the fill reaches the window's edge.
    def solid(color):
        image = image_from_rows(root, [[color] * 3 for _ in range(3)])
        images.append(image)
        return image

    close_idle = solid(t.background)
    close_fill = solid(CAPTION_CLOSE)
    element("PageCloseIcon.border", close_idle, [
        ("disabled", close_idle), ("pressed", close_fill), ("active", close_fill),
        ("focus", close_idle)], 1)
    style.layout("PageCloseIcon.TButton", [("PageCloseIcon.border", {"sticky": "nsew", "children": [
        ("Button.padding", {"sticky": "nsew", "children": [
            ("Button.label", {"sticky": "nsew"})]})]})])
    pad = max(0, (px(CONTROL_HEIGHT) + 2 * band - px(16)) // 2)
    style.configure("PageCloseIcon.TButton", padding=(band + pad, band + pad),
                    background=t.background, foreground=t.foreground)

    # A square primary icon button: the collapsed sidebar's quick action.
    outer = control + band
    element("SidebarPrimaryIcon.border", plate(control, t.primary, t.primary, surface=t.sidebar), [
        ("disabled", plate(control, mix(t.primary, t.sidebar, 0.5), mix(t.primary, t.sidebar, 0.5),
                          surface=t.sidebar)),
        ("pressed", plate(control, mix(t.primary, t.sidebar, 0.8), mix(t.primary, t.sidebar, 0.8),
                         surface=t.sidebar)),
        ("active", plate(control, mix(t.primary, t.sidebar, 0.8), mix(t.primary, t.sidebar, 0.8),
                        surface=t.sidebar)),
        ("focus", plate(control, t.primary, t.ring, mix(t.ring, t.sidebar, 0.5), surface=t.sidebar))], outer)
    style.layout("SidebarPrimaryIcon.TButton", [("SidebarPrimaryIcon.border", {"sticky": "nsew", "children": [
        ("Button.padding", {"sticky": "nsew", "children": [
            ("Button.label", {"sticky": "nsew"})]})]})])
    pad = max(0, (px(CONTROL_HEIGHT) + 2 * band - px(16)) // 2)
    style.configure("SidebarPrimaryIcon.TButton", padding=(band + pad, band + pad), background=t.sidebar,
                    foreground=t.primary_foreground)
    style.map("SidebarPrimaryIcon.TButton",
              foreground=[("disabled", mix(t.primary_foreground, t.sidebar, 0.5))])

    style.layout("PathIcon.TButton", [("Button.padding", {"sticky": "nsew", "children": [
        ("Button.label", {"sticky": "nsew"})]})])
    style.configure("PathIcon.TButton", padding=px(2), background=t.input_fill)

    style.configure("Link.TButton", font=FONTS["body"], foreground=t.primary, background=t.card,
                    padding=(px(4), max(0, (px(CONTROL_HEIGHT) - body_h) // 2)), anchor="center",
                    relief="flat", borderwidth=0)
    style.map("Link.TButton", foreground=[("disabled", t.disabled_text), ("active", t.primary)])
    style.layout("Link.TButton", [("Button.padding", {"sticky": "nsew", "children": [
        ("Button.label", {"sticky": "nsew"})]})])

    # ------------------------------------------------------------------ cards
    element("Card.border", plate(card, t.card, t.border, surface=t.background, ring_band=0, center_tile=256),
            [], card)
    style.layout("Card.TFrame", [("Card.border", {"sticky": "nsew"})])
    element("Popover.border", plate(card, t.popover, t.popover_border, surface=t.background, ring_band=0),
            [], card)
    style.layout("Popover.TFrame", [("Popover.border", {"sticky": "nsew"})])
    element("Panel.border", plate(control, t.sidebar, t.sidebar_border, surface=t.background, ring_band=0,
                                  center_tile=256),
            [], control)
    style.layout("Panel.TFrame", [("Panel.border", {"sticky": "nsew"})])
    element("Table.border", plate(control, t.card, t.border, surface=t.background, ring_band=0,
                                  center_tile=256),
            [], control)
    style.layout("Table.TFrame", [("Table.border", {"sticky": "nsew"})])
    element("TableInCard.border", plate(control, t.card, t.border, ring_band=0, center_tile=256),
            [], control)
    style.layout("TableInCard.TFrame", [("TableInCard.border", {"sticky": "nsew"})])
    element("Alert.border", plate(control, t.card, mix(t.destructive, t.card, 0.35), ring_band=0),
            [], control)
    style.layout("Alert.TFrame", [("Alert.border", {"sticky": "nsew"})])

    # ---------------------------------------------------------------- badges
    def badge(name, fill, border, text_color):
        element(name + ".border", plate(px(10), fill, border, ring_band=0), [], px(10))
        style.layout(name, [(name + ".border", {"sticky": "nsew", "children": [
            ("Label.padding", {"sticky": "nsew", "children": [
                ("Label.text", {"sticky": "nsew"})]})]})])
        style.configure(name, font=FONTS["small"], foreground=text_color, background=t.card,
                        padding=(px(8), px(2)), anchor="center")

    badge("Badge.TLabel", t.secondary, t.secondary, t.secondary_foreground)
    badge("BadgeOutline.TLabel", t.card, t.border, t.foreground)
    badge("BadgePrimary.TLabel", t.primary_soft, t.primary_soft, t.primary)
    badge("BadgeSuccess.TLabel", t.success_soft, t.success_soft, t.success)
    badge("BadgeDestructive.TLabel", t.destructive_soft, t.destructive_soft, t.destructive)

    # ------------------------------------------------------------------ tabs
    element("TabsList.border", plate(control, t.muted, t.muted, surface=t.background, ring_band=0),
            [], control)
    style.layout("TabsList.TFrame", [("TabsList.border", {"sticky": "nsew"})])
    for name, fill, text in (("Tab", t.muted, t.muted_foreground), ("TabActive", t.background, t.foreground)):
        button(name + ".TButton", (fill, fill, None), (fill, fill, None),
               (fill, fill, mix(t.ring, t.muted, 0.5)), (fill, fill, None), text=text,
               text_hover=t.foreground, height=SMALL_HEIGHT, surface=t.muted)

    # ----------------------------------------------------------------- inputs
    outer = control + band
    field_pad = (px(10) + band, max(0, (px(CONTROL_HEIGHT) + 2 * band - body_h) // 2))
    field = plate(control, t.input_fill, t.input)
    field_focus = plate(control, t.input_fill, t.ring, t.ring_soft)
    field_disabled = plate(control, mix(t.input_fill, t.card, 0.5), t.disabled_border)
    element("Entry.field", field, [("disabled", field_disabled), ("focus", field_focus),
                                   ("readonly", field)], outer, padding=field_pad)
    # The spinbox arrows sit at the field's right edge, so the field element keeps
    # almost no right padding; the text stops short of them through the style padding.
    arrow = px(14)

    def chevron(up):
        image = icon_image(root, "chevron-up" if up else "chevron-down", t.muted_foreground,
                           size=arrow)
        images.append(image)
        return image

    for name, image in (("Spinbox.uparrow", chevron(True)), ("Spinbox.downarrow", chevron(False))):
        style.element_create(name, "image", image, border=0, padding=0, sticky="",
                             width=arrow, height=arrow)
    # The two stacked arrows set the field's height, so the spinbox pads itself to
    # the same height as a plain entry instead of the text's padding.
    spin_pad = max(0, (px(CONTROL_HEIGHT) + 2 * band - 2 * arrow) // 2)
    element("Spinbox.field", field, [("disabled", field_disabled), ("focus", field_focus)], outer,
            padding=(field_pad[0], spin_pad, px(4), spin_pad))
    page_field = plate(control, t.input_fill, t.input, surface=t.background)
    page_focus = plate(control, t.input_fill, t.ring, t.ring_soft, surface=t.background)
    element("Page.Spinbox.field", page_field, [("focus", page_focus)], outer,
            padding=(field_pad[0], spin_pad, px(4), spin_pad))
    style.layout("Page.TSpinbox", [("Page.Spinbox.field" if name == "Spinbox.field" else name, options)
                                   for name, options in style.layout("TSpinbox")])
    for name in ("TEntry", "TSpinbox"):
        style.configure(name, fieldbackground=t.input_fill, foreground=t.foreground,
                        insertcolor=t.foreground, selectbackground=t.primary,
                        selectforeground=t.primary_foreground, borderwidth=0, padding=0)
        style.map(name, foreground=[("disabled", t.disabled_text)],
                  arrowcolor=[("disabled", t.disabled_border), ("active", t.foreground),
                              ("pressed", t.foreground)])
    style.configure("TSpinbox", background=t.input_fill, padding=(0, 0, arrow + px(6), 0))
    style.configure("Path.TEntry", padding=0)
    element("Path.Entry.field", field, [("disabled", field_disabled), ("focus", field_focus),
                                        ("readonly", field)], outer,
            padding=(field_pad[0], field_pad[1], field_pad[0] + px(40), field_pad[1]))
    style.layout("Path.TEntry", [("Path.Entry.field", {"sticky": "nsew", "children": [
        ("Entry.padding", {"sticky": "nsew", "children": [
            ("Entry.textarea", {"sticky": "nsew"})]})]})])

    # -------------------------------------------------------- checkbox, switch
    box = px(16)
    box_outer = box + 2 * band

    def check_image(fill, border, ring=None, checked=False, mark=None):
        rows = rounded_rows(box_outer, box_outer, px(4) + band, fill, border, t.card, ring, band)
        image = image_from_rows(root, rows)
        if checked:
            tick = icon_image(root, "check", mark)
            root.tk.call(str(image), "copy", str(tick), "-to", band, band, "-compositingrule", "overlay")
        images.append(image)
        return image

    unchecked = check_image(t.input_fill, t.input)
    unchecked_focus = check_image(t.input_fill, t.ring, t.ring_soft)
    unchecked_disabled = check_image(t.card, t.disabled_border)
    checked = check_image(t.primary, t.primary, checked=True, mark=t.primary_foreground)
    checked_focus = check_image(t.primary, t.primary, t.ring_soft, True, t.primary_foreground)
    checked_disabled = check_image(t.primary_disabled, t.primary_disabled, checked=True,
                                   mark=mix(t.primary_foreground, t.card, 0.5))
    image_states("Checkbutton.indicator", unchecked, [
        ("disabled", unchecked_disabled), ("disabled", "selected", checked_disabled),
        ("focus", "selected", checked_focus), ("focus", unchecked_focus),
        ("selected", checked)], padding=(0, 0, px(8), 0))
    style.configure("TCheckbutton", background=t.card, foreground=t.foreground, padding=(0, px(4)),
                    focusthickness=0)
    style.map("TCheckbutton", background=[("active", t.card)],
              foreground=[("disabled", t.disabled_text)])

    track_w, track_h = px(32), px(18)
    thumb = px(16)

    def switch_image(fill, knob, ring=None):
        outer = (track_w + 2 * band, track_h + 2 * band)
        rows = rounded_rows(outer[0], outer[1], track_h // 2 + band, fill, fill, t.card, ring, band)
        left = band + (track_h - thumb) // 2
        top = band + (track_h - thumb) // 2
        for y in range(thumb):
            for x in range(thumb):
                coverage = round_coverage(x, y, thumb, thumb, thumb / 2)
                under = rows[top + y][left + x]
                rows[top + y][left + x] = edge_color(((under, FULL - coverage), (knob, coverage)))
        image = image_from_rows(root, rows)
        images.append(image)
        return image

    off = switch_image(t.input if not t.dark else mix(t.input, t.card, 0.8),
                       t.background if not t.dark else t.foreground)
    off_focus = switch_image(t.input if not t.dark else mix(t.input, t.card, 0.8),
                             t.background if not t.dark else t.foreground, t.ring_soft)
    on = switch_image(t.primary, t.primary_foreground)
    on_focus = switch_image(t.primary, t.primary_foreground, t.ring_soft)
    image_states("Switch.indicator", off, [
        ("disabled", switch_image(mix(t.input, t.card, 0.5), t.card)),
        ("disabled", "selected", switch_image(t.primary_disabled, t.card)),
        ("focus", "selected", on_focus), ("focus", off_focus),
        ("selected", on)], padding=(px(8), 0, 0, 0))
    style.layout("Switch.TCheckbutton", [("Checkbutton.padding", {"sticky": "nswe", "children": [
        ("Switch.indicator", {"side": "right", "sticky": ""}),
        ("Checkbutton.label", {"sticky": "nswe"})]})])
    style.configure("Switch.TCheckbutton", background=t.card, foreground=t.foreground,
                    padding=(0, px(2)), focusthickness=0)
    style.map("Switch.TCheckbutton", background=[("active", t.card)],
              foreground=[("disabled", t.disabled_text)])

    # ------------------------------------------------------------- progress
    for orient in ("Horizontal", "Vertical"):
        track_fill = plate(px(4), t.muted, t.muted, ring_band=0)
        indicator = plate(px(3), t.primary, t.primary, ring_band=0)
        if orient == "Horizontal":
            element(orient + ".Progressbar.trough", track_fill, [], px(4))
            element(orient + ".Progressbar.pbar", indicator, [], px(3))
        style.configure(orient + ".TProgressbar", background=t.card, troughcolor=t.muted,
                        bordercolor=t.muted, lightcolor=t.muted, darkcolor=t.muted)

    # ------------------------------------------------------------ scrollbars
    for orient in ("Vertical", "Horizontal"):
        prefix = orient + ".Scrollbar."
        vertical = orient == "Vertical"
        size = (px(9), px(41)) if vertical else (px(41), px(9))
        thumb_image = plate(px(4), t.scrollbar, t.scrollbar, size=size, ring_band=0)
        hover_image = plate(px(4), t.muted_foreground, t.muted_foreground, size=size, ring_band=0)
        hidden = plate(px(4), t.card, t.card, size=size, ring_band=0)
        image_states(prefix + "thumb", thumb_image, [
            ("disabled", hidden), ("active", hover_image), ("pressed", hover_image)],
            border=px(4), padding=0, sticky="nsew",
            width=px(9) if vertical else px(17), height=px(17) if vertical else px(9))
        style.layout(orient + ".TScrollbar", [
            (prefix + "trough", {"sticky": "nsew", "children": [
                (prefix + "thumb", {"expand": 1, "sticky": "nsew"})]})])
        style.configure(orient + ".TScrollbar", background=t.card, troughcolor=t.card,
                        bordercolor=t.card, lightcolor=t.card, darkcolor=t.card, arrowcolor=t.card)

    # ----------------------------------------------------------------- table
    style.configure("Treeview", fieldbackground=t.card, background=t.card, foreground=t.foreground,
                    rowheight=px(ROW_HEIGHT), borderwidth=0, relief="flat")
    style.map("Treeview", background=[("selected", t.muted)], foreground=[("selected", t.foreground)])
    heading_font = (FONTS["small"][0], FONTS["small"][1], "bold")
    heading_h = tkfont.Font(root, font=heading_font).metrics("linespace")
    style.configure("Treeview.Heading", background=t.card, foreground=t.foreground,
                    font=heading_font, padding=(px(8), max(0, (px(HEADING_HEIGHT) - heading_h) // 2)),
                    relief="flat", borderwidth=0)
    style.map("Treeview.Heading", background=[("active", t.card), ("pressed", t.card)],
              foreground=[("active", t.foreground), ("pressed", t.foreground)])
    style.layout("Treeview", [("Treeview.treearea", {"sticky": "nsew"})])
    style.configure("TSeparator", background=t.border)

    # ----------------------------------------------------------- base styles
    style.configure(".", font=FONTS["body"], background=t.card, foreground=t.foreground,
                    bordercolor=t.card, lightcolor=t.card, darkcolor=t.card,
                    arrowcolor=t.muted_foreground, focuscolor=t.ring,
                    selectbackground=t.primary, selectforeground=t.primary_foreground,
                    insertcolor=t.foreground, troughcolor=t.muted)
    for prefix, surface in (("", t.card), ("Sidebar.", t.sidebar), ("Page.", t.background)):
        style.configure(prefix + "TFrame", background=surface)
        style.configure(prefix + "TLabel", background=surface, foreground=t.foreground)
        style.configure(prefix + "Muted.TLabel", background=surface, foreground=t.muted_foreground)
        for name, font in (("Brand", "brand"), ("Heading", "heading"), ("Section", "section"),
                           ("Figure", "figure"), ("Small", "small")):
            style.configure(prefix + name + ".TLabel", font=FONTS[font], background=surface,
                            foreground=t.foreground)
            style.configure(prefix + "Muted." + name + ".TLabel", font=FONTS[font],
                            background=surface, foreground=t.muted_foreground)
    style.configure("AlertTitle.TLabel", font=(FONTS["body"][0], FONTS["body"][1], "bold"),
                    background=t.card, foreground=t.destructive)


def apply_theme(root, mode):
    t = Theme(mode)
    style = ttk.Style(root)
    name = "fetchdock-" + mode
    if name not in style.theme_names():
        style.theme_create(name, parent="clam")
        style.theme_use(name)
        _configure(style, root, t)
    else:
        style.theme_use(name)
    root.configure(background=t.background)
    root.option_add("*selectBackground", t.primary)
    root.option_add("*selectForeground", t.primary_foreground)
    if os.name == "nt":
        root.after_idle(lambda: _titlebar(root, mode))
    return style


def style_tree(tree, t):
    """Row states a Treeview cannot get from its style."""
    tree.tag_configure("hover", background=t.row_hover)
    tree.tag_configure("current", background=t.muted)


class Scrollbar(ttk.Scrollbar):
    def set(self, first, last):
        scrollable = float(first) > 0 or float(last) < 1
        if scrollable == self.instate(["disabled"]):
            self.state(["!disabled" if scrollable else "disabled"])
        super().set(first, last)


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
