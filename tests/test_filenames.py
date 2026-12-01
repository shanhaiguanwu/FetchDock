"""文件名安全处理：非法字符、保留设备名、结尾点、长度、双扩展名、重名避让。"""
import os
import tempfile
import unittest
from pathlib import Path

from fetchdock.downloader import (MAX_FILENAME_LENGTH, infer_filename, sanitize_filename,
                        split_stem_ext, unique_filename)


class SanitizeTests(unittest.TestCase):
    def test_illegal_characters_and_separators_become_underscores(self):
        self.assertEqual(sanitize_filename('a<b>c:d"e/f\\g|h?i*j'), "a_b_c_d_e_f_g_h_i_j")
        self.assertEqual(sanitize_filename("line1\nline2\t"), "line1_line2")

    def test_trailing_dots_and_spaces_are_stripped(self):
        self.assertEqual(sanitize_filename("report.pdf.  "), "report.pdf")
        self.assertEqual(sanitize_filename("  spaced name .zip..."), "spaced name .zip")
        self.assertEqual(sanitize_filename("..."), "")
        self.assertEqual(sanitize_filename(". . ."), "")

    def test_dot_and_dotdot_are_rejected(self):
        self.assertEqual(sanitize_filename("."), "")
        self.assertEqual(sanitize_filename(".."), "")
        self.assertEqual(sanitize_filename(""), "")
        self.assertEqual(sanitize_filename(None), "")
        # 路径分隔符已被替换，不会产生目录穿越
        self.assertEqual(sanitize_filename("../../etc/passwd"), ".._.._etc_passwd")

    def test_windows_reserved_device_names_get_prefix(self):
        for name in ("CON", "nul.txt", "AUX", "com1", "LPT9.log", "PrN.tar.gz",
                     "AUX.backup.zip", "COM¹.log", "LPT² .archive.zip", "CONIN$.txt"):
            with self.subTest(name=name):
                self.assertTrue(sanitize_filename(name).startswith("_"))
        self.assertEqual(sanitize_filename("CON.txt"), "_CON.txt")
        self.assertEqual(sanitize_filename("console.txt"), "console.txt")
        self.assertEqual(sanitize_filename("CONfigure"), "CONfigure")

    def test_length_is_capped_keeping_extension(self):
        stem = "x" * 300
        name = sanitize_filename(stem + ".bin")
        self.assertEqual(len(name), MAX_FILENAME_LENGTH)
        self.assertTrue(name.endswith(".bin"))

        name = sanitize_filename("y" * 400 + ".tar.gz")
        self.assertEqual(len(name), MAX_FILENAME_LENGTH)
        self.assertTrue(name.endswith(".tar.gz"))

        # 没有扩展名时直接截断
        name = sanitize_filename("z" * 500)
        self.assertEqual(len(name), MAX_FILENAME_LENGTH)

        # 扩展名本身比上限还长：放弃扩展名，只保留原主体
        name = sanitize_filename("a" * 10 + "." + "e" * 300)
        self.assertEqual(name, "a" * 10)

    def test_short_names_are_untouched(self):
        for name in ("model.safetensors", "README", "v1.2.3-release.zip",
                     ".hidden", "中文 文件名.pdf", "FetchDock-2.0.4-windows-x64-setup.exe"):
            with self.subTest(name=name):
                self.assertEqual(sanitize_filename(name), name)


class SplitStemExtTests(unittest.TestCase):
    def test_double_extensions_are_kept_together(self):
        self.assertEqual(split_stem_ext("archive.tar.gz"), ("archive", ".tar.gz"))
        self.assertEqual(split_stem_ext("dump.sql.bz2"), ("dump", ".sql.bz2"))
        self.assertEqual(split_stem_ext("weights.bin.zst"), ("weights", ".bin.zst"))

    def test_single_extension_and_dotfiles(self):
        self.assertEqual(split_stem_ext("file.bin"), ("file", ".bin"))
        self.assertEqual(split_stem_ext(".gitignore"), (".gitignore", ""))
        self.assertEqual(split_stem_ext("noext"), ("noext", ""))
        # 四个字符以上的中段不视为双扩展名的一部分
        self.assertEqual(split_stem_ext("a.model.gz"), ("a.model", ".gz"))


class InferFilenameTests(unittest.TestCase):
    def test_content_disposition_wins_over_url(self):
        self.assertEqual(infer_filename("https://x.test/dir/name.bin",
                                        'attachment; filename="other.bin"'), "other.bin")
        self.assertEqual(infer_filename("https://x.test/dir/name.bin",
                                        "attachment; filename*=UTF-8''%E6%A8%A1%E5%9E%8B.bin"), "模型.bin")

    def test_url_path_is_decoded_and_sanitized(self):
        self.assertEqual(infer_filename("https://x.test/a/b/%E8%A7%86%E9%A2%91.mp4?x=1"), "视频.mp4")
        self.assertEqual(infer_filename("https://x.test/a/b/CON.mp4"), "_CON.mp4")
        self.assertEqual(infer_filename("https://x.test/a/b/trail...mp4."), "trail...mp4".rstrip("."))

    def test_fallback_when_nothing_usable(self):
        self.assertEqual(infer_filename("https://x.test/"), "download")
        self.assertEqual(infer_filename("https://x.test/.."), "download")
        self.assertEqual(infer_filename("https://x.test/."), "download")
        self.assertEqual(infer_filename("https://x.test/a/", cd='filename="..."'), "download")
        self.assertEqual(infer_filename("https://x.test/", fallback="fallback.bin"), "fallback.bin")


class UniqueFilenameTests(unittest.TestCase):
    def test_appends_counter_before_extension(self):
        with tempfile.TemporaryDirectory() as directory:
            Path(directory, "a.bin").write_bytes(b"1")
            self.assertEqual(unique_filename(directory, "a.bin"), "a (1).bin")
            Path(directory, "a (1).bin").write_bytes(b"2")
            self.assertEqual(unique_filename(directory, "a.bin"), "a (2).bin")
            self.assertEqual(unique_filename(directory, "b.bin"), "b.bin")

    def test_keeps_double_extension_together(self):
        with tempfile.TemporaryDirectory() as directory:
            Path(directory, "archive.tar.gz").write_bytes(b"1")
            self.assertEqual(unique_filename(directory, "archive.tar.gz"), "archive (1).tar.gz")

    def test_dotfile_counter_goes_before_extension(self):
        with tempfile.TemporaryDirectory() as directory:
            Path(directory, ".hidden").write_bytes(b"1")
            self.assertEqual(unique_filename(directory, ".hidden"), ".hidden (1)")


class DiskLevelTests(unittest.TestCase):
    """清洗后的名字必须真的能在 Windows 上创建文件。"""

    def test_sanitized_names_can_be_created(self):
        hostile = ["CON", "NUL.bin", "..", "a/b\\c", "trailing...", "x" * 300 + ".bin",
                   "a<b>|c?.txt", "  ", ".tar.gz"]
        with tempfile.TemporaryDirectory() as directory:
            for raw in hostile:
                with self.subTest(raw=raw[:20]):
                    name = sanitize_filename(raw) or "download"
                    path = Path(directory, name)
                    path.write_bytes(b"data")
                    self.assertEqual(os.path.basename(str(path)), name)
                    self.assertEqual(path.read_bytes(), b"data")
                    path.unlink()


if __name__ == "__main__":
    unittest.main()
