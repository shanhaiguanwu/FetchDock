import errno
from http.client import IncompleteRead
import socket
import ssl
from types import SimpleNamespace
import unittest
from unittest.mock import Mock
from urllib.error import HTTPError, URLError

from fetchdock.diagnostics import failure_kind
from fetchdock.downloader import AntiBotBlockedError, DownloadTask
from fetchdock.gui import DownloaderApp


class FailureDiagnosisTests(unittest.TestCase):
    def test_http_statuses_suggest_different_recovery_actions(self):
        for status, expected in ((403, "source"), (410, "source"), (407, "proxy"), (408, "network"),
                                 (429, "throttled"), (503, "server"), (400, "unknown")):
            with self.subTest(status=status):
                error = HTTPError("https://example.test/file", status, "fixture", None, None)
                self.assertEqual(failure_kind(error), expected)

    def test_typed_system_and_network_errors(self):
        for error, expected in (
            (OSError(errno.ENOSPC, "localized disk message"), "disk"),
            (PermissionError(errno.EACCES, "localized access message"), "permission"),
            (URLError(socket.gaierror(1, "localized DNS message")), "network"),
            (URLError(ssl.SSLCertVerificationError("localized TLS message")), "tls"),
            (IncompleteRead(b"abc", 3), "network"),
        ):
            with self.subTest(error=error):
                self.assertEqual(failure_kind(error), expected)

    def test_download_workers_can_use_local_messages_and_tool_output(self):
        self.assertEqual(failure_kind("磁盘空间不足，还需释放 1 MB"), "disk")
        self.assertEqual(failure_kind("换址校验失败：请求失败（HTTP 403）"), "checkpoint")
        self.assertEqual(failure_kind("ERROR: unable to download data: HTTP Error 503"), "server")
        self.assertEqual(failure_kind("unexpected error"), "unknown")
        self.assertEqual(failure_kind(AntiBotBlockedError("站点拦截提示", http_status=503)), "server")

    def test_expired_task_offers_only_the_supported_reconnect_action(self):
        app = object.__new__(DownloaderApp)
        task = DownloadTask("https://example.test/file", ".")
        app.bridge = object()
        self.assertEqual(app._diagnose_task(task, "expired", "")[2], "reconnect")
        app.bridge = None
        self.assertEqual(app._diagnose_task(task, "expired", "")[2], "replace")
        self.assertEqual(app._diagnose_task(object(), "expired", "")[2], "retry")
        self.assertIsNone(app._diagnose_task(task, "running", "old error"))

    def test_diagnostic_action_only_targets_the_selected_failed_task(self):
        app = object.__new__(DownloaderApp)
        task = SimpleNamespace(state="error", error="磁盘空间不足", output_dir="downloads")
        app._selected_task = Mock(return_value=task)
        app._reveal_file_location = Mock(return_value=True)
        app._run_diagnostic_action(task, "folder")
        app._reveal_file_location.assert_called_once_with(None, "downloads")
        app._reveal_file_location.reset_mock()
        app._selected_task.return_value = object()
        app._run_diagnostic_action(task, "folder")
        app._reveal_file_location.assert_not_called()

    def test_copy_diagnostic_redacts_url_and_request_credentials(self):
        app = object.__new__(DownloaderApp)
        task = SimpleNamespace(state="error", extra_headers={"Authorization": "credential-fixture"},
                               error="GET https://example.test/file?sig=signed-fixture failed with credential-fixture")
        app._selected_task = Mock(return_value=task)
        app.clipboard_clear = Mock()
        app.clipboard_append = Mock()
        app.diagnostic_copy = Mock()
        app._copy_diagnostic(task, ("任务未完成", "稍后重试", "retry"))
        copied = app.clipboard_append.call_args.args[0]
        self.assertIn("任务未完成", copied)
        self.assertIn("https://example.test/file", copied)
        self.assertNotIn("signed-fixture", copied)
        self.assertNotIn("credential-fixture", copied)
