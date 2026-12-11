import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from fetchdock.batch_import import preview_batch
from fetchdock.download_history import DownloadHistory
from fetchdock.downloader import MAX_FILENAME_LENGTH, sanitize_filename
from fetchdock.gui import detect_kind


class BatchImportTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name)
        self.history = DownloadHistory(self.folder / "data" / "history.sqlite3")

    def preview(self, text, tasks=()):
        return preview_batch(text, str(self.folder), tasks, self.history, detect_kind)

    def test_preview_ignores_blank_lines_and_preserves_link_order_and_queries(self):
        rows = self.preview(" https://example.test/files/你好.zip?sig=AbC \r\n\r\nbad link\n"
                            "https://user:pass@example.test/secret\nhttps://example.test/movie.m3u8")
        self.assertEqual([row.line for row in rows], [1, 3, 4, 5])
        self.assertEqual(rows[0].url, "https://example.test/files/你好.zip?sig=AbC")
        self.assertEqual(rows[0].filename, "你好.zip")
        self.assertTrue(rows[0].can_add)
        self.assertEqual(rows[1].notices, ("地址无效",))
        self.assertFalse(rows[2].can_add)
        self.assertEqual((rows[3].kind, rows[3].filename), ("hls", "movie.mp4"))

    def test_active_links_are_flagged_and_signed_queries_are_not_collapsed(self):
        task = SimpleNamespace(url="https://cdn.example.test/report.zip?sig=one",
                               source_url="https://EXAMPLE.test/report.zip?sig=one",
                               state="paused", output_dir=self.folder, filename="report.zip")
        rows = self.preview("https://example.test/report.zip?sig=one#fragment\n"
                            "https://example.test/report.zip?sig=two\n"
                            "https://EXAMPLE.test/report.zip?sig=two#another", [task])
        self.assertEqual(rows[0].notices, ("队列已有",))
        self.assertFalse(rows[0].can_add)
        self.assertEqual((rows[1].notices, rows[1].filename), (("队列同名",), "report (1).zip"))
        self.assertTrue(rows[1].can_add)
        self.assertIn("本批重复", rows[2].notices)
        self.assertFalse(rows[2].can_add)

    def test_history_same_name_is_selectable_and_preserves_existing_files(self):
        (self.folder / "Model.TAR.GZ").write_bytes(b"completed")
        (self.folder / "model (1).tar.gz.tdm.part").write_bytes(b"checkpoint")
        (self.folder / "model (2).tar.gz.part.0").write_bytes(b"legacy")
        self.history.add([("MODEL.TAR.GZ", str(self.folder), None, 1)])
        rows = self.preview("https://example.test/one/model.tar.gz\n"
                            "https://example.test/two/model.tar.gz\n"
                            "https://example.test/model.tar.gz.txt")
        self.assertEqual(rows[0].notices, ("历史同名",))
        self.assertEqual(rows[1].notices, ("本批同名", "历史同名"))
        self.assertEqual(rows[2].notices, ())
        self.assertEqual([row.filename for row in rows],
                         ["model (3).tar.gz", "model (4).tar.gz", "model.tar.gz.txt"])
        self.assertTrue(all(row.can_add for row in rows))
        self.assertEqual((self.folder / "Model.TAR.GZ").read_bytes(), b"completed")
        self.assertEqual((self.folder / "model (1).tar.gz.tdm.part").read_bytes(), b"checkpoint")

    def test_long_names_keep_the_disambiguating_suffix_after_sanitizing(self):
        name = "a" * MAX_FILENAME_LENGTH + ".zip"
        first, second = self.preview(f"https://example.test/one/{name}\nhttps://example.test/two/{name}")
        self.assertNotEqual(first.filename, second.filename)
        self.assertTrue(second.filename.endswith(" (1).zip"))
        self.assertEqual(sanitize_filename(second.filename), second.filename)

    def test_names_do_not_share_a_checkpoint_path_in_the_same_batch(self):
        first, second = self.preview("https://example.test/archive.zip\n"
                                     "https://example.test/archive.zip.tdm.part")
        self.assertEqual(first.filename, "archive.zip")
        self.assertNotEqual(second.filename, "archive.zip.tdm.part")
        first, second = self.preview("https://example.test/archive.zip.tdm.json\n"
                                     "https://example.test/archive.zip")
        self.assertEqual(first.filename, "archive.zip.tdm.json")
        self.assertEqual(second.filename, "archive (1).zip")
