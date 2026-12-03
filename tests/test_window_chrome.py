"""Native caption bits and the overall progress bar's open ends."""
import unittest
from unittest.mock import patch

import ctypes

from fetchdock.gui import (
    HTCAPTION, WM_NCLBUTTONDOWN, _POINT, _RECT, DownloaderApp, _native_drag,
    caption_drag_lparam, progress_bar_rows, restored_client_top, without_native_caption)

BG = "#242424"
FG = "#FFFFF0"

WS_CAPTION = 0x00C00000
WS_THICKFRAME = 0x00040000
WS_MINIMIZEBOX = 0x00020000
WS_MAXIMIZEBOX = 0x00010000
WS_SYSMENU = 0x00080000
# WS_OVERLAPPEDWINDOW without WS_OVERLAPPED (0): caption, menu, thick frame, min, max.
WS_OVERLAPPEDWINDOW = WS_CAPTION | WS_SYSMENU | WS_THICKFRAME | WS_MINIMIZEBOX | WS_MAXIMIZEBOX


class CaptionStyleTests(unittest.TestCase):
    def test_caption_bit_is_cleared_and_window_controls_stay(self):
        style = WS_OVERLAPPEDWINDOW | 0x10000000
        updated = without_native_caption(style)
        self.assertEqual(updated & WS_CAPTION, 0)
        self.assertEqual(updated & WS_THICKFRAME, WS_THICKFRAME)
        self.assertEqual(updated & WS_MINIMIZEBOX, WS_MINIMIZEBOX)
        self.assertEqual(updated & WS_MAXIMIZEBOX, WS_MAXIMIZEBOX)
        self.assertEqual(updated & WS_SYSMENU, WS_SYSMENU)
        self.assertEqual(without_native_caption(updated), updated)

    def test_sign_extended_style_drops_caption_without_touching_other_bits(self):
        # GetWindowLongPtr sign-extends a 32-bit style. Bit 31 is WS_POPUP.
        style = -2147483648 | WS_OVERLAPPEDWINDOW
        updated = without_native_caption(style)
        self.assertEqual(updated & WS_CAPTION, 0)
        self.assertEqual(updated & 0x80000000, 0x80000000)
        self.assertEqual(updated & WS_THICKFRAME, WS_THICKFRAME)
        self.assertLess(updated, 0x100000000)


class FrameDragTests(unittest.TestCase):
    def test_restored_client_reaches_the_window_top(self):
        self.assertEqual(restored_client_top(10, 16, False), 10)
        self.assertEqual(restored_client_top(10, 16, True), 16)
        buf = (ctypes.c_long * 4)(1, 40, 100, 80)
        rect = _RECT.from_address(ctypes.addressof(buf))
        rect.top = restored_client_top(8, rect.top, False)
        self.assertEqual(buf[1], 8)
        rect.top = restored_client_top(8, 40, True)
        self.assertEqual(buf[1], 40)

    def test_windows_drag_uses_the_system_move(self):
        self.assertEqual((WM_NCLBUTTONDOWN, HTCAPTION), (0x00A1, 2))
        self.assertEqual(caption_drag_lparam(12, 34) & 0xFFFFFFFF, (34 << 16) | 12)

    def test_drag_is_posted_so_the_click_handler_can_return(self):
        calls = []

        class User:
            def ReleaseCapture(self):
                calls.append("release")

            def GetCursorPos(self, point):
                ctypes.cast(point, ctypes.POINTER(_POINT)).contents.x = 12
                ctypes.cast(point, ctypes.POINTER(_POINT)).contents.y = 34
                return 1

            def PostMessageW(self, hwnd, msg, wparam, lparam):
                calls.append((int(msg), int(wparam), int(lparam) & 0xFFFFFFFF))
                return 1

            def SendMessageW(self, *args):
                raise AssertionError("SendMessage runs the move loop inside the Tk click")

        app = type("App", (), {"wm_frame": lambda self: "0x20"})()
        with patch("fetchdock.gui._user32", return_value=User()):
            self.assertTrue(_native_drag(app))
        self.assertEqual(calls, ["release", (WM_NCLBUTTONDOWN, HTCAPTION, (34 << 16) | 12)])

    def test_windows_motion_does_not_repaint_a_trail(self):
        calls = []
        app = type("App", (), {})()
        app._drag_origin = None
        app.geometry = lambda *args: calls.append(args)
        with patch("fetchdock.gui.os.name", "nt"):
            DownloaderApp._drag_window(app, None)
        self.assertEqual(calls, [])

    def test_other_platforms_still_drag_by_geometry(self):
        calls = []
        app = type("App", (), {})()
        app._drag_origin = (5, 7, 20, 30)
        app.geometry = lambda spec: calls.append(spec)
        event = type("Event", (), {"x_root": 15, "y_root": 27})()
        with patch("fetchdock.gui.os.name", "posix"):
            DownloaderApp._drag_window(app, event)
        self.assertEqual(calls, ["+30+50"])


def _open_slot(row, background, foreground):
    """Pixels of background after the outer right border, before the next ivory pixel."""
    x = len(row) - 1
    while x >= 0 and row[x] == background:
        x -= 1
    if x < 0 or row[x] != foreground:
        return 0
    x -= 1
    hole = 0
    while x >= 0 and row[x] == background:
        hole += 1
        x -= 1
    return hole if x >= 0 and row[x] == foreground else hole


class ProgressBarTests(unittest.TestCase):
    def test_partial_end_is_open_and_corners_are_rounded(self):
        rows = progress_bar_rows(96, 8, 0.62, BG, FG)
        self.assertEqual(len(rows), 8)
        self.assertEqual(rows[0][0], BG)
        self.assertEqual(rows[0][-1], BG)
        self.assertEqual(rows[-1][0], BG)
        self.assertEqual(rows[-1][-1], BG)
        # The old cap was a closed ring: a few dark pixels, then another ivory edge.
        self.assertGreater(_open_slot(rows[3], BG, FG), 8)
        self.assertGreater(_open_slot(rows[4], BG, FG), 8)

    def test_full_bar_is_solid_inside_the_rounded_ends(self):
        rows = progress_bar_rows(64, 8, 1, BG, FG)
        for row in rows[2:6]:
            self.assertNotIn(BG, row)
        self.assertEqual(rows[0][0], BG)
        self.assertEqual(rows[0][-1], BG)

    def test_empty_track_keeps_an_open_outline(self):
        rows = progress_bar_rows(64, 8, 0, BG, FG)
        self.assertGreater(_open_slot(rows[4], BG, FG), 8)
        self.assertTrue(any(color == FG for color in rows[4]))
