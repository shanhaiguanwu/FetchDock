"""The overall progress bar stays one open-ended stadium."""
import unittest

from fetchdock.gui import progress_bar_rows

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
