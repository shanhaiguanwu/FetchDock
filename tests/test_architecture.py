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
    "hls_downloader.py": 500,
    "dash_downloader.py": 550,
    "video_downloader.py": 350,
    "task_factory.py": 100,
    "ui/__init__.py": 50,
    "ui/bridge_coordinator.py": 600,
    "ui/common.py": 50,
    "ui/detail_panel.py": 300,
    "ui/dialogs.py": 150,
    "ui/mirror_panel.py": 300,
    "ui/presenter.py": 250,
    "ui/proxy_settings.py": 350,
    "ui/queue_interactions.py": 350,
    "ui/queue_page.py": 500,
    "ui/shapes.py": 150,
    "ui/sidebar.py": 250,
    "ui/task_queue.py": 650,
    "ui/theme_tokens.py": 150,
    "ui/update_controller.py": 250,
    "ui/widgets.py": 500,
}
FORBIDDEN_DOMAIN_IMPORTS = {
    "gui", "ui", "ui_theme", "settings_pages", "batch_import",
    "download_history", "queue_table", "window_frame",
}
DOWNLOAD_DOMAIN = (
    "downloader.py", "hls_downloader.py", "dash_downloader.py",
    "video_downloader.py", "task_factory.py",
)


def _imported_modules(tree):
    found = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                found.append(alias.name)
        elif isinstance(node, ast.ImportFrom):
            module = node.module or ""
            if node.level == 0 and module == "fetchdock":
                for alias in node.names:
                    found.append("fetchdock." + alias.name)
            elif module:
                found.append(module)
            else:
                for alias in node.names:
                    found.append(alias.name)
    return found


def _is_forbidden_ui(module):
    parts = [part for part in module.split(".") if part]
    if not parts:
        return False
    if parts[0] == "fetchdock":
        head = parts[1] if len(parts) > 1 else ""
    else:
        head = parts[0]
    return head in FORBIDDEN_DOMAIN_IMPORTS


def _is_theme_facade(module):
    parts = [part for part in module.split(".") if part]
    if not parts:
        return False
    if parts[0] == "fetchdock":
        return len(parts) > 1 and parts[1] == "ui_theme"
    return parts[0] == "ui_theme"


def _download_domain_paths():
    paths = sorted((FETCHDOCK / "download").glob("*.py"))
    paths.extend(FETCHDOCK / name for name in DOWNLOAD_DOMAIN)
    return paths


class ArchitectureTests(unittest.TestCase):
    def test_large_modules_stay_within_budget(self):
        for relative, limit in LINE_LIMITS.items():
            path = FETCHDOCK / relative
            count = len(path.read_text(encoding="utf-8").splitlines())
            self.assertLessEqual(count, limit, "%s grew to %d lines" % (relative, count))

    def test_download_domain_does_not_import_ui(self):
        for path in _download_domain_paths():
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
            for module in _imported_modules(tree):
                self.assertFalse(
                    _is_forbidden_ui(module),
                    "%s imports UI module %s" % (path.name, module))

    def test_guard_sees_absolute_ui_imports(self):
        tree = ast.parse(
            "import fetchdock.gui\n"
            "from fetchdock.ui import widgets\n"
            "from fetchdock import ui_theme\n"
            "from ..ui_theme import Theme\n")
        flagged = [name for name in _imported_modules(tree) if _is_forbidden_ui(name)]
        self.assertIn("fetchdock.gui", flagged)
        self.assertIn("fetchdock.ui", flagged)
        self.assertIn("fetchdock.ui_theme", flagged)
        self.assertIn("ui_theme", flagged)

    def test_ui_package_does_not_import_theme_facade(self):
        for path in sorted((FETCHDOCK / "ui").glob("*.py")):
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
            for module in _imported_modules(tree):
                self.assertFalse(
                    _is_theme_facade(module),
                    "%s imports theme facade %s" % (path.name, module))

    def test_compatibility_facades_keep_public_exports(self):
        from fetchdock import downloader, gui, ui_theme

        for name in ("DownloadTask", "http_open", "DEFAULT_UA", "infer_filename",
                     "sanitize_filename", "MAX_FILENAME_LENGTH", "DATA_SUFFIX",
                     "META_VERSION", "make_command_refresh", "valid_download_url",
                     "AntiBotBlockedError", "PartialDownloadError", "CancelledError"):
            self.assertTrue(hasattr(downloader, name), "downloader." + name)
        for method in ("attempt_token", "has_parts", "prepare_for_restart",
                       "persistence_snapshot", "restore_transfer_mode",
                       "has_live_worker", "replace_url", "switch_source",
                       "checkpoint_bytes", "set_thread_limit"):
            self.assertTrue(hasattr(downloader.DownloadTask, method),
                            "DownloadTask." + method)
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
