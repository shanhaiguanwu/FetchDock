"""Architecture guardrails for the desktop facade and download domain."""
import ast
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
FETCHDOCK = ROOT / "fetchdock"
LINE_LIMITS = {
    "gui.py": 1200,
    "downloader.py": 500,
    "ui_theme.py": 80,
}
FORBIDDEN_DOMAIN_IMPORTS = {
    "gui", "ui", "ui_theme", "settings_pages", "batch_import",
    "download_history", "queue_table", "window_frame",
}


def _imported_modules(tree):
    found = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                found.add(alias.name)
        elif isinstance(node, ast.ImportFrom):
            module = node.module or ""
            if node.level == 0:
                found.add(module)
            elif node.level == 1:
                found.add(module)
            elif node.level >= 2:
                if module:
                    found.add(module)
                for alias in node.names:
                    found.add(alias.name)
    return found


class ArchitectureTests(unittest.TestCase):
    def test_large_modules_stay_within_budget(self):
        for relative, limit in LINE_LIMITS.items():
            path = FETCHDOCK / relative
            count = len(path.read_text(encoding="utf-8").splitlines())
            self.assertLessEqual(count, limit, "%s grew to %d lines" % (relative, count))

    def test_download_domain_does_not_import_ui(self):
        for path in sorted((FETCHDOCK / "download").glob("*.py")):
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
            for module in _imported_modules(tree):
                head = module.split(".", 1)[0]
                self.assertNotIn(head, FORBIDDEN_DOMAIN_IMPORTS,
                                 "%s imports UI module %s" % (path.name, module))

    def test_compatibility_facades_keep_public_exports(self):
        from fetchdock import downloader, gui, ui_theme

        for name in ("DownloadTask", "http_open", "DEFAULT_UA", "infer_filename",
                     "sanitize_filename", "MAX_FILENAME_LENGTH", "DATA_SUFFIX",
                     "META_VERSION", "make_command_refresh", "valid_download_url",
                     "AntiBotBlockedError", "PartialDownloadError", "CancelledError"):
            self.assertTrue(hasattr(downloader, name), "downloader." + name)
        for name in ("DownloaderApp", "detect_kind", "load_config", "save_config",
                     "load_tasks", "save_tasks", "APP_DATA_DIR", "CONFIG_PATH",
                     "TASKS_PATH", "STATE_CN", "human_size", "human_eta",
                     "state_label", "in_progress"):
            self.assertTrue(hasattr(gui, name), "gui." + name)
        for name in ("Theme", "mix", "rounded_rows", "progress_rows", "draw_pill",
                     "draw_progress", "image_from_rows", "wrap_text", "apply_theme",
                     "style_tree", "Scrollbar", "TextPrompt", "AlertDialog",
                     "ask_yes_no", "show_message", "sync_titlebar", "_titlebar",
                     "FONTS", "THEME_LABELS", "TOKENS", "PALETTES", "HEADING_HEIGHT"):
            self.assertTrue(hasattr(ui_theme, name), "ui_theme." + name)


if __name__ == "__main__":
    unittest.main()
