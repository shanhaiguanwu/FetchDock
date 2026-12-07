"""镜像映射与轻量测速的单元测试。

全部用 mock 替换网络，不发起真实请求（见 docs/MIRROR_TEST_PLAN.md 第二节）。
"""
import unittest
import urllib.error
import urllib.request
from unittest.mock import patch

from fetchdock import mirror_source as ms


class MirrorMapTests(unittest.TestCase):
    """映射表变换的正确性。"""

    def test_hf_url_maps_to_hf_mirror(self):
        rows = ms.candidates_for(
            "https://huggingface.co/Comfy-Org/Qwen/resolve/main/vae/x.safetensors")
        self.assertEqual(rows[0]["url"],
                         "https://huggingface.co/Comfy-Org/Qwen/resolve/main/vae/x.safetensors")
        self.assertFalse(rows[0]["mirror"])
        self.assertEqual(rows[1]["url"],
                         "https://hf-mirror.com/Comfy-Org/Qwen/resolve/main/vae/x.safetensors")
        self.assertTrue(rows[1]["mirror"])

    def test_github_url_gets_prefix(self):
        rows = ms.candidates_for(
            "https://github.com/git/git/archive/refs/tags/v2.43.0.tar.gz")
        self.assertEqual(
            rows[1]["url"],
            "https://gh-proxy.com/https://github.com/git/git/archive/refs/tags/v2.43.0.tar.gz")

    def test_public_hf_download_flag_is_allowed(self):
        rows = ms.candidates_for(
            "https://huggingface.co/a/b/resolve/main/c.json?download=true")
        self.assertEqual(
            rows[1]["url"],
            "https://hf-mirror.com/a/b/resolve/main/c.json?download=true")

    def test_signed_urls_and_non_file_routes_have_no_mirror_candidate(self):
        for url in (
            "https://github.com/a/b/releases/download/v1/c.bin?token=fixture",
            "https://huggingface.co/a/b/resolve/main/c?download=true&signature=fixture",
            "https://huggingface.co/a/b/resolve/main/c#fixture",
            "https://objects.githubusercontent.com/fixture",
            "https://github.com/a/b/settings",
            "http://github.com/a/b/archive/latest.zip",
        ):
            with self.subTest(url=url):
                self.assertEqual(len(ms.candidates_for(url)), 1)

    def test_private_request_headers_disable_mirrors(self):
        url = "https://huggingface.co/a/b/resolve/main/c"
        for name in ("Authorization", "cookie", "X-Custom-Key"):
            with self.subTest(name=name):
                self.assertEqual(len(ms.candidates_for(url, {name: "fixture"})), 1)
        self.assertEqual(len(ms.candidates_for(url, {"Referer": "https://example.test"})), 2)

    def test_unknown_domain_yields_only_direct(self):
        rows = ms.candidates_for("https://pan.example.com/file/abc")
        self.assertEqual(len(rows), 1)
        self.assertFalse(rows[0]["mirror"])

    def test_candidates_capped_at_four(self):
        for url in ("https://huggingface.co/a/b/resolve/main/c",
                    "https://github.com/o/r/archive/v1.tar.gz"):
            with self.subTest(url=url):
                self.assertLessEqual(len(ms.candidates_for(url)), ms.MAX_CANDIDATES)

    def test_direct_is_always_first(self):
        for url in ("https://huggingface.co/a/b/resolve/main/c",
                    "https://example.com/x", "not a url", ""):
            with self.subTest(url=url):
                rows = ms.candidates_for(url)
                if rows:
                    self.assertFalse(rows[0]["mirror"])
                    self.assertEqual(rows[0]["name"], "直连")

    def test_invalid_url_yields_no_candidates(self):
        for url in ("", "not a url", "ftp://x/y", "http://", "file:///C:/x",
                    "https://user:pw@example.com/x", "http://a b/c"):
            with self.subTest(url=url):
                self.assertEqual(ms.candidates_for(url), [])

    def test_dead_mirrors_are_not_in_map(self):
        """实测失效的入口不得出现在映射表里。"""
        dead = ("hub.fastgit.org", "mirror.ghproxy.com", "gitclone.com",
                "kkgithub.com", "bgithub.xyz", "dockerpull.org",
                "docker.1panel.live")
        blob = repr(ms.MIRROR_MAP)
        for host in dead:
            with self.subTest(host=host):
                self.assertNotIn(host, blob)

    def test_university_mirrors_are_not_in_map(self):
        """实测 403 限流的高校站不得出现在映射表里。"""
        for host in ("tuna.tsinghua.edu.cn", "ustc.edu.cn", "bfsu.edu.cn"):
            with self.subTest(host=host):
                self.assertNotIn(host, repr(ms.MIRROR_MAP))


class ProbeQualityTests(unittest.TestCase):
    """单源测速行为。"""

    def _fake_response(self, chunks=(b"x" * 1024,), status=206):
        class Resp:
            def __init__(self):
                self._chunks = list(chunks)
                self.status = status
                self.headers = {}

            def read(self, _n):
                return self._chunks.pop(0) if self._chunks else b""

            def close(self):
                pass
        return Resp()

    def _opener_returning(self, response_factory):
        """构造一个 open() 返回指定响应的 opener。"""
        class Opener:
            def open(self, _req, timeout=None):
                return response_factory()
        return Opener()

    def _opener_raising(self, exc):
        class Opener:
            def open(self, _req, timeout=None):
                raise exc
        return Opener()

    def test_html_response_is_not_recommended_even_when_origin_fails(self):
        for content_type in ("text/html; charset=UTF-8", "application/xhtml+xml"):
            with self.subTest(content_type=content_type):
                response = self._fake_response(status=200)
                response.headers["Content-Type"] = content_type
                with patch.object(ms, "_opener", return_value=self._opener_returning(lambda: response)):
                    result = ms.probe_quality("https://hf-mirror.com/a/b/resolve/main/c")
                self.assertFalse(result["ok"])
                self.assertIsNone(ms.recommend([{"mirror": False, "ok": False},
                                                {"mirror": True, **result}]))

    def test_html_returned_only_for_large_range_also_disqualifies_mirror(self):
        html = self._fake_response(status=200)
        html.headers["Content-Type"] = "text/html"
        responses = iter((self._fake_response(), html))
        opener = self._opener_returning(lambda: next(responses))
        with patch.object(ms, "_opener", return_value=opener):
            result = ms.probe_quality("https://hf-mirror.com/a/b/resolve/main/c")
        self.assertFalse(result["ok"])

    def test_direct_candidate_bypasses_env_proxy(self):
        """直连测速必须用空代理表，绕过环境变量。"""
        captured = {}

        def fake_build_opener(*handlers):
            captured["handlers"] = handlers
            return self._opener_returning(self._fake_response)

        with patch.object(ms.urllib.request, "build_opener",
                          side_effect=fake_build_opener):
            ms.probe_quality("https://example.com/x", proxy=None, window=0)
        handlers = captured["handlers"]
        self.assertTrue(any(isinstance(h, urllib.request.ProxyHandler)
                            for h in handlers))
        self.assertEqual(handlers[0].proxies, {})

    def test_explicit_proxy_is_used(self):
        captured = {}

        def fake_build_opener(*handlers):
            captured["handlers"] = handlers
            return self._opener_returning(self._fake_response)

        with patch.object(ms.urllib.request, "build_opener",
                          side_effect=fake_build_opener):
            ms.probe_quality("https://example.com/x",
                             proxy="http://127.0.0.1:7897", window=0)
        self.assertEqual(captured["handlers"][0].proxies,
                         {"http": "http://127.0.0.1:7897",
                          "https": "http://127.0.0.1:7897"})

    def test_probe_uses_single_byte_range(self):
        """探活请求必须只取 1 字节。"""
        captured = []

        class Opener:
            def open(self, req, timeout=None):
                headers = {k.lower(): v for k, v in req.headers.items()}
                captured.append(headers.get("range"))
                return outer._fake_response()

        outer = self

        with patch.object(ms.urllib.request, "build_opener",
                          side_effect=lambda *h: Opener()):
            ms.probe_quality("https://example.com/x", window=0)
        self.assertEqual(captured[0], "bytes=0-0")

    def test_speed_uses_separate_large_range_request(self):
        """测速必须另发大区间请求。

        曾有的缺陷：直接用探活那次 `bytes=0-0` 的响应测吞吐，
        1 字节 ÷ 0.001 秒下限 = 恒定 1000 B/s，速度毫无区分度。
        """
        captured = []

        class Opener:
            def open(self, req, timeout=None):
                headers = {k.lower(): v for k, v in req.headers.items()}
                captured.append(headers.get("range"))
                return outer._fake_response(chunks=[b"x" * 65536] * 40)

        outer = self

        with patch.object(ms.urllib.request, "build_opener",
                          side_effect=lambda *h: Opener()):
            ms.probe_quality("https://example.com/x", window=0.05)
        self.assertEqual(len(captured), 2, "探活与测速必须是两次请求")
        self.assertEqual(captured[0], "bytes=0-0")
        self.assertNotEqual(captured[1], "bytes=0-0")
        self.assertIn("bytes=0-", captured[1])
        # 测速区间必须足够大，否则小文件会立刻读到末尾
        end = int(captured[1].split("-")[1])
        self.assertGreaterEqual(end, ms.SPEED_RANGE - 1)

    def test_speed_is_not_the_constant_one_byte_artifact(self):
        """速度不能恒为 1000 B/s（1 字节 ÷ 0.001 秒下限的假象）。"""
        class Opener:
            def open(self, req, timeout=None):
                return outer._fake_response(chunks=[b"x" * 65536] * 40)

        outer = self

        with patch.object(ms.urllib.request, "build_opener",
                          side_effect=lambda *h: Opener()):
            row = ms.probe_quality("https://example.com/x", window=0.05)
        self.assertGreater(row["speed"], 1000.0)

    def test_speed_failure_keeps_connectivity(self):
        """测速失败不影响连通性判定：能连上就仍算可用。"""
        calls = []

        class Opener:
            def open(self, req, timeout=None):
                headers = {k.lower(): v for k, v in req.headers.items()}
                rng = headers.get("range")
                calls.append(rng)
                if rng == "bytes=0-0":
                    return outer._fake_response()
                raise urllib.error.URLError("speed probe failed")

        outer = self

        with patch.object(ms.urllib.request, "build_opener",
                          side_effect=lambda *h: Opener()):
            row = ms.probe_quality("https://example.com/x", window=0.05)
        self.assertTrue(row["ok"], "连通性已确认，测速失败不应推翻它")
        self.assertEqual(row["speed"], 0.0)
        self.assertEqual(row["error"], "")

    def test_successful_probe_reports_ok_ttfb_and_speed(self):
        with patch.object(ms.urllib.request, "build_opener",
                          side_effect=lambda *h: self._opener_returning(
                              self._fake_response)):
            row = ms.probe_quality("https://example.com/x", window=0.05)
        self.assertTrue(row["ok"])
        self.assertGreaterEqual(row["ttfb_ms"], 0)
        self.assertGreater(row["speed"], 0.0)
        self.assertEqual(row["error"], "")

    def test_unreachable_candidate_marked_failed_without_raising(self):
        with patch.object(ms.urllib.request, "build_opener",
                          side_effect=lambda *h: self._opener_raising(
                              urllib.error.URLError("boom"))):
            row = ms.probe_quality("https://example.com/x", window=0)
        self.assertFalse(row["ok"])
        self.assertEqual(row["speed"], 0.0)
        self.assertTrue(row["error"])

    def test_invalid_url_is_rejected_before_network(self):
        row = ms.probe_quality("not a url")
        self.assertFalse(row["ok"])
        self.assertEqual(row["error"], "地址无效")

    def test_expiry_status_gives_up_without_second_ua(self):
        """4xx 过期类换 UA 也没用，只请求一次。"""
        calls = []

        class Opener:
            def open(self, _req, timeout=None):
                calls.append(1)
                raise urllib.error.HTTPError(
                    "https://x", 403, "Forbidden", {}, None)

        with patch.object(ms.urllib.request, "build_opener",
                          side_effect=lambda *h: Opener()):
            row = ms.probe_quality("https://example.com/x", window=0)
        self.assertFalse(row["ok"])
        self.assertEqual(row["error"], "HTTP 403")
        self.assertEqual(len(calls), 1)

    def test_server_error_retries_with_second_ua(self):
        calls = []

        class Opener:
            def open(self, req, timeout=None):
                # urllib 会把头名规范成首字母大写，取值时忽略大小写
                headers = {k.lower(): v for k, v in req.headers.items()}
                calls.append(headers.get("user-agent"))
                if len(calls) == 1:
                    raise urllib.error.HTTPError(
                        "https://x", 503, "Unavailable", {}, None)
                return outer._fake_response()

        outer = self

        with patch.object(ms.urllib.request, "build_opener",
                          side_effect=lambda *h: Opener()):
            row = ms.probe_quality("https://example.com/x", window=0)
        self.assertTrue(row["ok"])
        self.assertEqual(len(calls), 2)
        self.assertNotEqual(calls[0], calls[1])
        self.assertEqual(calls[0], ms.UA_BROWSER)
        self.assertEqual(calls[1], ms.UA_CURL)


class MeasureAllTests(unittest.TestCase):
    """并发测速与排序。"""

    def test_all_candidates_measured(self):
        rows = ms.measure_all(ms.candidates_for(
            "https://huggingface.co/a/b/resolve/main/c"), window=0)
        self.assertEqual(len(rows), 2)
        for row in rows:
            self.assertIn("ok", row)
            self.assertIn("ttfb_ms", row)
            self.assertIn("speed", row)

    def test_empty_candidates_returns_empty(self):
        self.assertEqual(ms.measure_all([]), [])

    def test_reachable_beats_unreachable_regardless_of_speed(self):
        rows = [
            {"name": "直连", "url": "u1", "mirror": False,
             "ok": False, "speed": 999.0},
            {"name": "m", "url": "u2", "mirror": True,
             "ok": True, "speed": 1.0},
        ]
        ordered = sorted(rows, key=ms._rank_key)
        self.assertTrue(ordered[0]["ok"])

    def test_faster_mirror_ranked_first(self):
        rows = [
            {"name": "直连", "url": "u1", "mirror": False,
             "ok": True, "speed": 100.0},
            {"name": "m", "url": "u2", "mirror": True,
             "ok": True, "speed": 900.0},
        ]
        ordered = sorted(rows, key=ms._rank_key)
        self.assertEqual(ordered[0]["speed"], 900.0)

    def test_measurement_error_does_not_propagate(self):
        with patch.object(ms, "probe_quality",
                          side_effect=RuntimeError("unexpected")):
            rows = ms.measure_all([{"name": "直连", "url": "https://x/y",
                                    "mirror": False}], window=0)
        self.assertEqual(len(rows), 1)
        self.assertFalse(rows[0]["ok"])
        self.assertTrue(rows[0]["error"])


class RecommendTests(unittest.TestCase):
    """推荐决策。"""

    def _row(self, mirror, ok, speed):
        return {"name": "m" if mirror else "直连", "url": "u",
                "mirror": mirror, "ok": ok, "speed": speed}

    def test_direct_unreachable_mirror_reachable_recommended(self):
        rows = [self._row(False, False, 0.0), self._row(True, True, 500.0)]
        self.assertIsNotNone(ms.recommend(rows))

    def test_mirror_much_faster_recommended(self):
        rows = [self._row(False, True, 100.0), self._row(True, True, 200.0)]
        best = ms.recommend(rows)
        self.assertIsNotNone(best)
        self.assertTrue(best["mirror"])

    def test_mirror_slower_than_direct_not_recommended(self):
        rows = [self._row(False, True, 1000.0), self._row(True, True, 900.0)]
        self.assertIsNone(ms.recommend(rows))

    def test_mirror_only_slightly_faster_not_recommended(self):
        """不足 MIN_SPEED_RATIO 倍不值得打断用户。"""
        rows = [self._row(False, True, 1000.0), self._row(True, True, 1200.0)]
        self.assertIsNone(ms.recommend(rows))

    def test_no_mirror_means_no_recommendation(self):
        self.assertIsNone(ms.recommend([self._row(False, True, 100.0)]))

    def test_all_unreachable_returns_none(self):
        rows = [self._row(False, False, 0.0), self._row(True, False, 0.0)]
        self.assertIsNone(ms.recommend(rows))

    def test_empty_rows_returns_none(self):
        self.assertIsNone(ms.recommend([]))

    def test_fastest_mirror_is_chosen(self):
        rows = [self._row(False, False, 0.0),
                self._row(True, True, 100.0),
                self._row(True, True, 900.0)]
        best = ms.recommend(rows)
        self.assertEqual(best["speed"], 900.0)

    def test_direct_zero_speed_with_working_mirror(self):
        rows = [self._row(False, True, 0.0), self._row(True, True, 50.0)]
        self.assertIsNotNone(ms.recommend(rows))


class ConnectionFailureTests(unittest.TestCase):
    """哪些失败值得触发测速。"""

    def test_connection_errors_trigger(self):
        for exc in (urllib.error.URLError("dns"),
                    TimeoutError("timeout"),
                    OSError("reset")):
            with self.subTest(exc=exc):
                self.assertTrue(ms.is_connection_failure(exc))

    def test_server_errors_trigger(self):
        for code in (500, 502, 503, 504):
            with self.subTest(code=code):
                exc = urllib.error.HTTPError("u", code, "err", {}, None)
                self.assertTrue(ms.is_connection_failure(exc))

    def test_expiry_codes_do_not_trigger(self):
        """过期类交给既有续链流程，不该测速换源。"""
        for code in (401, 403, 404, 410):
            with self.subTest(code=code):
                exc = urllib.error.HTTPError("u", code, "err", {}, None)
                self.assertFalse(ms.is_connection_failure(exc))

    def test_unrelated_exception_does_not_trigger(self):
        self.assertFalse(ms.is_connection_failure(ValueError("bad")))
        self.assertFalse(ms.is_connection_failure(KeyError("k")))


if __name__ == "__main__":
    unittest.main()
