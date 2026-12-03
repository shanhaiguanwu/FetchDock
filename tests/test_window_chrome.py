"""The overall progress bar stays one open-ended stadium."""
import unittest

from fetchdock.caption_menu import MENU_CHROMA, menu_plate_rows
from fetchdock.gui import progress_bar_rows
from fetchdock.native_chrome import client_edges, without_frame_growth

BG = "#242424"
FG = "#FFFFF0"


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


class ClientEdgeTests(unittest.TestCase):
    def test_restored_client_fills_the_window(self):
        self.assertEqual(client_edges(10, 20, 400, 300, False, 8), (10, 20, 400, 300))

    def test_zoomed_client_stays_inside_the_frame(self):
        self.assertEqual(client_edges(0, 0, 800, 600, True, 8), (8, 8, 792, 592))

    def test_frame_growth_is_cancelled_only_when_it_is_exactly_the_border(self):
        self.assertEqual(without_frame_growth(1296, 887, 1280, 840, 16, 47), (1280, 840))
        self.assertEqual(without_frame_growth(1400, 900, 1200, 800, 16, 47), (1400, 900))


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


class MenuPlateTests(unittest.TestCase):
    def test_corners_fall_outside_the_ivory_stroke(self):
        fill, border = "#242424", "#FFFFF0"
        rows = menu_plate_rows(120, 72, 12, fill, border, MENU_CHROMA)
        self.assertEqual(rows[0][0], MENU_CHROMA)
        self.assertEqual(rows[0][-1], MENU_CHROMA)
        self.assertEqual(rows[-1][0], MENU_CHROMA)
        self.assertEqual(rows[-1][-1], MENU_CHROMA)
        self.assertEqual(rows[1][1], MENU_CHROMA)
        mid = len(rows[0]) // 2
        self.assertEqual(rows[0][mid], border)
        self.assertEqual(rows[len(rows) // 2][mid], fill)
        self.assertNotEqual(rows[0][0], border)
