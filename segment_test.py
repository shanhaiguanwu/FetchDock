"""Check real segment counters without external network access or user settings."""

import io
from pathlib import Path
import re
import tempfile
import threading
import unittest
from unittest.mock import patch
import xml.etree.ElementTree as ET

from downloader import DownloadTask
from hls_downloader import HlsDownloader
from dash_downloader import DashDownloader


class Response(io.BytesIO):
    status = 206

    def __init__(self, body, content_range=None):
        super().__init__(body)
        self.headers = {"Content-Range": content_range} if content_range else {}


class SegmentTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="segments-")
        self.addCleanup(self.temp.cleanup)

    def test_http_resume_and_completed_parts(self):
        payload = b"abcdefghij"
        task = DownloadTask("https://example.invalid/file", self.temp.name,
                            filename="file.bin", threads=3)
        task.total = len(payload)
        task.final_path = str(Path(self.temp.name) / "file.bin")
        task._plan()
        Path(task._part_path(0)).write_bytes(b"ab")
        Path(task._part_path(1)).write_bytes(b"efgh")

        def fetch(request, **kwargs):
            start, end = map(int, re.search(r"bytes=(\d+)-(\d+)", request.get_header("Range")).groups())
            return Response(payload[start:end + 1], "bytes %d-%d/%d" % (start, end, len(payload)))

        with patch("downloader.http_open", side_effect=fetch), patch("downloader.CHUNK_SIZE", 2):
            self.assertEqual(task._run_segments(), "ok")
        self.assertEqual([(d, n) for _, d, n, _ in task.get_segments()], [(4, 4), (4, 4), (2, 2)])
        self.assertEqual(task.downloaded_total(), len(payload))
        self.assertEqual(b"".join(Path(task._part_path(i)).read_bytes() for i in range(3)), payload)
        with patch("downloader.os.path.getsize", side_effect=AssertionError("UI read disk")):
            self.assertEqual(len(task.get_segments()), 3)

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

        with patch("downloader.http_open", side_effect=fetch), \
                patch("downloader.CHUNK_SIZE", 8), patch("downloader.MIN_SPLIT_SIZE", 16):
            self.assertEqual(task._run_segments(), "ok", task.error)
        self.assertEqual(task._segments, [(0, 0, 35), (2, 36, 63), (1, 64, 127)])
        for idx, start, end in task._segments:
            self.assertEqual(Path(task._part_path(idx)).read_bytes(), payload[start:end + 1])
        self.assertEqual(task.downloaded_total(), len(payload))
        task._merge()
        self.assertEqual(Path(task.final_path).read_bytes(), payload)

    def test_failed_checkpoint_does_not_split_an_active_range(self):
        task = DownloadTask("https://example.invalid/file", self.temp.name, threads=2)
        task._segments = [(0, 0, 15), (1, 16, 31)]
        task._active_ends = {0: 15}
        task._segment_downloaded = {0: 2, 1: 16}
        with patch("downloader.MIN_SPLIT_SIZE", 4), patch.object(task, "_save_meta", return_value=False):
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
        with patch("downloader.http_open", return_value=response):
            self.assertEqual(task._run_segments(), "ok")
        self.assertEqual(task.get_segments(), [("01", 5, None, "B")])

    def test_hls_counts_successes_and_ignores_dry_probe(self):
        task = HlsDownloader("https://example.invalid/list.m3u8", self.temp.name)
        with patch("hls_downloader.http_open", side_effect=lambda *a, **k: Response(b"ts")):
            task._fetch_segment("https://example.invalid/a.ts", None, 0, 0, dry=True)
            self.assertEqual(task.get_segments(), [])
            merged = task._download_all(["a.ts", "b.ts", "c.ts"], None, 0)
        self.assertEqual(task.get_segments(), [("HLS", 3, 3, "片")])
        self.assertEqual(Path(merged).read_bytes(), b"tststs")

    def test_hls_tasks_do_not_overwrite_each_others_merge_file(self):
        first = HlsDownloader("https://example.invalid/one.m3u8", self.temp.name)
        second = HlsDownloader("https://example.invalid/two.m3u8", self.temp.name)
        with patch("hls_downloader.http_open", side_effect=lambda *a, **k: Response(b"first")):
            one = first._download_all(["a.ts"], None, 0)
        with patch("hls_downloader.http_open", side_effect=lambda *a, **k: Response(b"second")):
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
