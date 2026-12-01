"""aria2 兼容 JSON-RPC 入口：参数安全、方法子集、鉴权、错误映射、桥接路由。"""
import json
import unittest
import urllib.error
import urllib.request

from fetchdock.app_version import VERSION
from fetchdock.aria2_rpc import (Aria2Service, RpcError, add_uri_params, http_status_for,
                       parse_headers, parse_target)
from fetchdock.browser_bridge import BrowserBridge

SECRET = "s3cret"
RPC_ORIGIN = "https://ariang.example.test"
TASKS = [
    {"id": "aaa111", "name": "run.bin", "state": "running", "dir": "D:/dl",
     "downloaded": 500, "total": 1000, "speed": 250},
    {"id": "bbb222", "name": "wait.bin", "state": "queued", "dir": "D:/dl", "downloaded": 0, "total": 10},
    {"id": "ccc333", "name": "pause.bin", "state": "paused", "dir": "D:/dl", "downloaded": 5, "total": 10},
    {"id": "ddd444", "name": "done.bin", "state": "done", "dir": "D:/dl", "downloaded": 100, "total": 100},
    {"id": "eee555", "name": "bad.bin", "state": "error", "dir": "D:/dl", "downloaded": 1, "total": 100,
     "error": "HTTP 403"},
]


def make_service(secret=SECRET):
    added, actions = [], []

    def add_task(url, headers, relative_dir, name):
        added.append((url, headers, relative_dir, name))
        return "gid%04d" % len(added)

    def action(gid, act):
        actions.append((gid, act))
        return {"ok": True} if gid in {t["id"] for t in TASKS} else {"ok": False, "error": "task not found"}

    return Aria2Service(add_task, lambda: TASKS, action, lambda: {"max-connection-per-server": "8"},
                        "D:/dl", secret), added, actions


def rpc(service, method, params=None, rid=1, token=None):
    params = list(params or [])
    if token is not None:
        params.insert(0, "token:" + token)
    status, body = service.handle(json.dumps({"jsonrpc": "2.0", "id": rid, "method": method, "params": params}).encode())
    return status, body


def _no_proxy_open(req_or_url, timeout=5):
    """打开回环地址：显式禁用代理，避免系统 HTTP_PROXY 把 127.0.0.1 也转发出去。"""
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    return opener.open(req_or_url, timeout=timeout)


class ParamTests(unittest.TestCase):
    def test_parse_target_rejects_traversal_and_absolute_paths(self):
        for out, directory in (("../x.zip", ""), ("..\\x.zip", ""), ("a/../../x", ""), ("C:/x.zip", ""),
                               ("/etc/passwd", ""), ("x.zip", "/abs"), ("x.zip", "C:\\abs"), ("x.zip", "\\\\srv\\share"),
                               ("x\x00.zip", "")):
            with self.subTest(out=out, directory=directory), self.assertRaises(RpcError):
                parse_target({"out": out, "dir": directory})

    def test_parse_target_accepts_relative_subfolders(self):
        self.assertEqual(parse_target({"out": "name.zip"}), (None, "name.zip"))
        self.assertEqual(parse_target({"out": "sub/deep/name.zip"}), (["sub", "deep"], "name.zip"))
        self.assertEqual(parse_target({"dir": "sub", "out": "name.zip"}), (["sub"], "name.zip"))
        self.assertEqual(parse_target({"dir": "sub/"}), (["sub"], None))
        self.assertEqual(parse_target({"out": "sub/"}), (["sub"], None))
        self.assertEqual(parse_target({}), (None, None))
        self.assertEqual(parse_target({"out": "./a/./b.zip"}), (["a"], "b.zip"))

    def test_parse_headers_merges_aria2_fields(self):
        headers = parse_headers({"header": ["Cookie: a=b", "Referer: https://r/"], "user-agent": "UA/1",
                                "referer": "https://ignored/", "header-case": "x"})
        self.assertEqual(headers, {"Cookie": "a=b", "Referer": "https://r/", "User-Agent": "UA/1"})
        self.assertEqual(parse_headers({}), {})
        self.assertEqual(parse_headers({"header": "X-A: 1"}), {"X-A": "1"})
        self.assertEqual(parse_headers({"header": ["garbage", 5]}), {})

    def test_add_uri_params(self):
        url, headers, rel, name = add_uri_params([["https://x.test/a.zip"],
                                                  {"dir": "sub", "out": "b.zip", "header": ["Cookie: c=1"]}])
        self.assertEqual((url, rel, name), ("https://x.test/a.zip", ["sub"], "b.zip"))
        self.assertEqual(headers, {"Cookie": "c=1"})
        for bad in ([], [["ftp://x/"]], [["not-a-url"]], ["x"]):
            with self.subTest(bad=bad), self.assertRaises(RpcError):
                add_uri_params(bad)
        # options 不是 dict 时按空处理，不报错
        self.assertEqual(add_uri_params([["https://ok/"], "x"])[0], "https://ok/")


class ServiceTests(unittest.TestCase):
    def setUp(self):
        self.service, self.added, self.actions = make_service()

    def test_auth_is_required_when_secret_is_set(self):
        status, body = rpc(self.service, "aria2.getVersion", token="wrong")
        self.assertEqual(status, 400)
        self.assertEqual(body["error"]["code"], 2)
        self.assertEqual(body["error"]["message"], "Unauthorized")
        status, body = rpc(self.service, "aria2.getVersion", token=SECRET)
        self.assertEqual(body["result"]["version"], self.service.handle(json.dumps({"method": "aria2.getVersion", "id": 1,
            "params": ["token:" + SECRET]}).encode())[1]["result"]["version"])

    def test_no_secret_means_open(self):
        service, _, _ = make_service(secret="")
        status, body = rpc(service, "aria2.getVersion")
        self.assertEqual(status, 200)
        self.assertIn("version", body["result"])

    def test_version_options_and_stat(self):
        version = rpc(self.service, "aria2.getVersion", token=SECRET)[1]["result"]
        self.assertEqual(version, {"version": VERSION, "enabledFeatures": ["HTTPS"]})
        self.assertEqual(rpc(self.service, "aria2.getGlobalOption", token=SECRET)[1]["result"],
                         {"max-connection-per-server": "8", "dir": "D:/dl"})
        stat = rpc(self.service, "aria2.getGlobalStat", token=SECRET)[1]["result"]
        self.assertEqual((stat["numActive"], stat["numWaiting"], stat["numPaused"], stat["numStopped"]),
                         ("1", "1", "1", "2"))
        self.assertEqual(stat["downloadSpeed"], "250")

    def test_tell_filters_by_status_and_shapes_like_aria2(self):
        active = rpc(self.service, "aria2.tellActive", token=SECRET)[1]["result"]
        self.assertEqual([t["gid"] for t in active], ["aaa111"])
        self.assertEqual(active[0]["totalLength"], "1000")
        self.assertEqual(active[0]["completedLength"], "500")
        self.assertEqual(active[0]["files"][0]["path"], "D:/dl/run.bin")
        waiting = rpc(self.service, "aria2.tellWaiting", token=SECRET)[1]["result"]
        self.assertEqual([t["gid"] for t in waiting], ["bbb222", "ccc333"])
        stopped = rpc(self.service, "aria2.tellStopped", token=SECRET)[1]["result"]
        self.assertEqual({t["gid"] for t in stopped}, {"ddd444", "eee555"})
        bad = next(t for t in stopped if t["gid"] == "eee555")
        self.assertEqual((bad["errorCode"], bad["errorMessage"]), ("1", "HTTP 403"))
        done = next(t for t in stopped if t["gid"] == "ddd444")
        self.assertEqual(done["status"], "complete")

    def test_tell_status(self):
        status, body = rpc(self.service, "aria2.tellStatus", ["aaa111"], token=SECRET)
        self.assertEqual(body["result"]["gid"], "aaa111")
        status, body = rpc(self.service, "aria2.tellStatus", ["zzz999"], token=SECRET)
        self.assertEqual(body["error"]["code"], 1)
        status, body = rpc(self.service, "aria2.tellStatus", [], token=SECRET)
        self.assertEqual(status, 400)

    def test_add_uri_returns_gid_and_passes_headers_and_target(self):
        status, body = rpc(self.service, "aria2.addUri",
                           [["https://x.test/a.zip"], {"dir": "models", "out": "a.zip", "header": ["Cookie: s=1"]}],
                           token=SECRET)
        self.assertEqual(status, 200)
        self.assertEqual(body["result"], "gid0001")
        self.assertEqual(self.added, [("https://x.test/a.zip", {"Cookie": "s=1"}, ["models"], "a.zip")])

    def test_pause_unpause_remove_map_to_bridge_actions(self):
        self.assertEqual(rpc(self.service, "aria2.pause", ["ccc333"], token=SECRET)[1]["result"], "ccc333")
        self.assertEqual(rpc(self.service, "aria2.unpause", ["ccc333"], token=SECRET)[1]["result"], "ccc333")
        self.assertEqual(rpc(self.service, "aria2.remove", ["ccc333"], token=SECRET)[1]["result"], "ccc333")
        self.assertEqual(self.actions, [("ccc333", "pause"), ("ccc333", "resume"), ("ccc333", "cancel")])
        status, body = rpc(self.service, "aria2.remove", ["zzz999"], token=SECRET)
        self.assertEqual(body["error"]["message"], "task not found")

    def test_multicall_and_batch(self):
        status, body = rpc(self.service, "system.multicall", [[
            {"methodName": "aria2.getVersion", "params": ["token:" + SECRET]},
            {"methodName": "aria2.tellStatus", "params": ["token:" + SECRET, "nope"]},
            "garbage",
            {"methodName": "aria2.getVersion", "params": []},
            {"methodName": "system.multicall", "params": [[]]}]])
        self.assertEqual(status, 200)
        self.assertIn("version", body["result"][0][0])
        self.assertEqual(body["result"][1]["code"], 1)
        self.assertEqual(body["result"][2]["code"], 1)
        self.assertEqual(body["result"][3]["message"], "Unauthorized")
        self.assertEqual(body["result"][4]["code"], 1)
        # JSON-RPC 批量：整个数组一次提交
        batch = json.dumps([
            {"jsonrpc": "2.0", "id": 1, "method": "aria2.getVersion", "params": ["token:" + SECRET]},
            {"jsonrpc": "2.0", "id": 2, "method": "aria2.tellActive", "params": ["token:" + SECRET]},
            {"jsonrpc": "2.0", "id": 3, "method": "nope", "params": ["token:" + SECRET]}]).encode()
        status, bodies = self.service.handle(batch)
        self.assertEqual(status, 200)
        self.assertEqual([b["id"] for b in bodies], [1, 2, 3])
        self.assertEqual(bodies[2]["error"]["code"], 1)       # 方法不存在走 aria2 错误码

    def test_unknown_method_and_malformed_requests(self):
        status, body = rpc(self.service, "aria2.bogus", token=SECRET)
        self.assertEqual(body["error"]["message"], "No such method: aria2.bogus")
        status, body = self.service.handle(b"not json")
        self.assertEqual(status, 500)
        self.assertEqual(body["error"]["code"], -32700)
        status, body = self.service.handle(json.dumps("string").encode())
        self.assertEqual(body["error"]["code"], -32700)
        status, body = self.service.handle(json.dumps({"method": 5, "id": 1}).encode())
        self.assertEqual(body["error"]["code"], -32600)
        status, body = self.service.handle(json.dumps({"method": "aria2.getVersion", "params": "x", "id": 1}).encode())
        self.assertEqual(body["error"]["code"], -32602)

    def test_change_option_is_accepted_and_ignored(self):
        self.assertEqual(rpc(self.service, "aria2.changeOption", ["aaa111", {"max-connection-per-server": "1"}],
                             token=SECRET)[1]["result"], "OK")

    def test_http_status_mapping(self):
        self.assertEqual(http_status_for({"result": 1}), 200)
        self.assertEqual(http_status_for([{"result": 1}]), 200)
        self.assertEqual(http_status_for({"error": {"code": 1}}), 400)
        self.assertEqual(http_status_for({"error": {"code": 2}}), 400)
        self.assertEqual(http_status_for({"error": {"code": -32601}}), 500)


class BridgeRouteTests(unittest.TestCase):
    def setUp(self):
        self.service, _, _ = make_service()
        self.bridge = BrowserBridge(port=0, on_rpc=self.service.handle, rpc_origin=RPC_ORIGIN).start()
        self.port = self.bridge.port
        self._wait_ready()

    def _wait_ready(self):
        """等到服务真正可连（start() 返回时 serve_forever 线程可能尚未 accept）。"""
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
            self.bridge._thread.join(5)

    def post(self, path, body, content_type="application/json", headers=None):
        req = urllib.request.Request("http://127.0.0.1:%d%s" % (self.port, path), data=body, method="POST",
                                     headers=dict(headers or {}, **{"Content-Type": content_type}))
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))   # 回环请求绕过系统代理
        try:
            with opener.open(req, timeout=5) as resp:
                return resp.status, json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            return exc.code, json.loads(exc.read().decode("utf-8"))

    def test_jsonrpc_is_routed_with_aria2_error_semantics(self):
        status, body = self.post("/jsonrpc", json.dumps({"jsonrpc": "2.0", "id": 1, "method": "aria2.getVersion",
                                                         "params": ["token:" + SECRET]}).encode())
        self.assertEqual(status, 200)
        self.assertIn("version", body["result"])
        # 未鉴权：aria2 的惯例是 HTTP 200 + error 对象，这里沿用宿主的 400 映射
        status, body = self.post("/jsonrpc", json.dumps({"jsonrpc": "2.0", "id": 1, "method": "aria2.getVersion"}).encode())
        self.assertEqual(status, 400)
        self.assertEqual(body["error"]["code"], 2)
        status, body = self.post("/jsonrpc", b"{bad", content_type="text/plain")
        self.assertEqual(status, 500)
        self.assertEqual(body["error"]["code"], -32700)

    def test_jsonrpc_rejects_wrong_content_type_and_host(self):
        status, body = self.post("/jsonrpc", b"{}", content_type="application/x-www-form-urlencoded")
        self.assertEqual(status, 415)
        status, body = self.post("/jsonrpc", b"{}", headers={"Host": "evil.example"})
        self.assertEqual(status, 403)

    def test_web_rpc_is_limited_to_configured_origin_and_requires_token(self):
        url = "http://127.0.0.1:%d/jsonrpc" % self.port
        req = urllib.request.Request(url, method="OPTIONS", headers={"Origin": RPC_ORIGIN})
        with _no_proxy_open(req) as resp:
            self.assertEqual(resp.headers["Access-Control-Allow-Origin"], RPC_ORIGIN)
        payload = {"jsonrpc": "2.0", "id": 1, "method": "aria2.getVersion"}
        status, _ = self.post("/jsonrpc", json.dumps(payload).encode(), headers={"Origin": RPC_ORIGIN})
        self.assertEqual(status, 400)
        payload["params"] = ["token:" + SECRET]
        data = json.dumps(payload).encode()
        req = urllib.request.Request(url, data=data,
                                     headers={"Origin": RPC_ORIGIN, "Content-Type": "application/json"})
        with _no_proxy_open(req) as resp:
            self.assertEqual(resp.status, 200)
            self.assertEqual(resp.headers["Access-Control-Allow-Origin"], RPC_ORIGIN)
        for origin in ("https://other.example.test", "null"):
            with self.subTest(origin=origin):
                status, _ = self.post("/jsonrpc", data, headers={"Origin": origin})
                self.assertEqual(status, 403)
        status, _ = self.post("/action", b"{}", headers={"Origin": RPC_ORIGIN})
        self.assertEqual(status, 403)

    def test_jsonrpc_is_optional(self):
        bridge = BrowserBridge(port=0).start()
        try:
            for _ in range(50):
                try:
                    with _no_proxy_open("http://127.0.0.1:%d/ping" % bridge.port, timeout=1):
                        break
                except Exception:
                    import time
                    time.sleep(0.02)
            req = urllib.request.Request("http://127.0.0.1:%d/jsonrpc" % bridge.port, data=b"{}", method="POST",
                                         headers={"Content-Type": "application/json"})
            with self.assertRaises(urllib.error.HTTPError) as ctx:
                _no_proxy_open(req, timeout=5)
            self.assertEqual(ctx.exception.code, 404)
        finally:
            bridge.stop()


if __name__ == "__main__":
    unittest.main()
