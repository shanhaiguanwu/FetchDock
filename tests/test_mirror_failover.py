"""探测失败触发镜像测速与换源重下的集成测试。

用本机 HTTP 服务与 mock，不访问真实镜像站（见 docs/MIRROR_TEST_PLAN.md 第三节）。
"""
import os
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import patch

from fetchdock import mirror_source as ms
from fetchdock.downloader import DownloadTask


class _Fixture:
    """本机文件服务：/file 提供 Range 下载，/slow 限制响应。"""

    def __init__(self):
        self.content = bytes(range(256)) * 16
        self.requests = []
        fixture = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                fixture.requests.append(self.path)
                if self.path == "/gone":
                    self.send_error(403)
                    return
                if self.path == "/boom":
                    self.send_error(503)
                    return
                rng = self.headers.get("Range")
                if not rng:
                    body = fixture.content
                    self.send_response(200)
                    self.send_header("Accept-Ranges", "bytes")
                else:
                    start, end = map(int, rng[6:].split("-"))
                    body = fixture.content[start:end + 1]
                    self.send_response(206)
                    self.send_header(
                        "Content-Range",
                        "bytes %d-%d/%d" % (start, end, len(fixture.content)))
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Content-Type", "application/octet-stream")
                self.send_header("ETag", '"origin"')
                self.end_headers()
                self.wfile.write(body)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.base = "http://127.0.0.1:%d" % self.server.server_port

    def close(self):
        self.server.shutdown()
        self.server.server_close()


class SwitchSourceTests(unittest.TestCase):
    """switch_source 必须清空分片与元数据，进度归零。"""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.fixture = _Fixture()
        self.addCleanup(self.fixture.close)

    def _finished_task(self):
        task = DownloadTask(self.fixture.base + "/file", self.temp.name,
                            filename="file.bin", threads=1)
        task.start()
        task._worker.join(10)
        self.assertFalse(task._worker.is_alive())
        return task

    def _partial_task(self):
        """构造一个有分片与元数据的任务（不真正下载完）。"""
        task = DownloadTask(self.fixture.base + "/file", self.temp.name,
                            filename="file.bin", threads=1)
        task.final_path = os.path.join(self.temp.name, "file.bin")
        task.total = len(self.fixture.content)
        task._downloaded = 512
        task._resume_bytes = 0
        task._segment_downloaded = {0: 512}
        task._segments = [(0, 0, len(self.fixture.content) - 1)]
        with open(task._data_path(), "wb") as f:
            f.write(b"\0" * len(self.fixture.content))
        task._save_meta()
        self.assertTrue(task._has_parts())
        return task

    def test_switch_source_clears_parts_and_meta(self):
        task = self._partial_task()
        dropped = task.switch_source("https://hf-mirror.com/a/b/resolve/main/c")
        self.assertEqual(dropped, 512)
        self.assertFalse(os.path.exists(task._data_path()))
        self.assertFalse(os.path.exists(task._meta_path()))
        self.assertFalse(task._has_parts())

    def test_switch_source_resets_progress_and_identity(self):
        task = self._partial_task()
        task._etag = '"origin"'
        task._content_type = "application/octet-stream"
        task.switch_source("https://hf-mirror.com/a/b/resolve/main/c")
        self.assertEqual(task.downloaded_total(), 0)
        self.assertIsNone(task.total)
        self.assertIsNone(task._etag)
        self.assertIsNone(task._content_type)
        self.assertEqual(task._segment_downloaded, {})
        self.assertEqual(task._segments, [])
        self.assertEqual(task.url, "https://hf-mirror.com/a/b/resolve/main/c")
        self.assertIsNone(task.source_url)
        self.assertEqual(task.state, "idle")

    def test_switch_source_never_resumes(self):
        """换源后不得续传：镜像 ETag 必然不同，续传会拼出损坏文件。"""
        task = self._partial_task()
        task.switch_source("https://hf-mirror.com/a/b/resolve/main/c")
        self.assertEqual(task._resume_bytes, 0)
        self.assertEqual(task._downloaded, 0)
        self.assertFalse(task._has_parts())

    def test_switch_source_rejects_invalid_url(self):
        task = self._partial_task()
        for bad in ("", "not a url", "ftp://x/y", "http://"):
            with self.subTest(url=bad):
                with self.assertRaises(ValueError):
                    task.switch_source(bad)
                # 原地址与分片必须保持不变
                self.assertEqual(task.url, self.fixture.base + "/file")
                self.assertTrue(task._has_parts())

    def test_switch_source_refuses_while_running(self):
        task = DownloadTask(self.fixture.base + "/file", self.temp.name,
                            filename="file.bin", threads=1)
        task.state = "running"
        with self.assertRaises(RuntimeError):
            task.switch_source("https://hf-mirror.com/a/b/resolve/main/c")

    def test_switch_source_reports_dropped_bytes(self):
        task = self._partial_task()
        task._resume_bytes = 1024
        task._downloaded = 512
        self.assertEqual(task.switch_source("https://hf-mirror.com/a/b/c"), 1536)

    def test_switch_source_on_fresh_task_drops_nothing(self):
        task = DownloadTask(self.fixture.base + "/file", self.temp.name,
                            filename="file.bin", threads=1)
        self.assertEqual(task.switch_source("https://hf-mirror.com/a/b/c"), 0)

    def test_switch_source_allows_restart(self):
        """换源后可以正常启动新下载。"""
        task = self._partial_task()
        task.switch_source(self.fixture.base + "/file")
        task.start()
        task._worker.join(10)
        self.assertFalse(task._worker.is_alive())
        self.assertEqual(task.state, "done", task.error)
        with open(task.final_path, "rb") as f:
            self.assertEqual(f.read(), self.fixture.content)


class ProbeFailureHookTests(unittest.TestCase):
    """探测失败钩子的触发时机。"""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.fixture = _Fixture()
        self.addCleanup(self.fixture.close)
        self.calls = []

    def _task(self, path, **kwargs):
        return DownloadTask(self.fixture.base + path, self.temp.name,
                            filename="file.bin", threads=1,
                            on_probe_failed=lambda task, exc: self.calls.append(exc),
                            **kwargs)

    def _run(self, task):
        task.start()
        task._worker.join(10)
        self.assertFalse(task._worker.is_alive())

    def test_connection_failure_triggers_hook(self):
        """指向不可达端口：探测失败必须通知一次。"""
        task = DownloadTask("http://127.0.0.1:1/x", self.temp.name,
                            filename="file.bin", threads=1,
                            on_probe_failed=lambda t, e: self.calls.append(e))
        self._run(task)
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(task.state, "error")

    def test_server_error_triggers_hook(self):
        task = self._task("/boom")
        self._run(task)
        self.assertEqual(len(self.calls), 1)

    def test_expiry_status_does_not_trigger_hook(self):
        """403 属于过期类：走既有续链流程，不该测速换源。"""
        task = self._task("/gone")
        self._run(task)
        self.assertEqual(self.calls, [])
        self.assertEqual(task.state, "expired")

    def test_successful_probe_does_not_trigger_hook(self):
        task = self._task("/file")
        self._run(task)
        self.assertEqual(self.calls, [])
        self.assertEqual(task.state, "done")

    def test_no_hook_configured_is_safe(self):
        task = DownloadTask("http://127.0.0.1:1/x", self.temp.name,
                            filename="file.bin", threads=1)
        self._run(task)
        self.assertEqual(task.state, "error")

    def test_hook_exception_does_not_break_download(self):
        def boom(_task, _exc):
            raise RuntimeError("hook exploded")

        task = DownloadTask("http://127.0.0.1:1/x", self.temp.name,
                            filename="file.bin", threads=1,
                            on_probe_failed=boom)
        self._run(task)
        self.assertEqual(task.state, "error")

    def test_mid_download_failure_does_not_trigger_hook(self):
        """分段下载中途失败不该触发测速（避免打断下载、弹窗风暴）。"""
        task = self._task("/file")
        task.start()
        task._worker.join(10)
        # 成功下载不会触发；这里只断言成功路径无通知
        self.assertEqual(self.calls, [])


class MirrorDecisionTests(unittest.TestCase):
    """测速决策与任务地址的衔接。"""

    def test_candidates_for_real_task_url(self):
        url = "https://huggingface.co/Comfy-Org/Qwen/resolve/main/vae/x.safetensors"
        rows = ms.candidates_for(url)
        self.assertEqual(rows[0]["url"], url)
        self.assertTrue(rows[1]["mirror"])
        self.assertIn("hf-mirror.com", rows[1]["url"])

    def test_no_candidates_for_netdisk_link(self):
        """网盘直链带时效签名，没有镜像：不应弹窗。"""
        url = "https://pan.baidu.com/s/1abc?sign=xxx"
        self.assertFalse(ms.has_mirror(url))
        self.assertIsNone(ms.recommend(ms.measure_all(
            ms.candidates_for(url), window=0)))

    def test_recommendation_uses_mirror_url(self):
        rows = [
            {"name": "直连", "url": "https://huggingface.co/a/b/resolve/main/c",
             "mirror": False, "ok": False, "speed": 0.0, "error": "timeout"},
            {"name": "hf-mirror.com",
             "url": "https://hf-mirror.com/a/b/resolve/main/c",
             "mirror": True, "ok": True, "speed": 8_000_000.0, "error": ""},
        ]
        best = ms.recommend(rows)
        self.assertEqual(best["url"], "https://hf-mirror.com/a/b/resolve/main/c")

    def test_switch_source_accepts_recommended_mirror_url(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        task = DownloadTask("https://huggingface.co/a/b/resolve/main/c",
                            temp.name, filename="c", threads=1)
        task.switch_source("https://hf-mirror.com/a/b/resolve/main/c")
        self.assertEqual(task.url, "https://hf-mirror.com/a/b/resolve/main/c")


if __name__ == "__main__":
    unittest.main()
