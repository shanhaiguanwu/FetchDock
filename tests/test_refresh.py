"""HF renewal and manual URL replacement against a local HTTP server."""
import os
import json
from pathlib import Path
import subprocess
import tempfile
import threading
import unittest
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import Mock, patch

from fetchdock.downloader import CancelledError, DownloadTask, hf_source_url, make_command_refresh, valid_download_url
from fetchdock.gui import DownloaderApp


SOURCE = "https://huggingface.co/datasets/owner/repo/blob/release%2F1/folder/file.bin"


class RefreshTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.content = bytes(range(256)) * 8
        self.expired = False
        self.expire_new = False
        self.new_expired = False
        self.renew_target = "/new"
        self.requests = []
        fixture = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                fixture.requests.append((self.path, self.headers.get("Range")))
                if self.path == "/origin":
                    self.send_response(302)
                    self.send_header("Location", "/fresh" if fixture.new_expired else
                                     fixture.renew_target if fixture.expired else "/old")
                    self.end_headers()
                    return
                if ((self.path == "/old" and fixture.expired) or
                        (self.path == "/new" and fixture.new_expired)):
                    self.send_error(403)
                    return
                if self.path == "/browser" and self.headers.get("Cookie") != "session=fresh":
                    self.send_error(403)
                    return
                start, end = map(int, self.headers["Range"][6:].split("-"))
                body = fixture.content[start:end + 1]
                if self.path == "/wrong-bytes":
                    body = bytes(byte ^ 1 for byte in body)
                self.send_response(200 if self.path == "/no-range" else 206)
                if self.path == "/no-range":
                    body = fixture.content
                    self.send_header("Accept-Ranges", "bytes")
                elif self.path != "/bad-range":
                    self.send_header("Content-Range", "bytes %d-%d/%d" % (start, end, len(fixture.content)))
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Content-Type", "application/octet-stream")
                if self.path != "/wrong-bytes":
                    self.send_header("ETag", '"different"' if self.path == "/different" else '"same"')
                self.end_headers()
                if self.path == "/old" and len(body) > 1:
                    body = body[:128]
                    fixture.expired = True
                    self.close_connection = True
                if self.path == "/new" and fixture.expire_new and len(body) > 1:
                    body = body[:128]
                    fixture.new_expired = True
                    self.close_connection = True
                self.wfile.write(body)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.base = "http://127.0.0.1:%d" % self.server.server_port
        self.opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def fetch(self, request, **kwargs):
        if request.full_url.startswith("https://huggingface.co/"):
            self.assertEqual(request.full_url, hf_source_url(SOURCE))
            request = urllib.request.Request(self.base + "/origin", headers=dict(request.header_items()))
        return self.opener.open(request, timeout=5)

    def data_of(self, task, start, end):
        """读取数据文件的 [start, end) 区间：单文件布局下区间内容按偏移落在同一文件里。"""
        with open(task._data_path(), "rb") as f:
            f.seek(start)
            return f.read(end - start)

    def run_task(self, task, resume=False):
        with patch("fetchdock.downloader.http_open", side_effect=self.fetch), \
                patch("fetchdock.downloader.CHUNK_SIZE", 16), \
                patch("fetchdock.downloader.EXPIRY_MAX_ATTEMPTS", 1), \
                patch("fetchdock.downloader.time.sleep"):
            task.resume() if resume else task.start()
            task._worker.join(10)
            self.assertFalse(task._worker.is_alive(), "download did not stop")

    def interrupted_task(self):
        task = DownloadTask(self.base + "/old", self.temp.name, filename="file.bin", threads=1)
        self.run_task(task)
        self.assertEqual(task.state, "expired", task.error)
        self.assertEqual(self.data_of(task, 0, 128), self.content[:128])
        return task

    def test_hf_auto_renews_same_task_and_keeps_downloaded_bytes(self):
        task = DownloadTask(SOURCE, self.temp.name, threads=1)
        self.run_task(task)
        self.assertEqual(task.state, "done", task.error)
        self.assertEqual(task.source_url, hf_source_url(SOURCE))
        self.assertEqual(task.url, self.base + "/new")
        self.assertEqual(Path(task.final_path).read_bytes(), self.content)
        self.assertEqual(sum(url == "/origin" for url, _ in self.requests), 2)
        self.assertIn(("/new", "bytes=128-2047"), self.requests)
        self.assertFalse(list(Path(self.temp.name).glob("*.part.*")))

    def test_original_download_link_is_revisited_after_redirect_expires(self):
        origin = self.base + "/origin"
        task = DownloadTask(origin, self.temp.name, filename="file.bin", threads=1)
        self.run_task(task)
        self.assertEqual(task.state, "done", task.error)
        self.assertEqual(task.source_url, origin)
        self.assertEqual(task.url, self.base + "/new")
        self.assertEqual(Path(task.final_path).read_bytes(), self.content)
        self.assertEqual(sum(url == "/origin" for url, _ in self.requests), 2)
        self.assertIn(("/new", "bytes=128-2047"), self.requests)

    def test_generic_original_download_link_survives_metadata_restart(self):
        old = self.interrupted_task()
        old.source_url = self.base + "/origin"
        old._save_meta()
        task = DownloadTask(old.url, self.temp.name, filename=old.filename)
        self.run_task(task)
        self.assertEqual(task.state, "done", task.error)
        self.assertEqual(task.source_url, self.base + "/origin")
        self.assertEqual(Path(task.final_path).read_bytes(), self.content)
        self.assertIn(("/new", "bytes=128-2047"), self.requests)

    def test_explicit_refresh_hook_still_takes_priority_over_original_entry(self):
        hook = Mock(return_value=self.base + "/new")
        task = DownloadTask(self.base + "/origin", self.temp.name, filename="file.bin",
                            threads=1, refresh=hook)
        self.run_task(task)
        self.assertEqual(task.state, "done", task.error)
        hook.assert_called_once_with(self.base + "/old")
        self.assertEqual(Path(task.final_path).read_bytes(), self.content)
        self.assertEqual(sum(url == "/origin" for url, _ in self.requests), 1)

    def test_unknown_link_waits_then_manual_url_resumes_same_parts(self):
        task = self.interrupted_task()
        original_path = task.final_path
        task.replace_url(self.base + "/new")
        self.assertEqual(task.url, self.base + "/old")
        self.run_task(task, resume=True)
        self.assertEqual(task.state, "done", task.error)
        self.assertEqual(task.final_path, original_path)
        self.assertEqual(Path(original_path).read_bytes(), self.content)
        self.assertIn(("/new", "bytes=128-2047"), self.requests)

    def test_browser_reconnect_validates_saved_bytes_with_fresh_headers_and_resumes(self):
        task = self.interrupted_task()
        original_path = task.final_path
        task.extra_headers = {"Cookie": "session=old", "Authorization": "old-only"}
        task.source_url = self.base + "/origin"
        task._save_meta()
        task.replace_url(self.base + "/browser", browser_headers={"Cookie": "session=fresh"})
        self.run_task(task, resume=True)
        self.assertEqual(task.state, "done", task.error)
        self.assertEqual(task.final_path, original_path)
        self.assertEqual(Path(original_path).read_bytes(), self.content)
        self.assertEqual(task.extra_headers, {"Cookie": "session=fresh"})
        self.assertIsNone(task.source_url)
        self.assertIn(("/browser", "bytes=0-127"), self.requests)
        self.assertIn(("/browser", "bytes=128-2047"), self.requests)
        self.assertNotIn(("/browser", "bytes=0-2047"), self.requests)

    def test_browser_reconnect_rejects_different_saved_bytes_even_when_length_matches(self):
        task = self.interrupted_task()
        task.extra_headers = {"Cookie": "session=old"}
        checkpoint = Path(task._meta_path()).read_bytes()
        task.replace_url(self.base + "/wrong-bytes", browser_headers={"Cookie": "session=fresh"})
        self.run_task(task, resume=True)
        self.assertEqual(task.state, "error", task.error)
        self.assertIn("文件内容", task.error)
        self.assertEqual(task.url, self.base + "/old")
        self.assertEqual(task.extra_headers, {"Cookie": "session=old"})
        self.assertEqual(Path(task._meta_path()).read_bytes(), checkpoint)
        self.assertEqual(self.data_of(task, 0, 128), self.content[:128])

    def test_hf_renews_twice_without_restarting_downloaded_ranges(self):
        self.expire_new = True
        task = DownloadTask(SOURCE, self.temp.name, threads=1)
        self.run_task(task)
        self.assertEqual(task.state, "done", task.error)
        self.assertEqual(task._refresh_rounds, 2)
        self.assertEqual(task.url, self.base + "/fresh")
        self.assertEqual(Path(task.final_path).read_bytes(), self.content)
        self.assertIn(("/new", "bytes=128-2047"), self.requests)
        self.assertIn(("/fresh", "bytes=256-2047"), self.requests)

    def test_hf_rejects_new_address_that_only_advertises_range_support(self):
        task = self.interrupted_task()
        task.source_url = hf_source_url(SOURCE)
        self.renew_target = "/no-range"
        metadata = Path(task._meta_path()).read_bytes()
        self.run_task(task, resume=True)
        self.assertEqual(task.state, "expired", task.error)
        self.assertIn("不支持分段", task.error)
        self.assertEqual(task.url, self.base + "/old")
        self.assertEqual(self.data_of(task, 0, 128), self.content[:128])
        self.assertEqual(Path(task._meta_path()).read_bytes(), metadata)

    def test_manual_replacement_rejects_incomplete_range_probe(self):
        task = self.interrupted_task()
        task.replace_url(self.base + "/bad-range")
        self.run_task(task, resume=True)
        self.assertEqual(task.state, "error", task.error)
        self.assertIn("Range 探测", task.error)
        self.assertEqual(task.url, self.base + "/old")
        self.assertEqual(self.data_of(task, 0, 128), self.content[:128])

    def test_cancel_during_hf_refresh_does_not_commit_new_address(self):
        task = self.interrupted_task()
        task.source_url = hf_source_url(SOURCE)
        task._save_meta()
        metadata = Path(task._meta_path()).read_bytes()

        def cancel_and_fetch(request, **kwargs):
            response = self.fetch(request, **kwargs)
            task.cancel(keep_parts=True)
            return response

        with patch("fetchdock.downloader.http_open", side_effect=cancel_and_fetch):
            with self.assertRaises(CancelledError):
                task._handle_expiry()
        self.assertEqual(task.state, "cancelled")
        self.assertEqual(task.url, self.base + "/old")
        self.assertEqual(self.data_of(task, 0, 128), self.content[:128])
        self.assertEqual(Path(task._meta_path()).read_bytes(), metadata)

    def test_manual_replacement_rejects_same_size_different_etag(self):
        task = self.interrupted_task()
        before = self.data_of(task, 0, 128)
        metadata = Path(task._meta_path()).read_bytes()
        task.replace_url(self.base + "/different")
        self.run_task(task, resume=True)
        self.assertEqual(task.state, "error")
        self.assertIn("ETag", task.error)
        self.assertEqual(task.url, self.base + "/old")
        self.assertEqual(self.data_of(task, 0, 128), before)
        self.assertEqual(Path(task._meta_path()).read_bytes(), metadata)

    def test_restart_restores_identity_and_original_segment_layout(self):
        old = self.interrupted_task()
        checkpoint = Path(old._meta_path())
        legacy = json.loads(checkpoint.read_text(encoding="utf-8"))
        del legacy["segments"]
        checkpoint.write_text(json.dumps(legacy), encoding="utf-8")
        task = DownloadTask(self.base + "/new", self.temp.name, filename=old.filename, threads=8)
        self.run_task(task)
        self.assertEqual(task.state, "done", task.error)
        self.assertEqual(task.threads, 1)
        self.assertEqual(Path(task.final_path).read_bytes(), self.content)
        self.assertIn(("/new", "bytes=128-2047"), self.requests)

    def test_restart_renews_expired_url_and_restores_dynamic_tail(self):
        old = DownloadTask(self.base + "/old", self.temp.name, filename="file.bin", threads=2,
                           source_url=self.base + "/origin")
        old.final_path = str(Path(self.temp.name) / old.filename)
        old.total = len(self.content)
        old._etag = '"same"'
        old._plan()
        # 模拟运行中途的进度表：区间 0 下到 128、区间 1 完成、空闲线程拆出区间 2 并下了 7 字节
        old._segment_downloaded = {0: 128, 1: 1024}
        old._active_ends = {0: 1023}
        with patch("fetchdock.downloader.MIN_SPLIT_SIZE", 64):
            self.assertEqual(old._split_active_segment(), (2, 576, 1023))
        old._segment_downloaded[2] = 7
        # 落盘为旧版（<=2.0.4）分片格式：元数据无 downloaded 字段，数据在 .part.N 里
        legacy = [self.content[:128], self.content[1024:], self.content[576:583]]
        for idx, chunk in enumerate(legacy):
            Path(str(Path(self.temp.name) / old.filename) + ".part.%d" % idx).write_bytes(chunk)
        meta = old._load_meta()
        meta.pop("downloaded", None)
        meta.pop("format", None)
        Path(old._meta_path()).write_text(json.dumps(meta), encoding="utf-8")
        os.remove(old._data_path())         # 2.0.4 只有 .part.N，没有数据文件
        self.expired = True

        restored = DownloadTask(old.url, self.temp.name, filename=old.filename, threads=8)
        self.run_task(restored)
        self.assertEqual(restored.state, "done", restored.error)
        self.assertEqual(restored._refresh_rounds, 1)
        self.assertEqual(restored.threads, 2)
        self.assertEqual(Path(restored.final_path).read_bytes(), self.content)
        requests = {value for url, value in self.requests if url == "/new"}
        self.assertEqual(requests, {"bytes=0-0", "bytes=128-575", "bytes=583-1023"})

    def test_restart_rejects_changed_file_before_writing_parts(self):
        old = self.interrupted_task()
        task = DownloadTask(self.base + "/different", self.temp.name, filename=old.filename)
        self.run_task(task)
        self.assertEqual(task.state, "error")
        self.assertIn("ETag", task.error)
        self.assertEqual(self.data_of(old, 0, 128), self.content[:128])

    def test_hf_source_survives_desktop_save_and_restart(self):
        old = self.interrupted_task()
        old.source_url = hf_source_url(SOURCE)
        old._save_meta()
        app = object.__new__(DownloaderApp)
        app.tasks = [old]
        app.task_options = {id(old): {"kind": "http"}}
        with patch("fetchdock.gui.save_tasks") as save:
            app._save_pending_tasks()
        record = save.call_args.args[0][0]
        self.assertEqual(record["source_url"], hf_source_url(SOURCE))
        task = DownloadTask(record["url"], record["output_dir"], filename=record["filename"],
                            source_url=record["source_url"])
        self.run_task(task)
        self.assertEqual(task.state, "done", task.error)
        self.assertEqual(Path(task.final_path).read_bytes(), self.content)

    def test_metadata_alone_restores_hf_source_before_expired_probe(self):
        old = self.interrupted_task()
        old.source_url = hf_source_url(SOURCE)
        old._save_meta()
        task = DownloadTask(old.url, self.temp.name, filename=old.filename)
        self.run_task(task)
        self.assertEqual(task.state, "done", task.error)
        self.assertEqual(task.source_url, hf_source_url(SOURCE))

    def test_expired_hf_without_permission_keeps_parts(self):
        task = self.interrupted_task()
        task.source_url = hf_source_url(SOURCE)
        with patch.object(task, "_probe_url", side_effect=OSError("offline")), \
                patch("fetchdock.downloader.http_open", side_effect=OSError("login required")):
            self.assertFalse(task._handle_expiry())
        self.assertEqual(task.state, "expired")
        self.assertEqual(self.data_of(task, 0, 128), self.content[:128])

    def restore_gui_task(self, task):
        app = object.__new__(DownloaderApp)
        app.tasks = [task]
        app.task_options = {}
        with patch("fetchdock.gui.save_tasks") as save:
            app._save_pending_tasks()
        record = save.call_args.args[0][0]
        app.tasks = []
        app._log = lambda *_: None
        app._register_task = lambda restored_task, *a, **kw: app.tasks.append(restored_task)
        app._make_task = lambda url, out, threads, rate, kind, **kw: DownloadTask(
            url, out, threads=threads, filename=kw.get("filename"), source_url=kw.get("source_url"),
            extra_headers=kw.get("extra_headers"))
        with patch("fetchdock.gui.load_tasks", return_value=[record]):
            app._restore_tasks()
        return app.tasks[0]

    def test_pending_manual_replacement_survives_desktop_restart(self):
        task = self.interrupted_task()
        task.replace_url(self.base + "/new")
        restored = self.restore_gui_task(task)
        self.assertEqual(restored._pending_url, self.base + "/new")
        self.run_task(restored, resume=True)
        self.assertEqual(restored.state, "done", restored.error)
        self.assertEqual(Path(restored.final_path).read_bytes(), self.content)

    def test_pending_browser_reconnect_survives_desktop_restart(self):
        task = self.interrupted_task()
        task.extra_headers = {"Cookie": "session=old"}
        task.replace_url(self.base + "/browser", browser_headers={"Cookie": "session=fresh"})
        restored = self.restore_gui_task(task)
        self.assertEqual(restored.extra_headers, {"Cookie": "session=old"})
        self.assertEqual(restored._pending_browser_headers["Cookie"], "session=fresh")
        self.run_task(restored, resume=True)
        self.assertEqual(restored.state, "done", restored.error)
        self.assertEqual(Path(restored.final_path).read_bytes(), self.content)

    def test_paused_worker_finishes_before_replacement_starts(self):
        task = DownloadTask(self.base + "/new", self.temp.name, filename="file.bin", threads=1)
        started, release = threading.Event(), threading.Event()
        download = task._download_one_attempt

        def delayed(*args):
            started.set()
            if not release.wait(5):
                raise AssertionError("test did not release old worker")
            return download(*args)

        with patch("fetchdock.downloader.http_open", side_effect=self.fetch), \
                patch.object(task, "_download_one_attempt", side_effect=delayed):
            task.start()
            self.assertTrue(started.wait(5))
            old_worker = task._worker
            task.pause()
            task.replace_url(self.base + "/fresh")
            task.resume()
            release.set()
            task._worker.join(10)
        self.assertFalse(old_worker.is_alive())
        self.assertFalse(task._worker.is_alive())
        self.assertEqual(task.state, "done", task.error)
        self.assertEqual(task.url, self.base + "/fresh")
        self.assertEqual(Path(task.final_path).read_bytes(), self.content)


class RefreshInputTests(unittest.TestCase):
    def test_hf_login_page_is_not_saved_as_a_download(self):
        with tempfile.TemporaryDirectory() as directory:
            task = DownloadTask(SOURCE, directory)
            with patch.object(task, "_probe_url", return_value=(
                    128, True, None, None, "text/html", "https://huggingface.co/login")):
                task.start()
                task._worker.join(5)
            self.assertEqual(task.state, "expired")
            self.assertEqual(list(Path(directory).iterdir()), [])

    def test_hf_identity_preserves_repo_kind_revision_and_nested_path(self):
        for prefix in ("", "datasets/", "spaces/"):
            url = "https://huggingface.co/%sowner/repo/blob/release%%2F1/a/b.bin?x=1#readme" % prefix
            self.assertEqual(hf_source_url(url),
                             "https://huggingface.co/%sowner/repo/resolve/release%%2F1/a/b.bin?x=1&download=true" % prefix)
        for url in ("https://cdn-lfs.huggingface.co/file.bin?signature=x",
                    "https://huggingface.co/owner/repo/tree/main",
                    "https://huggingface.co.evil/owner/repo/resolve/main/file",
                    "https://huggingface.co:444/owner/repo/resolve/main/file"):
            self.assertIsNone(hf_source_url(url))

    def test_failed_command_with_url_output_is_rejected(self):
        result = subprocess.CompletedProcess("helper", 1, b"https://example.com/file\n", b"failed")
        with patch("fetchdock.downloader.subprocess.run", return_value=result), self.assertRaises(RuntimeError):
            make_command_refresh("helper")("https://example.com/old")
        result.returncode = 0
        with patch("fetchdock.downloader.subprocess.run", return_value=result):
            self.assertEqual(make_command_refresh("helper")("old"), "https://example.com/file")

    def test_invalid_replacement_is_rejected_before_changing_task(self):
        task = DownloadTask("https://example.com/old", ".")
        for url in ("http://", "file:///tmp/file", "https://user:secret@example.com/file",
                    "https://example.com/a\r\nHeader: x", "https://example.com:0/file"):
            self.assertFalse(valid_download_url(url))
            with self.assertRaises(ValueError):
                task.replace_url(url)
        self.assertEqual(task.url, "https://example.com/old")


if __name__ == "__main__":
    unittest.main()
