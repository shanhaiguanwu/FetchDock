"""Theme tokens and shapes: the parts of the redesigned UI that are pure functions."""
import unittest

from fetchdock.icons import icon_mask
from fetchdock.ui_theme import Theme, mix, progress_rows, rounded_rows


class ThemeTests(unittest.TestCase):
    def test_translucent_tokens_are_blended_on_the_surface_they_sit_on(self):
        for mode in ("light", "dark"):
            t = Theme(mode)
            self.assertEqual(t.border, mix(t.foreground, t.card, 0.10))
            self.assertEqual(t.page_border, mix(t.foreground, t.background, 0.10))
            self.assertEqual(t.ring_soft, mix(t.ring, t.card, 0.5))
            self.assertEqual(t.row_hover, mix(t.muted, t.card, 0.5))
            self.assertEqual(t.primary_hover, mix(t.primary, t.card, 0.8))

    def test_dark_theme_lifts_cards_above_the_page(self):
        dark = Theme("dark")
        self.assertNotEqual(dark.card, dark.background)
        self.assertEqual(dark.card, dark.popover)
        self.assertEqual(dark.popover_border, dark.border)

    def test_every_token_is_an_opaque_hex_color(self):
        for mode in ("light", "dark"):
            t = Theme(mode)
            for name, value in vars(t).items():
                if isinstance(value, str) and name not in ("mode",):
                    self.assertRegex(value, r"^#[0-9a-f]{6}$", "%s.%s" % (mode, name))

    def test_disabled_text_is_half_foreground(self):
        t = Theme("light")
        self.assertEqual(t.disabled_text, mix(t.foreground, t.card, 0.5))


class ShapeTests(unittest.TestCase):
    def test_icons_keep_partial_alpha_at_windows_scale_factors(self):
        for size in (16, 20, 24):
            with self.subTest(size=size):
                mask = icon_mask("pencil", size)
                self.assertEqual((len(mask), len(mask[0])), (size, size))
                self.assertTrue(any(0 < alpha < 255 for row in mask for alpha in row))

    def test_rounded_corners_blend_at_the_edge_and_keep_solid_colors(self):
        colors = {"#ffffff", "#e4e4e7", "#fafafa"}
        rows = rounded_rows(48, 48, 14, "#ffffff", "#e4e4e7", "#fafafa")
        self.assertLess(colors, {color for row in rows for color in row})

    def test_progress_caps_blend_without_painting_past_the_track(self):
        fill, track, outside = "#2563eb", "#e4e4e7", "#ffffff"
        for height in (8, 10, 12):
            empty = progress_rows(100, height, 0, track, fill, outside)
            half = progress_rows(100, height, 0.5, track, fill, outside)
            full = progress_rows(100, height, 1, track, fill, outside)
            self.assertEqual(full[0][0], outside)
            self.assertEqual(empty[height // 2][50], track)
            self.assertEqual(half[height // 2][25], fill)
            self.assertEqual(half[height // 2][75], track)
            self.assertTrue(any(color not in (fill, track, outside) for row in half for color in row))

    def test_plate_corners_fall_outside_the_border(self):
        rows = rounded_rows(48, 48, 14, "#ffffff", "#e4e4e7", "#fafafa")
        self.assertEqual(rows[0][0], "#fafafa")
        self.assertEqual(rows[0][-1], "#fafafa")
        self.assertEqual(rows[-1][0], "#fafafa")
        self.assertEqual(rows[24][0], "#e4e4e7")
        self.assertEqual(rows[24][24], "#ffffff")

    def test_focus_ring_sits_outside_the_border(self):
        rows = rounded_rows(48, 48, 12, "#ffffff", "#a1a1aa", "#fafafa", "#d4d4d8", 2)
        self.assertEqual(rows[24][0], "#d4d4d8")
        self.assertEqual(rows[24][2], "#a1a1aa")
        self.assertEqual(rows[24][4], "#ffffff")

    def test_progress_indicator_is_a_pill_inside_the_track(self):
        rows = progress_rows(80, 8, 0.5, "#27272a", "#2f6df6")
        self.assertIsNone(rows[0][0])
        filled = [x for x, color in enumerate(rows[4]) if color == "#2f6df6"]
        self.assertTrue(filled)
        self.assertLess(max(filled), 80)
        self.assertEqual(rows[4][79], "#27272a")

    def test_empty_progress_is_track_only(self):
        rows = progress_rows(80, 8, 0, "#27272a", "#2f6df6")
        self.assertEqual({color for row in rows for color in row}, {None, "#27272a"})

    def test_full_progress_fills_the_track(self):
        rows = progress_rows(80, 8, 1, "#27272a", "#2f6df6")
        self.assertEqual(rows[4][40], "#2f6df6")
        self.assertEqual(rows[4][79], "#2f6df6")


if __name__ == "__main__":
    unittest.main()
