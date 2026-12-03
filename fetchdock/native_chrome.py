"""Paint the Windows caption and the native menu bar in the app's two colors.

The caption stays the system caption. This module never removes WS_CAPTION and
never starts a move loop.
"""

import ctypes
import os

from .ui_theme import PALETTES, _titlebar

ODT_MENU = 1
ODS_SELECTED = 0x0001
ODS_DISABLED = 0x0004
ODS_CHECKED = 0x0008
WM_DRAWITEM = 0x002B
WM_MEASUREITEM = 0x002C
MIIM_FTYPE = 0x00000100
MIIM_DATA = 0x00000020
MFT_OWNERDRAW = 0x00000100
MFT_SEPARATOR = 0x00000800
MIM_BACKGROUND = 0x00000002
MIM_APPLYTOSUBMENUS = 0x80000000
DT_VCENTER = 0x0004
DT_SINGLELINE = 0x0020
DT_NOPREFIX = 0x0800
TRANSPARENT = 1

_state = {
    "items": {},
    "next": 1,
    "bg": 0x242424,
    "fg": 0x00F0FFFF,
    "dim": 0x00F0FFFF,
    "bg_brush": None,
    "fg_brush": None,
    "procs": {},
}


class _RECT(ctypes.Structure):
    _fields_ = [("left", ctypes.c_long), ("top", ctypes.c_long),
                ("right", ctypes.c_long), ("bottom", ctypes.c_long)]


class _DRAWITEM(ctypes.Structure):
    _fields_ = [
        ("CtlType", ctypes.c_uint), ("CtlID", ctypes.c_uint),
        ("itemID", ctypes.c_uint), ("itemAction", ctypes.c_uint),
        ("itemState", ctypes.c_uint), ("hwndItem", ctypes.c_void_p),
        ("hDC", ctypes.c_void_p), ("rcItem", _RECT), ("itemData", ctypes.c_void_p),
    ]


class _MEASUREITEM(ctypes.Structure):
    _fields_ = [
        ("CtlType", ctypes.c_uint), ("CtlID", ctypes.c_uint),
        ("itemID", ctypes.c_uint), ("itemWidth", ctypes.c_uint),
        ("itemHeight", ctypes.c_uint), ("itemData", ctypes.c_void_p),
    ]


class _MENUITEMINFO(ctypes.Structure):
    _fields_ = [
        ("cbSize", ctypes.c_uint), ("fMask", ctypes.c_uint),
        ("fType", ctypes.c_uint), ("fState", ctypes.c_uint),
        ("wID", ctypes.c_uint), ("hSubMenu", ctypes.c_void_p),
        ("hbmpChecked", ctypes.c_void_p), ("hbmpUnchecked", ctypes.c_void_p),
        ("dwItemData", ctypes.c_void_p), ("dwTypeData", ctypes.c_wchar_p),
        ("cch", ctypes.c_uint), ("hbmpItem", ctypes.c_void_p),
    ]


class _MENUINFO(ctypes.Structure):
    _fields_ = [
        ("cbSize", ctypes.c_uint), ("fMask", ctypes.c_uint),
        ("dwStyle", ctypes.c_uint), ("cyMax", ctypes.c_uint),
        ("hbrBack", ctypes.c_void_p), ("dwContextHelpID", ctypes.c_uint),
        ("dwMenuData", ctypes.c_void_p),
    ]


def _colorref(color):
    return int.from_bytes(bytes.fromhex(color[1:]), "little")


def _blend(foreground, background):
    def channel(index):
        return round(int(foreground[index:index + 2], 16) * 0.45
                     + int(background[index:index + 2], 16) * 0.55)
    return "#%02x%02x%02x" % (channel(1), channel(3), channel(5))


def _hwnd_key(value):
    bits = ctypes.sizeof(ctypes.c_void_p) * 8
    return int(value) & ((1 << bits) - 1)


def _user32():
    dll = getattr(_user32, "dll", None)
    if dll is not None:
        return dll
    dll = ctypes.WinDLL("user32", use_last_error=True)
    for name, restype, argtypes in (
        ("GetMenu", ctypes.c_void_p, [ctypes.c_void_p]),
        ("GetSubMenu", ctypes.c_void_p, [ctypes.c_void_p, ctypes.c_int]),
        ("GetMenuItemCount", ctypes.c_int, [ctypes.c_void_p]),
        ("GetMenuItemInfoW", ctypes.c_int, [ctypes.c_void_p, ctypes.c_uint, ctypes.c_int, ctypes.c_void_p]),
        ("SetMenuItemInfoW", ctypes.c_int, [ctypes.c_void_p, ctypes.c_uint, ctypes.c_int, ctypes.c_void_p]),
        ("SetMenuInfo", ctypes.c_int, [ctypes.c_void_p, ctypes.c_void_p]),
        ("DrawMenuBar", ctypes.c_int, [ctypes.c_void_p]),
        ("FillRect", ctypes.c_int, [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p]),
        ("DrawTextW", ctypes.c_int, [ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_int, ctypes.c_void_p, ctypes.c_uint]),
        ("CallWindowProcW", ctypes.c_ssize_t, [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint, ctypes.c_ssize_t, ctypes.c_ssize_t]),
        ("DefWindowProcW", ctypes.c_ssize_t, [ctypes.c_void_p, ctypes.c_uint, ctypes.c_ssize_t, ctypes.c_ssize_t]),
        ("GetWindowLongPtrW", ctypes.c_ssize_t, [ctypes.c_void_p, ctypes.c_int]),
        ("SetWindowLongPtrW", ctypes.c_ssize_t, [ctypes.c_void_p, ctypes.c_int, ctypes.c_ssize_t]),
    ):
        fn = getattr(dll, name, None)
        if fn is None and name.startswith("GetWindowLong"):
            fn = dll.GetWindowLongW
        if fn is None and name.startswith("SetWindowLong"):
            fn = dll.SetWindowLongW
        if fn is None:
            continue
        fn.restype = restype
        fn.argtypes = argtypes
        setattr(dll, name, fn)
    gdi = ctypes.WinDLL("gdi32", use_last_error=True)
    gdi.CreateSolidBrush.argtypes = [ctypes.c_uint]
    gdi.CreateSolidBrush.restype = ctypes.c_void_p
    gdi.DeleteObject.argtypes = [ctypes.c_void_p]
    gdi.DeleteObject.restype = ctypes.c_int
    gdi.CreateFontW.argtypes = [ctypes.c_int] * 13 + [ctypes.c_wchar_p]
    gdi.CreateFontW.restype = ctypes.c_void_p
    gdi.SelectObject.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
    gdi.SelectObject.restype = ctypes.c_void_p
    gdi.SetTextColor.argtypes = [ctypes.c_void_p, ctypes.c_uint]
    gdi.SetTextColor.restype = ctypes.c_uint
    gdi.SetBkMode.argtypes = [ctypes.c_void_p, ctypes.c_int]
    gdi.SetBkMode.restype = ctypes.c_int
    dll.gdi = gdi
    if not getattr(dll, "font", None):
        dll.font = gdi.CreateFontW(-16, 0, 0, 0, 400, 0, 0, 0, 1, 0, 0, 5, 0, "Microsoft YaHei UI")
    _user32.dll = dll
    return dll


def _call_previous(hwnd, msg, wparam, lparam):
    user32 = _user32()
    previous = _state["procs"].get(_hwnd_key(hwnd), (None, None))[1]
    handle = ctypes.c_void_p(_hwnd_key(hwnd))
    if previous:
        return user32.CallWindowProcW(ctypes.c_void_p(previous), handle, msg, wparam, lparam)
    return user32.DefWindowProcW(handle, msg, wparam, lparam)


def _on_message(hwnd, msg, wparam, lparam):
    try:
        if msg == WM_DRAWITEM and lparam and _draw_item(lparam):
            return 1
        if msg == WM_MEASUREITEM and lparam and _measure_item(lparam):
            return 1
        return _call_previous(hwnd, msg, wparam, lparam)
    except Exception:
        try:
            return _call_previous(hwnd, msg, wparam, lparam)
        except Exception:
            return 0


def _draw_item(lparam):
    item = _DRAWITEM.from_address(_hwnd_key(lparam))
    if item.CtlType != ODT_MENU:
        return False
    text = _state["items"].get(_hwnd_key(item.itemData), "")
    selected = bool(item.itemState & ODS_SELECTED)
    disabled = bool(item.itemState & ODS_DISABLED)
    fill = _state["fg_brush"] if selected else _state["bg_brush"]
    color = _state["bg"] if selected else (_state["dim"] if disabled else _state["fg"])
    user32 = _user32()
    user32.FillRect(item.hDC, ctypes.byref(item.rcItem), fill)
    if item.itemState & ODS_CHECKED:
        text = "✓  " + text
    user32.gdi.SetBkMode(item.hDC, TRANSPARENT)
    user32.gdi.SetTextColor(item.hDC, color)
    old = user32.gdi.SelectObject(item.hDC, user32.font) if user32.font else None
    rect = _RECT(item.rcItem.left + 12, item.rcItem.top, item.rcItem.right - 8, item.rcItem.bottom)
    user32.DrawTextW(item.hDC, text, -1, ctypes.byref(rect), DT_SINGLELINE | DT_VCENTER | DT_NOPREFIX)
    if old:
        user32.gdi.SelectObject(item.hDC, old)
    return True


def _measure_item(lparam):
    item = _MEASUREITEM.from_address(_hwnd_key(lparam))
    if item.CtlType != ODT_MENU:
        return False
    text = _state["items"].get(_hwnd_key(item.itemData), "")
    item.itemHeight = 24
    item.itemWidth = 28 + max(48, len(text) * 16)
    return True


def _install_proc(hwnd):
    key = _hwnd_key(hwnd)
    if key in _state["procs"]:
        return
    user32 = _user32()
    previous = _hwnd_key(user32.GetWindowLongPtrW(ctypes.c_void_p(key), -4))
    if not previous:
        return
    callback = ctypes.WINFUNCTYPE(
        ctypes.c_ssize_t, ctypes.c_void_p, ctypes.c_uint, ctypes.c_ssize_t, ctypes.c_ssize_t
    )(_on_message)
    address = ctypes.cast(callback, ctypes.c_void_p).value
    if not address:
        return
    _state["procs"][key] = (callback, previous)
    user32.SetWindowLongPtrW(ctypes.c_void_p(key), -4, address)


def _remember(hmenu, index, text):
    user32 = _user32()
    info = _MENUITEMINFO()
    info.cbSize = ctypes.sizeof(_MENUITEMINFO)
    info.fMask = MIIM_FTYPE | MIIM_DATA
    if not user32.GetMenuItemInfoW(hmenu, index, True, ctypes.byref(info)):
        return
    if info.fType & MFT_SEPARATOR:
        return
    key = _hwnd_key(info.dwItemData) if info.fType & MFT_OWNERDRAW and info.dwItemData else 0
    if not key or key not in _state["items"]:
        key = _state["next"]
        _state["next"] += 1
    _state["items"][key] = text
    info.fMask = MIIM_FTYPE | MIIM_DATA
    info.fType = info.fType | MFT_OWNERDRAW
    info.dwItemData = key
    user32.SetMenuItemInfoW(hmenu, index, True, ctypes.byref(info))


def _sync_menu(widget, hmenu):
    if not hmenu:
        return
    user32 = _user32()
    try:
        last = widget.index("end")
    except Exception:
        return
    if last is None:
        return
    for index in range(int(last) + 1):
        try:
            if widget.type(index) == "separator":
                continue
            label = widget.entrycget(index, "label")
        except Exception:
            continue
        _remember(hmenu, index, label)
        if widget.type(index) == "cascade":
            path = widget.entrycget(index, "menu")
            child = widget.nametowidget(path) if path else None
            _sync_menu(child, user32.GetSubMenu(hmenu, index))


def paint(root, menubar, mode):
    """Color the system caption and, on Windows, the native menu bar."""
    _titlebar(root, mode)
    background, foreground = PALETTES[mode]
    if menubar is not None:
        colors = {
            "background": background, "foreground": foreground,
            "activebackground": foreground, "activeforeground": background,
            "disabledforeground": foreground,
        }
        menus = [menubar]
        try:
            last = menubar.index("end")
        except Exception:
            last = None
        if last is not None:
            for index in range(int(last) + 1):
                try:
                    if menubar.type(index) != "cascade":
                        continue
                    menus.append(menubar.nametowidget(menubar.entrycget(index, "menu")))
                except Exception:
                    continue
        for menu in menus:
            try:
                menu.configure(**colors)
            except Exception:
                pass
    if os.name != "nt" or menubar is None:
        return
    try:
        hwnd = int(root.wm_frame(), 0)
    except (AttributeError, ValueError, Exception):
        return
    if not hwnd:
        return
    try:
        user32 = _user32()
        _install_proc(hwnd)
        hmenu = user32.GetMenu(ctypes.c_void_p(hwnd))
        if not hmenu:
            return
        _state["bg"] = _colorref(background)
        _state["fg"] = _colorref(foreground)
        _state["dim"] = _colorref(_blend(foreground, background))
        gdi = user32.gdi
        fresh = {}
        for name, color in (("bg_brush", _state["bg"]), ("fg_brush", _state["fg"])):
            fresh[name] = gdi.CreateSolidBrush(color)
        info = _MENUINFO()
        info.cbSize = ctypes.sizeof(_MENUINFO)
        info.fMask = MIM_BACKGROUND | MIM_APPLYTOSUBMENUS
        info.hbrBack = fresh["bg_brush"]
        user32.SetMenuInfo(hmenu, ctypes.byref(info))
        for name, brush in fresh.items():
            old = _state.get(name)
            _state[name] = brush
            if old:
                gdi.DeleteObject(old)
        _sync_menu(menubar, hmenu)
        user32.DrawMenuBar(ctypes.c_void_p(hwnd))
    except (OSError, AttributeError):
        return
