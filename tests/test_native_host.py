"""Unit tests for fixed extension ID, native host resilience, self-check and UI guidance."""
import base64
import hashlib
import json
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from fetchdock import native_host
from fetchdock.gui import DownloaderApp
from fetchdock.settings_pages import render_native_host_status

ROOT = Path(__file__).resolve().parent.parent


class FakeRegKey:
    def __init__(self, value):
        self.value = value

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


class NativeHostTests(unittest.TestCase):
    def test_manifest_has_valid_rsa_key_and_stable_extension_id(self):
        manifest_path = ROOT / "browser_ext" / "manifest.json"
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        key = manifest.get("key")
        self.assertIsInstance(key, str)
        der = base64.b64decode(key, validate=True)
        # 2048-bit RSA SubjectPublicKeyInfo DER is 294 bytes and starts with ASN.1 SEQUENCE (0x30).
        self.assertEqual(der[0], 0x30)
        self.assertEqual(len(der), 294)

        expected = hashlib.sha256(der).hexdigest()[:32].translate(
            str.maketrans("0123456789abcdef", "abcdefghijklmnop")
        )
        self.assertEqual(native_host.extension_id_from_key(key), expected)
        self.assertEqual(native_host.manifest_extension_id(manifest_path), expected)

        # Copying manifest into two unrelated directories must keep the exact same primary ID.
        with tempfile.TemporaryDirectory() as first, tempfile.TemporaryDirectory() as second:
            for directory in (first, second):
                ext = Path(directory) / "browser_ext"
                ext.mkdir()
                (ext / "manifest.json").write_text(json.dumps({"key": key}), encoding="utf-8")
            self.assertEqual(native_host.primary_extension_id(Path(first)), expected)
            self.assertEqual(native_host.primary_extension_id(Path(second)), expected)
            self.assertNotEqual(
                native_host.unpacked_extension_id(Path(first) / "browser_ext"),
                native_host.unpacked_extension_id(Path(second) / "browser_ext"),
            )

    def test_extension_id_from_key_rejects_invalid_values(self):
        for bad in (None, 123, "", "   ", "not-valid-base64!!!"):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                native_host.extension_id_from_key(bad)

    def test_install_prefers_fixed_key_and_merges_legacy_and_existing_origins(self):
        real_key = json.loads((ROOT / "browser_ext" / "manifest.json").read_text(encoding="utf-8"))["key"]
        fixed_id = native_host.extension_id_from_key(real_key)
        existing_id = "b" * 32
        with tempfile.TemporaryDirectory() as directory, \
                patch.object(native_host, "ROOT", Path(directory)), \
                patch("winreg.CreateKey"), patch("winreg.SetValueEx"):
            ext_dir = Path(directory) / "browser_ext"
            ext_dir.mkdir()
            (ext_dir / "manifest.json").write_text(json.dumps({"key": real_key}), encoding="utf-8")
            host_dir = Path(directory) / ".native-host"
            host_dir.mkdir()
            manifest_file = host_dir / (native_host.HOST_NAME + ".json")
            manifest_file.write_text(json.dumps({
                "allowed_origins": ["chrome-extension://%s/" % existing_id],
            }), encoding="utf-8")

            native_host.install([])
            saved = json.loads(manifest_file.read_text(encoding="utf-8"))
            legacy_id = native_host.unpacked_extension_id(ext_dir)
            self.assertIn("chrome-extension://%s/" % fixed_id, saved["allowed_origins"])
            self.assertIn("chrome-extension://%s/" % legacy_id, saved["allowed_origins"])
            self.assertIn("chrome-extension://%s/" % existing_id, saved["allowed_origins"])

    def test_install_recovers_from_corrupted_or_unreadable_old_manifest(self):
        valid_origin = "chrome-extension://%s/" % ("c" * 32)
        cases = [
            ("corrupt_json", "{not valid json", False),
            ("non_dict", '["unexpected"]', False),
            ("bad_origins_type", json.dumps({"allowed_origins": None}), False),
            ("mixed_origins", json.dumps({"allowed_origins": [123, "bad", valid_origin]}), True),
        ]
        for label, content, keep_valid in cases:
            with self.subTest(case=label), tempfile.TemporaryDirectory() as directory, \
                    patch.object(native_host, "ROOT", Path(directory)), \
                    patch("winreg.CreateKey"), patch("winreg.SetValueEx"):
                host_dir = Path(directory) / ".native-host"
                host_dir.mkdir()
                manifest_file = host_dir / (native_host.HOST_NAME + ".json")
                manifest_file.write_text(content, encoding="utf-8")
                native_host.install(["a" * 32])
                saved = json.loads(manifest_file.read_text(encoding="utf-8"))
                self.assertIn("chrome-extension://%s/" % ("a" * 32), saved["allowed_origins"])
                if keep_valid:
                    self.assertIn(valid_origin, saved["allowed_origins"])
                else:
                    self.assertEqual(saved["allowed_origins"], ["chrome-extension://%s/" % ("a" * 32)])

        # Also verify IO failure while reading old manifest falls back safely.
        with tempfile.TemporaryDirectory() as directory, \
                patch.object(native_host, "ROOT", Path(directory)), \
                patch("winreg.CreateKey"), patch("winreg.SetValueEx"):
            host_dir = Path(directory) / ".native-host"
            host_dir.mkdir()
            manifest_file = host_dir / (native_host.HOST_NAME + ".json")
            manifest_file.write_text("{}", encoding="utf-8")
            real_read_text = Path.read_text

            def flaky_read(self_path, *args, **kwargs):
                if self_path == manifest_file:
                    raise OSError("permission denied")
                return real_read_text(self_path, *args, **kwargs)

            with patch.object(Path, "read_text", flaky_read):
                native_host.install(["d" * 32])
            saved = json.loads(manifest_file.read_text(encoding="utf-8"))
            self.assertEqual(saved["allowed_origins"], ["chrome-extension://%s/" % ("d" * 32)])

    def test_frozen_install_from_gui_exe_registers_native_exe(self):
        with tempfile.TemporaryDirectory() as directory, \
                patch.object(native_host, "ROOT", Path(directory)), \
                patch.object(native_host.sys, "frozen", True, create=True), \
                patch.object(native_host.sys, "executable", str(Path(directory) / "FetchDock.exe")), \
                patch("winreg.CreateKey"), patch("winreg.SetValueEx"):
            native_host.install(["a" * 32])
            manifest = json.loads(
                (Path(directory) / ".native-host" / "com.tdm.downloader.json").read_text(encoding="utf-8")
            )
            self.assertEqual(
                os.path.normcase(manifest["path"]),
                os.path.normcase(str((Path(directory) / "FetchDockNative.exe").resolve())),
            )

    @unittest.skipUnless(os.name == "nt", "Windows registry mock test")
    def test_inspect_registration_reports_unregistered_stale_and_ok(self):
        real_key = json.loads((ROOT / "browser_ext" / "manifest.json").read_text(encoding="utf-8"))["key"]
        fixed_id = native_host.extension_id_from_key(real_key)
        chrome_key = r"Software\Google\Chrome\NativeMessagingHosts\com.tdm.downloader"
        edge_key = r"Software\Microsoft\Edge\NativeMessagingHosts\com.tdm.downloader"
        registry = {}

        def fake_open(_root, subkey):
            if subkey not in registry:
                raise FileNotFoundError(subkey)
            return FakeRegKey(registry[subkey])

        def fake_query(handle, _name):
            return (handle.value, 1)

        with tempfile.TemporaryDirectory() as directory, \
                patch.object(native_host, "ROOT", Path(directory)), \
                patch("winreg.OpenKey", side_effect=fake_open), \
                patch("winreg.QueryValueEx", side_effect=fake_query):
            ext_dir = Path(directory) / "browser_ext"
            ext_dir.mkdir()
            (ext_dir / "manifest.json").write_text(json.dumps({"key": real_key}), encoding="utf-8")
            expected_manifest = (Path(directory) / ".native-host" / "com.tdm.downloader.json").resolve()
            expected_launcher = native_host.expected_launcher_path(Path(directory))

            # 1. Both unregistered.
            report = native_host.inspect_registration()
            self.assertEqual(report["extension_id"], fixed_id)
            self.assertTrue(report["extension_id_fixed"])
            self.assertEqual(report["browsers"]["chrome"]["status"], "unregistered")
            self.assertEqual(report["browsers"]["edge"]["status"], "unregistered")

            # 2. Chrome points to an old install path; Edge points to current path with missing manifest file.
            registry[chrome_key] = r"C:\OldFetchDock\.native-host\com.tdm.downloader.json"
            registry[edge_key] = str(expected_manifest)
            report = native_host.inspect_registration()
            self.assertEqual(report["browsers"]["chrome"]["status"], "stale")
            self.assertEqual(report["browsers"]["chrome"]["status_text"], "指向旧路径")
            self.assertEqual(report["browsers"]["edge"]["status"], "stale")

            # 3. Manifest exists but launcher path mismatches.
            expected_manifest.parent.mkdir(exist_ok=True)
            expected_manifest.write_text(json.dumps({
                "path": r"C:\OldFetchDock\FetchDockNative.exe",
                "allowed_origins": ["chrome-extension://%s/" % fixed_id],
            }), encoding="utf-8")
            registry[chrome_key] = str(expected_manifest)
            report = native_host.inspect_registration()
            self.assertEqual(report["browsers"]["chrome"]["status"], "stale")

            # 4. Launcher path matches, but allowed_origins lacks fixed extension ID.
            expected_manifest.write_text(json.dumps({
                "path": str(expected_launcher),
                "allowed_origins": ["chrome-extension://%s/" % ("e" * 32)],
            }), encoding="utf-8")
            report = native_host.inspect_registration()
            self.assertEqual(report["browsers"]["chrome"]["status"], "stale")

            # 5. Fully matching registration.
            expected_manifest.write_text(json.dumps({
                "path": str(expected_launcher),
                "allowed_origins": ["chrome-extension://%s/" % fixed_id],
            }), encoding="utf-8")
            report = native_host.inspect_registration()
            self.assertEqual(report["browsers"]["chrome"]["status"], "ok")
            self.assertEqual(report["browsers"]["chrome"]["status_text"], "已注册且匹配当前路径")
            self.assertEqual(report["browsers"]["edge"]["status"], "ok")

    def test_settings_render_and_gui_actions_work_with_mocks(self):
        class Var:
            def __init__(self, value=""):
                self.value = value

            def get(self):
                return self.value

            def set(self, value):
                self.value = value

        class Badge:
            def __init__(self):
                self.style = ""

            def configure(self, **kwargs):
                if "style" in kwargs:
                    self.style = kwargs["style"]

        app = object.__new__(DownloaderApp)
        app.ext_dir_var = Var()
        app.ext_id_var = Var()
        app.native_host_feedback_var = Var()
        app._native_host_rows = {
            "chrome": {"badge": Badge(), "badge_var": Var(), "detail_var": Var()},
            "edge": {"badge": Badge(), "badge_var": Var(), "detail_var": Var()},
        }
        report = {
            "extension_dir": r"C:\FetchDock\browser_ext",
            "extension_id": "a" * 32,
            "extension_id_fixed": True,
            "browsers": {
                "chrome": {"status": "ok", "status_text": "已注册且匹配当前路径", "detail": "ok"},
                "edge": {"status": "stale", "status_text": "指向旧路径", "detail": "old"},
            },
        }
        render_native_host_status(app, report)
        self.assertEqual(app.ext_dir_var.get(), r"C:\FetchDock\browser_ext")
        self.assertIn("固定扩展 ID", app.ext_id_var.get())
        self.assertEqual(app._native_host_rows["chrome"]["badge"].style, "BadgeSuccess.TLabel")
        self.assertEqual(app._native_host_rows["edge"]["badge"].style, "BadgeDestructive.TLabel")

        logs = []
        app._log = logs.append
        with patch.object(native_host, "install") as mock_install, \
                patch.object(native_host, "inspect_registration", return_value=report):
            self.assertTrue(app._register_native_host())
            mock_install.assert_called_once_with([], browser=None)
        self.assertTrue(logs)

        copied = []
        app.clipboard_clear = lambda: copied.clear()
        app.clipboard_append = copied.append
        app.update_idletasks = lambda: None
        app._copy_extension_dir()
        self.assertEqual(copied, [r"C:\FetchDock\browser_ext"])

        help_text = app._bridge_help_text()
        self.assertIn("chrome://extensions/", help_text)
        self.assertIn("edge://extensions/", help_text)

    def test_installer_iss_defaults_browser_integration_tasks_checked(self):
        iss = (ROOT / "release" / "FetchDock.iss").read_text(encoding="utf-8")
        for task in ("edgeintegration", "chromeintegration"):
            line = next((row for row in iss.splitlines() if f'Name: "{task}"' in row), "")
            self.assertTrue(line, f"missing {task} task in FetchDock.iss")
            self.assertNotIn("unchecked", line)
            self.assertIn("Check:", line)


if __name__ == "__main__":
    unittest.main()
