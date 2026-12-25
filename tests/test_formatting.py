"""Direct unit tests for fetchdock.formatting."""
import unittest

from fetchdock import formatting


class FormattingTests(unittest.TestCase):
    def test_state_labels_cover_known_states_and_unknown_fallback(self):
        expected = {
            "idle": "空闲", "probing": "探测中", "running": "下载中",
            "paused": "已暂停", "merging": "合并中", "done": "已完成",
            "queued": "排队中", "expired": "源已过期", "error": "失败",
            "cancelled": "已取消",
        }
        self.assertEqual(formatting.STATE_CN, expected)
        for state, label in expected.items():
            self.assertEqual(formatting.state_label(state), label)
        self.assertEqual(formatting.state_label("custom"), "custom")
        self.assertIsNone(formatting.state_label(None))

    def test_in_progress_only_includes_active_transfer_states(self):
        for state in ("probing", "running", "merging"):
            self.assertTrue(formatting.in_progress(state), state)
        for state in ("idle", "paused", "done", "queued", "error", "expired",
                      "cancelled", "", None):
            self.assertFalse(formatting.in_progress(state), repr(state))

    def test_human_size_boundaries_and_invalid_values(self):
        cases = [
            (0, "0.0 B"),
            (1, "1.0 B"),
            (512, "512.0 B"),
            (1023, "1023.0 B"),
            (1024, "1.0 KB"),
            (1536, "1.5 KB"),
            (1024 ** 2, "1.0 MB"),
            (1024 ** 3, "1.0 GB"),
            (1024 ** 4, "1.0 TB"),
            (1024 ** 5, "1024.0 TB"),
            ("2048", "2.0 KB"),
            (0.5, "0.5 B"),
            (-2048, "-2048.0 B"),
        ]
        for value, expected in cases:
            with self.subTest(value=value):
                self.assertEqual(formatting.human_size(value), expected)
        for value in (None, "not-a-number", "", object()):
            with self.subTest(value=value):
                self.assertEqual(formatting.human_size(value), "-")

    def test_human_eta_formats_seconds_minutes_and_hours(self):
        cases = [
            (None, "-"),
            (0, "00:00"),
            (5, "00:05"),
            (59, "00:59"),
            (59.9, "00:59"),
            (60, "01:00"),
            (3599, "59:59"),
            (3600, "1:00:00"),
            (3661, "1:01:01"),
            (90061, "25:01:01"),
            ("90", "01:30"),
        ]
        for value, expected in cases:
            with self.subTest(value=value):
                self.assertEqual(formatting.human_eta(value), expected)


if __name__ == "__main__":
    unittest.main()
