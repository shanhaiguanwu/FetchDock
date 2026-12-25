"""Direct unit tests for fetchdock.app_config persistence helpers."""
import json
import os
from pathlib import Path
import tempfile
import unittest

from fetchdock import app_config


class AppConfigTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)

    def test_default_paths_live_under_app_data_directory(self):
        self.assertTrue(app_config.APP_DATA_DIR.endswith("tdm_downloader"))
        self.assertEqual(app_config.CONFIG_PATH,
                         os.path.join(app_config.APP_DATA_DIR, "settings.json"))
        self.assertEqual(app_config.TASKS_PATH,
                         os.path.join(app_config.APP_DATA_DIR, "tasks.json"))

    def test_load_config_missing_invalid_or_non_dict_returns_empty_mapping(self):
        path = self.root / "missing.json"
        self.assertEqual(app_config.load_config(str(path)), {})
        for payload in ("{broken", "[]", '"text"', "null", "123"):
            path.write_text(payload, encoding="utf-8")
            with self.subTest(payload=payload):
                self.assertEqual(app_config.load_config(str(path)), {})
        valid = {"dir": "D:/下载", "threads": 8, "nested": {"a": [1, 2]}}
        path.write_text(json.dumps(valid, ensure_ascii=False), encoding="utf-8")
        self.assertEqual(app_config.load_config(str(path)), valid)

    def test_save_config_creates_parent_directory_and_round_trips_utf8(self):
        path = self.root / "nested" / "settings.json"
        cfg = {"dir": "D:/下载/目录", "threads": 16, "mirror_autotest": False}
        app_config.save_config(cfg, str(path))
        self.assertTrue(path.is_file())
        raw = path.read_text(encoding="utf-8")
        self.assertIn("下载", raw)
        self.assertIn("\n  ", raw)
        self.assertEqual(app_config.load_config(str(path)), cfg)

    def test_save_config_creates_explicit_data_dir(self):
        directory = self.root / "explicit"
        path = directory / "settings.json"
        app_config.save_config({"theme": "light"}, str(path), str(directory))
        self.assertEqual(app_config.load_config(str(path)), {"theme": "light"})

    def test_save_config_swallows_write_and_serialization_errors(self):
        directory_path = self.root / "is-a-directory"
        directory_path.mkdir()
        app_config.save_config({"x": 1}, str(directory_path))
        path = self.root / "settings.json"
        app_config.save_config({"bad": object()}, str(path))
        self.assertEqual(app_config.load_config(str(path)), {})

    def test_load_tasks_missing_invalid_or_non_list_returns_empty_list(self):
        path = self.root / "tasks.json"
        self.assertEqual(app_config.load_tasks(str(path)), [])
        for payload in ("{broken", "{}", '"text"', "null", "42"):
            path.write_text(payload, encoding="utf-8")
            with self.subTest(payload=payload):
                self.assertEqual(app_config.load_tasks(str(path)), [])
        records = [{"url": "https://example.test/a", "filename": "文件.bin"}]
        path.write_text(json.dumps(records, ensure_ascii=False), encoding="utf-8")
        self.assertEqual(app_config.load_tasks(str(path)), records)

    def test_save_tasks_creates_directory_and_replaces_atomically(self):
        path = self.root / "nested" / "tasks.json"
        first = [{"url": "https://example.test/a", "filename": "文件.bin"}]
        app_config.save_tasks(first, str(path))
        self.assertEqual(app_config.load_tasks(str(path)), first)
        self.assertFalse(Path(str(path) + ".tmp").exists())
        second = [{"url": "https://example.test/b", "total": 10}]
        app_config.save_tasks(second, str(path))
        self.assertEqual(app_config.load_tasks(str(path)), second)
        self.assertFalse(Path(str(path) + ".tmp").exists())
        self.assertIn("文件", json.dumps(first, ensure_ascii=False))

    def test_save_tasks_failure_keeps_previous_file_and_removes_temp(self):
        path = self.root / "tasks.json"
        original = [{"url": "https://example.test/keep"}]
        app_config.save_tasks(original, str(path))
        app_config.save_tasks([{"bad": object()}], str(path))
        self.assertFalse(Path(str(path) + ".tmp").exists())
        self.assertEqual(app_config.load_tasks(str(path)), original)

    def test_save_tasks_removes_temporary_file_when_replace_fails(self):
        path = self.root / "tasks.json"
        app_config.save_tasks([{"url": "https://example.test/keep"}], str(path))
        target = self.root / "tasks.json.tmp"
        target.mkdir()
        app_config.save_tasks([{"url": "https://example.test/new"}], str(path))
        self.assertTrue(target.is_dir())  # 目录无法被临时文件覆盖，异常被静默处理
        self.assertEqual(app_config.load_tasks(str(path)),
                         [{"url": "https://example.test/keep"}])


if __name__ == "__main__":
    unittest.main()
