"""Local-only integration checks: headers, bridge batches, privacy and native framing."""
import io
import json
import os
from pathlib import Path
import queue
import struct
import subprocess
import tempfile
import threading
import time
import unittest
import urllib.request
from unittest.mock import patch
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from fetchdock.browser_bridge import BrowserBridge
from fetchdock.downloader import DownloadTask
from fetchdock.gui import DownloaderApp
from fetchdock import native_host
from fetchdock.transfer import normalize_item, redact_log


class TransferTests(unittest.TestCase):
    def test_new_item_waits_for_queue_order_or_active_drag(self):
        app = object.__new__(DownloaderApp)
        app.max_concurrent = 2
        app._removed_http_tasks = []
        new_task = DownloadTask("https://example.test/new.bin", ".")
        waiting = DownloadTask("https://example.test/waiting.bin", ".")
        waiting.state = "queued"
        app.tasks = [waiting]
        app._queue_drag_point = None
        self.assertTrue(app._should_queue_task(new_task))
        app.tasks.clear()
        self.assertFalse(app._should_queue_task(new_task))
        app._queue_drag_point = (10, 20)
        self.assertTrue(app._should_queue_task(new_task))

    def test_queued_retry_waits_for_removed_http_worker(self):
        app = object.__new__(DownloaderApp)
        app.max_concurrent = 1
        app._queue_drag_point = None
        removed = DownloadTask("https://example.test/retry.bin", ".")
        retry = DownloadTask(removed.url, ".")
        retry.state = "queued"
        app.tasks = [retry]
        app._removed_http_tasks = [removed]

        with patch.object(removed, "has_live_worker", return_value=True) as is_alive, \
                patch.object(retry, "start") as start:
            app._try_start_queued()
            start.assert_not_called()
            self.assertEqual(retry.state, "queued")
            is_alive.return_value = False
            app._try_start_queued()
            start.assert_called_once_with()
            self.assertEqual(app._removed_http_tasks, [])

    def test_frozen_launcher_uses_sibling_gui(self):
        with tempfile.TemporaryDirectory() as directory, \
                patch.object(native_host, "ROOT", Path(directory)), \
                patch.object(native_host.sys, "frozen", True, create=True), \
                patch.object(native_host, "find_bridge", side_effect=[0, 16789]), \
                patch.object(native_host.subprocess, "Popen") as start:
            self.assertEqual(native_host.launch_downloader(), {"ok": True, "port": 16789})
            self.assertEqual(start.call_args.args[0], [str(Path(directory) / "FetchDock.exe")])

    def test_frozen_install_uses_console_native_executable(self):
        with tempfile.TemporaryDirectory() as directory, \
                patch.object(native_host, "ROOT", Path(directory)), \
                patch.object(native_host.sys, "frozen", True, create=True), \
                patch.object(native_host.sys, "executable", str(Path(directory) / "FetchDockNative.exe")), \
                patch("winreg.CreateKey"), patch("winreg.SetValueEx") as register:
            (Path(directory) / "browser_ext").mkdir()
            (Path(directory) / "browser_ext/manifest.json").write_text("{}", encoding="utf-8")
            native_host.install(["a" * 32])
            native_host.install([])
            manifest = json.loads((Path(directory) / ".native-host" / "com.tdm.downloader.json").read_text(encoding="utf-8"))
            self.assertEqual(manifest["path"], str(Path(directory) / "FetchDockNative.exe"))
            extension_id = native_host.unpacked_extension_id(Path(directory) / "browser_ext")
            self.assertIn("chrome-extension://%s/" % extension_id, manifest["allowed_origins"])
            self.assertIn("chrome-extension://%s/" % ("a" * 32), manifest["allowed_origins"])
            self.assertEqual(register.call_count, 4)

    def test_unpacked_extension_id_uses_windows_chromium_path(self):
        self.assertEqual(native_host.unpacked_extension_id(r"d:\Program Files\FetchDock\browser_ext"),
                         "jmnalidblideabdljcdhdeclfeinbjid")

    def test_install_can_register_each_browser_separately(self):
        for browser, key in (("edge", r"Microsoft\Edge"), ("chrome", r"Google\Chrome")):
            with self.subTest(browser=browser), tempfile.TemporaryDirectory() as directory, \
                    patch.object(native_host, "ROOT", Path(directory)), \
                    patch("winreg.CreateKey") as create, patch("winreg.SetValueEx"):
                native_host.install(["a" * 32], browser=browser)
                self.assertEqual(create.call_count, 1)
                self.assertEqual(create.call_args.args[1],
                                 r"Software\%s\NativeMessagingHosts\com.tdm.downloader" % key)

    def test_headers_are_validated_without_destroying_credentials(self):
        item = normalize_item({"url": "https://example.com/a", "headers": {
            "cookie": "session=fake", "user-agent": "PanUA", "referer": "",
            "Origin": "https://example.com", "Range": "bytes=0-1", "Host": "evil",
            "Accept-Encoding": "gzip"}, "kind": "http"})
        self.assertEqual(item["extra_headers"], {"Cookie": "session=fake", "User-Agent": "PanUA",
                         "Referer": "", "Origin": "https://example.com", "Accept-Encoding": "identity"})
        for invalid in [None, {"url": "file:///a"}, {"url": "http://"},
                        {"url": "http://user:pass@example.com/"},
                        {"url": "https://example.com/a", "headers": {"Cookie": "a\r\nx:y"}},
                        {"url": "https://example.com/a", "headers": []},
                        {"url": "https://example.com/a", "headers": {"bad:name": "x"}}]:
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                normalize_item(invalid)

    def test_bridge_queue_and_batch_limit(self):
        app = object.__new__(DownloaderApp)
        app._bridge_queue = queue.Queue()
        app._update_lock = threading.Lock()
        app._applying_update = False
        payload = {"skip_check": True, "items": [
            {"url": "https://example.com/a?token=fake", "filename": "文件.m3u8",
             "kind": "http", "headers": {"Cookie": "session=fake", "User-Agent": "PanUA"}},
            {"url": "javascript:bad"}, None]}
        result = app._bridge_on_add(payload)
        self.assertEqual(result["added"], 1)
        self.assertEqual(len(result["results"]), 3)
        queued = app._bridge_queue.get_nowait()
        self.assertEqual(queued["kind"], "http")
        self.assertEqual(queued["extra_headers"]["Cookie"], "session=fake")
        result = app._bridge_on_add({"items": [payload["items"][0]] * 51})
        self.assertFalse(result["ok"])
        self.assertTrue(app._bridge_queue.empty())

    def test_manual_extension_submit_defers_http_probe_and_requests_only_a_local_picker(self):
        app = object.__new__(DownloaderApp)
        app._bridge_queue = queue.Queue()
        app._update_lock = threading.Lock()
        app._applying_update = False
        folder_request = "f" * 32
        payload = {"defer_precheck": True, "directory_request": folder_request, "items": [
            {"url": "https://example.test/file", "output_dir": "D:/unsolicited"}]}
        with patch.object(app, "_bridge_precheck") as precheck:
            self.assertEqual(app._bridge_on_add(payload)["added"], 1)
            precheck.assert_not_called()
        item = app._bridge_queue.get_nowait()
        self.assertTrue(item["reject_webpage"])
        self.assertEqual(item["directory_request"], folder_request)
        self.assertNotIn("output_dir", item)
        self.assertFalse(app._bridge_on_add(dict(payload, directory_request="D:/unsolicited"))["ok"])
        self.assertTrue(app._bridge_queue.empty())

    def test_browser_reconnect_acknowledges_only_the_paired_candidate(self):
        app = object.__new__(DownloaderApp)
        app._bridge_queue = queue.Queue()
        app._update_lock = threading.Lock()
        app._applying_update = False
        app._reconnect_token = "a" * 32
        app._bridge_folder_items = {}
        accepted = []

        def receive(item):
            accepted.append(item)
            app._reconnect_token = None
            return True

        app._browser_reconnect = (None, receive)
        payload = {"source": "cloud-extension", "reconnect_token": app._reconnect_token, "items": [
            {"url": "https://example.test/new", "cookie": "session=fresh"},
        ]}
        self.assertFalse(app._bridge_on_add(dict(payload, reconnect_token="bad"))["results"][0]["ok"])
        self.assertFalse(app._bridge_on_add(dict(payload, items=payload["items"] * 2))["results"][0]["ok"])
        self.assertTrue(app._bridge_queue.empty())

        responses = []
        worker = threading.Thread(target=lambda: responses.append(app._bridge_on_add(payload)), daemon=True)
        worker.start()
        queued = app._bridge_queue.get(timeout=2)
        app._bridge_queue.put(queued)
        with patch.object(app, "_process_bridge_actions"), patch.object(app, "_add_external_items") as add:
            app._process_bridge_queue()
            add.assert_not_called()
        worker.join(timeout=2)
        self.assertTrue(responses[0]["awaiting_reconnect"])
        self.assertEqual(accepted[0]["extra_headers"]["Cookie"], "session=fresh")
        self.assertFalse(app._bridge_on_add(payload)["results"][0]["ok"])
        self.assertTrue(app._bridge_queue.empty())

    def test_auto_capture_waits_for_desktop_and_discards_browser_credentials(self):
        app = object.__new__(DownloaderApp)
        app._bridge_queue = queue.Queue()
        app._update_lock = threading.Lock()
        app._applying_update = False
        payload = {"source": "browser-auto-capture", "expected_size": 4,
                   "expected_mime": "application/zip", "items": [
                       {"url": "https://example.test/archive", "filename": "test.zip", "cookie": "private"}]}
        result = []
        with patch.object(app, "_bridge_precheck", return_value=(True, {})) as probe:
            worker = threading.Thread(target=lambda: result.append(app._bridge_on_add(payload)), daemon=True)
            worker.start()
            item = app._bridge_queue.get(timeout=2)
            self.assertEqual(result, [])
            self.assertEqual(item["extra_headers"], {"Accept-Encoding": "identity"})
            item["capture_ack"].set_result(True)
            worker.join(timeout=2)
        self.assertEqual(result[0]["added"], 1)
        self.assertEqual(probe.call_args.kwargs["expected"], (4, "application/zip"))
        with patch.object(app, "_bridge_precheck", return_value=(False, {})):
            self.assertEqual(app._bridge_on_add(payload)["added"], 0)
        self.assertTrue(app._bridge_queue.empty())

    def test_auto_capture_precheck_matches_the_browser_file(self):
        app = object.__new__(DownloaderApp)
        app._bridge_proxy_cache = "direct"

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                self.send_response(206)
                self.send_header("Content-Type", "text/html" if self.path == "/login" else "application/zip")
                self.send_header("Content-Range", "bytes 1-1/4" if self.path == "/wrong-range" else "bytes 0-0/4")
                self.send_header("Content-Length", "1")
                self.end_headers()
                self.wfile.write(b"x")

        with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
            worker = threading.Thread(target=server.serve_forever, daemon=True)
            worker.start()
            base = "http://127.0.0.1:%d" % server.server_port
            try:
                for path, expected, accepted in [
                    ("/file", (4, "application/zip"), True),
                    ("/file", (5, "application/zip"), False),
                    ("/login", (4, "text/html"), False),
                    ("/wrong-range", (4, "application/zip"), False),
                ]:
                    with self.subTest(path=path, expected=expected):
                        self.assertEqual(app._bridge_precheck(base + path, {}, expected)[0], accepted)
            finally:
                server.shutdown()
                worker.join(timeout=2)

    def test_http_probe_and_parts_keep_headers_and_range(self):
        content = b"local-test-content" * 20000
        requests = []

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                captured = dict(self.headers)
                requests.append(captured)
                if (self.headers.get("User-Agent") != "PanUA" or
                        self.headers.get("Cookie") != "session=fake" or
                        self.headers.get("Referer") != "https://pan.example/" or
                        self.headers.get("Accept-Encoding") != "identity"):
                    self.send_error(403)
                    return
                start, end = map(int, self.headers["Range"][6:].split("-"))
                data = content[start:end + 1]
                self.send_response(206)
                self.send_header("Content-Range", "bytes %d-%d/%d" % (start, end, len(content)))
                self.send_header("Content-Length", str(len(data)))
                self.send_header("Accept-Ranges", "bytes")
                self.end_headers()
                self.wfile.write(data)

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        logs = []
        try:
            with tempfile.TemporaryDirectory() as directory:
                item = normalize_item({"url": "http://127.0.0.1:%d/file?token=fake-secret" % server.server_port,
                    "headers": {"Cookie": "session=fake", "User-Agent": "PanUA",
                                "Referer": "https://pan.example/", "Range": "bad"}})
                task = DownloadTask(item["url"], directory, filename="文件.bin", threads=3,
                                    proxy="direct", extra_headers=item["extra_headers"], on_log=logs.append)
                task.start()
                deadline = time.monotonic() + 15
                while task.state not in ("done", "error", "expired") and time.monotonic() < deadline:
                    time.sleep(0.03)
                self.assertEqual(task.state, "done", task.error)
                self.assertEqual(Path(task.final_path).read_bytes(), content)
                self.assertGreater(len(requests), 2)
                self.assertEqual(requests[0]["Range"], "bytes=0-0")
                self.assertNotIn("fake-secret", "\n".join(logs))
                self.assertNotIn("session=fake", "\n".join(logs))
        finally:
            server.shutdown()
            server.server_close()

    def test_redacts_urls_headers_and_exception_text(self):
        result = redact_log("https://user:password@example.com/a?token=sekret#fragment Cookie: session=fake",
                            {"Cookie": "session=fake"})
        for secret in ("password", "sekret", "fragment", "session=fake"):
            self.assertNotIn(secret, result)
        self.assertIn("example.com/a", result)

    def test_native_message_framing_and_action_validation(self):
        def call(message):
            encoded = json.dumps(message).encode("utf-8")
            output = io.BytesIO()
            native_host.serve(io.BytesIO(struct.pack("=I", len(encoded)) + encoded), output)
            data = output.getvalue()
            self.assertEqual(struct.unpack("=I", data[:4])[0], len(data[4:]))
            return json.loads(data[4:])

        with patch.object(native_host, "launch_downloader", return_value={"ok": True, "port": 16788}) as launch:
            self.assertTrue(call({"action": "launch"})["ok"])
            self.assertFalse(call({"action": "exec", "command": "bad"})["ok"])
            self.assertFalse(call({"action": "launch", "path": "bad"})["ok"])
            self.assertEqual(launch.call_count, 1)
        for data in (b"", struct.pack("=I", 999999), struct.pack("=I", 5) + b"{}"):
            output = io.BytesIO()
            native_host.serve(io.BytesIO(data), output)
            self.assertFalse(json.loads(output.getvalue()[4:])["ok"])

    def test_native_reuses_existing_bridge(self):
        with patch.object(native_host, "find_bridge", return_value=16789), patch.object(native_host.subprocess, "Popen") as start:
            self.assertEqual(native_host.launch_downloader(), {"ok": True, "port": 16789})
            start.assert_not_called()

    @unittest.skipUnless(os.environ.get("TDM_TEST_NATIVE_LAUNCH") == "1", "opt-in real GUI startup")
    def test_native_launches_gui_and_submits_download(self):
        if native_host.find_bridge():
            self.skipTest("existing user downloader is running")
        children = []
        original_start = subprocess.Popen
        data = b"native-launch-download-check" * 1000

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                if self.headers.get("Cookie") != "test=fake":
                    self.send_error(403)
                    return
                start, end = map(int, self.headers["Range"][6:].split("-"))
                block = data[start:end + 1]
                self.send_response(206)
                self.send_header("Content-Range", "bytes %d-%d/%d" % (start, end, len(data)))
                self.send_header("Content-Length", str(len(block)))
                self.send_header("Accept-Ranges", "bytes")
                self.end_headers()
                self.wfile.write(block)

        def capture_start(*args, **kwargs):
            child = original_start(*args, **kwargs)
            children.append(child)
            return child

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            with tempfile.TemporaryDirectory() as directory:
                settings = Path(directory) / "tdm_downloader"
                settings.mkdir()
                (settings / "settings.json").write_text(json.dumps({
                    "dir": directory, "proxy": "direct", "threads": 3}), encoding="utf-8")
                with patch.dict(os.environ, {"APPDATA": directory}), \
                        patch.object(native_host.subprocess, "Popen", side_effect=capture_start):
                    result = native_host.launch_downloader()
                self.assertTrue(result["ok"], result)
                self.assertEqual(len(children), 1)
                self.assertEqual(native_host.launch_downloader()["port"], result["port"])
                payload = {"skip_check": True, "items": [{
                    "url": "http://127.0.0.1:%d/file?token=fake" % server.server_port,
                    "filename": "native.bin", "kind": "http", "headers": {"Cookie": "test=fake"}}]}
                request = urllib.request.Request("http://127.0.0.1:%d/add" % result["port"],
                    data=json.dumps(payload).encode(), headers={"Content-Type": "application/json"})
                opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
                with opener.open(request, timeout=5) as response:
                    self.assertEqual(json.load(response)["added"], 1)
                output = Path(directory) / "native.bin"
                deadline = time.monotonic() + 10
                while not output.exists() and time.monotonic() < deadline:
                    time.sleep(0.1)
                self.assertEqual(output.read_bytes(), data)
                for child in children:
                    child.terminate()
                    child.wait(timeout=5)
                children.clear()
        finally:
            for child in children:
                child.terminate()
                child.wait(timeout=5)
            server.shutdown()
            server.server_close()


if __name__ == "__main__":
    unittest.main()
