"""Check real segment counters without external network access or user settings."""

import io
import os
from pathlib import Path
import re
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch
import xml.etree.ElementTree as ET

from fetchdock.downloader import DownloadTask
from fetchdock.hls_downloader import HlsDownloader
from fetchdock.dash_downloader import DashDownloader


class Response(io.BytesIO):
    status = 206

    def __init__(self, body, content_range=None):
        super().__init__(body)
        self.headers = {"Content-Range": content_range} if content_range else {}


class SegmentTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="segments-")
        self.addCleanup(self.temp.cleanup)

    def test_legacy_parts_are_migrated_and_resumed(self):
        """<=2.0.4 的 .part.N 断点在续传前自动迁移进单文件布局，且不丢已完成字节。"""
        payload = b"abcdefghij"
        task = DownloadTask("https://example.invalid/file", self.temp.name,
                            filename="file.bin", threads=3)
        task.total = len(payload)
        task.final_path = str(Path(self.temp.name) / "file.bin")
        task._segments = [(0, 0, 3), (1, 4, 7), (2, 8, 9)]   # 与旧版 3 等分布局一致
        # 旧版遗留分片：分片 0 已下 2 字节（ab），分片 1 已下完（efgh），分片 2 未开始
        Path(str(Path(self.temp.name) / "file.bin") + ".part.0").write_bytes(b"ab")
        Path(str(Path(self.temp.name) / "file.bin") + ".part.1").write_bytes(b"efgh")
        self.assertTrue(task._has_parts())
        task._plan()                       # 预分配阶段负责把旧分片迁进数据文件

        def fetch(request, **kwargs):
            start, end = map(int, re.search(r"bytes=(\d+)-(\d+)", request.get_header("Range")).groups())
            # 续传起点必须尊重旧分片已完成的部分：区间 0 从 2 开始，区间 1 不再请求
            self.assertNotEqual(start, 4, "completed legacy part must not be re-downloaded")
            return Response(payload[start:end + 1], "bytes %d-%d/%d" % (start, end, len(payload)))

        with patch("fetchdock.downloader.http_open", side_effect=fetch), patch("fetchdock.downloader.CHUNK_SIZE", 2):
            self.assertEqual(task._run_segments(), "ok")
        self.assertEqual([(d, n) for _, d, n, _ in task.get_segments()], [(4, 4), (4, 4), (2, 2)])
        self.assertEqual(task.downloaded_total(), len(payload))
        data = Path(task._data_path()).read_bytes()
        self.assertEqual(data, payload.ljust(len(payload)))       # 单文件按偏移写入
        self.assertEqual(task._legacy_parts(), [], "legacy parts removed after migration")
        with patch("fetchdock.downloader.os.path.getsize", side_effect=AssertionError("UI read disk")):
            self.assertEqual(len(task.get_segments()), 3)
        task._finalize()
        self.assertEqual(Path(task.final_path).read_bytes(), payload)
        self.assertEqual(os.listdir(self.temp.name), ["file.bin"])

    def test_idle_worker_splits_a_slow_response_without_overlapping_writes(self):
        payload = bytes(range(128))
        task = DownloadTask("https://example.invalid/file", self.temp.name,
                            filename="file.bin", threads=2)
        task.total = len(payload)
        task.final_path = str(Path(self.temp.name) / task.filename)
        task._plan()
        prefix_written = threading.Event()
        helper_started = threading.Event()
        donor_closed = threading.Event()
        check = self

        class SlowResponse(Response):
            def read(self, amount):
                if self.tell() == 8:
                    prefix_written.set()
                    check.assertTrue(helper_started.wait(5), "idle worker did not take the tail")
                return super().read(amount)

            def close(self):
                donor_closed.set()
                super().close()

        def fetch(request, **kwargs):
            start, end = map(int, request.get_header("Range")[6:].split("-"))
            content_range = "bytes %d-%d/%d" % (start, end, len(payload))
            if start == 0:
                return SlowResponse(payload[start:end + 1], content_range)
            if start == 64:
                self.assertTrue(prefix_written.wait(5))
            else:
                self.assertEqual((start, end), (36, 63))
                helper_started.set()
                self.assertTrue(donor_closed.wait(5))
            return Response(payload[start:end + 1], content_range)

        with patch("fetchdock.downloader.http_open", side_effect=fetch), \
                patch("fetchdock.downloader.CHUNK_SIZE", 8), patch("fetchdock.downloader.MIN_SPLIT_SIZE", 16):
            self.assertEqual(task._run_segments(), "ok", task.error)
        self.assertEqual(task._segments, [(0, 0, 35), (2, 36, 63), (1, 64, 127)])
        data = Path(task._data_path()).read_bytes()      # 单文件：每个区间落在自己的偏移上
        for idx, start, end in task._segments:
            self.assertEqual(data[start:end + 1], payload[start:end + 1])
        self.assertEqual(task.downloaded_total(), len(payload))
        task._finalize()
        self.assertEqual(Path(task.final_path).read_bytes(), payload)

    def test_running_range_download_applies_higher_and_lower_thread_limits(self):
        payload = bytes(range(128))
        task = DownloadTask("https://example.invalid/file", self.temp.name,
                            filename="file.bin", threads=1)
        task.total = len(payload)
        task.final_path = str(Path(self.temp.name) / task.filename)
        task._plan()
        donor_waiting, helper_waiting = threading.Event(), threading.Event()
        let_donor_read, let_helper_read = threading.Event(), threading.Event()
        helper_closed = threading.Event()
        resumed = []

        class HeldResponse(Response):
            def __init__(self, body, content_range, waiting, release, closed=None):
                super().__init__(body, content_range)
                self.waiting, self.release, self.closed_event = waiting, release, closed

            def read(self, amount):
                if self.tell() == 8:
                    self.waiting.set()
                    if not self.release.wait(5):
                        raise TimeoutError("test segment was never released")
                return super().read(amount)

            def close(self):
                if self.closed_event is not None:
                    self.closed_event.set()
                super().close()

        def fetch(request, **_kwargs):
            start, end = map(int, request.get_header("Range")[6:].split("-"))
            body = payload[start:end + 1]
            content_range = "bytes %d-%d/%d" % (start, end, len(payload))
            if start == 0:
                return HeldResponse(body, content_range, donor_waiting, let_donor_read)
            if start == 68:
                return HeldResponse(body, content_range, helper_waiting, let_helper_read, helper_closed)
            resumed.append(start)
            return Response(body, content_range)

        with patch("fetchdock.downloader.http_open", side_effect=fetch), \
                patch("fetchdock.downloader.CHUNK_SIZE", 8), patch("fetchdock.downloader.MIN_SPLIT_SIZE", 16), \
                ThreadPoolExecutor(max_workers=1) as worker:
            result = worker.submit(task._run_segments)
            try:
                self.assertTrue(donor_waiting.wait(3))
                task.set_thread_limit(2)
                self.assertTrue(helper_waiting.wait(3), "raising the limit must start a second request")
                task.set_thread_limit(1)
                let_helper_read.set()
                self.assertTrue(helper_closed.wait(3), "the extra request must close before the original finishes")
            finally:
                let_helper_read.set()
                let_donor_read.set()
            self.assertEqual(result.result(timeout=5), "ok")
        self.assertEqual(resumed, [84])
        task._finalize()
        self.assertEqual(Path(task.final_path).read_bytes(), payload)

    def test_failed_checkpoint_does_not_split_an_active_range(self):
        task = DownloadTask("https://example.invalid/file", self.temp.name, threads=2)
        task._segments = [(0, 0, 15), (1, 16, 31)]
        task._active_ends = {0: 15}
        task._segment_downloaded = {0: 2, 1: 16}
        with patch("fetchdock.downloader.MIN_SPLIT_SIZE", 4), patch.object(task, "_save_meta", return_value=False):
            self.assertIsNone(task._split_active_segment())
        self.assertEqual(task._segments, [(0, 0, 15), (1, 16, 31)])
        self.assertEqual(task._active_ends, {0: 15})

    def test_unknown_size_remains_unknown(self):
        task = DownloadTask("https://example.invalid/file", self.temp.name)
        task._use_range = False
        task.final_path = str(Path(self.temp.name) / "unknown.bin")
        task._plan()
        response = Response(b"hello")
        response.status = 200
        with patch("fetchdock.downloader.http_open", return_value=response):
            self.assertEqual(task._run_segments(), "ok")
        self.assertEqual(task.get_segments(), [("01", 5, None, "B")])

    def test_hls_applies_live_limit_to_waiting_fragments(self):
        task = HlsDownloader("https://example.invalid/list.m3u8", self.temp.name, max_workers=1)
        started = [threading.Event() for _ in range(3)]
        release = [threading.Event() for _ in range(2)]
        request_lock = threading.Lock()
        requests = []

        def fetch(url, *_args):
            with request_lock:
                index = len(requests)
                requests.append(url)
                started[index].set()
            if index < len(release) and not release[index].wait(5):
                raise TimeoutError("test fragment was never released")
            return b"ts"

        with patch.object(task, "_fetch_segment", side_effect=fetch), ThreadPoolExecutor(max_workers=1) as worker:
            merged = worker.submit(task._download_all, ["a.ts", "b.ts", "c.ts"], None, 0)
            try:
                self.assertTrue(started[0].wait(3))
                self.assertFalse(started[1].is_set())
                task.set_thread_limit(2)
                self.assertTrue(started[1].wait(3))
                task.set_thread_limit(1)
                release[1].set()
                self.assertFalse(started[2].wait(0.1))
            finally:
                for event in release:
                    event.set()
            self.assertEqual(Path(merged.result(timeout=5)).read_bytes(), b"tststs")

    def test_hls_counts_successes_and_ignores_dry_probe(self):
        task = HlsDownloader("https://example.invalid/list.m3u8", self.temp.name)
        with patch("fetchdock.hls_downloader.http_open", side_effect=lambda *a, **k: Response(b"ts")):
            task._fetch_segment("https://example.invalid/a.ts", None, 0, 0, dry=True)
            self.assertEqual(task.get_segments(), [])
            merged = task._download_all(["a.ts", "b.ts", "c.ts"], None, 0)
        self.assertEqual(task.get_segments(), [("HLS", 3, 3, "片")])
        self.assertEqual(Path(merged).read_bytes(), b"tststs")

    def test_hls_tasks_do_not_overwrite_each_others_merge_file(self):
        first = HlsDownloader("https://example.invalid/one.m3u8", self.temp.name)
        second = HlsDownloader("https://example.invalid/two.m3u8", self.temp.name)
        with patch("fetchdock.hls_downloader.http_open", side_effect=lambda *a, **k: Response(b"first")):
            one = first._download_all(["a.ts"], None, 0)
        with patch("fetchdock.hls_downloader.http_open", side_effect=lambda *a, **k: Response(b"second")):
            two = second._download_all(["b.ts"], None, 0)
        self.assertNotEqual(one, two)
        self.assertEqual(Path(one).read_bytes(), b"first")
        self.assertEqual(Path(two).read_bytes(), b"second")

    def test_dash_counts_media_without_init_and_delegates_on_demand(self):
        task = DashDownloader("https://example.invalid/list.mpd", self.temp.name)
        track = {"rep": ET.Element("Representation", id="test"), "template": object()}
        with patch.object(task, "_build_segment_plan", return_value=("init", ["a", "b"])), \
                patch.object(task, "_fetch_binary", return_value=b"mp4"):
            task._download_track(None, track, "video")
            task._download_track(None, track, "audio")
        self.assertEqual(task.get_segments(), [("视频", 2, 2, "片"), ("音频", 2, 2, "片")])
        child = DownloadTask("https://example.invalid/video", self.temp.name)
        child._segments = [(0, 0, 7)]
        child._segment_downloaded = {0: 3}
        task._segment_counts.clear()
        task._track_tasks["video"] = child
        self.assertEqual(task.get_segments(), [("视频01", 3, 8, "B")])


if __name__ == "__main__":
    unittest.main()
