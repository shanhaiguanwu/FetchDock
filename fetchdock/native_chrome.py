"""Keep the Windows caption buttons and drag, and let the client paint that row.

The window menu bar is not used. A menu bar is a second strip under the caption,
and on Windows that strip stays white. The menu labels live in the caption row
instead. This module does not remove WS_CAPTION and does not start a move loop.
"""

import ctypes
from ctypes import wintypes
import os

from .ui_theme import _titlebar

WM_NCCALCSIZE = 0x0083
WM_NCHITTEST = 0x0084
WM_NCMOUSEMOVE = 0x00A0
WM_NCLBUTTONDOWN = 0x00A1
WM_NCLBUTTONUP = 0x00A2
WM_NCLBUTTONDBLCLK = 0x00A3
WM_NCMOUSELEAVE = 0x02A2
WM_GETTITLEBARINFOEX = 0x033F
WM_WINDOWPOSCHANGING = 0x0046
WM_ENTERSIZEMOVE = 0x0231
WM_EXITSIZEMOVE = 0x0232
SWP_NOSIZE = 0x0001
HTTRANSPARENT = -1
HTCAPTION = 2
HTMINBUTTON = 8
HTMAXBUTTON = 9
HTLEFT = 10
HTRIGHT = 11
HTTOP = 12
HTTOPLEFT = 13
HTTOPRIGHT = 14
HTBOTTOM = 15
HTBOTTOMLEFT = 16
HTBOTTOMRIGHT = 17
HTCLOSE = 20
RESIZE_GRIP = 8
SM_CYFRAME = 32
SM_CXPADDEDBORDER = 92
DWMWA_CAPTION_BUTTON_BOUNDS = 5
MONITOR_DEFAULTTONEAREST = 2
CAPTION_BUTTONS = ((2, HTMINBUTTON), (3, HTMAXBUTTON), (5, HTCLOSE))
UNAVAILABLE_CAPTION_BUTTON = 0x0001 | 0x8000 | 0x10000  # Unavailable, invisible, offscreen.

_state = {"procs": {}, "caption": 32, "menus": 0, "framed": None, "sizing": False}


class _RECT(ctypes.Structure):
    _fields_ = [("left", ctypes.c_long), ("top", ctypes.c_long),
                ("right", ctypes.c_long), ("bottom", ctypes.c_long)]


class _TITLEBARINFOEX(ctypes.Structure):
    _fields_ = [("cbSize", wintypes.DWORD), ("rcTitleBar", wintypes.RECT),
                ("rgstate", wintypes.DWORD * 6), ("rgrect", wintypes.RECT * 6)]


class _MONITORINFO(ctypes.Structure):
    _fields_ = [("cbSize", wintypes.DWORD), ("monitor", wintypes.RECT),
                ("work", wintypes.RECT), ("flags", wintypes.DWORD)]


class _WINDOWPOS(ctypes.Structure):
    _fields_ = [("hwnd", ctypes.c_void_p), ("hwndInsertAfter", ctypes.c_void_p),
                ("x", ctypes.c_int), ("y", ctypes.c_int),
                ("cx", ctypes.c_int), ("cy", ctypes.c_int),
                ("flags", ctypes.c_uint)]


class _MARGINS(ctypes.Structure):
    _fields_ = [("cxLeftWidth", ctypes.c_int), ("cxRightWidth", ctypes.c_int),
                ("cyTopHeight", ctypes.c_int), ("cyBottomHeight", ctypes.c_int)]


def set_caption_metrics(height, menu_width):
    _state["caption"] = max(1, int(height))
    _state["menus"] = max(0, int(menu_width))


def caption_row_height(root=None):
    """Height of the system caption row. 32px off Windows, where there is no DWM."""
    if os.name != "nt":
        return 32
    try:
        hwnd = int(root.wm_frame(), 0) if root is not None else 0
    except (AttributeError, ValueError, Exception):
        hwnd = 0
    try:
        user32, dwmapi = _win32()
        if hwnd:
            rect = _RECT()
            if dwmapi.DwmGetWindowAttribute(
                    ctypes.c_void_p(hwnd), DWMWA_CAPTION_BUTTON_BOUNDS,
                    ctypes.byref(rect), ctypes.sizeof(rect)) == 0 and rect.bottom > rect.top:
                return max(32, rect.bottom - rect.top)
        return max(32, user32.GetSystemMetrics(4))  # SM_CYCAPTION
    except (OSError, AttributeError):
        return 32


def _hwnd_key(value):
    bits = ctypes.sizeof(ctypes.c_void_p) * 8
    return int(value) & ((1 << bits) - 1)


def _win32():
    cached = getattr(_win32, "pair", None)
    if cached is not None:
        return cached
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    dwmapi = ctypes.WinDLL("dwmapi", use_last_error=True)
    user32.MonitorFromPoint.argtypes = [wintypes.POINT, wintypes.DWORD]
    user32.MonitorFromPoint.restype = wintypes.HMONITOR
    user32.GetMonitorInfoW.argtypes = [wintypes.HMONITOR, ctypes.POINTER(_MONITORINFO)]
    user32.GetMonitorInfoW.restype = wintypes.BOOL
    user32.GetSystemMetrics.argtypes = [ctypes.c_int]
    user32.GetSystemMetrics.restype = ctypes.c_int
    user32.ScreenToClient.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
    user32.ScreenToClient.restype = ctypes.c_int
    user32.GetClientRect.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
    user32.GetClientRect.restype = ctypes.c_int
    user32.GetWindowRect.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
    user32.GetWindowRect.restype = ctypes.c_int
    user32.AdjustWindowRectEx.argtypes = [ctypes.c_void_p, ctypes.c_uint, ctypes.c_int, ctypes.c_uint]
    user32.AdjustWindowRectEx.restype = ctypes.c_int
    user32.InvalidateRect.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_int]
    user32.InvalidateRect.restype = ctypes.c_int
    user32.IsZoomed.argtypes = [ctypes.c_void_p]
    user32.IsZoomed.restype = ctypes.c_int
    user32.CallWindowProcW.argtypes = [
        ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint, ctypes.c_ssize_t, ctypes.c_ssize_t]
    user32.CallWindowProcW.restype = ctypes.c_ssize_t
    user32.DefWindowProcW.argtypes = [ctypes.c_void_p, ctypes.c_uint, ctypes.c_ssize_t, ctypes.c_ssize_t]
    user32.DefWindowProcW.restype = ctypes.c_ssize_t
    user32.SetWindowPos.argtypes = [
        ctypes.c_void_p, ctypes.c_void_p, ctypes.c_int, ctypes.c_int,
        ctypes.c_int, ctypes.c_int, ctypes.c_uint]
    user32.SetWindowPos.restype = ctypes.c_int
    get_long = getattr(user32, "GetWindowLongPtrW", None) or user32.GetWindowLongW
    set_long = getattr(user32, "SetWindowLongPtrW", None) or user32.SetWindowLongW
    get_long.argtypes = [ctypes.c_void_p, ctypes.c_int]
    get_long.restype = ctypes.c_ssize_t
    set_long.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_ssize_t]
    set_long.restype = ctypes.c_ssize_t
    user32.GetWindowLongPtrW = get_long
    user32.SetWindowLongPtrW = set_long
    dwmapi.DwmExtendFrameIntoClientArea.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
    dwmapi.DwmExtendFrameIntoClientArea.restype = ctypes.c_long
    dwmapi.DwmDefWindowProc.argtypes = [
        ctypes.c_void_p, ctypes.c_uint, ctypes.c_ssize_t, ctypes.c_ssize_t, ctypes.c_void_p]
    dwmapi.DwmDefWindowProc.restype = ctypes.c_int
    dwmapi.DwmGetWindowAttribute.argtypes = [
        ctypes.c_void_p, ctypes.c_uint, ctypes.c_void_p, ctypes.c_uint]
    dwmapi.DwmGetWindowAttribute.restype = ctypes.c_long
    _win32.pair = (user32, dwmapi)
    return _win32.pair


def monitor_work_area(x, y):
    """Return the work area of the display nearest this virtual-screen point."""
    if os.name != "nt":
        return None
    user32, _dwm = _win32()
    monitor = user32.MonitorFromPoint(wintypes.POINT(x, y), MONITOR_DEFAULTTONEAREST)
    info = _MONITORINFO()
    info.cbSize = ctypes.sizeof(info)
    if monitor and user32.GetMonitorInfoW(monitor, ctypes.byref(info)):
        work = info.work
        return work.left, work.top, work.right, work.bottom
    return None


def _call_previous(hwnd, msg, wparam, lparam):
    user32, _dwm = _win32()
    previous = _state["procs"].get(_hwnd_key(hwnd), (None, None))[1]
    handle = ctypes.c_void_p(_hwnd_key(hwnd))
    if previous:
        return user32.CallWindowProcW(ctypes.c_void_p(previous), handle, msg, wparam, lparam)
    return user32.DefWindowProcW(handle, msg, wparam, lparam)


def client_edges(left, top, right, bottom, zoomed, frame):
    """Client rect for a window rectangle.

    A restored window's client is the whole window, so the old frame is not left
    as an unpainted glass strip. A zoomed window stays inside the work area.
    """
    if zoomed and frame > 0:
        return (left + frame, top + frame, right - frame, bottom - frame)
    return (left, top, right, bottom)


def without_frame_growth(cx, cy, current_w, current_h, border_w, border_h):
    """Cancel the one step Tk adds for a border the client now fills."""
    if border_w > 0 and cx == current_w + border_w:
        cx = current_w
    if border_h > 0 and cy == current_h + border_h:
        cy = current_h
    return cx, cy


def _adjust_client(hwnd, lparam):
    """Cover the window. Do not ask the previous proc, which keeps the glass border."""
    user32, _dwm = _win32()
    rect = _RECT.from_address(_hwnd_key(lparam))
    frame = user32.GetSystemMetrics(SM_CYFRAME) + user32.GetSystemMetrics(SM_CXPADDEDBORDER)
    zoomed = bool(user32.IsZoomed(ctypes.c_void_p(_hwnd_key(hwnd))))
    rect.left, rect.top, rect.right, rect.bottom = client_edges(
        rect.left, rect.top, rect.right, rect.bottom, zoomed, max(frame, 0))
    return 0


def _system_border(user32, hwnd):
    style = user32.GetWindowLongPtrW(ctypes.c_void_p(_hwnd_key(hwnd)), -16) & 0xFFFFFFFF
    rect = _RECT(0, 0, 0, 0)
    user32.AdjustWindowRectEx(ctypes.byref(rect), style, False, 0)
    return max(0, rect.right - rect.left), max(0, rect.bottom - rect.top)


def _cancel_frame_growth(hwnd, lparam):
    user32, _dwm = _win32()
    handle = ctypes.c_void_p(_hwnd_key(hwnd))
    if _state.get("sizing") or user32.IsZoomed(handle):
        return
    pos = _WINDOWPOS.from_address(_hwnd_key(lparam))
    if pos.flags & SWP_NOSIZE or pos.cx <= 0 or pos.cy <= 0:
        return
    current = _RECT()
    if not user32.GetWindowRect(handle, ctypes.byref(current)):
        return
    border_w, border_h = _system_border(user32, hwnd)
    pos.cx, pos.cy = without_frame_growth(
        pos.cx, pos.cy, current.right - current.left, current.bottom - current.top,
        border_w, border_h)


def _screen_point(lparam):
    return wintypes.POINT(ctypes.c_short(lparam & 0xFFFF).value,
                          ctypes.c_short((lparam >> 16) & 0xFFFF).value)


def _client_point(user32, hwnd, lparam):
    point = _screen_point(lparam)
    user32.ScreenToClient(hwnd, ctypes.byref(point))
    return point


def _caption_button_at(hwnd, point):
    info = _TITLEBARINFOEX()
    info.cbSize = ctypes.sizeof(info)
    _call_previous(hwnd, WM_GETTITLEBARINFOEX, 0, ctypes.addressof(info))
    for index, hit in CAPTION_BUTTONS:
        rect = info.rgrect[index]
        if (not info.rgstate[index] & UNAVAILABLE_CAPTION_BUTTON and
                rect.left <= point.x < rect.right and rect.top <= point.y < rect.bottom):
            return hit
    return None


def _hit_test(hwnd, lparam):
    user32, _dwm = _win32()
    handle = ctypes.c_void_p(_hwnd_key(hwnd))
    pt = _client_point(user32, handle, lparam)
    on_caption = 0 <= pt.y < _state["caption"]
    if on_caption:
        if pt.x < _state["menus"]:
            return 1  # HTCLIENT, so the menu labels receive the click.
        # DWM can miss the caption buttons after the maximized client rect is inset.
        button = _caption_button_at(hwnd, _screen_point(lparam))
        if button is not None:
            return button
    bounds = _RECT()
    user32.GetClientRect(handle, ctypes.byref(bounds))
    width = bounds.right - bounds.left
    height = bounds.bottom - bounds.top
    if width > RESIZE_GRIP * 2 and height > RESIZE_GRIP * 2:
        left = pt.x < RESIZE_GRIP
        right = pt.x >= width - RESIZE_GRIP
        top = pt.y < RESIZE_GRIP
        bottom = pt.y >= height - RESIZE_GRIP
        if top and left:
            return HTTOPLEFT
        if top and right:
            return HTTOPRIGHT
        if bottom and left:
            return HTBOTTOMLEFT
        if bottom and right:
            return HTBOTTOMRIGHT
        if left:
            return HTLEFT
        if right:
            return HTRIGHT
        if bottom:
            return HTBOTTOM
        if top:
            return HTTOP
    if on_caption:
        return HTCAPTION
    return None


def _on_message(hwnd, msg, wparam, lparam):
    try:
        if msg in (WM_NCHITTEST, WM_NCMOUSEMOVE, WM_NCMOUSELEAVE,
                   WM_NCLBUTTONDOWN, WM_NCLBUTTONUP, WM_NCLBUTTONDBLCLK):
            _user32, dwmapi = _win32()
            handled = ctypes.c_ssize_t()
            if dwmapi.DwmDefWindowProc(hwnd, msg, wparam, lparam, ctypes.byref(handled)):
                if msg != WM_NCHITTEST or handled.value not in (0, 1):
                    return handled.value
        if msg == WM_ENTERSIZEMOVE:
            _state["sizing"] = True
        elif msg == WM_EXITSIZEMOVE:
            _state["sizing"] = False
        if msg == WM_NCCALCSIZE and wparam and lparam:
            return _adjust_client(hwnd, lparam)
        if msg == WM_WINDOWPOSCHANGING and lparam:
            _cancel_frame_growth(hwnd, lparam)
        if msg == WM_NCHITTEST and lparam:
            hit = _hit_test(hwnd, lparam)
            if hit is not None:
                return hit
        return _call_previous(hwnd, msg, wparam, lparam)
    except Exception:
        try:
            return _call_previous(hwnd, msg, wparam, lparam)
        except Exception:
            return 0


def _on_caption_child_message(hwnd, msg, wparam, lparam):
    if msg == WM_NCHITTEST:
        user32, _dwm = _win32()
        point = _client_point(user32, ctypes.c_void_p(_hwnd_key(hwnd)), lparam)
        if 0 <= point.y < _state["caption"]:
            return HTTRANSPARENT
    return _call_previous(hwnd, msg, wparam, lparam)


def _install_proc(hwnd, handler):
    key = _hwnd_key(hwnd)
    if key in _state["procs"]:
        return
    user32, _dwm = _win32()
    previous = _hwnd_key(user32.GetWindowLongPtrW(ctypes.c_void_p(key), -4))
    if not previous:
        return
    callback = ctypes.WINFUNCTYPE(
        ctypes.c_ssize_t, ctypes.c_void_p, ctypes.c_uint, ctypes.c_ssize_t, ctypes.c_ssize_t
    )(handler)
    address = ctypes.cast(callback, ctypes.c_void_p).value
    if not address:
        return
    _state["procs"][key] = (callback, previous)
    user32.SetWindowLongPtrW(ctypes.c_void_p(key), -4, address)


def paint(root, caption, mode):
    """Color the system caption. On Windows, fold that row into the client."""
    _titlebar(root, mode)
    if os.name != "nt":
        return
    try:
        hwnd = int(root.wm_frame(), 0)
        client = root.winfo_id()
    except (AttributeError, ValueError, Exception):
        return
    # Tk can report the client itself before it creates the Windows wrapper.
    if not hwnd or hwnd == client:
        return
    try:
        user32, dwmapi = _win32()
        _install_proc(hwnd, _on_message)
        # The caption background and Tk client otherwise receive the mouse before the system frame.
        _install_proc(client, _on_caption_child_message)
        _install_proc(caption.winfo_id(), _on_caption_child_message)
        height = _state["caption"] or caption_row_height(root)
        dwmapi.DwmExtendFrameIntoClientArea(
            ctypes.c_void_p(hwnd), ctypes.byref(_MARGINS(0, 0, height, 0)))
        if _state["framed"] != hwnd:
            # SWP_NOSIZE | SWP_NOMOVE | SWP_NOZORDER | SWP_NOACTIVATE | SWP_FRAMECHANGED
            user32.SetWindowPos(ctypes.c_void_p(hwnd), None, 0, 0, 0, 0, 0x0037)
            user32.InvalidateRect(ctypes.c_void_p(hwnd), None, True)
            _state["framed"] = hwnd
    except (OSError, AttributeError):
        return
