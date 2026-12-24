"""Small coverage masks and Tk photos for the desktop widgets."""

from collections import OrderedDict
from functools import lru_cache
import struct
import tkinter as tk
import zlib


SAMPLES = 4
OFFSETS = tuple((i + 0.5) / SAMPLES for i in range(SAMPLES))
FULL = SAMPLES ** 2


def scaled(widget, pixels):
    return max(1, round(pixels * widget.winfo_fpixels("1i") / 96))


@lru_cache(maxsize=2048)
def corner_coverage(dx, dy, radius):
    """Sample a pixel at a rounded corner, with axes pointing outward."""
    radius_sq = radius * radius
    return sum(max(0, dx + x) ** 2 + max(0, dy + y) ** 2 <= radius_sq
               for x in OFFSETS for y in OFFSETS)


def round_coverage(x, y, width, height, radius, inset=0):
    if not (inset <= x < width - inset and inset <= y < height - inset):
        return 0
    radius = min(radius, width / 2, height / 2)
    if radius <= inset:
        return FULL
    dx = max(radius - x - 1, x - (width - radius))
    dy = max(radius - y - 1, y - (height - radius))
    if dx <= -1 or dy <= -1:
        return FULL
    return corner_coverage(dx, dy, radius - inset)


@lru_cache(maxsize=4096)
def edge_color(layers):
    """Blend disjoint sample counts; fully covered pixels keep their exact token."""
    layers = tuple((color, weight) for color, weight in layers if weight)
    if len(layers) == 1:
        return layers[0][0]
    rgb = [0, 0, 0]
    for color, weight in layers:
        for channel, offset in enumerate((1, 3, 5)):
            rgb[channel] += int(color[offset:offset + 2], 16) * weight
    return "#%02x%02x%02x" % tuple((value + FULL // 2) // FULL for value in rgb)


def alpha_photo(master, mask, color):
    """Load a coverage mask through Tk's PNG decoder to retain fractional alpha."""
    width, height = len(mask[0]), len(mask)
    rgb = bytes(component >> 8 for component in master.winfo_rgb(color))
    raw = b"".join(b"\0" + b"".join(rgb + bytes((coverage,)) for coverage in row) for row in mask)

    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))

    header = struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0)
    data = b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header) + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b"")
    return tk.PhotoImage(master=master, data=data, format="png")


def clear_shapes(canvas):
    canvas.delete("all")
    canvas._shape_refs = []


def place_shape(canvas, x, y, key, photo_factory, **options):
    cache = canvas.__dict__.setdefault("_shape_cache", OrderedDict())
    if key not in cache:
        cache[key] = photo_factory()
        if len(cache) > 128:
            cache.popitem(last=False)
    else:
        cache.move_to_end(key)
    photo = cache[key]
    canvas.__dict__.setdefault("_shape_refs", []).append(photo)
    return canvas.create_image(round(x), round(y), image=photo, anchor="nw", **options)
