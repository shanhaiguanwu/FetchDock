"""Rounded shapes, progress rendering and text wrapping for FetchDock."""
import re
from tkinter import PhotoImage

from ..raster import FULL, edge_color, place_shape, round_coverage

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
_TOKEN = re.compile(r"[A-Za-z0-9_./:\@#%&?=\-+~]+|\s+|.", re.S)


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
