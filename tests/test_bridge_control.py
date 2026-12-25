"""浏览器桥接 /tasks 与 /action 接口：路由、门禁、输入校验与回调接线（无 GUI）。"""
import json
import threading
import unittest
import urllib.error
import urllib.request

from fetchdock.browser_bridge import BRIDGE_VERSION, BrowserBridge


def _no_proxy_open(req_or_url, timeout=5):
    """打开回环地址：显式禁用代理。urllib 默认读 HTTP_PROXY，会把 127.0.0.1 也转发出去。"""
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    return opener.open(req_or_url, timeout=timeout)


def request(port, method, path, body=None, headers=None, raw=False):
    """返回 (status, body)；raw=True 时 body 是响应头字典且不解析 JSON。"""
    data = json.dumps(body).encode("utf-8") if body is not None else None
    headers = dict(headers or {})
    if data is not None and "Content-Type" not in headers:
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request("http://127.0.0.1:%d%s" % (port, path), data=data, method=method,
                                 headers=headers)
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))   # 回环请求必须绕过系统代理
    try:
        with opener.open(req, timeout=5) as resp:
            return resp.status, dict(resp.headers) if raw else _json(resp.read())
    except urllib.error.HTTPError as exc:
        return exc.code, dict(exc.headers) if raw else _json(exc.read())


def _json(payload):
    return json.loads(payload.decode("utf-8")) if payload else None


class BridgeControlTests(unittest.TestCase):
    def setUp(self):
        self.actions = []
        self.snapshot = [{"id": "abc123def456", "name": "model.bin", "state": "running"}]

        def on_action(task_id, action):
            self.actions.append((task_id, action))
            return {"ok": True, "message": "done"}

        self.bridge = BrowserBridge(port=0, on_add=lambda p: {"ok": True, "added": 0, "results": []},
                                    on_tasks=lambda: self.snapshot, on_action=on_action).start()
        self.port = self.bridge.port
        self._wait_ready()

    def _wait_ready(self):
        import time
        for _ in range(50):
            try:
                with _no_proxy_open("http://127.0.0.1:%d/ping" % self.port, timeout=1):
                    return
            except Exception:
                time.sleep(0.02)
        self.fail("bridge did not become ready")

    def tearDown(self):
        self.bridge.stop()
        if self.bridge._thread is not None:
            self.bridge._thread.join(5)          # 等 accept 线程真正退出，避免与下一个用例交错

    def test_ping_advertises_bridge_version(self):
        from fetchdock import native_host

        status, body = request(self.port, "GET", "/ping")
        self.assertEqual(status, 200)
        self.assertEqual(body["bridge"], BRIDGE_VERSION)
        self.assertTrue(body["ok"])
        expected_paths = native_host.bridge_paths()
        self.assertEqual(body["native_host_path"], expected_paths["native_host_path"])
        self.assertEqual(body["extension_dir"], expected_paths["extension_dir"])

    def test_ping_omits_local_paths_for_non_loopback_host(self):
        remote = BrowserBridge(port=0, host="0.0.0.0")
        info = remote.ping_info()
        self.assertTrue(info["ok"])
        self.assertNotIn("native_host_path", info)
        self.assertNotIn("extension_dir", info)

    def test_tasks_returns_snapshot_without_extra_fields(self):
        status, body = request(self.port, "GET", "/tasks")
        self.assertEqual(status, 200)
        self.assertEqual(body["tasks"], self.snapshot)
        self.assertEqual(body["app"], "tdm")
        self.assertIn("time", body)
        for key in ("url", "headers", "cookie", "extra_headers"):
            self.assertNotIn(key, body["tasks"][0])

    def test_tasks_is_read_only_and_rejects_post(self):
        status, body = request(self.port, "POST", "/tasks")
        self.assertEqual(status, 404)
        self.assertEqual(body["error"], "not found")

    def test_action_requires_valid_id_and_known_action(self):
        for bad_id in ("", "ABC", "../x", "abc", "a" * 40, 123, None):
            with self.subTest(bad_id=bad_id):
                status, body = request(self.port, "POST", "/action", body={"id": bad_id, "action": "pause"})
                self.assertEqual(status, 200)
                self.assertFalse(body["ok"])
                self.assertEqual(body["error"], "invalid task id")
        for bad_action in ("delete", "PAUSE", "", None, ["pause"]):
            with self.subTest(bad_action=bad_action):
                status, body = request(self.port, "POST", "/action",
                                        body={"id": "abc123def456", "action": bad_action})
                self.assertFalse(body["ok"])
                self.assertEqual(body["error"], "unsupported action")
        self.assertEqual(self.actions, [])

    def test_action_forwards_to_host_and_returns_its_result(self):
        for action in ("pause", "resume", "cancel", "open"):
            with self.subTest(action=action):
                status, body = request(self.port, "POST", "/action",
                                       body={"id": "abc123def456", "action": action})
                self.assertEqual(status, 200)
                self.assertEqual(body, {"ok": True, "message": "done"})
        self.assertEqual(self.actions, [("abc123def456", a) for a in ("pause", "resume", "cancel", "open")])

    def test_action_rejects_non_json_and_bad_shapes(self):
        status, body = request(self.port, "POST", "/action", body={"id": "abc123def456"},
                               headers={"Content-Type": "text/plain"})
        self.assertEqual(status, 415)
        status, body = request(self.port, "POST", "/action", body={"id": "abc123def456"},
                               headers={"Content-Type": "application/json; charset=utf-8"})
        self.assertEqual(status, 200)
        self.assertFalse(body["ok"])
        status, body = request(self.port, "POST", "/action", body=[1, 2, 3])
        self.assertEqual(status, 400)
        self.assertEqual(body["error"], "invalid payload")

    def test_host_header_must_be_loopback(self):
        status, body = request(self.port, "GET", "/tasks", headers={"Host": "evil.example"})
        self.assertEqual(status, 403)
        status, body = request(self.port, "POST", "/action", body={"id": "abc123def456", "action": "pause"},
                                headers={"Host": "evil.example"})
        self.assertEqual(status, 403)
        self.assertEqual(self.actions, [])

    def test_cors_headers_only_for_extension_origin(self):
        extension = "chrome-extension://abcdefghijklmnopabcdefghijklmnop"
        status, headers = request(self.port, "OPTIONS", "/tasks", headers={"Origin": extension}, raw=True)
        self.assertEqual(status, 204)
        self.assertEqual(headers["Access-Control-Allow-Origin"], extension)
        self.assertIn("POST", headers["Access-Control-Allow-Methods"])
        status, headers = request(self.port, "GET", "/tasks", headers={"Origin": extension}, raw=True)
        self.assertEqual(status, 200)
        self.assertEqual(headers["Access-Control-Allow-Origin"], extension)
        for origin in ("https://evil.example", "http://127.0.0.1:1", ""):
            with self.subTest(origin=origin):
                status, headers = request(self.port, "GET", "/tasks", headers={"Origin": origin}, raw=True)
                self.assertEqual(status, 200)
                self.assertNotIn("Access-Control-Allow-Origin", headers)
                status, headers = request(self.port, "OPTIONS", "/action", headers={"Origin": origin}, raw=True)
                self.assertEqual(status, 204)
                self.assertNotIn("Access-Control-Allow-Origin", headers)

    def test_host_failure_is_reported_not_leaked(self):
        """宿主回调抛异常时走 /add 同款的 500 兜底，正文不含异常细节。"""
        def explode(task_id, action):
            raise RuntimeError("secret token abc")
        self.bridge.on_action = explode
        status, body = request(self.port, "POST", "/action", body={"id": "abc123def456", "action": "pause"})
        self.assertEqual(status, 500)
        self.assertFalse(body["ok"])
        self.assertEqual(body["error"], "internal error")
        self.assertNotIn("secret token", json.dumps(body))


class BridgeWithoutHostTests(unittest.TestCase):
    def test_tasks_and_action_without_callbacks(self):
        bridge = BrowserBridge(port=0).start()
        try:
            import time
            for _ in range(50):
                try:
                    with _no_proxy_open("http://127.0.0.1:%d/ping" % bridge.port, timeout=1):
                        break
                except Exception:
                    time.sleep(0.02)
            status, body = request(bridge.port, "GET", "/tasks")
            self.assertEqual(status, 200)
            self.assertEqual(body["tasks"], [])
            status, body = request(bridge.port, "POST", "/action", body={"id": "abc123def456", "action": "pause"})
            self.assertEqual(status, 200)
            self.assertEqual(body, {"ok": False, "error": "bridge not ready"})
        finally:
            bridge.stop()

    def test_snapshot_host_exception_yields_empty_list(self):
        def boom():
            raise RuntimeError("host is not ready")
        bridge = BrowserBridge(port=0, on_tasks=boom).start()
        try:
            status, body = request(bridge.port, "GET", "/tasks")
            self.assertEqual(status, 200)
            self.assertEqual(body["tasks"], [])
        finally:
            bridge.stop()


if __name__ == "__main__":
    unittest.main()
