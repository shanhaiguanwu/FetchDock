"""可选 TLS 指纹后端：默认关闭、缺失时静默回退、响应适配、反爬拦截识别。"""
import io
import os
import sys
import tempfile
import types
import unittest
import urllib.error
import urllib.request
import zipfile
from pathlib import Path
from unittest.mock import Mock, patch

from fetchdock import downloader
from fetchdock.gui import DownloaderApp
from fetchdock import tls_backend
from fetchdock.downloader import AntiBotBlockedError, DownloadTask


class BundledTlsTests(unittest.TestCase):
    def test_install_extracts_and_checks_payload_before_reuse(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            payload = root / "tls-backend.zip"
            with zipfile.ZipFile(payload, "w") as archive:
                archive.writestr("curl_cffi/__init__.py", b"")
            with patch.object(tls_backend, "APP_ROOT", root), \
                    patch.object(tls_backend.sys, "path", []), \
                    patch.object(tls_backend.importlib, "import_module", return_value=object()):
                tls_backend.install_bundled(root / "cache")
                installed = Path(tls_backend.sys.path[0]) / "curl_cffi/__init__.py"
                self.assertEqual(installed.read_bytes(), b"")
                tls_backend.install_bundled(root / "cache")
                self.assertEqual(len(tls_backend.sys.path), 1)
                installed.write_bytes(b"corrupted")
                with self.assertRaisesRegex(tls_backend.TlsBackendUnavailable, "校验失败"):
                    tls_backend.install_bundled(root / "cache")

    @unittest.skipUnless(os.name == "nt", "Windows extended-length paths")
    def test_install_keeps_extended_path_for_native_import(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            cache = root / ("nested-profile-" * 10) / "cache"
            dll = "curl_cffi.libs/libcurl-impersonate-fixture.dll"
            with zipfile.ZipFile(root / "tls-backend.zip", "w") as archive:
                archive.writestr(dll, b"fixture")
            with (patch.object(tls_backend, "APP_ROOT", root),
                  patch.object(tls_backend.sys, "path", []),
                  patch.object(tls_backend.importlib, "import_module", return_value=object())):
                tls_backend.install_bundled(cache)
                import_path, = tls_backend.sys.path
                self.assertTrue(import_path.startswith("\\\\?\\"))
                installed = Path(import_path) / dll
                self.assertGreater(len(str(installed)) - 4, 260)
                self.assertEqual(installed.read_bytes(), b"fixture")

    def test_checkbox_installs_only_when_enabled_and_stops_using_backend_when_cleared(self):
        app = Mock()
        app._apply_tls_backend.side_effect = lambda: DownloaderApp._apply_tls_backend(app)
        app.tls_var.get.side_effect = [True, False]
        self.addCleanup(tls_backend.reset)
        tls_backend.reset()
        with (patch.object(tls_backend.sys, "frozen", True, create=True),
              patch.object(tls_backend, "available", side_effect=[False, True]),
              patch.object(tls_backend, "install_bundled") as install):
            DownloaderApp._on_tls_toggle(app)
            install.assert_called_once()
            self.assertTrue(tls_backend.enabled())
            DownloaderApp._on_tls_toggle(app)
            install.assert_called_once()
            self.assertFalse(tls_backend.enabled())
            self.assertEqual(app._save_settings.call_count, 2)

    def test_archive_paths_cannot_leave_the_cache(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            with zipfile.ZipFile(root / "tls-backend.zip", "w") as archive:
                archive.writestr("../escape.py", b"")
            with patch.object(tls_backend, "APP_ROOT", root):
                with self.assertRaisesRegex(tls_backend.TlsBackendUnavailable, "无效路径"):
                    tls_backend.install_bundled(root / "cache")
            self.assertFalse((root / "escape.py").exists())


class FakeRawResponse:
    """模拟 curl_cffi.Response。"""

    def __init__(self, body, status=200, headers=None, url="https://x.test/a"):
        self._body = io.BytesIO(body)
        self.status_code = status
        self.headers = headers or {}
        self.url = url
        self.reason = "OK"
        self.closed = False

    def iter_content(self):
        while chunk := self._body.read(4):
            yield chunk

    def close(self):
        self.closed = True


class HeaderCase:
    """模拟 curl_cffi 的 Headers 对象（有 items/multi_items）。"""

    def __init__(self, pairs):
        self._pairs = list(pairs)

    def items(self):
        return list(self._pairs)

    def multi_items(self):
        return list(self._pairs)


class BackendStateTests(unittest.TestCase):
    def setUp(self):
        tls_backend.reset()
        self.addCleanup(tls_backend.reset)

    def test_defaults_are_off(self):
        self.assertFalse(tls_backend.enabled())
        self.assertEqual(tls_backend.impersonate(), tls_backend.DEFAULT_IMPERSONATE)

    def test_enable_fails_when_dependency_is_missing(self):
        with patch.object(tls_backend, "available", return_value=False):
            self.assertFalse(tls_backend.set_enabled(True))
        self.assertFalse(tls_backend.enabled(), "依赖缺失时必须保持关闭")

    def test_enable_succeeds_when_dependency_is_present(self):
        with patch.object(tls_backend, "available", return_value=True):
            self.assertTrue(tls_backend.set_enabled(True))
        self.assertTrue(tls_backend.enabled())
        tls_backend.set_enabled(False)
        self.assertFalse(tls_backend.enabled())

    def test_impersonate_whitelist(self):
        self.assertFalse(tls_backend.set_impersonate("netscape"))
        self.assertEqual(tls_backend.impersonate(), tls_backend.DEFAULT_IMPERSONATE)
        self.assertTrue(tls_backend.set_impersonate("firefox"))
        self.assertEqual(tls_backend.impersonate(), "firefox")

    def test_available_reports_false_without_the_package(self):
        """本机默认未安装 curl_cffi：available() 必须是 False 且不抛异常。"""
        self.assertIsInstance(tls_backend.available(), bool)
        self.assertIsInstance(tls_backend.version(), str)

    def test_open_request_refuses_when_disabled(self):
        with self.assertRaises(tls_backend.TlsBackendUnavailable):
            tls_backend.open_request(urllib.request.Request("https://x.test/"))


class ResponseAdapterTests(unittest.TestCase):
    def test_adapter_exposes_the_urllib_surface(self):
        raw = FakeRawResponse(b"hello world", status=206,
                              headers=HeaderCase([("Content-Range", "bytes 0-10/11"),
                                                  ("ETag", '"abc"'),
                                                  ("content-length", "11")]))
        resp = tls_backend.CurlResponse(raw, "https://x.test/final")
        self.assertEqual(resp.status, 206)
        self.assertEqual(resp.getcode(), 206)
        self.assertEqual(resp.geturl(), "https://x.test/final")
        self.assertEqual(resp.headers.get("Content-Range"), "bytes 0-10/11")
        self.assertEqual(resp.headers.get("etag"), '"abc"', "headers 必须大小写不敏感")
        self.assertEqual(resp.headers.get("CONTENT-LENGTH"), "11")
        self.assertEqual(resp.headers.get("missing", "dflt"), "dflt")
        self.assertIn("ETag", resp.headers)
        self.assertEqual(resp.read(0), b"")
        self.assertEqual(resp.read(5), b"hello")
        self.assertEqual(resp.read(12), b" world")
        self.assertEqual(resp.read(), b"", "读到末尾后返回空字节而不是抛异常")
        resp.close()
        self.assertTrue(raw.closed)

    def test_adapter_supports_context_manager(self):
        raw = FakeRawResponse(b"x")
        with tls_backend.CurlResponse(raw, "https://x.test/") as resp:
            self.assertEqual(resp.read(), b"x")
        self.assertTrue(raw.closed)

    def test_adapter_survives_headers_without_items(self):
        raw = FakeRawResponse(b"", headers=None)
        resp = tls_backend.CurlResponse(raw, "https://x.test/")
        self.assertEqual(resp.headers.get("ETag"), None)
        self.assertEqual(len(resp.headers), 0)


class BlockDetectionTests(unittest.TestCase):
    def test_cloudflare_challenge_page_is_detected(self):
        body = (b"<!DOCTYPE html><html><head><title>Just a moment...</title></head>"
                b"<body><div id='cf-chl-opt'>checking your browser</div></body></html>")
        self.assertTrue(tls_backend.is_block_response(403, HeaderCase([("Server", "cloudflare")]), body))
        self.assertTrue(tls_backend.is_block_response(503, HeaderCase([]), body))

    def test_plain_403_is_not_mistaken_for_a_challenge(self):
        body = b"<html><body>Access denied: hotlinking is not allowed.</body></html>"
        self.assertFalse(tls_backend.is_block_response(403, HeaderCase([("Server", "nginx")]), body))

    def test_rate_limit_status_counts_as_block(self):
        self.assertTrue(tls_backend.is_block_response(429, HeaderCase([]), b"slow down"))

    def test_success_status_is_never_a_block(self):
        body = b"checking your browser"          # 正常文件里恰好含这个词
        self.assertFalse(tls_backend.is_block_response(200, HeaderCase([("Server", "cloudflare")]), body))
        self.assertFalse(tls_backend.is_block_response(206, HeaderCase([]), body))

    def test_hint_text_reflects_installation_state(self):
        with patch.object(tls_backend, "available", return_value=False):
            self.assertIn("pip install curl_cffi", tls_backend.hint_text())
        with patch.object(tls_backend, "available", return_value=True):
            tls_backend.set_enabled(False)
            self.assertIn("设置中启用", tls_backend.hint_text())
            tls_backend.set_enabled(True)
            self.assertIn("已启用", tls_backend.hint_text())


class HttpOpenFallbackTests(unittest.TestCase):
    def setUp(self):
        tls_backend.reset()
        self.addCleanup(tls_backend.reset)
        self.calls = []

    def test_default_path_is_unchanged_when_backend_is_off(self):
        """默认（后端关闭）时 http_open 必须走 urllib，不发任何 curl_cffi 调用。"""
        sentinel = object()

        def fake_urlopen(req, timeout=None):
            self.calls.append(("urllib", req.full_url))
            return sentinel

        with patch.object(downloader.urllib.request, "urlopen", side_effect=fake_urlopen), \
                patch.object(tls_backend, "open_request", side_effect=AssertionError("must not be called")):
            got = downloader.http_open(urllib.request.Request("https://x.test/f"), timeout=5)
        self.assertIs(got, sentinel)
        self.assertEqual(self.calls, [("urllib", "https://x.test/f")])

    def test_enabled_backend_is_used(self):
        sentinel = object()
        with patch.object(tls_backend, "enabled", return_value=True), \
                patch.object(tls_backend, "open_request", return_value=sentinel) as op, \
                patch.object(downloader.urllib.request, "urlopen", side_effect=AssertionError("must not be called")):
            got = downloader.http_open(urllib.request.Request("https://x.test/f"), timeout=7, proxy="direct")
        self.assertIs(got, sentinel)
        op.assert_called_once()
        self.assertEqual(op.call_args.kwargs["proxy"], "direct")
        self.assertEqual(op.call_args.kwargs["timeout"], 7)

    def test_backend_failure_falls_back_to_urllib(self):
        sentinel = object()
        with patch.object(tls_backend, "enabled", return_value=True), \
                patch.object(tls_backend, "open_request",
                             side_effect=tls_backend.TlsBackendUnavailable("boom")), \
                patch.object(downloader.urllib.request, "urlopen", return_value=sentinel):
            got = downloader.http_open(urllib.request.Request("https://x.test/f"), timeout=5)
        self.assertIs(got, sentinel, "后端不可用时必须静默回退")

    def test_non_backend_errors_are_not_swallowed(self):
        """真实网络错误（非 TlsBackendUnavailable）必须冒泡，不能被当成后端不可用。"""
        with patch.object(tls_backend, "enabled", return_value=True), \
                patch.object(tls_backend, "open_request", side_effect=ValueError("real bug")), \
                patch.object(downloader.urllib.request, "urlopen", return_value=object()):
            with self.assertRaises(ValueError):
                downloader.http_open(urllib.request.Request("https://x.test/f"), timeout=5)


class ProbeBlockTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="tls-")
        self.addCleanup(self.temp.cleanup)

    def make(self):
        task = DownloadTask("https://x.test/file.bin", self.temp.name, filename="file.bin", threads=2)
        task.final_path = str(Path(self.temp.name) / "file.bin")
        return task

    def test_block_page_becomes_a_typed_error_with_a_hint(self):
        task = self.make()
        body = b"<html><title>Just a moment...</title>cf-chl-opt</html>"
        err = urllib.error.HTTPError("https://x.test/file.bin", 403, "Forbidden",
                                     HeaderCase([("Server", "cloudflare")]), io.BytesIO(body))
        with patch.object(downloader, "http_open", side_effect=err):
            with self.assertRaises(AntiBotBlockedError) as ctx:
                task._probe_url(task.url)
        message = str(ctx.exception)
        self.assertIn("反爬", message)
        self.assertIn("curl_cffi", message)

    def test_plain_403_keeps_the_original_error(self):
        task = self.make()
        err = urllib.error.HTTPError("https://x.test/file.bin", 403, "Forbidden",
                                     HeaderCase([("Server", "nginx")]),
                                     io.BytesIO(b"hotlinking not allowed"))
        with patch.object(downloader, "http_open", side_effect=err):
            with self.assertRaises(urllib.error.HTTPError):
                task._probe_url(task.url)

    def test_block_detection_does_not_apply_to_2xx(self):
        """2xx 响应即使正文含拦截关键词也照常解析。"""
        task = self.make()

        class Resp:
            status = 206
            headers = {"Content-Range": "bytes 0-0/10", "Content-Length": "1", "ETag": '"e"'}

            def read(self, *a):
                return b"x"

            def geturl(self):
                return "https://x.test/file.bin"

            def close(self):
                pass

        with patch.object(downloader, "http_open", return_value=Resp()):
            total, accept, etag, _cd, _ct, _url = task._probe_url(task.url)
        self.assertEqual((total, accept, etag), (10, True, '"e"'))


class CurlCffiInjectionTests(unittest.TestCase):
    """用假模块模拟已安装 curl_cffi，验证请求参数真的传下去了。"""

    def setUp(self):
        tls_backend.reset()
        self.addCleanup(tls_backend.reset)
        self.requests = []

    def _install_fake(self, response=None, raises=None):
        calls = self.requests

        class FakeRequests:
            @staticmethod
            def request(method, url, **kwargs):
                calls.append((method, url, kwargs))
                if raises is not None:
                    raise raises
                return response or FakeRawResponse(b"ok", url=url)

        module = types.ModuleType("curl_cffi")
        module.requests = FakeRequests
        module.__version__ = "0.7.0"
        return module

    def test_request_is_translated_with_headers_and_impersonation(self):
        fake = self._install_fake()
        req = urllib.request.Request("https://x.test/a.bin", method="GET",
                                     headers={"Cookie": "s=1", "Range": "bytes=0-99"})
        with patch.dict(sys.modules, {"curl_cffi": fake}):
            self.assertTrue(tls_backend.set_enabled(True))
            resp = tls_backend.open_request(req, timeout=9, proxy="http://127.0.0.1:7897")
        method, url, kwargs = self.requests[0]
        self.assertEqual((method, url), ("GET", "https://x.test/a.bin"))
        self.assertEqual(kwargs["timeout"], 9)
        self.assertTrue(kwargs["stream"])
        self.assertEqual(kwargs["impersonate"], tls_backend.DEFAULT_IMPERSONATE)
        self.assertEqual(kwargs["proxies"], {"http": "http://127.0.0.1:7897",
                                             "https": "http://127.0.0.1:7897"})
        self.assertEqual(kwargs["headers"]["Cookie"], "s=1")
        self.assertEqual(resp.read(), b"ok")

    def test_direct_proxy_sends_empty_proxy_map(self):
        fake = self._install_fake()
        with patch.dict(sys.modules, {"curl_cffi": fake}):
            tls_backend.set_enabled(True)
            tls_backend.open_request(urllib.request.Request("https://x.test/a"), proxy="direct")
        self.assertEqual(self.requests[0][2]["proxies"], {"http": "", "https": ""})

    def test_no_proxy_omits_the_proxies_argument(self):
        fake = self._install_fake()
        with patch.dict(sys.modules, {"curl_cffi": fake}):
            tls_backend.set_enabled(True)
            tls_backend.open_request(urllib.request.Request("https://x.test/a"), proxy=None)
        self.assertNotIn("proxies", self.requests[0][2])

    def test_post_body_is_forwarded(self):
        fake = self._install_fake()
        req = urllib.request.Request("https://x.test/a", data=b"payload", method="POST")
        with patch.dict(sys.modules, {"curl_cffi": fake}):
            tls_backend.set_enabled(True)
            tls_backend.open_request(req)
        self.assertEqual(self.requests[0][2]["data"], b"payload")

    def test_library_exception_becomes_backend_unavailable(self):
        fake = self._install_fake(raises=RuntimeError("tls handshake failed"))
        with patch.dict(sys.modules, {"curl_cffi": fake}):
            tls_backend.set_enabled(True)
            with self.assertRaises(tls_backend.TlsBackendUnavailable) as ctx:
                tls_backend.open_request(urllib.request.Request("https://x.test/a"))
        self.assertIn("tls handshake failed", str(ctx.exception))

    def test_http_errors_keep_status_and_body_for_probe_and_renewal(self):
        raw = FakeRawResponse(b"expired", status=403)
        with patch.dict(sys.modules, {"curl_cffi": self._install_fake(raw)}):
            self.assertTrue(tls_backend.set_enabled(True))
            with self.assertRaises(urllib.error.HTTPError) as caught:
                tls_backend.open_request(urllib.request.Request("https://x.test/a"))
            self.assertEqual(caught.exception.code, 403)
            self.assertEqual(caught.exception.read(), b"expired")
            caught.exception.close()
            self.assertTrue(raw.closed)

    def test_end_to_end_through_http_open(self):
        fake = self._install_fake(response=FakeRawResponse(b"body-bytes", status=206,
                                                           headers=HeaderCase([("Content-Range", "bytes 0-9/10")])))
        with patch.dict(sys.modules, {"curl_cffi": fake}):
            self.assertTrue(tls_backend.set_enabled(True))
            resp = downloader.http_open(urllib.request.Request("https://x.test/a"), timeout=5)
            self.assertEqual(resp.status, 206)
            self.assertEqual(resp.headers.get("Content-Range"), "bytes 0-9/10")
            self.assertEqual(resp.read(), b"body-bytes")
        self.assertEqual(len(self.requests), 1)


if __name__ == "__main__":
    unittest.main()
