"""回环/内网地址的代理绕过判定。

背景：`urllib` 的 `proxy_bypass("127.0.0.1")` 返回 False，即**不会**自动绕过系统
代理。用户一旦配置了 `HTTP_PROXY`，发往本机或内网的下载就会全部走代理并失败。
`http_open()` 因此对这类地址强制直连。
"""
import unittest
import urllib.request
from unittest.mock import patch

from fetchdock import downloader


class LoopbackDetectionTests(unittest.TestCase):
    def test_loopback_hosts(self):
        for url in ("http://127.0.0.1/x", "http://127.0.0.1:8080/x", "https://127.0.0.1/x",
                    "http://127.5.6.7/x", "http://localhost/x", "http://LOCALHOST:1234/x",
                    "http://app.localhost/x", "http://[::1]/x", "http://[::1]:9000/x"):
            with self.subTest(url=url):
                self.assertTrue(downloader.is_loopback_or_private(url), url)

    def test_private_networks(self):
        for url in ("http://10.0.0.5/x", "http://10.255.255.254/x", "http://172.16.3.4/x",
                    "http://172.31.255.1/x", "http://192.168.1.1/x", "http://169.254.1.1/x"):
            with self.subTest(url=url):
                self.assertTrue(downloader.is_loopback_or_private(url), url)

    def test_public_addresses_are_not_private(self):
        for url in ("http://8.8.8.8/x", "https://example.com/x", "http://172.32.0.1/x",
                    "http://11.0.0.1/x", "http://192.169.0.1/x"):
            with self.subTest(url=url):
                self.assertFalse(downloader.is_loopback_or_private(url), url)

    def test_malformed_urls_are_not_private(self):
        for url in ("", "not a url", "http://", "file:///C:/x"):
            with self.subTest(url=url):
                self.assertFalse(downloader.is_loopback_or_private(url), url)


class HttpOpenProxyTests(unittest.TestCase):
    """http_open 的代理选择：回环强制直连，外部仍跟随环境变量。"""

    def _capture(self, url, proxy=None):
        calls = {}

        def fake_build_opener(*handlers):
            calls["handlers"] = handlers

            class Opener:
                def open(self, req, timeout=None):
                    calls["opened"] = req.full_url
                    return "RESP"
            return Opener()

        def fake_urlopen(req, timeout=None):
            calls["urlopen"] = req.full_url
            return "RESP"

        with patch.object(downloader.urllib.request, "build_opener", side_effect=fake_build_opener), \
                patch.object(downloader.urllib.request, "urlopen", side_effect=fake_urlopen):
            result = downloader.http_open(urllib.request.Request(url), timeout=5, proxy=proxy)
        return result, calls

    def test_loopback_uses_a_direct_opener(self):
        result, calls = self._capture("http://127.0.0.1:8000/f.bin")
        self.assertEqual(result, "RESP")
        self.assertIn("handlers", calls, "回环地址必须走显式直连的 opener")
        self.assertNotIn("urlopen", calls, "回环地址不能走会读环境变量的 urlopen")
        handlers = calls["handlers"]
        self.assertTrue(any(isinstance(h, urllib.request.ProxyHandler) for h in handlers))
        self.assertEqual(handlers[0].proxies, {}, "直连 opener 的代理表必须为空")

    def test_private_address_uses_a_direct_opener(self):
        result, calls = self._capture("http://192.168.1.10/f.bin")
        self.assertEqual(result, "RESP")
        self.assertEqual(calls["handlers"][0].proxies, {})

    def test_public_address_still_follows_environment(self):
        result, calls = self._capture("https://example.com/f.bin")
        self.assertEqual(result, "RESP")
        self.assertIn("urlopen", calls, "外部地址必须保留原有的环境变量代理行为")

    def test_explicit_proxy_is_respected_for_loopback(self):
        """用户显式指定代理时，即使是回环地址也照办（不做隐式覆盖）。"""
        result, calls = self._capture("http://127.0.0.1:8000/f.bin", proxy="http://127.0.0.1:7897")
        self.assertEqual(result, "RESP")
        self.assertNotIn("urlopen", calls)
        self.assertEqual(calls["handlers"][0].proxies,
                         {"http": "http://127.0.0.1:7897", "https": "http://127.0.0.1:7897"})

    def test_direct_is_unchanged(self):
        result, calls = self._capture("https://example.com/f.bin", proxy="direct")
        self.assertEqual(result, "RESP")
        self.assertEqual(calls["handlers"][0].proxies, {})


if __name__ == "__main__":
    unittest.main()
