import tempfile
import unittest
from pathlib import Path

from fetchdock.download_history import DownloadHistory


class DownloadHistoryTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.folder = Path(directory.name)
        self.database = self.folder / "history.sqlite3"

    def test_completed_records_survive_reopening_and_list_newest_first(self):
        history = DownloadHistory(self.database)
        self.assertEqual(history.search(""), [])
        for index, filename in enumerate(("first.txt", "second.txt"), start=1):
            history.add([(filename, str(self.folder), str(self.folder / filename), index)])

        records = DownloadHistory(self.database).search("")
        self.assertEqual([row[1] for row in records], ["second.txt", "first.txt"])
        self.assertEqual(records[0][2:4], (str(self.folder), str(self.folder / "second.txt")))

    def test_filename_search_is_case_insensitive_and_treats_symbols_as_text(self):
        history = DownloadHistory(self.database)
        history.add([
            ("模型-Ä_[100%].zip", str(self.folder), None, 1),
            ("报告-100.txt", str(self.folder), None, 2),
        ])
        self.assertEqual([row[1] for row in history.search("  ä_[100%] ")], ["模型-Ä_[100%].zip"])
        self.assertEqual([row[1] for row in history.search("报告")], ["报告-100.txt"])
        self.assertEqual(history.search("缺失"), [])
