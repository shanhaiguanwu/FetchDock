"""Direct unit tests for fetchdock.download.worker logic."""
from collections import deque
import io
import urllib.error
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from fetchdock.download import worker
from fetchdock.download.errors import (
    CancelledError, PartialDownloadError, RangeNotSupportedError,
    UrlExpiredError, _WorkerRetired,
)
from fetchdock.download.net import DEFAULT_UA


class FakeEvent:
    def __init__(self, *, is_set=True, on_wait=None):
        self._is_set = is_set
        self.waits = []
        self.on_wait = on_wait

    def is_set(self):
        return self._is_set

    def set(self):
        self._is_set = True

    def clear(self):
        self._is_set = False

    def wait(self, timeout=None):
        self.waits.append(timeout)
        if self.on_wait is not None:
            self.on_wait(timeout)
        return self._is_set


class FakeResponse:
    def __init__(self, body=b"", *, status=206, headers=None, on_read=None):
        self.status = status
        self.headers = dict(headers or {})
        self._data = bytes(body)
        self._offset = 0
        self.closed = False
        self.reads = []
        self.on_read = on_read

    def read(self, size=-1):
        if self.on_read is not None:
            self.on_read(len(self.reads))
        self.reads.append(size)
        if size is None or size < 0:
            chunk = self._data[self._offset:]
            self._offset = len(self._data)
            return chunk
        chunk = self._data[self._offset:self._offset + size]
        self._offset += len(chunk)
        return chunk

    def close(self):
        self.closed = True


class MemoryFile(io.BytesIO):
    def __init__(self, initial=b"", *, write_limit=None):
        super().__init__(initial)
        self.close_called = False
        self.write_limit = write_limit
        self.write_calls = []

    def write(self, data):
        self.write_calls.append(bytes(data))
        if self.write_limit is not None:
            data = bytes(data)[:self.write_limit]
        return super().write(data)

    def close(self):
        self.close_called = True


class AttemptTask:
    def __init__(self, total=10):
        self.url = "http://example.test/file.bin"
        self.proxy = None
        self.context = None
        self.total = total
        self.thread_limit = 4
        self._use_range = True
        self._etag = '"etag"'
        self._content_type = "application/octet-stream"
        self.reject_webpage = False
        self._cancel_evt = FakeEvent(is_set=False)
        self._pause_evt = FakeEvent(is_set=True)
        self._active_ends = {}
        self._lock = threading.Lock()
        self._downloaded = 0
        self._segment_downloaded = {}
        self.logs = []
        self.throttled = []
        self.persisted = []
        self.open_calls = []
        self.file = None
        self.extra = {}
        self.merged_headers = []

    def _log(self, message):
        self.logs.append(message)

    def _merge_extra_headers(self, headers, extra_headers=None):
        self.merged_headers.append(dict(headers))
        headers.update(self.extra)

    def _open_data_file(self, truncate_to=None):
        self.open_calls.append(truncate_to)
        self.file = MemoryFile(b"\x00" * max(32, self.total + 8))
        if truncate_to is not None:
            self.file.seek(0)
            self.file.truncate(truncate_to)
        return self.file

    def _throttle(self, nbytes):
        self.throttled.append(nbytes)

    def _persist_progress(self, force=False):
        self.persisted.append(force)


def make_opener(response=None, error=None):
    requests = []

    def opener(request, proxy=None, context=None):
        headers = {key.lower(): value for key, value in request.header_items()}
        requests.append({
            "url": request.full_url,
            "range": headers.get("range"),
            "cookie": headers.get("cookie"),
            "ua": headers.get("user-agent"),
            "accept": headers.get("accept"),
            "proxy": proxy,
            "context": context,
        })
        if error is not None:
            raise error
        return response

    return opener, requests


def http_error(code, url="http://example.test/file.bin"):
    return urllib.error.HTTPError(url, code, "error", {}, io.BytesIO(b""))


class ThrottleTests(unittest.TestCase):
    def _task(self, max_rate):
        return type("ThrottleTask", (), {
            "max_rate": max_rate,
            "_lock": threading.Lock(),
            "_rate_start": 100.0,
            "_rate_bytes": 0,
            "_cancel_evt": FakeEvent(is_set=False),
            "_pause_evt": FakeEvent(is_set=True),
        })()

    def test_disabled_limit_returns_without_touching_budget(self):
        task = self._task(0)
        worker.throttle(task, 10 ** 6)
        self.assertEqual(task._rate_bytes, 0)

    def test_accumulates_within_same_window(self):
        task = self._task(100)
        with patch("fetchdock.download.worker.time.time", return_value=100.5):
            worker.throttle(task, 40)
            worker.throttle(task, 60)
        self.assertEqual(task._rate_bytes, 100)

    def test_resets_budget_after_one_second(self):
        task = self._task(100)
        task._rate_bytes = 80
        with patch("fetchdock.download.worker.time.time", return_value=102.0):
            worker.throttle(task, 50)
        self.assertEqual(task._rate_start, 102.0)
        self.assertEqual(task._rate_bytes, 50)

    def test_cancelled_during_over_quota_raises_and_rolls_back(self):
        task = self._task(10)
        task._cancel_evt.set()
        with patch("fetchdock.download.worker.time.time", return_value=100.5):
            with self.assertRaises(CancelledError):
                worker.throttle(task, 20)
        self.assertEqual(task._rate_bytes, 0)

    def test_running_task_polls_at_fifty_ms_until_window_resets(self):
        times = iter([100.5, 101.1])
        fake_pause = FakeEvent(is_set=True)
        task = self._task(10)
        task._rate_bytes = 8
        task._pause_evt = fake_pause
        with patch("fetchdock.download.worker.time.time", side_effect=lambda: next(times)):
            worker.throttle(task, 3)
        self.assertEqual(fake_pause.waits, [0.05])
        self.assertEqual(task._rate_start, 101.1)
        self.assertEqual(task._rate_bytes, 3)

    def test_paused_task_waits_for_window_or_resume(self):
        times = iter([100.5, 101.1])
        state = {"resumed": False, "waits": []}

        def on_wait(timeout):
            state["waits"].append(timeout)
            state["resumed"] = True

        fake_pause = type("TogglePause", (), {
            "is_set": lambda self: state["resumed"],
            "wait": lambda self, timeout=None: on_wait(timeout),
        })()
        task = self._task(10)
        task._rate_bytes = 8
        task._pause_evt = fake_pause
        with patch("fetchdock.download.worker.time.time", side_effect=lambda: next(times)):
            worker.throttle(task, 3)
        self.assertEqual(state["waits"], [0.5])
        self.assertEqual(task._rate_bytes, 3)


class PersistProgressTests(unittest.TestCase):
    def test_throttled_progress_and_forced_flush(self):
        saves = []

        class Task:
            _lock = threading.Lock()
            _meta_dirty = 100.0

            def _save_meta(self):
                saves.append(self._lock.locked())

        task = Task()
        with patch("fetchdock.download.worker.time.monotonic",
                   side_effect=[101.0, 102.0, 103.5]):
            worker.persist_progress(task)
            worker.persist_progress(task)
            worker.persist_progress(task)
        self.assertEqual(task._meta_dirty, 102.0)
        self.assertEqual(saves, [True])
        with patch("fetchdock.download.worker.time.monotonic", return_value=103.6):
            worker.persist_progress(task, force=True)
        self.assertEqual(saves, [True, True])
        self.assertEqual(task._meta_dirty, 103.6)


class OpenDataFileTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)

    def test_creates_and_truncates_data_file(self):
        path = self.root / "data.bin"
        task = type("Task", (), {"_data_path": lambda self: str(path)})()
        handle = worker.open_data_file(task, 5, open)
        try:
            self.assertTrue(path.is_file())
            self.assertEqual(path.stat().st_size, 5)
        finally:
            handle.close()
        path.write_bytes(b"abcdef")
        handle = worker.open_data_file(task, None, open)
        try:
            self.assertEqual(handle.read(), b"abcdef")
        finally:
            handle.close()
        handle = worker.open_data_file(task, 3, open)
        try:
            self.assertEqual(path.read_bytes(), b"abc")
        finally:
            handle.close()


class DownloadSegmentTests(unittest.TestCase):
    def _task(self):
        task = type("SegmentTask", (), {})()
        task._lock = threading.Lock()
        task._cancel_evt = FakeEvent(is_set=False)
        task._pause_evt = FakeEvent(is_set=True)
        task._segment_downloaded = {}
        task._active_ends = {}
        task._use_range = True
        task._resume_bytes = 0
        task.thread_limit = 4
        task.logs = []
        task.attempts = []
        task._log = task.logs.append
        return task

    def test_cancel_before_start_raises_without_attempt(self):
        task = self._task()
        task._cancel_evt.set()
        with self.assertRaises(CancelledError):
            worker.download_segment(task, 0, 0, 9, 0, 2, 1)
        self.assertEqual(task.attempts, [])

    def test_waits_for_pause_and_passes_effective_end_to_attempt(self):
        task = self._task()
        task._pause_evt = FakeEvent(is_set=False)
        task._active_ends = {0: 8}
        task._segment_downloaded = {0: 2}

        def attempt(*args):
            task.attempts.append(args)
            return 9

        task._download_one_attempt = attempt
        self.assertIsNone(worker.download_segment(task, 0, 0, 9, 1, 2, 1))
        self.assertEqual(task._pause_evt.waits, [None])
        self.assertEqual(task.attempts, [(0, 0, 8, 2, 9, 1)])

    def test_retired_when_slot_exceeds_thread_limit(self):
        task = self._task()
        task.thread_limit = 2
        with self.assertRaises(_WorkerRetired):
            worker.download_segment(task, 0, 0, 9, 2, 2, 1)
        self.assertEqual(task.attempts, [])

    def test_already_completed_segment_returns_without_attempt(self):
        task = self._task()
        task._segment_downloaded = {0: 10}
        self.assertIsNone(worker.download_segment(task, 0, 0, 9, 0, 2, 1))
        task._segment_downloaded = {0: 6}
        task._active_ends = {0: 5}
        self.assertIsNone(worker.download_segment(task, 0, 0, 9, 0, 2, 1))
        self.assertEqual(task.attempts, [])

    def test_transient_failures_retry_with_backoff_and_progress(self):
        task = self._task()
        task._segment_downloaded = {0: 0}

        def failing(*args):
            task.attempts.append(args)
            task._segment_downloaded[0] = 5
            raise OSError("boom")

        task._download_one_attempt = failing
        with patch("fetchdock.download.worker.time.sleep") as sleep:
            with self.assertRaisesRegex(OSError, "boom"):
                worker.download_segment(task, 0, 0, 9, 0, 2, 3)
        self.assertEqual(len(task.attempts), 2)
        self.assertEqual(task.attempts[0][3], 0)
        self.assertEqual(task.attempts[1][3], 5)
        self.assertEqual([call.args[0] for call in sleep.call_args_list], [2])
        self.assertTrue(any("第 1 次重试" in line for line in task.logs))

    def test_expiry_errors_use_shorter_retry_budget_and_raise_url_expired(self):
        task = self._task()

        def failing(*args):
            task.attempts.append(args)
            raise http_error(403)

        task._download_one_attempt = failing
        with patch("fetchdock.download.worker.time.sleep") as sleep:
            with self.assertRaises(UrlExpiredError):
                worker.download_segment(task, 0, 0, 9, 0, 5, 2)
        self.assertEqual(len(task.attempts), 2)
        self.assertEqual([call.args[0] for call in sleep.call_args_list], [1])

    def test_terminal_errors_propagate_without_retry(self):
        for error in (RangeNotSupportedError("no range"), UrlExpiredError("expired"),
                      _WorkerRetired()):
            with self.subTest(error=type(error).__name__):
                task = self._task()
                task._download_one_attempt = lambda *args, err=error: (_ for _ in ()).throw(err)
                with patch("fetchdock.download.worker.time.sleep") as sleep:
                    with self.assertRaises(type(error)):
                        worker.download_segment(task, 0, 0, 9, 0, 5, 2)
                sleep.assert_not_called()

    def test_cancel_after_failure_stops_retry_loop(self):
        task = self._task()

        def failing(*args):
            task.attempts.append(args)
            raise OSError("boom")

        def sleep(_seconds):
            task._cancel_evt.set()

        task._download_one_attempt = failing
        with patch("fetchdock.download.worker.time.sleep", side_effect=sleep):
            with self.assertRaises(CancelledError):
                worker.download_segment(task, 0, 0, 9, 0, 5, 2)
        self.assertEqual(len(task.attempts), 1)

    def test_whole_file_mode_restarts_from_zero_after_failure(self):
        task = self._task()
        task._use_range = False
        task._segment_downloaded = {0: 5}
        task._resume_bytes = 10
        results = iter([OSError("boom"), 4])

        def attempt(*args):
            task.attempts.append(args)
            result = next(results)
            if isinstance(result, Exception):
                raise result
            return result

        task._download_one_attempt = attempt
        with patch("fetchdock.download.worker.time.sleep"):
            self.assertIsNone(worker.download_segment(task, 0, None, None, 0, 2, 2))
        self.assertEqual(task.attempts[0][3], 5)
        self.assertEqual(task.attempts[1][3], 0)
        self.assertEqual(task._resume_bytes, 5)
        self.assertTrue(any("整包模式" in line for line in task.logs))


class DownloadOneAttemptTests(unittest.TestCase):
    def _response(self, body=b"12345678", **overrides):
        headers = {
            "Content-Type": "application/octet-stream",
            "Content-Range": "bytes 2-9/10",
            "ETag": '"etag"',
        }
        headers.update(overrides.pop("headers", {}))
        return FakeResponse(body, status=overrides.pop("status", 206),
                            headers=headers, **overrides)

    def test_success_writes_at_offset_and_reports_progress(self):
        task = AttemptTask(total=10)
        task.extra = {"Cookie": "session=fake"}
        response = self._response()
        opener, requests = make_opener(response)
        result = worker.download_one_attempt(task, 0, 0, 9, 2, 10, 0, opener, 3)
        self.assertEqual(result, 10)
        self.assertEqual(task._downloaded, 8)
        self.assertEqual(task._segment_downloaded, {0: 10})
        self.assertEqual(task.open_calls, [None])
        self.assertEqual(task.file.getvalue()[2:10], b"12345678")
        self.assertEqual(task.file.getvalue()[:2], b"\x00\x00")
        self.assertEqual(task.throttled, [3, 3, 2])
        self.assertEqual(task.persisted, [False, False, False])
        self.assertTrue(task.file.close_called)
        self.assertTrue(response.closed)
        request = requests[0]
        self.assertEqual(request["url"], task.url)
        self.assertEqual(request["range"], "bytes=2-9")
        self.assertEqual(request["ua"], DEFAULT_UA)
        self.assertEqual(request["accept"], "*/*")
        self.assertEqual(request["cookie"], "session=fake")
        self.assertEqual(request["proxy"], None)
        self.assertEqual(task.merged_headers[0]["Range"], "bytes=2-9")
        self.assertEqual(task._pause_evt.waits, [None, None, None, None])

    def test_open_ended_range_skips_content_range_validation(self):
        task = AttemptTask(total=10)
        response = self._response(body=b"abc", status=206, headers={
            "Content-Type": "application/octet-stream"})
        opener, requests = make_opener(response)
        result = worker.download_one_attempt(task, 0, 5, None, 2, None, 0, opener, 4)
        self.assertEqual(result, 5)
        self.assertEqual(requests[0]["range"], "bytes=7-")
        self.assertEqual(task.file.getvalue()[7:10], b"abc")
        self.assertEqual(task._segment_downloaded, {0: 5})

    def test_whole_file_mode_sends_no_range_and_truncates_to_done(self):
        task = AttemptTask(total=10)
        task._use_range = False
        task._etag = None
        response = FakeResponse(b"cdef", status=200, headers={
            "Content-Type": "application/octet-stream"})
        opener, requests = make_opener(response)
        result = worker.download_one_attempt(task, 0, 0, None, 2, None, 0, opener, 4)
        self.assertEqual(result, 6)
        self.assertIsNone(requests[0]["range"])
        self.assertEqual(task.open_calls, [2])
        self.assertEqual(task.file.getvalue(), b"\x00\x00cdef")
        self.assertEqual(task._downloaded, 4)

    def test_http_416_returns_done_when_segment_already_complete(self):
        task = AttemptTask(total=10)
        opener, _ = make_opener(error=http_error(416))
        self.assertEqual(worker.download_one_attempt(task, 0, 0, 9, 10, 10, 0, opener, 4), 10)
        self.assertEqual(task.open_calls, [])

    def test_http_416_reraises_when_segment_incomplete_or_open_ended(self):
        for done, expected in ((9, 10), (10, None)):
            with self.subTest(done=done, expected=expected):
                task = AttemptTask(total=10)
                opener, _ = make_opener(error=http_error(416))
                with self.assertRaises(urllib.error.HTTPError) as caught:
                    worker.download_one_attempt(task, 0, 0, 9, done, expected, 0, opener, 4)
                self.assertEqual(caught.exception.code, 416)

    def test_other_http_errors_are_reraised_after_close(self):
        task = AttemptTask(total=10)
        opener, _ = make_opener(error=http_error(403))
        with self.assertRaises(urllib.error.HTTPError) as caught:
            worker.download_one_attempt(task, 0, 0, 9, 0, 10, 0, opener, 4)
        self.assertEqual(caught.exception.code, 403)
        self.assertEqual(task.open_calls, [])

    def test_rejects_html_when_task_forbids_webpages(self):
        task = AttemptTask(total=10)
        task.reject_webpage = True
        response = self._response(body=b"<html>", status=200,
                                  headers={"Content-Type": "text/html; charset=utf-8"})
        opener, _ = make_opener(response)
        with self.assertRaisesRegex(UrlExpiredError, "网页而不是文件内容"):
            worker.download_one_attempt(task, 0, 0, 9, 0, 10, 0, opener, 4)
        self.assertTrue(response.closed)
        self.assertEqual(task.open_calls, [])

    def test_allows_html_when_original_content_type_is_html(self):
        task = AttemptTask(total=10)
        task.reject_webpage = True
        task._content_type = "text/html"
        response = self._response(body=b"<b>ok</b>1", status=206,
                                  headers={"Content-Type": "text/html",
                                           "Content-Range": "bytes 0-9/10"})
        opener, _ = make_opener(response)
        result = worker.download_one_attempt(task, 0, 0, 9, 0, 10, 0, opener, 16)
        self.assertEqual(result, 10)

    def test_etag_change_aborts_but_weak_etags_are_ignored(self):
        task = AttemptTask(total=10)
        response = self._response(headers={"ETag": '"new"', "Content-Range": "bytes 0-9/10"})
        opener, _ = make_opener(response)
        with self.assertRaisesRegex(IOError, "ETag"):
            worker.download_one_attempt(task, 0, 0, 9, 0, 10, 0, opener, 16)
        self.assertTrue(response.closed)
        self.assertEqual(task.open_calls, [])
        weak = AttemptTask(total=10)
        weak._etag = 'W/"old"'
        response = self._response(body=b"1234567890", status=206,
                                  headers={"ETag": '"new"', "Content-Range": "bytes 0-9/10"})
        opener, _ = make_opener(response)
        self.assertEqual(worker.download_one_attempt(weak, 0, 0, 9, 0, 10, 0, opener, 16), 10)

    def test_invalid_range_responses_degrade_or_expire(self):
        task = AttemptTask(total=10)
        response = self._response(body=b"x", status=200,
                                  headers={"Content-Type": "application/octet-stream"})
        opener, _ = make_opener(response)
        with self.assertRaises(RangeNotSupportedError):
            worker.download_one_attempt(task, 0, 0, 9, 0, 10, 0, opener, 16)
        self.assertTrue(any("Range 响应无效" in line for line in task.logs))
        self.assertTrue(response.closed)

        task = AttemptTask(total=10)
        response = self._response(body=b"<html>", status=200,
                                  headers={"Content-Type": "text/html"})
        opener, _ = make_opener(response)
        with self.assertRaises(UrlExpiredError):
            worker.download_one_attempt(task, 0, 0, 9, 0, 10, 0, opener, 16)

        task = AttemptTask(total=10)
        response = self._response(headers={"Content-Range": "bytes 3-9/10"})
        opener, _ = make_opener(response)
        with self.assertRaises(RangeNotSupportedError):
            worker.download_one_attempt(task, 0, 0, 9, 0, 10, 0, opener, 16)

    def test_range_bound_and_total_mismatches_raise_partial_errors(self):
        cases = [
            ("bytes 2-10/10", "响应范围超出请求"),
            ("bytes 2-9/11", "文件总大小已变化"),
        ]
        for content_range, message in cases:
            with self.subTest(content_range=content_range):
                task = AttemptTask(total=10)
                response = self._response(headers={"Content-Range": content_range})
                opener, _ = make_opener(response)
                with self.assertRaisesRegex(PartialDownloadError, message):
                    worker.download_one_attempt(task, 0, 0, 9, 2, 10, 0, opener, 4)
                self.assertTrue(response.closed)
                self.assertEqual(task.open_calls, [])

    def test_response_longer_than_expected_raises_without_partial_write(self):
        task = AttemptTask(total=10)
        task._etag = None
        response = self._response(body=b"0123456789X", headers={
            "Content-Range": "bytes 0-9/10"})
        opener, _ = make_opener(response)
        with self.assertRaisesRegex(PartialDownloadError, "超出请求范围"):
            worker.download_one_attempt(task, 0, 0, 9, 0, 10, 0, opener, 16)
        self.assertEqual(task._downloaded, 0)
        self.assertEqual(task.file.write_calls, [])
        self.assertTrue(task.file.close_called)
        self.assertTrue(response.closed)

    def test_short_read_raises_partial_error(self):
        task = AttemptTask(total=10)
        task._etag = None
        response = self._response(body=b"1234", headers={
            "Content-Range": "bytes 0-9/10"})
        opener, _ = make_opener(response)
        with self.assertRaisesRegex(PartialDownloadError, "短读"):
            worker.download_one_attempt(task, 0, 0, 9, 0, 10, 0, opener, 16)
        self.assertEqual(task._downloaded, 4)
        self.assertEqual(task._segment_downloaded, {0: 4})
        self.assertTrue(task.file.close_called)
        self.assertTrue(response.closed)

    def test_short_write_raises_and_closes_handles(self):
        task = AttemptTask(total=10)
        task._etag = None
        response = self._response(body=b"abcd", headers={
            "Content-Range": "bytes 0-9/10"})
        opener, _ = make_opener(response)

        def broken_open(truncate_to=None):
            task.open_calls.append(truncate_to)
            task.file = MemoryFile(b"\x00" * 16, write_limit=0)
            return task.file

        task._open_data_file = broken_open
        with self.assertRaisesRegex(IOError, "写入下载数据未完成"):
            worker.download_one_attempt(task, 0, 0, 9, 0, 10, 0, opener, 4)
        self.assertEqual(task._downloaded, 0)
        self.assertTrue(task.file.close_called)
        self.assertTrue(response.closed)

    def test_active_end_shortening_stops_early_without_extra_reads(self):
        task = AttemptTask(total=10)
        task._active_ends = {0: 5}
        response = self._response(body=b"12345678", headers={
            "Content-Range": "bytes 2-9/10"})
        opener, _ = make_opener(response)
        result = worker.download_one_attempt(task, 0, 0, 9, 2, 10, 0, opener, 4)
        self.assertEqual(result, 6)
        self.assertEqual(len(response.reads), 1)
        self.assertEqual(task.file.getvalue()[2:6], b"1234")
        self.assertEqual(task._downloaded, 4)
        self.assertEqual(task._segment_downloaded, {0: 6})

    def test_cancel_before_open_and_during_read(self):
        task = AttemptTask(total=10)
        task._cancel_evt.set()
        response = self._response(headers={"Content-Range": "bytes 0-9/10"})
        opener, _ = make_opener(response)
        with self.assertRaises(CancelledError):
            worker.download_one_attempt(task, 0, 0, 9, 0, 10, 0, opener, 4)
        self.assertEqual(task.open_calls, [])
        self.assertTrue(response.closed)

        task = AttemptTask(total=10)
        response = self._response(headers={"Content-Range": "bytes 0-9/10"})

        def on_read(index):
            if index == 0:
                task._cancel_evt.set()

        response.on_read = on_read
        opener, _ = make_opener(response)
        with self.assertRaises(CancelledError):
            worker.download_one_attempt(task, 0, 0, 9, 0, 10, 0, opener, 4)
        self.assertEqual(task._downloaded, 0)
        self.assertEqual(task.file.write_calls, [])
        self.assertTrue(task.file.close_called)
        self.assertTrue(response.closed)

    def test_slot_retirement_happens_inside_attempt_loop(self):
        task = AttemptTask(total=10)
        task.thread_limit = 2
        task._etag = None
        response = self._response(headers={"Content-Range": "bytes 0-9/10"})
        opener, _ = make_opener(response)
        with self.assertRaises(_WorkerRetired):
            worker.download_one_attempt(task, 0, 0, 9, 0, 10, 2, opener, 4)
        self.assertTrue(task.file.close_called)
        self.assertTrue(response.closed)


class RunSegmentsTests(unittest.TestCase):
    class RunTask:
        def __init__(self, segments, download):
            self._lock = threading.Lock()
            self._segments = list(segments)
            self._segment_downloaded = {idx: 0 for idx, _s, _e in segments}
            self._resume_bytes = 5
            self._downloaded = 99
            self._active_ends = {}
            self._cancel_evt = FakeEvent(is_set=False)
            self._pause_evt = FakeEvent(is_set=True)
            self.thread_limit = 2
            self._use_range = True
            self._last_time = 0
            self._last_bytes = 0
            self.meta_saves = 0
            self.meta_ok = True
            self.persist = []
            self.errors = []
            self.error = None
            self.logs = []
            self._download = download
            self.split_calls = 0

        def _save_meta(self, segments=None):
            self.meta_saves += 1
            return self.meta_ok

        def _split_active_segment(self):
            self.split_calls += 1
            return None

        def _segment_worker(self, slot, segment, pending, results, active, finished):
            return worker.segment_worker(self, slot, segment, pending, results, active, finished)

        def _download_segment(self, idx, start, end, slot):
            return self._download(self, idx, start, end, slot)

        def _set_error(self, error):
            self.errors.append(error)
            self.error = str(error)

        def _log(self, message):
            self.logs.append(message)

        def _persist_progress(self, force=False):
            self.persist.append(force)

    def test_empty_layout_saves_meta_and_returns_ok(self):
        task = self.RunTask([], lambda *args: None)
        self.assertEqual(worker.run_segments(task), "ok")
        self.assertEqual(task._resume_bytes, 0)
        self.assertEqual(task._downloaded, 0)
        self.assertEqual(task._active_ends, {})
        self.assertEqual(task.meta_saves, 1)
        self.assertEqual(task.persist, [True])
        self.assertGreater(task._last_time, 0)

    def test_initial_meta_failure_raises_before_scheduling(self):
        task = self.RunTask([], lambda *args: None)
        task.meta_ok = False
        with self.assertRaisesRegex(IOError, "无法保存分片布局"):
            worker.run_segments(task)
        self.assertEqual(task.persist, [])
        self.assertEqual(task.split_calls, 0)

    def test_cancel_raises_after_final_progress_flush(self):
        task = self.RunTask([], lambda *args: None)
        task._cancel_evt.set()
        with self.assertRaises(CancelledError):
            worker.run_segments(task)
        self.assertEqual(task.persist, [True])
        self.assertEqual(task.meta_saves, 1)

    def test_successful_segment_download(self):
        calls = []

        def download(task, idx, start, end, slot):
            calls.append((idx, start, end, slot))
            task._segment_downloaded[idx] = end - start + 1
            return end - start + 1

        task = self.RunTask([(0, 0, 3)], download)
        self.assertEqual(worker.run_segments(task), "ok")
        self.assertEqual(calls, [(0, 0, 3, 0)])
        self.assertEqual(task._segment_downloaded, {0: 4})
        self.assertEqual(task._resume_bytes, 0)
        self.assertEqual(task._active_ends, {})
        self.assertEqual(task.persist, [True])

    def test_failed_segment_sets_error_and_logs(self):
        def download(*_args):
            raise RuntimeError("boom")

        task = self.RunTask([(0, 0, 3)], download)
        self.assertEqual(worker.run_segments(task), "error")
        self.assertEqual(len(task.errors), 1)
        self.assertIsInstance(task.errors[0], RuntimeError)
        self.assertEqual(task.error, "boom")
        self.assertTrue(any("分片下载失败: boom" in line for line in task.logs))
        self.assertEqual(task.persist, [True])

    def test_expired_segment_marks_expired_without_setting_error(self):
        def download(*_args):
            raise UrlExpiredError("HTTP 403 Forbidden")

        task = self.RunTask([(0, 0, 3)], download)
        self.assertEqual(worker.run_segments(task), "expired")
        self.assertEqual(task.error, "HTTP 403 Forbidden")
        self.assertEqual(task.errors, [])
        self.assertEqual(task.persist, [True])

    def test_range_not_supported_result_degrades(self):
        def download(*_args):
            raise RangeNotSupportedError()

        task = self.RunTask([(0, 0, 3)], download)
        self.assertEqual(worker.run_segments(task), "degrade")
        self.assertEqual(task.persist, [True])


class SegmentWorkerTests(unittest.TestCase):
    def _task(self, error=None):
        task = type("WorkerTask", (), {})()
        task._lock = threading.Lock()
        task._active_ends = {0: 9}
        task._download_segment = (lambda *args: (_ for _ in ()).throw(error)) if error else (
            lambda *args: None)
        return task

    def _args(self, task):
        return (0, (0, 0, 9), deque(), [], {0}, threading.Event())

    def test_normal_exit_releases_slot_and_sets_finished(self):
        task = self._task()
        slot, segment, pending, results, active, finished = self._args(task)
        worker.segment_worker(task, slot, segment, pending, results, active, finished)
        self.assertEqual(active, set())
        self.assertEqual(results, [])
        self.assertEqual(list(pending), [])
        self.assertEqual(task._active_ends, {})
        self.assertTrue(finished.is_set())

    def test_retired_worker_requeues_segment(self):
        task = self._task(_WorkerRetired())
        slot, segment, pending, results, active, finished = self._args(task)
        worker.segment_worker(task, slot, segment, pending, results, active, finished)
        self.assertEqual(list(pending), [(0, 0, 9)])
        self.assertEqual(results, [])
        self.assertEqual(active, set())
        self.assertTrue(finished.is_set())

    def test_errors_are_reported_and_cancel_is_silent(self):
        task = self._task(RuntimeError("boom"))
        slot, segment, pending, results, active, finished = self._args(task)
        worker.segment_worker(task, slot, segment, pending, results, active, finished)
        self.assertEqual(len(results), 1)
        self.assertIsInstance(results[0], RuntimeError)
        self.assertTrue(finished.is_set())

        task = self._task(CancelledError())
        slot, segment, pending, results, active, finished = self._args(task)
        worker.segment_worker(task, slot, segment, pending, results, active, finished)
        self.assertEqual(results, [])
        self.assertTrue(finished.is_set())

        task = self._task(RangeNotSupportedError())
        slot, segment, pending, results, active, finished = self._args(task)
        worker.segment_worker(task, slot, segment, pending, results, active, finished)
        self.assertEqual(results, ["degrade"])


if __name__ == "__main__":
    unittest.main()
