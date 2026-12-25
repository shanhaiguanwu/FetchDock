"""续链命令默认值、拼装、失效提示与清空。"""
import inspect
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from fetchdock import app_config, cli
from fetchdock.settings_pages import (
    _sync_refresh_cmd,
    clear_refresh_cmd_field,
    pick_refresh_script,
)

ROOT = Path(__file__).resolve().parent.parent
FETCHDOCK = ROOT / "fetchdock"
DEVELOPER_PATH_MARKERS = (
    "D:/Dev/",
    "D:\\Dev\\",
    "D:/Projects/Personal",
    "D:\\Projects\\Personal",
    "D:/tools/",
    "D:\\tools\\",
    "get_new_link.py",
    "hf_link.py",
)
STALE_COMMAND = (
    '"D:/Dev/Path/Python/python.exe" '
    '"D:/Projects/Personal/多线程下载器/tools/hf_link.py"'
)


class _Var:
    def __init__(self, value=""):
        self.value = value

    def get(self):
        return self.value

    def set(self, value):
        self.value = value


class RefreshCmdConfigTests(unittest.TestCase):
    def test_default_refresh_cmd_is_empty(self):
        self.assertEqual(app_config.DEFAULT_REFRESH_CMD, "")
        self.assertEqual(app_config.refresh_cmd_from_config({}), "")
        self.assertEqual(app_config.refresh_cmd_from_config(None), "")
        self.assertEqual(app_config.refresh_cmd_from_config({"refresh_cmd": "  "}), "")
        self.assertEqual(app_config.refresh_cmd_from_config({"refresh_cmd": None}), "")
        self.assertEqual(
            inspect.signature(cli.run_cli).parameters["refresh_cmd"].default, "")
        with tempfile.TemporaryDirectory() as directory:
            missing = Path(directory) / "settings.json"
            loaded = app_config.load_config(str(missing))
        self.assertEqual(app_config.refresh_cmd_from_config(loaded), "")

    def test_shipped_sources_have_no_developer_refresh_paths(self):
        hits = []
        for path in FETCHDOCK.rglob("*.py"):
            text = path.read_text(encoding="utf-8")
            for marker in DEVELOPER_PATH_MARKERS:
                if marker in text:
                    hits.append("%s: %s" % (path.relative_to(ROOT), marker))
        self.assertEqual(hits, [])
        help_text = app_config.refresh_cmd_help_text()
        self.assertIn("python refresh_link.py", help_text)
        self.assertNotIn("D:/", help_text)
        self.assertNotIn("D:\\", help_text)

    def test_build_command_quotes_paths_with_spaces(self):
        command = app_config.build_refresh_command(
            r"C:\Program Files\tools\refresh link.py",
            interpreter=r"C:\Program Files\Python\python.exe",
        )
        self.assertEqual(
            command,
            '"C:\\Program Files\\Python\\python.exe" '
            '"C:\\Program Files\\tools\\refresh link.py"',
        )
        self.assertEqual(
            app_config.command_file_targets(command),
            [
                r"C:\Program Files\Python\python.exe",
                r"C:\Program Files\tools\refresh link.py",
            ],
        )
        self.assertEqual(
            app_config.build_refresh_command(r"C:\Program Files\refresh.ps1"),
            'powershell -NoProfile -File "C:\\Program Files\\refresh.ps1"',
        )
        self.assertEqual(
            app_config.build_refresh_command(r"C:\Program Files\refresh.bat"),
            '"C:\\Program Files\\refresh.bat"',
        )
        self.assertEqual(
            app_config.build_refresh_command(r"C:\Program Files\refresh.exe"),
            '"C:\\Program Files\\refresh.exe"',
        )
        self.assertEqual(app_config.build_refresh_command(""), "")
        self.assertEqual(app_config.build_refresh_command("   "), "")

    def test_runtime_interpreter_is_not_taken_from_a_frozen_executable(self):
        self.assertEqual(
            app_config.python_interpreter_for_refresh(
                r"D:\FetchDock\FetchDock.exe", frozen=True),
            "python",
        )
        self.assertEqual(
            app_config.python_interpreter_for_refresh(
                r"C:\Python\python.exe", frozen=False),
            r"C:\Python\python.exe",
        )

    def test_missing_script_shows_hint_and_existing_script_does_not(self):
        def exists(path):
            return path.endswith("python.exe")

        self.assertEqual(
            app_config.refresh_cmd_status(STALE_COMMAND, exists=exists),
            app_config.REFRESH_CMD_MISSING_HINT,
        )
        self.assertEqual(
            app_config.refresh_cmd_status(STALE_COMMAND, exists=lambda _path: True),
            "",
        )
        self.assertEqual(app_config.refresh_cmd_status("", exists=lambda _path: False), "")
        self.assertEqual(app_config.refresh_cmd_status("   ", exists=lambda _path: False), "")

        app = SimpleNamespace(
            refresh_cmd_var=_Var(STALE_COMMAND),
            _refresh_command="",
            refresh_cmd_hint_var=_Var(""),
        )
        _sync_refresh_cmd(app)
        self.assertEqual(app._refresh_command, STALE_COMMAND)
        self.assertEqual(app.refresh_cmd_hint_var.get(), app_config.REFRESH_CMD_MISSING_HINT)

    def test_clear_removes_command_hint_and_keeps_other_settings(self):
        original = {"proxy": "http://127.0.0.1:7897", "refresh_cmd": STALE_COMMAND}
        cleared = app_config.clear_refresh_config(original)
        self.assertEqual(original["refresh_cmd"], STALE_COMMAND)
        self.assertEqual(cleared["refresh_cmd"], "")
        self.assertEqual(cleared["proxy"], original["proxy"])
        self.assertEqual(app_config.refresh_cmd_status(cleared["refresh_cmd"]), "")

        app = SimpleNamespace(
            refresh_cmd_var=_Var(STALE_COMMAND),
            _refresh_command=STALE_COMMAND,
            refresh_cmd_hint_var=_Var(app_config.REFRESH_CMD_MISSING_HINT),
        )
        self.assertEqual(clear_refresh_cmd_field(app), "")
        self.assertEqual(app.refresh_cmd_var.get(), "")
        self.assertEqual(app._refresh_command, "")
        self.assertEqual(app.refresh_cmd_hint_var.get(), "")

    def test_pick_script_fills_quoted_command_and_cancel_keeps_current(self):
        app = SimpleNamespace(
            refresh_cmd_var=_Var("keep"),
            _refresh_command="keep",
            refresh_cmd_hint_var=_Var(""),
        )
        with patch("fetchdock.settings_pages.filedialog.askopenfilename", return_value=""):
            self.assertEqual(pick_refresh_script(app), "")
        self.assertEqual(app.refresh_cmd_var.get(), "keep")

        selected = r"C:\Program Files\refresh link.py"
        with patch("fetchdock.settings_pages.filedialog.askopenfilename", return_value=selected):
            command = pick_refresh_script(app)
        self.assertEqual(app.refresh_cmd_var.get(), command)
        self.assertIn('"C:\\Program Files\\refresh link.py"', command)
        self.assertNotIn("get_new_link.py", command)
        self.assertNotIn("hf_link.py", command)


if __name__ == "__main__":
    unittest.main()
