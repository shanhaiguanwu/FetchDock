"""Resolution-independent line icon geometry rendered into coverage masks."""

import math
from functools import lru_cache

from .raster import SAMPLES, alpha_photo, scaled


SIZE = 16
LINE_RADIUS = 0.63


def _bounds(mask, x0, y0, x1, y1):
    scale = len(mask) / SIZE
    left = max(0, math.floor((x0 + 0.5) * scale))
    top = max(0, math.floor((y0 + 0.5) * scale))
    right = min(len(mask), math.ceil((x1 + 0.5) * scale))
    bottom = min(len(mask), math.ceil((y1 + 0.5) * scale))
    return scale, range(left, right), range(top, bottom)


def _line(rows, x0, y0, x1, y1, color):
    r = LINE_RADIUS
    scale, xs, ys = _bounds(rows, min(x0, x1) - r, min(y0, y1) - r,
                             max(x0, x1) + r, max(y0, y1) + r)
    dx, dy = x1 - x0, y1 - y0
    length = dx * dx + dy * dy
    for y in ys:
        py = (y + 0.5) / scale - 0.5 - y0
        for x in xs:
            px = (x + 0.5) / scale - 0.5 - x0
            t = max(0, min(1, (px * dx + py * dy) / length)) if length else 0
            if (px - t * dx) ** 2 + (py - t * dy) ** 2 <= r * r:
                rows[y][x] = color


def _polyline(rows, points, color):
    for (x0, y0), (x1, y1) in zip(points, points[1:]):
        _line(rows, x0, y0, x1, y1, color)


def _arc(rows, cx, cy, rx, ry, start, end, color):
    angles = [*range(start, end, 10), end]
    points = [(cx + rx * math.cos(math.radians(a)), cy + ry * math.sin(math.radians(a)))
              for a in angles]
    _polyline(rows, points, color)


def _circle(rows, cx, cy, r, color):
    _arc(rows, cx, cy, r, r, 0, 360, color)


def _rect(rows, x0, y0, x1, y1, color):
    _polyline(rows, [(x0, y0), (x1, y0), (x1, y1), (x0, y1), (x0, y0)], color)


def _fill(rows, x0, y0, x1, y1, color):
    _, xs, ys = _bounds(rows, x0 - 0.5, y0 - 0.5, x1 + 0.5, y1 + 0.5)
    for y in ys:
        for x in xs:
            rows[y][x] = color


def _list(rows, c):
    for y in (4, 8, 12):
        _fill(rows, 2, y - 1, 3, y, c)
        _line(rows, 6, y, 14, y, c)


def _clock(rows, c):
    _circle(rows, 8, 8, 6, c)
    _polyline(rows, [(8, 4.5), (8, 8), (11, 10)], c)


def _files(rows, c):
    _polyline(rows, [(5, 2), (12, 2), (12, 11)], c)
    _polyline(rows, [(12, 13), (4, 13), (4, 5), (5, 5)], c)
    _line(rows, 4, 5, 5, 2, c)


def _plus(rows, c):
    _line(rows, 8, 3, 8, 13, c)
    _line(rows, 3, 8, 13, 8, c)


def _download(rows, c):
    _line(rows, 8, 2, 8, 10, c)
    _polyline(rows, [(4.5, 7), (8, 10.5), (11.5, 7)], c)
    _polyline(rows, [(3, 11), (3, 13.5), (13, 13.5), (13, 11)], c)


def _globe(rows, c):
    _circle(rows, 8, 8, 6, c)
    _line(rows, 2, 8, 14, 8, c)
    _arc(rows, 8, 8, 2.6, 6, 0, 360, c)


def _activity(rows, c):
    _polyline(rows, [(1.5, 8), (4.5, 8), (6.5, 3), (9.5, 13), (11.5, 8), (14.5, 8)], c)


def _sun(rows, c):
    _circle(rows, 8, 8, 3, c)
    for dx, dy in ((0, -6), (0, 6), (-6, 0), (6, 0), (-4.2, -4.2), (4.2, -4.2), (-4.2, 4.2), (4.2, 4.2)):
        _line(rows, 8 + dx * 0.72, 8 + dy * 0.72, 8 + dx, 8 + dy, c)


def _moon(rows, c):
    _arc(rows, 8, 8, 6, 6, 40, 320, c)
    _arc(rows, 11.2, 8, 4.6, 5.4, 100, 260, c)


def _link(rows, c):
    # Two chain links: a bracket on each side joined by a bar.
    _polyline(rows, [(6.5, 5), (3.5, 5), (3.5, 11), (6.5, 11)], c)
    _polyline(rows, [(9.5, 5), (12.5, 5), (12.5, 11), (9.5, 11)], c)
    _line(rows, 6.5, 8, 9.5, 8, c)


def _pencil(rows, c):
    _polyline(rows, [(10.5, 2.5), (13.5, 5.5), (5.5, 13.5), (2.5, 13.5), (2.5, 10.5), (10.5, 2.5)], c)


def _help(rows, c):
    _circle(rows, 8, 8, 6, c)
    _polyline(rows, [(6, 6), (7, 5), (9, 5), (10, 6), (9.5, 7.5), (8, 8.5), (8, 10)], c)
    _fill(rows, 7.5, 11.5, 8.5, 12.5, c)


def _shield(rows, c):
    _polyline(rows, [(8, 1.5), (13, 3.5), (13, 8), (8, 14), (3, 8), (3, 3.5), (8, 1.5)], c)


def _info(rows, c):
    _circle(rows, 8, 8, 6, c)
    _fill(rows, 7.5, 4, 8.5, 5, c)
    _line(rows, 8, 7, 8, 11.5, c)


def _folder(rows, c):
    _polyline(rows, [(2, 13), (2, 4), (6, 4), (7.5, 6), (14, 6), (14, 13), (2, 13)], c)


def _pause(rows, c):
    _fill(rows, 4, 3, 5, 12, c)
    _fill(rows, 10, 3, 11, 12, c)


def _play(rows, c):
    scale, xs, ys = _bounds(rows, 4, 3, 12, 13)
    for y in ys:
        py = (y + 0.5) / scale - 0.5
        edge = 12 - 1.6 * abs(py - 8)
        for x in xs:
            if (x + 0.5) / scale - 0.5 <= edge:
                rows[y][x] = c


def _close(rows, c):
    _line(rows, 3.5, 3.5, 12.5, 12.5, c)
    _line(rows, 12.5, 3.5, 3.5, 12.5, c)


def _minimize(rows, c):
    _line(rows, 2.5, 7.5, 12.5, 7.5, c)


def _maximize(rows, c):
    _rect(rows, 3, 3, 12, 12, c)


def _restore(rows, c):
    _rect(rows, 2.5, 5, 10, 12.5, c)
    _polyline(rows, [(5, 5), (5, 2.5), (12.5, 2.5), (12.5, 10), (10, 10)], c)


def _trash(rows, c):
    _line(rows, 2, 4.5, 14, 4.5, c)
    _polyline(rows, [(6, 4.5), (6, 2.5), (10, 2.5), (10, 4.5)], c)
    _polyline(rows, [(4, 4.5), (4.5, 13.5), (11.5, 13.5), (12, 4.5)], c)
    _line(rows, 7, 7, 7, 11, c)
    _line(rows, 9, 7, 9, 11, c)


def _refresh(rows, c):
    _arc(rows, 8, 8, 5.5, 5.5, 300, 660, c)
    _polyline(rows, [(10, 1.5), (13.5, 2.5), (12.5, 6)], c)


def _check(rows, c):
    _polyline(rows, [(3.5, 8.5), (6.5, 11.5), (12.5, 4.5)], c)


def _chevron_down(rows, c):
    _polyline(rows, [(4, 6), (8, 10), (12, 6)], c)


def _chevron_up(rows, c):
    _polyline(rows, [(4, 10), (8, 6), (12, 10)], c)


def _chevron_right(rows, c):
    _polyline(rows, [(6, 4), (10, 8), (6, 12)], c)


def _panel(rows, c):
    _rect(rows, 2.5, 3.5, 13.5, 12.5, c)
    _line(rows, 6.5, 3.5, 6.5, 12.5, c)


def _search(rows, c):
    _circle(rows, 7, 7, 4.5, c)
    _line(rows, 10.5, 10.5, 14, 14, c)


def _power(rows, c):
    _arc(rows, 8, 9, 5.5, 5.5, 300, 600, c)
    _line(rows, 8, 2, 8, 8, c)


def _sliders(rows, c):
    for y, x in ((4, 10), (8, 5), (12, 11)):
        _line(rows, 2, y, 14, y, c)
        _fill(rows, x - 1, y - 1, x + 1, y + 1, c)


PAINTERS = {
    "list": _list, "clock": _clock, "files": _files, "plus": _plus, "download": _download,
    "globe": _globe, "activity": _activity, "sun": _sun, "moon": _moon, "link": _link,
    "pencil": _pencil,
    "help": _help, "shield": _shield, "info": _info, "folder": _folder, "pause": _pause,
    "play": _play, "close": _close, "trash": _trash, "refresh": _refresh, "check": _check,
    "chevron-down": _chevron_down, "chevron-up": _chevron_up, "chevron-right": _chevron_right,
    "search": _search, "power": _power, "sliders": _sliders, "panel": _panel,
    "minimize": _minimize, "maximize": _maximize, "restore": _restore,
}


@lru_cache(maxsize=128)
def icon_mask(kind, size):
    span = size * SAMPLES
    mask = [bytearray(span) for _ in range(span)]
    PAINTERS[kind](mask, 1)
    area = SAMPLES ** 2
    return tuple(bytes((sum(sum(mask[yy][x:x + SAMPLES]) for yy in range(y, y + SAMPLES)) * 255
                   + area // 2) // area for x in range(0, span, SAMPLES))
                 for y in range(0, span, SAMPLES))


def icon_image(master, kind, color, *, size=None):
    return alpha_photo(master, icon_mask(kind, size or scaled(master, SIZE)), color)
