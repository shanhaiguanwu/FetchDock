"""单文件偏移写入布局：预分配、进度持久化、取消清理、降级、磁盘预检。"""
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from fetchdock.downloader import DATA_SUFFIX, META_VERSION, DownloadTask, PartialDownloadError


class Response(io.BytesIO):
    def __init__(self, body, content_range=None):
        super().__init__(body)
        self.status = 206
        self.headers = {"Content-Range": content_range} if content_range else {}

    def geturl(self):
        return "https://example.invalid/file"


PAYLOAD = bytes(range(256)) * 64          # 16 KiB


def range_server(payload, requests=None, fail_after=None):
    """返回 (fetch, requests)：fetch 按 Range 头切片并记录请求。"""
    requests = requests if requests is not None else []

    def fetch(request, **kwargs):
        rng = request.get_header("Range")
        start, end = map(int, rng[6:].split("-"))
        end = min(end, len(payload) - 1) if end else len(payload) - 1
        requests.append((start, end))
        body = payload[start:end + 1]
        if fail_after is not None and start + fail_after < end:
            body = body[:fail_after]
            raise PartialDownloadError("simulated short read")
        return Response(body, "bytes %d-%d/%d" % (start, end, len(payload)))
    return fetch, requests


class LayoutTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="layout-")
        self.addCleanup(self.temp.cleanup)
        self.out = self.temp.name

    def make(self, payload=PAYLOAD, threads=4):
        task = DownloadTask("https://example.invalid/file", self.out,
                            filename="file.bin", threads=threads)
        task.total = len(payload)
        task.final_path = str(Path(self.out) / "file.bin")
        return task

    # -------------------- 预分配与完成 --------------------

    def test_plan_preallocates_a_single_data_file_and_finalize_only_renames(self):
        task = self.make()
        task._plan()
        data = Path(task._data_path())
        self.assertTrue(data.exists())
        self.assertEqual(data.name, "file.bin" + DATA_SUFFIX)
        self.assertEqual(data.stat().st_size, len(PAYLOAD))
        self.assertEqual(task._legacy_parts(), [])
        fetch, requests = range_server(PAYLOAD)
        with patch("fetchdock.downloader.http_open", side_effect=fetch):
            self.assertEqual(task._run_segments(), "ok")
        replaced = []
        real_replace = os.replace

        def spy_replace(src, dst, *a, **k):
            replaced.append((src, dst))
            return real_replace(src, dst, *a, **k)

        with patch("fetchdock.downloader.os.replace", side_effect=spy_replace), \
                patch("fetchdock.downloader.shutil.copyfileobj", side_effect=AssertionError("no merge copy allowed")):
            task._finalize()
        self.assertEqual(replaced, [(str(data), str(Path(self.out) / "file.bin"))])
        self.assertEqual(Path(task.final_path).read_bytes(), PAYLOAD)
        self.assertEqual(sorted(os.listdir(self.out)), ["file.bin"])

    def test_metadata_records_format_and_downloaded_map(self):
        task = self.make()
        task._segments = [(0, 0, 4095), (1, 4096, 8191), (2, 8192, len(PAYLOAD) - 1)]
        task._segment_downloaded = {0: 100, 1: 4096, 2: 0}
        task._plan()
        meta = json.loads(Path(task._meta_path()).read_text(encoding="utf-8"))
        self.assertEqual(meta["format"], META_VERSION)
        self.assertEqual(meta["downloaded"], {"0": 100, "1": 4096, "2": 0})
        self.assertEqual(meta["segments"], [[0, 0, 4095], [1, 4096, 8191], [2, 8192, len(PAYLOAD) - 1]])

    # -------------------- 续传 --------------------

    def test_resume_continues_from_recorded_offsets_not_file_size(self):
        task = self.make(threads=2)
        task._plan()
        # 模拟已下 1/4：数据文件里前 4096 字节是真实内容，其余是预分配的零
        with open(task._data_path(), "r+b") as f:
            f.write(PAYLOAD[:4096])
        task._segment_downloaded = {0: 4096, 1: 0}
        task._save_meta()

        fresh = DownloadTask("https://example.invalid/file", self.out, filename="file.bin", threads=2)
        fresh.final_path = str(Path(self.out) / "file.bin")
        fresh._restore_resume_identity(fresh._load_meta())
        self.assertEqual(fresh._segment_downloaded, {0: 4096, 1: 0})
        self.assertEqual(fresh.total, len(PAYLOAD))
        fetch, requests = range_server(PAYLOAD)
        with patch("fetchdock.downloader.http_open", side_effect=fetch):
            self.assertEqual(fresh._run_segments(), "ok")
        # 区间 0 从 4096 处继续，区间 1 从 8192 开始（它的起点），而不是从 0
        self.assertIn((4096, 8191), requests)
        self.assertEqual([r for r in requests if r[0] == 0], [], "completed prefix must not be re-downloaded")
        self.assertEqual(Path(fresh._data_path()).read_bytes(), PAYLOAD)

    def test_restart_after_interrupted_write_resumes_from_real_progress(self):
        """异常中断时内存进度表是真实写入数；重试必须用它而不是区间起点。"""
        task = self.make(threads=1)
        task._segments = [(0, 0, len(PAYLOAD) - 1)]
        task._plan()
        calls = []

        def flaky(request, **kwargs):
            rng = request.get_header("Range")
            start, end = map(int, rng[6:].split("-"))
            calls.append(start)
            if len(calls) == 1:
                # 第一次：写了 300 字节后断开
                resp = Response(PAYLOAD[start:start + 300], "bytes %d-%d/%d" % (start, end, len(PAYLOAD)))
                return resp
            return Response(PAYLOAD[start:end + 1], "bytes %d-%d/%d" % (start, end, len(PAYLOAD)))

        with patch("fetchdock.downloader.http_open", side_effect=flaky), patch("fetchdock.downloader.MAX_RETRY", 5), \
                patch("fetchdock.downloader.time.sleep"):
            self.assertEqual(task._run_segments(), "ok")
        self.assertEqual(calls[:2], [0, 300], "second request must start where the first one stopped writing")
        self.assertEqual(Path(task._data_path()).read_bytes(), PAYLOAD)

    def test_forced_exit_after_small_write_resumes_without_corrupting_file(self):
        payload = PAYLOAD[:4096]
        worker = """
import os
import sys
from unittest.mock import patch
from tests.test_layout import DownloadTask, PAYLOAD, Response

class Interrupted(Response):
    def read(self, amount):
        if self.tell():
            os._exit(47)
        return super().read(amount)

task = DownloadTask("https://example.invalid/file", sys.argv[1], filename="file.bin", threads=1)
task.final_path = os.path.join(sys.argv[1], "file.bin")
task.total = 4096
task._plan()
with patch("fetchdock.downloader.http_open", return_value=Interrupted(PAYLOAD[:4096], "bytes 0-4095/4096")):
    task._download_one_attempt(0, 0, 4095, 0, 4096)
"""
        result = subprocess.run([sys.executable, "-B", "-c", worker, self.out], timeout=10)
        self.assertEqual(result.returncode, 47)
        fresh = self.make(payload, threads=1)
        fresh._restore_resume_identity(fresh._load_meta())
        self.assertEqual(fresh._segment_downloaded, {0: len(payload)})
        with patch("fetchdock.downloader.http_open", side_effect=AssertionError("checkpoint bytes must be reused")):
            self.assertEqual(fresh._run_segments(), "ok")
        fresh._finalize()
        self.assertEqual(Path(fresh.final_path).read_bytes(), payload)

    def test_old_single_file_checkpoint_redownloads_unverified_bytes(self):
        task = self.make(threads=1)
        task._plan()
        checkpoint = Path(task._meta_path())
        meta = json.loads(checkpoint.read_text(encoding="utf-8"))
        meta.update(format=2, downloaded={"0": len(PAYLOAD)})
        checkpoint.write_text(json.dumps(meta), encoding="utf-8")

        fresh = self.make(threads=1)
        fresh._restore_resume_identity(fresh._load_meta())
        fetch, requests = range_server(PAYLOAD)
        with patch("fetchdock.downloader.http_open", side_effect=fetch):
            self.assertEqual(fresh._run_segments(), "ok")
        fresh._finalize()
        self.assertEqual(requests, [(0, len(PAYLOAD) - 1)])
        self.assertEqual(Path(fresh.final_path).read_bytes(), PAYLOAD)

    def test_retry_does_not_reuse_memory_progress_when_data_file_is_missing(self):
        task = self.make(threads=1)
        task._plan()
        task._segment_downloaded[0] = len(PAYLOAD)
        Path(task._data_path()).unlink()
        fetch, requests = range_server(PAYLOAD)
        with patch.object(task, "_probe", return_value=(
                len(PAYLOAD), True, task.filename, "application/octet-stream", None, task.url)), \
                patch("fetchdock.downloader.http_open", side_effect=fetch):
            task._run()
        self.assertEqual(task.state, "done", task.error)
        self.assertEqual(requests, [(0, len(PAYLOAD) - 1)])
        self.assertEqual(Path(task.final_path).read_bytes(), PAYLOAD)

    def test_legacy_migration_retains_original_until_checkpoint_is_saved(self):
        task = self.make(threads=2)
        legacy = Path(task.final_path + ".part.0")
        legacy.write_bytes(PAYLOAD[:1024])
        real_open = open

        def interrupt_copy(path, *args, **kwargs):
            if Path(path) == legacy:
                raise OSError("migration interrupted")
            return real_open(path, *args, **kwargs)

        with patch("fetchdock.downloader.open", side_effect=interrupt_copy, create=True):
            with self.assertRaisesRegex(OSError, "migration interrupted"):
                task._plan()
        self.assertTrue(legacy.is_file())
        self.assertEqual(Path(task._data_path()).stat().st_size, len(PAYLOAD))

        fresh = self.make(threads=2)
        with patch.object(fresh, "_save_meta", return_value=False):
            with self.assertRaisesRegex(OSError, "无法保存分片布局"):
                fresh._plan()
        self.assertEqual(legacy.read_bytes(), PAYLOAD[:1024])

        fresh = self.make(threads=2)
        fresh._plan()
        self.assertFalse(legacy.exists())
        self.assertEqual(Path(fresh._data_path()).read_bytes()[:1024], PAYLOAD[:1024])
        self.assertEqual(json.loads(Path(fresh._meta_path()).read_text())["downloaded"]["0"], 1024)

    # -------------------- 进度持久化 --------------------

    def test_progress_is_persisted_throttled_and_always_after_threads_exit(self):
        task = self.make()
        task._plan()
        saves = []
        real_save = task._save_meta

        def counting_save(segments=None):
            saves.append(time.time())
            return real_save(segments)

        task._save_meta = counting_save
        task._meta_dirty = 0
        task._persist_progress()
        self.assertEqual(len(saves), 1, "first call after a long gap persists")
        task._persist_progress()
        self.assertEqual(len(saves), 1, "within 2 seconds it is throttled")
        task._persist_progress(force=True)
        self.assertEqual(len(saves), 2, "force bypasses the throttle")
        task._segment_downloaded[0] = 10
        with patch("fetchdock.downloader.http_open", side_effect=range_server(PAYLOAD)[0]):
            task._run_segments()
        self.assertGreaterEqual(len(saves), 3, "progress is flushed when worker threads exit")

    # -------------------- 取消 --------------------

    def test_cancel_removes_data_file_after_worker_exits(self):
        """cancel() 曾与仍在写入的分片线程竞争而残留 .part.N；现在由工作线程退出时清理。"""
        task = self.make(threads=2)
        task._plan()

        class Trickle(io.BytesIO):
            """每读一块睡 20ms，保证任务在取消时仍在下载途中。"""
            def __init__(self, body, rng):
                super().__init__(body)
                self.status = 206
                self.headers = {"Content-Range": rng}

            def read(self, amount=-1):
                chunk = super().read(min(amount, 256))
                time.sleep(0.02)
                return chunk

        def slow(request, **kwargs):
            start, end = map(int, request.get_header("Range")[6:].split("-"))
            return Trickle(PAYLOAD[start:end + 1], "bytes %d-%d/%d" % (start, end, len(PAYLOAD)))

        probe = (len(PAYLOAD), True, '"etag"', None, "application/octet-stream", task.url)
        with patch("fetchdock.downloader.http_open", side_effect=slow), patch("fetchdock.downloader.CHUNK_SIZE", 64), \
                patch.object(task, "_probe_url", return_value=probe):
            task.state = "idle"
            task.start()
            deadline = time.time() + 5
            while time.time() < deadline and task.downloaded_total() == 0:
                time.sleep(0.01)
            self.assertGreater(task.downloaded_total(), 0)
            task.cancel()
            task._worker.join(10)
        self.assertEqual(task.state, "cancelled")
        self.assertEqual(sorted(os.listdir(self.out)), [], "no data file, no metadata, no legacy parts")

    def test_cancel_keep_parts_preserves_data_for_later_resume(self):
        task = self.make(threads=2)
        task._plan()

        class Trickle(io.BytesIO):
            def __init__(self, body, rng):
                super().__init__(body)
                self.status = 206
                self.headers = {"Content-Range": rng}

            def read(self, amount=-1):
                chunk = super().read(min(amount, 256))
                time.sleep(0.02)
                return chunk

        def slow(request, **kwargs):
            start, end = map(int, request.get_header("Range")[6:].split("-"))
            return Trickle(PAYLOAD[start:end + 1], "bytes %d-%d/%d" % (start, end, len(PAYLOAD)))

        probe = (len(PAYLOAD), True, '"etag"', None, "application/octet-stream", task.url)
        with patch("fetchdock.downloader.http_open", side_effect=slow), patch("fetchdock.downloader.CHUNK_SIZE", 64), \
                patch.object(task, "_probe_url", return_value=probe):
            task.state = "idle"
            task.start()
            deadline = time.time() + 5
            while time.time() < deadline and task.downloaded_total() == 0:
                time.sleep(0.01)
            task.cancel(keep_parts=True)
            task._worker.join(10)
        self.assertTrue(Path(task._data_path()).exists())
        self.assertTrue(Path(task._meta_path()).exists())
        self.assertGreater(task.downloaded_total(), 0)

    def test_cancel_interrupts_a_rate_limited_download_promptly(self):
        """限速等待曾用裸 sleep，取消要等满一个配额窗口（1s 以上）；现在用事件等待。"""
        task = self.make(threads=2)
        task.max_rate = 1024                 # 1 KB/s，写满配额后线程会进入限速等待

        class Trickle(io.BytesIO):
            def __init__(self, body, rng):
                super().__init__(body)
                self.status = 206
                self.headers = {"Content-Range": rng}

            def read(self, amount=-1):
                time.sleep(0.01)
                return super().read(min(amount, 512))

        def slow(request, **kwargs):
            start, end = map(int, request.get_header("Range")[6:].split("-"))
            return Trickle(PAYLOAD[start:end + 1], "bytes %d-%d/%d" % (start, end, len(PAYLOAD)))

        probe = (len(PAYLOAD), True, '"etag"', None, "application/octet-stream", task.url)
        with patch("fetchdock.downloader.http_open", side_effect=slow), patch("fetchdock.downloader.CHUNK_SIZE", 256), \
                patch.object(task, "_probe_url", return_value=probe):
            task.state = "idle"
            task.start()
            deadline = time.time() + 5
            while time.time() < deadline and task.downloaded_total() < 1024:
                time.sleep(0.01)
            self.assertGreaterEqual(task.downloaded_total(), 1024, "quota must be exhausted first")
            started = time.time()
            task.cancel()
            elapsed = time.time() - started
            task._worker.join(5)
        self.assertLess(elapsed, 1.0, "cancel must not wait for the rate window")
        self.assertEqual(task.state, "cancelled")
        self.assertEqual(sorted(os.listdir(self.out)), [])

    # -------------------- 降级与磁盘预检 --------------------

    def test_degrade_wipes_data_and_restarts_single_thread(self):
        task = self.make(threads=2)
        task._segments = [(0, 0, 8191), (1, 8192, len(PAYLOAD) - 1)]
        task._plan()
        with open(task._data_path(), "r+b") as f:
            f.write(b"\xaa" * 8192)       # 不可信的旧数据（PAYLOAD 不含 0xaa）

        def ignoring_range(request, **kwargs):
            resp = Response(PAYLOAD)       # 200 整包，忽略 Range
            resp.status = 200
            return resp

        with patch("fetchdock.downloader.http_open", side_effect=ignoring_range):
            self.assertEqual(task._run_segments(), "degrade")
        # 主流程模拟：清理后按整包模式重下
        task._cleanup()
        task._use_range = False
        task.threads = 1
        task._resume_bytes = 0
        task._downloaded = 0
        task._segment_downloaded = {}
        task._segments = []
        task._plan()
        self.assertEqual(task._segments, [(0, None, None)])
        with patch("fetchdock.downloader.http_open", side_effect=ignoring_range):
            self.assertEqual(task._run_segments(), "ok")
        self.assertEqual(Path(task._data_path()).read_bytes(), PAYLOAD)
        self.assertNotIn(b"\xaa" * 64, Path(task._data_path()).read_bytes())

    def test_disk_space_precheck_blocks_before_any_file_is_created(self):
        task = self.make()
        usage = shutil.disk_usage(self.out)
        tiny = type("Usage", (), {"free": len(PAYLOAD) - 1, "total": usage.total, "used": usage.used})
        with patch("fetchdock.downloader.shutil.disk_usage", return_value=tiny):
            with self.assertRaisesRegex(IOError, "磁盘空间不足"):
                task._plan()
        self.assertFalse(Path(task._data_path()).exists(), "precheck must run before preallocation")

    def test_disk_space_precheck_counts_only_remaining_bytes_on_resume(self):
        task = self.make(threads=1)
        Path(task._data_path()).write_bytes(PAYLOAD[:-100])
        usage = shutil.disk_usage(self.out)
        small = type("Usage", (), {"free": 150, "total": usage.total, "used": usage.used})
        with patch("fetchdock.downloader.shutil.disk_usage", return_value=small):
            task._plan()
        with patch("fetchdock.downloader.shutil.disk_usage", side_effect=AssertionError("file is already allocated")):
            self.make(threads=1)._plan()
        self.assertEqual(Path(task._data_path()).stat().st_size, len(PAYLOAD))

    # -------------------- 边界 --------------------

    def test_finalize_refuses_when_a_range_is_incomplete(self):
        task = self.make(threads=2)
        task._plan()
        task._segment_downloaded[task._segments[0][0]] = 10
        with self.assertRaisesRegex(IOError, "未完成"):
            task._finalize()
        self.assertTrue(Path(task._data_path()).exists(), "data is kept for later resume")
        self.assertFalse(Path(task.final_path).exists())

    def test_finalize_rejects_size_mismatch(self):
        task = self.make(threads=1)
        task._plan()
        for idx, _s, _e in task._segments:
            task._segment_downloaded[idx] = 10 ** 6
        with open(task._data_path(), "r+b") as f:
            f.truncate(len(PAYLOAD) - 1)
        with self.assertRaisesRegex(IOError, "大小不一致"):
            task._finalize()
        self.assertFalse(Path(task.final_path).exists())


if __name__ == "__main__":
    unittest.main()
