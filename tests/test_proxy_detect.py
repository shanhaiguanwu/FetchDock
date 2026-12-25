"""代理自动识别、代理配置解析与直连模式回归测试。"""
import ast
import io
import json
import os
from pathlib import Path
import socket
import tempfile
import threading
import time
import unittest
from unittest.mock import Mock, patch
import urllib.request

from fetchdock import app_config, proxy_detect, updater
from fetchdock.downloader import DownloadTask
from fetchdock.dash_downloader import DashDownloader
from fetchdock.hls_downloader import HlsDownloader
from fetchdock.ui import proxy_settings, update_controller


class ProxyConfigParsingTests(unittest.TestCase):
    def test_constants_and_backward_compatible_values(self):
        self.assertEqual(proxy_detect.FOLLOW_SYSTEM, "")
        self.assertEqual(proxy_detect.DIRECT, "direct")
        cases = (
            (None, ""),
            ("", ""),
            ("   ", ""),
            ("direct", "direct"),
            (" DIRECT ", "direct"),
            ("http://127.0.0.1:7897 ", "http://127.0.0.1:7897"),
            ("socks5://127.0.0.1:1080", "socks5://127.0.0.1:1080"),
        )
        for raw, expected in cases:
            with self.subTest(raw=raw):
                self.assertEqual(proxy_detect.parse_proxy_config(raw), expected)

    def test_proxy_mode_and_direct_helper(self):
        self.assertEqual(proxy_detect.proxy_mode(""), "system")
        self.assertEqual(proxy_detect.proxy_mode(None), "system")
        self.assertEqual(proxy_detect.proxy_mode("direct"), "direct")
        self.assertEqual(proxy_detect.proxy_mode("Direct"), "direct")
        self.assertEqual(proxy_detect.proxy_mode("http://127.0.0.1:7897"), "custom")
        self.assertTrue(proxy_detect.is_direct_proxy("direct"))
        self.assertTrue(proxy_detect.is_direct_proxy("direct"))
        self.assertFalse(proxy_detect.is_direct_proxy(""))
        self.assertFalse(proxy_detect.is_direct_proxy("http://127.0.0.1:7897"))

    def test_valid_proxy_url_accepts_http_https_and_socks5_only(self):
        for value in ("http://127.0.0.1:7897", "https://proxy.example.com:8443",
                      "socks5://127.0.0.1:1080", "http://user:pass@127.0.0.1:7890"):
            with self.subTest(value=value):
                self.assertTrue(proxy_detect.valid_proxy_url(value))
        for value in ("", "   ", None, "direct", "127.0.0.1:7897", "ftp://127.0.0.1:21",
                      "http://", "socks5://", "http://host:0", "http://host:bad",
                      "http://127.0.0.1:7897 path", "direct://proxy"):
            with self.subTest(value=value):
                self.assertFalse(proxy_detect.valid_proxy_url(value))

    def test_module_is_ui_free_and_only_imports_stdlib(self):
        source = Path(proxy_detect.__file__).read_text(encoding="utf-8")
        tree = ast.parse(source)
        names = []
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                names.extend(alias.name for alias in node.names)
            elif isinstance(node, ast.ImportFrom):
                names.append(node.module or "")
        for name in names:
            with self.subTest(module=name):
                self.assertFalse(name == "tkinter" or name.startswith("tkinter."), name)
                self.assertFalse(name in ("gui", "ui", "ui_theme", "settings_pages"), name)
                self.assertFalse(name.startswith(("fetchdock.ui", "fetchdock.gui")), name)


class _FakeKey:
    def __init__(self, values):
        self.values = values

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


class _FakeWinreg:
    HKEY_CURRENT_USER = object()

    def __init__(self, values=None, error=None):
        self.values = dict(values or {})
        self.error = error
        self.opened = None

    def OpenKey(self, root, path):
        self.opened = (root, path)
        if self.error is not None:
            raise self.error
        return _FakeKey(self.values)

    def QueryValueEx(self, key, name):
        if name not in key.values:
            raise FileNotFoundError(name)
        return key.values[name], 1


class SystemAndEnvironmentDetectionTests(unittest.TestCase):
    def test_parse_windows_proxy_server_forms(self):
        self.assertEqual(proxy_detect.parse_windows_proxy_server(""), {})
        self.assertEqual(
            proxy_detect.parse_windows_proxy_server("127.0.0.1:7897"),
            {"http": "http://127.0.0.1:7897", "https": "http://127.0.0.1:7897"})
        parsed = proxy_detect.parse_windows_proxy_server(
            "http=127.0.0.1:7890;https=127.0.0.1:7891;socks=127.0.0.1:1080;ftp=127.0.0.1:21")
        self.assertEqual(parsed["http"], "http://127.0.0.1:7890")
        self.assertEqual(parsed["https"], "http://127.0.0.1:7891")
        self.assertEqual(parsed["socks"], "socks5://127.0.0.1:1080")
        self.assertNotIn("ftp", parsed)
        self.assertEqual(
            proxy_detect.parse_windows_proxy_server("http=http://proxy.example:8080"),
            {"http": "http://proxy.example:8080"})

    def test_read_windows_registry_proxies_enabled_disabled_and_errors(self):
        fake = _FakeWinreg({"ProxyEnable": 1, "ProxyServer": "127.0.0.1:7897"})
        with patch.object(proxy_detect, "winreg", fake):
            self.assertEqual(proxy_detect.read_windows_registry_proxies(),
                             {"http": "http://127.0.0.1:7897",
                              "https": "http://127.0.0.1:7897"})
        self.assertEqual(fake.opened[1], proxy_detect.REGISTRY_PATH)

        disabled = _FakeWinreg({"ProxyEnable": 0, "ProxyServer": "127.0.0.1:7897"})
        with patch.object(proxy_detect, "winreg", disabled):
            self.assertEqual(proxy_detect.read_windows_registry_proxies(), {})

        with patch.object(proxy_detect, "winreg", _FakeWinreg(error=OSError("missing"))):
            self.assertEqual(proxy_detect.read_windows_registry_proxies(), {})
        with patch.object(proxy_detect, "winreg", _FakeWinreg({"ProxyEnable": 1})):
            self.assertEqual(proxy_detect.read_windows_registry_proxies(), {})
        with patch.object(proxy_detect, "winreg", None):
            self.assertEqual(proxy_detect.read_windows_registry_proxies(), {})

    def test_detect_urllib_proxies_reads_getproxies(self):
        raw = {"http": "127.0.0.1:7890", "https": "http://127.0.0.1:7891",
               "no": "localhost,127.0.0.1", "ftp": "ftp://127.0.0.1:21"}
        with patch.object(proxy_detect.urllib.request, "getproxies", return_value=raw):
            self.assertEqual(proxy_detect.detect_urllib_proxies(),
                             {"https": "http://127.0.0.1:7891",
                              "http": "http://127.0.0.1:7890"})
        with patch.object(proxy_detect.urllib.request, "getproxies", side_effect=OSError("boom")):
            self.assertEqual(proxy_detect.detect_urllib_proxies(), {})

    def test_detect_system_proxies_merges_sources_and_dedupes(self):
        with patch.object(proxy_detect, "detect_urllib_proxies",
                          return_value={"https": "http://127.0.0.1:7890"}):
            with patch.object(proxy_detect, "read_windows_registry_proxies",
                              return_value={"http": "http://127.0.0.1:7897",
                                            "https": "http://127.0.0.1:7897/"}):
                self.assertEqual(proxy_detect.detect_system_proxies(),
                                 ["http://127.0.0.1:7890", "http://127.0.0.1:7897/"])

    def test_detect_env_proxies_uppercase_lowercase_and_defaults(self):
        env = {
            "HTTP_PROXY": "http://upper.example:1111",
            "http_proxy": "http://lower.example:2222",
            "HTTPS_PROXY": "127.0.0.1:7891",
            "ALL_PROXY": "socks5://127.0.0.1:1080",
            "NO_PROXY": "localhost",
        }
        self.assertEqual(proxy_detect.detect_env_proxies(env), {
            "http": "http://lower.example:2222",
            "https": "http://127.0.0.1:7891",
            "all": "socks5://127.0.0.1:1080",
        })
        self.assertEqual(proxy_detect.detect_env_proxies({"HTTP_PROXY": "", "https_proxy": "  "}), {})
        with patch.dict(os.environ, {"HTTP_PROXY": "http://env.example:8080"}, clear=True):
            self.assertEqual(proxy_detect.detect_env_proxies(),
                             {"http": "http://env.example:8080"})

    def test_dedupe_proxies_skips_empty_direct_and_normalizes_key(self):
        self.assertEqual(proxy_detect.dedupe_proxies([
            "http://127.0.0.1:7897", " HTTP://127.0.0.1:7897/ ", "direct", "", None,
            "http://127.0.0.1:7897", "socks5://127.0.0.1:1080",
        ]), ["http://127.0.0.1:7897", "socks5://127.0.0.1:1080"])

    def test_detect_configured_proxies_is_quick_and_combines_system_environment(self):
        with patch.object(proxy_detect, "detect_system_proxies",
                          return_value=["http://127.0.0.1:7897"]):
            with patch.object(proxy_detect, "detect_env_proxies",
                              return_value={"https": "http://127.0.0.1:7891",
                                            "http": "http://127.0.0.1:7897"}):
                summary = proxy_detect.detect_configured_proxies()
        self.assertEqual(summary["system"], ["http://127.0.0.1:7897"])
        self.assertEqual(summary["environment"],
                         ["http://127.0.0.1:7891", "http://127.0.0.1:7897"])
        self.assertEqual(summary["local"], [])
        self.assertEqual(summary["candidates"],
                         ["http://127.0.0.1:7897", "http://127.0.0.1:7891"])


class LocalProxyProbeTests(unittest.TestCase):
    def test_probe_local_proxies_filters_dedupes_and_keeps_priority_order(self):
        calls = []

        def fake_probe(host, port, timeout):
            calls.append((host, port, timeout))
            return port in (8080, 7897, 1080)

        result = proxy_detect.probe_local_proxies(
            ports=(7897, 7890, 7897, 1080, 8080, "bad", 0, 70000), timeout=0.05,
            probe=fake_probe)
        self.assertEqual(result, [
            "http://127.0.0.1:7897", "http://127.0.0.1:1080", "http://127.0.0.1:8080"])
        self.assertEqual([port for _host, port, _timeout in calls], [7897, 7890, 1080, 8080])
        self.assertTrue(all(host == "127.0.0.1" and timeout == 0.05
                            for host, _port, timeout in calls))

    def test_probe_local_proxies_runs_in_parallel_and_ignores_errors(self):
        lock = threading.Lock()
        state = {"active": 0, "max_active": 0}

        def slow_probe(host, port, timeout):
            with lock:
                state["active"] += 1
                state["max_active"] = max(state["max_active"], state["active"])
            try:
                time.sleep(0.03)
                if port == 7891:
                    raise OSError("boom")
                return True
            finally:
                with lock:
                    state["active"] -= 1

        started = time.time()
        result = proxy_detect.probe_local_proxies(
            ports=(7897, 7890, 7891, 10808, 10809, 8080), probe=slow_probe)
        elapsed = time.time() - started
        self.assertEqual(len(result), 5)
        self.assertNotIn("7891", " ".join(result))
        self.assertGreaterEqual(state["max_active"], 2)
        self.assertLess(elapsed, 0.2)

    def test_probe_local_proxies_uses_module_probe_by_default(self):
        with patch.object(proxy_detect, "probe_proxy_port",
                          side_effect=lambda host, port, timeout: port == 7897) as probe:
            self.assertEqual(proxy_detect.probe_local_proxies(ports=(7890, 7897)),
                             ["http://127.0.0.1:7897"])
        probe.assert_any_call("127.0.0.1", 7890, proxy_detect.PROBE_TIMEOUT)
        probe.assert_any_call("127.0.0.1", 7897, proxy_detect.PROBE_TIMEOUT)
        # 单端口走快速路径，同样可 mock
        with patch.object(proxy_detect, "probe_proxy_port", return_value=True):
            self.assertEqual(proxy_detect.probe_local_proxies(ports=(1080,)),
                             ["http://127.0.0.1:1080"])
        self.assertEqual(proxy_detect.probe_local_proxies(ports=()), [])

    def test_probe_proxy_port_detects_listening_and_closed_ports(self):
        server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        server.bind(("127.0.0.1", 0))
        server.listen(1)
        port = server.getsockname()[1]
        try:
            self.assertTrue(proxy_detect.probe_proxy_port("127.0.0.1", port, timeout=0.5))
        finally:
            server.close()
        closed = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        closed.bind(("127.0.0.1", 0))
        closed_port = closed.getsockname()[1]
        closed.close()
        self.assertFalse(proxy_detect.probe_proxy_port("127.0.0.1", closed_port, timeout=0.1))

    def test_detect_proxy_candidates_merges_categories_and_dedupes(self):
        with patch.object(proxy_detect, "detect_system_proxies",
                          return_value=["http://127.0.0.1:7897", "https://remote.example:8443"]):
            with patch.object(proxy_detect, "detect_env_proxies",
                              return_value={"https": "http://127.0.0.1:7891",
                                            "http": "http://127.0.0.1:7897"}):
                with patch.object(proxy_detect, "probe_proxy_port",
                                  side_effect=lambda host, port, timeout: port in (7897, 7891, 8080)):
                    summary = proxy_detect.detect_proxy_candidates(
                        environ={}, ports=(7897, 7891, 8080))
        self.assertEqual(summary["system"],
                         ["http://127.0.0.1:7897", "https://remote.example:8443"])
        self.assertEqual(summary["environment"],
                         ["http://127.0.0.1:7891", "http://127.0.0.1:7897"])
        self.assertEqual(summary["local"], [
            "http://127.0.0.1:7897", "http://127.0.0.1:7891", "http://127.0.0.1:8080"])
        self.assertEqual(summary["candidates"], [
            "http://127.0.0.1:7897", "https://remote.example:8443",
            "http://127.0.0.1:7891", "http://127.0.0.1:8080"])


class DirectModeBypassTests(unittest.TestCase):
    def test_http_open_direct_ignores_system_environment_proxy(self):
        calls = {}

        def fake_build_opener(*handlers):
            calls["handlers"] = handlers

            class Opener:
                def open(self, req, timeout=None):
                    calls["opened"] = req.full_url
                    return "RESP"
            return Opener()

        env = {"HTTP_PROXY": "http://127.0.0.1:9", "http_proxy": "http://127.0.0.1:9",
               "HTTPS_PROXY": "http://127.0.0.1:9", "https_proxy": "http://127.0.0.1:9",
               "ALL_PROXY": "http://127.0.0.1:9"}
        with patch.dict(os.environ, env, clear=False), \
                patch.object(urllib.request, "build_opener", side_effect=fake_build_opener), \
                patch.object(urllib.request, "urlopen",
                             side_effect=AssertionError("direct must not call urlopen")):
            result = self._http_open("https://example.com/f.bin", proxy="direct")
        self.assertEqual(result, "RESP")
        self.assertNotIn("urlopen", calls)
        handlers = calls["handlers"]
        self.assertTrue(any(isinstance(h, urllib.request.ProxyHandler) for h in handlers))
        self.assertEqual(handlers[0].proxies, {})

    def _http_open(self, url, proxy=None):
        from fetchdock import downloader
        return downloader.http_open(urllib.request.Request(url), timeout=5, proxy=proxy)

    def _capture_http_open(self, url, proxy=None):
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

        with patch.object(urllib.request, "build_opener", side_effect=fake_build_opener), \
                patch.object(urllib.request, "urlopen", side_effect=fake_urlopen):
            result = self._http_open(url, proxy=proxy)
        return result, calls

    def test_http_open_empty_value_keeps_legacy_behavior(self):
        result, calls = self._capture_http_open("https://example.com/f.bin", proxy="")
        self.assertEqual(result, "RESP")
        self.assertIn("urlopen", calls, "空字符串必须继续表示跟随系统/环境变量代理")
        result, calls = self._capture_http_open("http://127.0.0.1:8000/f.bin", proxy="")
        self.assertEqual(result, "RESP")
        self.assertEqual(calls["handlers"][0].proxies, {})
        self.assertNotIn("urlopen", calls)

    def test_http_open_explicit_url_and_direct_alias(self):
        result, calls = self._capture_http_open(
            "https://example.com/f.bin", proxy="http://127.0.0.1:7897")
        self.assertEqual(calls["handlers"][0].proxies,
                         {"http": "http://127.0.0.1:7897", "https": "http://127.0.0.1:7897"})
        self.assertNotIn("urlopen", calls)
        result, calls = self._capture_http_open("https://example.com/f.bin", proxy=" Direct ")
        self.assertEqual(calls["handlers"][0].proxies, {})
        self.assertNotIn("urlopen", calls)

    def test_updater_opener_honors_direct_url_and_follow_system(self):
        url = updater.API + "/releases"
        cases = (
            ("direct", {}),
            ("http://127.0.0.1:7897", {"http": "http://127.0.0.1:7897",
                                       "https": "http://127.0.0.1:7897"}),
        )
        for proxy, expected in cases:
            with self.subTest(proxy=proxy):
                response = io.BytesIO(b"[]")
                response.headers = {}
                with patch.object(updater.urllib.request, "build_opener") as build:
                    build.return_value.open.return_value = response
                    self.assertIs(updater.open_github(url, proxy=proxy), response)
                handlers = build.call_args.args
                proxy_handlers = [h for h in handlers
                                  if isinstance(h, urllib.request.ProxyHandler)]
                self.assertEqual(len(proxy_handlers), 1)
                self.assertEqual(proxy_handlers[0].proxies, expected)
        response = io.BytesIO(b"[]")
        response.headers = {}
        with patch.object(updater.urllib.request, "build_opener") as build:
            build.return_value.open.return_value = response
            updater.open_github(url, proxy="")
        handlers = build.call_args.args
        self.assertFalse(any(isinstance(h, urllib.request.ProxyHandler) for h in handlers),
                         "空配置必须保留原来的 urllib 默认行为")

    def test_updater_functions_forward_proxy_setting(self):
        metadata = io.BytesIO(b"[]")
        metadata.headers = {}
        with patch.object(updater, "open_github", return_value=metadata) as request:
            self.assertIsNone(updater.check_release(proxy="direct"))
        self.assertEqual(request.call_args.kwargs["proxy"], "direct")
        payload = b"installer fixture"
        release = {"version": "9.9.9",
                   "name": "FetchDock-9.9.9-windows-x64-setup.exe",
                   "size": len(payload), "sha256": __import__("hashlib").sha256(payload).hexdigest(),
                   "url": updater.API + "/releases/assets/1"}
        with tempfile.TemporaryDirectory() as directory, \
                patch.object(updater, "open_github", return_value=io.BytesIO(payload)) as request:
            path = updater.download_release(release, directory, proxy="http://127.0.0.1:7897")
            self.assertEqual(path.read_bytes(), payload)
        self.assertEqual(request.call_args.kwargs["proxy"], "http://127.0.0.1:7897")

    def test_video_downloader_builds_direct_or_url_proxy_arguments(self):
        from fetchdock import video_downloader

        class FakeProcess:
            def __init__(self, args):
                self.args = args
                self.stdout = iter(())
                self.stderr = iter(())

            def wait(self):
                return 1

            def terminate(self):
                pass

        with tempfile.TemporaryDirectory() as directory:
            for proxy, expected in (("direct", ""), ("http://127.0.0.1:7897", "http://127.0.0.1:7897"),
                                    ("", None), (None, None)):
                with self.subTest(proxy=proxy):
                    downloader = video_downloader.VideoDownloader(
                        "https://example.test/video", directory, proxy=proxy)
                    spawned = []

                    def fake_popen(args, **kwargs):
                        spawned.append(args)
                        return FakeProcess(args)

                    with patch.object(video_downloader, "find_ytdlp", return_value="yt-dlp"), \
                            patch.object(video_downloader, "find_ffmpeg_dir", return_value=""), \
                            patch.object(video_downloader.subprocess, "Popen", side_effect=fake_popen):
                        downloader._run()
                    self.assertEqual(len(spawned), 1)
                    args = spawned[0]
                    if expected is None:
                        self.assertNotIn("--proxy", args)
                    else:
                        index = args.index("--proxy")
                        self.assertEqual(args[index + 1], expected)

    def test_download_tasks_keep_direct_and_legacy_proxy_values(self):
        with tempfile.TemporaryDirectory() as directory:
            self.assertEqual(DownloadTask("https://example.test/a", directory,
                                          proxy="direct").proxy, "direct")
            self.assertIsNone(DownloadTask("https://example.test/a", directory, proxy="").proxy)
            self.assertEqual(DownloadTask("https://example.test/a", directory,
                                          proxy="http://127.0.0.1:7897").proxy,
                             "http://127.0.0.1:7897")
            self.assertEqual(HlsDownloader("https://example.test/a.m3u8", directory,
                                           proxy="direct").proxy, "direct")
            self.assertEqual(DashDownloader("https://example.test/a.mpd", directory,
                                            proxy="direct").proxy, "direct")


class AppConfigProxySettingTests(unittest.TestCase):
    def test_load_proxy_setting_reads_normalized_values(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "settings.json"
            cases = (
                ({}, ""),
                ({"proxy": ""}, ""),
                ({"proxy": "  "}, ""),
                ({"proxy": "direct"}, "direct"),
                ({"proxy": " DIRECT "}, "direct"),
                ({"proxy": "http://127.0.0.1:7897"}, "http://127.0.0.1:7897"),
                ({"proxy": "socks5://127.0.0.1:1080"}, "socks5://127.0.0.1:1080"),
            )
            for payload, expected in cases:
                with self.subTest(payload=payload):
                    path.write_text(json.dumps(payload), encoding="utf-8")
                    self.assertEqual(app_config.load_proxy_setting(str(path)), expected)
            path.write_text("{broken", encoding="utf-8")
            self.assertEqual(app_config.load_proxy_setting(str(path)), "")
            self.assertEqual(app_config.load_proxy_setting(str(Path(directory) / "missing.json")), "")


class _SyncThread:
    def __init__(self, target, daemon=None, name=None):
        self.target = target

    def start(self):
        self.target()


class _RecordingUpdater:
    UpdateError = updater.UpdateError

    def __init__(self):
        self.calls = []

    def check_release(self, proxy=None):
        self.calls.append(("check", proxy))
        return None

    def download_release(self, release, root, proxy=None):
        self.calls.append(("download", proxy))
        return Path(root) / "FetchDock-setup.exe"


class _LegacyUpdater:
    """旧版/替身 updater 不接受 proxy 参数，控制器不得因此报错。"""
    UpdateError = updater.UpdateError

    def check_release(self):
        return None

    def download_release(self, release, root):
        return Path(root) / "FetchDock-setup.exe"


class UpdateControllerProxyTests(unittest.TestCase):
    def _controller(self, fake_updater, proxy_value):
        return update_controller.UpdateController(
            state=update_controller.UpdateState(),
            set_status=lambda _text: None,
            updater_module=fake_updater,
            thread_factory=_SyncThread,
            proxy_getter=lambda: proxy_value)

    def test_controller_forwards_explicit_and_direct_proxy_to_updater(self):
        for value in ("direct", "http://127.0.0.1:7897"):
            with self.subTest(value=value):
                fake = _RecordingUpdater()
                controller = self._controller(fake, value)
                self.assertTrue(controller.check())
                self.assertEqual(fake.calls, [("check", value)])

    def test_controller_keeps_follow_system_default_and_legacy_updater_signatures(self):
        fake = _RecordingUpdater()
        controller = self._controller(fake, "")
        self.assertTrue(controller.check())
        self.assertEqual(fake.calls, [("check", None)])
        controller = self._controller(_LegacyUpdater(), "direct")
        self.assertTrue(controller.check())


class _Var:
    def __init__(self, value=""):
        self.value = value
        self.watchers = []

    def get(self):
        return self.value

    def set(self, value):
        self.value = value
        for callback in list(self.watchers):
            callback()

    def trace_add(self, _mode, callback):
        self.watchers.append(callback)


class _Widget:
    def __init__(self):
        self.options = {}
        self.visible = False
        self.bound = {}

    def configure(self, **kwargs):
        self.options.update(kwargs)

    def winfo_manager(self):
        return "pack" if self.visible else ""

    def pack(self, **kwargs):
        self.visible = True
        self.pack_kwargs = kwargs

    def pack_forget(self):
        self.visible = False

    def focus_set(self):
        pass

    def icursor(self, _position):
        pass

    def bind(self, sequence, callback):
        self.bound[sequence] = callback


class _FakeApp:
    def __init__(self, initial=""):
        self.proxy_var = _Var(initial)
        self.proxy_choice_var = _Var()
        self.proxy_custom_var = _Var()
        self._proxy_detection = {}
        self._proxy_options = []
        self._proxy_detecting = False
        self._proxy_ui_custom = False
        self._proxy_syncing = False
        self.proxy_combo = _Widget()
        self.proxy_refresh_button = _Widget()
        self._proxy_combo_row = _Widget()
        self._proxy_custom_row = _Widget()
        self.proxy_custom_entry = _Widget()
        self.hints = []
        self.after_calls = []
        self.proxy_custom_var.trace_add("write", lambda *_: proxy_settings.on_custom_change(self))
        self.proxy_var.trace_add("write", lambda *_: self._refresh_proxy_hint())
        self.proxy_var.trace_add("write", lambda *_: proxy_settings._on_proxy_var_write(self))

    def _refresh_proxy_hint(self):
        self.hints.append(self.proxy_var.get())

    def after(self, delay, callback):
        self.after_calls.append((delay, callback))
        return len(self.after_calls)

    def run_pending_after(self):
        pending = list(self.after_calls)
        self.after_calls.clear()
        for _delay, callback in pending:
            callback()


class ProxySettingsUiTests(unittest.TestCase):
    SUMMARY = {
        "system": ["http://127.0.0.1:7897"],
        "environment": [],
        "local": ["http://127.0.0.1:7890", "http://127.0.0.1:7897", "http://127.0.0.1:7890/"],
        "candidates": ["http://127.0.0.1:7897", "http://127.0.0.1:7890"],
    }

    def test_build_proxy_options_labels_order_and_dedupe(self):
        options = proxy_settings.build_proxy_options(self.SUMMARY)
        self.assertEqual([item["key"] for item in options],
                         ["system", "direct", "local", "local", "custom"])
        self.assertEqual([item["value"] for item in options],
                         ["", "direct", "http://127.0.0.1:7890",
                          "http://127.0.0.1:7897", None])
        self.assertEqual([item["label"] for item in options], [
            "跟随系统（http://127.0.0.1:7897）",
            "不使用代理（直连）",
            "本机代理：http://127.0.0.1:7890",
            "本机代理：http://127.0.0.1:7897",
            "自定义代理…",
        ])
        self.assertEqual(proxy_settings.build_proxy_options({"system": []})[0]["label"], "跟随系统")
        self.assertEqual(proxy_settings.build_proxy_options(
            {"system": [], "environment": ["http://env.example:8080"]})[0]["label"],
            "跟随系统（http://env.example:8080）")

    def test_widget_sync_maps_initial_values_and_custom_urls(self):
        app = _FakeApp(initial="direct")
        self.assertTrue(proxy_settings.finish_proxy_detection(app, self.SUMMARY))
        self.assertEqual(app.proxy_choice_var.get(), "不使用代理（直连）")
        self.assertFalse(app._proxy_custom_row.visible)
        app.proxy_var.set("http://127.0.0.1:7890")
        self.assertEqual(app.proxy_choice_var.get(), "本机代理：http://127.0.0.1:7890")
        app.proxy_var.set("socks5://127.0.0.1:1080")
        self.assertEqual(app.proxy_choice_var.get(), "自定义代理…")
        self.assertTrue(app._proxy_custom_row.visible)
        self.assertEqual(app.proxy_custom_var.get(), "socks5://127.0.0.1:1080")
        app.proxy_var.set("")
        self.assertEqual(app.proxy_choice_var.get(), "跟随系统（http://127.0.0.1:7897）")
        self.assertFalse(app._proxy_custom_row.visible)

    def test_selecting_options_and_custom_input_updates_raw_value(self):
        app = _FakeApp()
        proxy_settings.finish_proxy_detection(app, self.SUMMARY)
        app.proxy_choice_var.set("本机代理：http://127.0.0.1:7897")
        proxy_settings.on_proxy_choice(app)
        self.assertEqual(app.proxy_var.get(), "http://127.0.0.1:7897")
        self.assertFalse(app._proxy_custom_row.visible)
        app.proxy_choice_var.set("不使用代理（直连）")
        proxy_settings.on_proxy_choice(app)
        self.assertEqual(app.proxy_var.get(), "direct")
        app.proxy_choice_var.set("自定义代理…")
        proxy_settings.on_proxy_choice(app)
        self.assertTrue(app._proxy_ui_custom)
        self.assertTrue(app._proxy_custom_row.visible)
        app.proxy_custom_var.set("not-a-proxy")
        self.assertEqual(app.proxy_var.get(), "direct")
        app.proxy_custom_var.set("socks5://127.0.0.1:1080")
        self.assertEqual(app.proxy_var.get(), "socks5://127.0.0.1:1080")
        app.proxy_custom_var.set("")
        self.assertEqual(app.proxy_var.get(), "")
        self.assertTrue(app._proxy_ui_custom, "清空自定义输入后仍停留在自定义选项并显示提示")

    def test_refresh_detection_runs_in_background_and_fills_combobox(self):
        app = _FakeApp()
        proxy_settings.finish_proxy_detection(app, {"system": [], "environment": [
            "http://env.example:8080"], "local": [], "candidates": []})
        button = app.proxy_refresh_button
        pending = []
        result = {
            "system": ["http://127.0.0.1:7897"], "environment": [],
            "local": ["http://127.0.0.1:1080", "http://127.0.0.1:1080/"],
            "candidates": ["http://127.0.0.1:7897", "http://127.0.0.1:1080"],
        }
        detector = Mock(return_value=result)
        self.assertTrue(proxy_settings.start_proxy_detection(
            app, detector=detector, thread_factory=pending.append))
        self.assertTrue(app._proxy_detecting)
        self.assertEqual(button.options.get("state"), "disabled")
        self.assertEqual(button.options.get("text"), "识别中…")
        self.assertFalse(proxy_settings.start_proxy_detection(app, detector=detector,
                                                              thread_factory=pending.append))
        detector.assert_not_called()
        self.assertTrue(app.after_calls, "主线程必须安排 after 轮询而不是由后台线程操作 Tk")
        pending[0]()
        detector.assert_called_once_with()
        self.assertTrue(app._proxy_detecting, "轮询取到结果前保持识别中状态")
        app.run_pending_after()
        self.assertFalse(app._proxy_detecting)
        self.assertEqual(button.options.get("state"), "normal")
        self.assertEqual(button.options.get("text"), "重新识别")
        self.assertEqual(app.proxy_combo.options.get("values"), [
            "跟随系统（http://127.0.0.1:7897）", "不使用代理（直连）",
            "本机代理：http://127.0.0.1:1080", "自定义代理…"])
        self.assertEqual(app.proxy_choice_var.get(), "跟随系统（http://127.0.0.1:7897）")

    def test_detection_failure_keeps_previous_options_and_restores_button(self):
        app = _FakeApp()
        proxy_settings.finish_proxy_detection(app, self.SUMMARY)
        previous = list(app._proxy_options)
        app.proxy_refresh_button.configure(state="disabled", text="识别中…")
        app._proxy_detecting = True
        self.assertFalse(proxy_settings.finish_proxy_detection(app, None, error="boom"))
        self.assertEqual(app._proxy_options, previous)
        self.assertEqual(app.proxy_refresh_button.options.get("state"), "normal")
        self.assertEqual(app.proxy_refresh_button.options.get("text"), "重新识别")


if __name__ == "__main__":
    unittest.main()
