"""Security and lifecycle checks for GitHub release updates."""
import hashlib
import io
import json
from pathlib import Path
import queue
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
import urllib.error
import urllib.request

from fetchdock import updater
from fetchdock.app_version import VERSION
from fetchdock.gui import DownloaderApp


def next_version(current=VERSION):
    """比当前版本高一个 patch，保证 fixture 永远被判定为“有更新”。"""
    parts = updater.version_tuple(current)
    return ".".join(str(part) for part in parts[:-1] + (parts[-1] + 1,))


NEXT = next_version()


def release(version=NEXT, data=b"installer fixture"):
    return {"tag_name": "FetchDock-v" + version, "assets": [{"id": 123,
        "name": "FetchDock-%s-windows-x64-setup.exe" % version, "state": "uploaded",
        "size": len(data), "digest": "sha256:" + hashlib.sha256(data).hexdigest()}]}


class UpdateTests(unittest.TestCase):
    def test_selects_only_newest_published_fetchdock_installer(self):
        releases = [release("2.0.3"), release("2.0.9"), release("1.9.9"),
            dict(release("9.0.0"), draft=True), dict(release("8.0.0"), prerelease=True),
            {"tag_name": "FileLens-v20.0.0"}, {"tag_name": "FetchDock-v../evil"}]
        selected = updater.select_release(releases, current="2.0.8")
        self.assertEqual(selected["version"], "2.0.9")
        self.assertEqual(selected["url"], updater.API + "/releases/assets/123")
        self.assertIsNone(updater.select_release([release("2.0.1")], current="2.0.8"))
        self.assertEqual(updater.version_tuple("2.0.2"), updater.version_tuple("2.0.2.0"))

    def test_requires_uploaded_asset_size_and_digest(self):
        for field, value in (("digest", None), ("size", -1), ("state", "starter"), ("id", "../other")):
            row = release()
            row["assets"][0][field] = value
            with self.subTest(field=field), self.assertRaises(updater.UpdateError):
                updater.select_release([row])

    def test_update_api_is_confined_to_release_endpoints(self):
        for url in ["http://api.github.com/repos/" + updater.REPOSITORY + "/releases",
                    "https://evil.test/releases", updater.API + "/actions/secrets",
                    "https://api.github.com/repos/other/repo/releases"]:
            with self.subTest(url=url), self.assertRaises(updater.UpdateError):
                updater.open_github(url, "fixture-not-a-secret")

    def test_cross_host_redirect_strips_token_and_rejects_unknown_hosts(self):
        request = urllib.request.Request(updater.API + "/releases/assets/123",
            headers={"Authorization": "Bearer fixture-not-a-secret"})
        handler = updater.SafeRedirect()
        redirected = handler.redirect_request(request, None, 302, "Found", {},
            "https://release-assets.githubusercontent.com/asset?signature=fake")
        self.assertIsNone(redirected.get_header("Authorization"))
        for url in ["https://evil.test/asset", "http://release-assets.githubusercontent.com/asset",
                    "https://evil@api.github.com/asset"]:
            with self.subTest(url=url), self.assertRaises(updater.UpdateError):
                handler.redirect_request(request, None, 302, "Found", {}, url)

    def test_pagination_selects_fetchdock_even_after_other_projects(self):
        first = io.BytesIO(json.dumps([{"tag_name": "FileLens-v9.0.0"}]).encode())
        first.headers = {"Link": '<' + updater.API + '/releases?page=2>; rel="next"'}
        second = io.BytesIO(json.dumps([release()]).encode())
        second.headers = {}
        with patch("fetchdock.updater.open_github", side_effect=[first, second]) as request:
            self.assertEqual(updater.check_release(token="fixture")["version"], NEXT)
        self.assertEqual(request.call_count, 2)

    def test_public_update_checks_and_downloads_without_reading_credentials(self):
        metadata = io.BytesIO(json.dumps([release()]).encode())
        metadata.headers = {}
        with tempfile.TemporaryDirectory() as directory, \
                patch("fetchdock.updater.get_token") as credentials, \
                patch("fetchdock.updater.urllib.request.build_opener") as opener:
            opener.return_value.open.side_effect = [metadata, io.BytesIO(b"installer fixture")]
            selected = updater.check_release()
            path = updater.download_release(selected, directory)
            self.assertEqual(path.read_bytes(), b"installer fixture")
            credentials.assert_not_called()
            requests = [call.args[0] for call in opener.return_value.open.call_args_list]
            self.assertEqual([request.get_header("Authorization") for request in requests], [None, None])
            self.assertEqual(requests[1].get_header("Accept"), "application/octet-stream")

    def test_anonymous_access_denial_retries_with_saved_credentials(self):
        url = updater.API + "/releases/assets/123"
        denied = urllib.error.HTTPError(url, 404, "Not Found", {}, io.BytesIO(b""))
        with patch("fetchdock.updater.get_token", return_value="fixture") as credentials, \
                patch("fetchdock.updater.urllib.request.build_opener") as opener:
            opener.return_value.open.side_effect = [denied, io.BytesIO(b"installer fixture")]
            with updater.open_github(url, binary=True) as response:
                self.assertEqual(response.read(), b"installer fixture")
            credentials.assert_called_once_with()
            first, retry = [call.args[0] for call in opener.return_value.open.call_args_list]
            self.assertIsNone(first.get_header("Authorization"))
            self.assertEqual(retry.get_header("Authorization"), "Bearer fixture")
            self.assertEqual(retry.get_header("Accept"), "application/octet-stream")

    def test_anonymous_rate_limit_gives_retry_guidance_without_saved_credentials(self):
        url = updater.API + "/releases"
        denied = urllib.error.HTTPError(url, 403, "Forbidden", {"X-RateLimit-Remaining": "0"}, io.BytesIO(b""))
        with patch("fetchdock.updater.get_token", side_effect=updater.UpdateError("No token")), \
                patch("fetchdock.updater.urllib.request.build_opener") as opener:
            opener.return_value.open.side_effect = denied
            with self.assertRaisesRegex(updater.UpdateError, "匿名访问已达限额"):
                updater.open_github(url)

    def test_download_checks_bytes_and_reuses_verified_cache(self):
        with tempfile.TemporaryDirectory() as directory:
            selected = updater.select_release([release()])
            with patch("fetchdock.updater.open_github", return_value=io.BytesIO(b"installer fixture")) as request:
                path = updater.download_release(selected, directory, token="fixture")
                self.assertEqual(path.read_bytes(), b"installer fixture")
                self.assertEqual(updater.download_release(selected, directory, token="fixture"), path)
                self.assertEqual(request.call_count, 1)
            path.unlink()
            with patch("fetchdock.updater.open_github", return_value=io.BytesIO(b"tampered content")), self.assertRaises(updater.UpdateError):
                updater.download_release(selected, directory, token="fixture")
            self.assertFalse(path.exists())
            self.assertEqual(list(path.parent.glob("*.part")), [])

    def test_dpapi_token_round_trip_never_writes_plaintext(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "token.dpapi"
            updater.save_token("fixture-not-a-real-token", path)
            self.assertNotIn(b"fixture-not-a-real-token", path.read_bytes())
            self.assertEqual(updater.get_token(path), "fixture-not-a-real-token")

    def test_git_credential_fallback_is_noninteractive(self):
        with tempfile.TemporaryDirectory() as directory, patch("fetchdock.updater.shutil.which", return_value="git.exe"), \
                patch("fetchdock.updater.subprocess.run", return_value=SimpleNamespace(returncode=0,
                    stdout="username=test\npassword=fixture\n")) as run:
            self.assertEqual(updater.get_token(Path(directory) / "absent"), "fixture")
            self.assertEqual(run.call_args.kwargs["env"]["GCM_INTERACTIVE"], "Never")
            self.assertEqual(run.call_args.kwargs["env"]["GIT_TERMINAL_PROMPT"], "0")

    def test_installer_waits_for_parent_and_preserves_quoted_install_path(self):
        with tempfile.TemporaryDirectory(prefix="FetchDock's ") as directory:
            selected = updater.select_release([release()])
            cache = Path(directory) / ".updates"
            cache.mkdir()
            installer = cache / selected["name"]
            installer.write_bytes(b"installer fixture")
            with patch("fetchdock.updater.subprocess.Popen") as start:
                updater.launch_installer(installer, selected, directory, 12345)
                command = start.call_args.args[0]
                self.assertIn("WaitForExit", command[-1])
                self.assertIn('/DIR="', command[-1])
                self.assertIn("FetchDock''s", command[-1])
                self.assertIn("failed-version.txt", command[-1])
                self.assertIn("-Encoding ASCII", command[-1])
                self.assertNotIn("ExecutionPolicy", command)
            installer.write_bytes(b"changed")
            with self.assertRaises(updater.UpdateError):
                updater.launch_installer(installer, selected, directory, 12345)

    def test_failed_version_stops_automatic_loop_but_allows_manual_retry(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / ".updates").mkdir()
            (root / ".updates/failed-version.txt").write_text(NEXT + "\n", encoding="ascii")
            app = object.__new__(DownloaderApp)
            app._update_busy, app._pending_update = False, None
            app._update_events, app.update_status = queue.Queue(), Mock()
            with patch("fetchdock.gui.sys.executable", str(root / "FetchDock.exe")), \
                    patch("fetchdock.gui.updater.get_token", side_effect=AssertionError("GUI should defer credentials to the updater")), \
                    patch("fetchdock.gui.updater.check_release", return_value=updater.select_release([release()])), \
                    patch("fetchdock.gui.updater.download_release", return_value=root / "fixture.exe") as download, \
                    patch("fetchdock.gui.threading.Thread", side_effect=lambda target, **kwargs: SimpleNamespace(start=target)):
                app._check_updates(automatic=True)
                self.assertEqual(app._update_events.get_nowait()[0], "error")
                download.assert_not_called()
                app._update_busy = False
                app._check_updates()
                download.assert_called_once()
                self.assertEqual(app._update_events.get_nowait()[0], "downloading")
                self.assertEqual(app._update_events.get_nowait()[0], "ready")

    def test_busy_downloads_defer_update_and_new_pushes_are_rejected_during_install(self):
        app = object.__new__(DownloaderApp)
        app._update_events = queue.Queue()
        app._update_lock = threading.Lock()
        app._bridge_queue = queue.Queue()
        app._bridge_folder_items = {}
        app._removed_http_tasks = []
        app._applying_update = False
        app._pending_update = (updater.select_release([release()]), Path("fixture.exe"))
        app.tasks = [SimpleNamespace(state="running")]
        app.update_status = Mock()
        app._on_close = Mock()
        self.assertFalse(app._process_updates())
        app._on_close.assert_not_called()
        app.tasks = []
        app._bridge_queue.put({"url": "https://example.test/a"})
        self.assertFalse(app._process_updates())
        app._bridge_queue.get_nowait()
        app._bridge_folder_items["request"] = [{"url": "https://example.test/a"}]
        self.assertFalse(app._process_updates())
        app._bridge_folder_items.clear()
        with patch("fetchdock.gui.updater.launch_installer") as start:
            self.assertTrue(app._process_updates())
            start.assert_called_once()
        self.assertFalse(app._bridge_on_add({"items": []})["ok"])
        app._on_close.assert_called_once()


if __name__ == "__main__":
    unittest.main()
