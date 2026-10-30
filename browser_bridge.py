# -*- coding: utf-8 -*-
"""浏览器扩展桥接服务（本地回环 HTTP）
============================================
浏览器扩展（browser_ext/）把「右键下载」的任务通过本服务送进下载器。

接口：
  GET  /ping   健康检查（扩展用它发现下载器与实际端口）
  POST /add    添加下载任务（JSON：{"items": [{url, filename, referer, cookie, headers}],
               "skip_check": bool}）

安全设计（本服务只绑定 127.0.0.1，不对外网开放）：
  1) 校验 Host 头必须是 127.0.0.1 / localhost —— 防 DNS rebinding；
  2) POST 必须为 application/json —— 普通网页无法伪造该请求：
     发送这类请求浏览器会先发 CORS 预检，而本服务只对
     chrome-extension:// 来源放行预检，其他来源一律不放行；
  3) 不读取任何敏感信息，只接收下载任务。

端口：默认 16788，被占用时自动向后顺延（扩展会扫描 16788-16797）。

仅使用标准库。
"""

import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

BRIDGE_VERSION = "1.0"
BRIDGE_DEFAULT_PORT = 16788
BRIDGE_PORT_TRIES = 10


class _Handler(BaseHTTPRequestHandler):
    """单请求处理：只做路由与门禁，业务逻辑交给 BrowserBridge。"""

    server_version = "tdm-bridge/" + BRIDGE_VERSION

    # 静默日志（默认实现会往 stderr 刷访问记录）
    def log_message(self, fmt, *args):
        pass

    # ---- 门禁工具 ----

    def _origin(self):
        return (self.headers.get("Origin") or "").strip()

    def _host_ok(self):
        host = (self.headers.get("Host") or "").strip().lower()
        host = host.split(":")[0].strip()
        return host in ("127.0.0.1", "localhost")

    def _send_json(self, code, obj):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        origin = self._origin()
        if origin.startswith("chrome-extension://"):
            # 仅为浏览器扩展补充 CORS 头；普通网页拿不到（保护本地接口）
            self.send_header("Access-Control-Allow-Origin", origin)
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            pass

    # ---- 路由 ----

    def do_OPTIONS(self):
        # CORS 预检：只对 chrome-extension:// 放行，其余来源不放行
        if not self._host_ok():
            self.send_response(403)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        self.send_response(204)
        self.send_header("Content-Length", "0")
        origin = self._origin()
        if origin.startswith("chrome-extension://"):
            self.send_header("Access-Control-Allow-Origin", origin)
            self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
            self.send_header("Access-Control-Allow-Headers", "Content-Type")
            self.send_header("Access-Control-Max-Age", "600")
        self.end_headers()

    def do_GET(self):
        if not self._host_ok():
            self._send_json(403, {"ok": False, "error": "bad host"})
            return
        path = self.path.split("?", 1)[0]
        if path == "/ping":
            self._send_json(200, self.server.bridge.ping_info())
        else:
            self._send_json(404, {"ok": False, "error": "not found"})

    def do_POST(self):
        if not self._host_ok():
            self._send_json(403, {"ok": False, "error": "bad host"})
            return
        path = self.path.split("?", 1)[0]
        if path != "/add":
            self._send_json(404, {"ok": False, "error": "not found"})
            return
        ctype = (self.headers.get("Content-Type") or "")
        ctype = ctype.split(";", 1)[0].strip().lower()
        if ctype != "application/json":
            self._send_json(415, {
                "ok": False,
                "error": "content-type must be application/json"})
            return
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = 0
        if length <= 0 or length > 8 * 1024 * 1024:
            self._send_json(400, {"ok": False, "error": "bad body size"})
            return
        try:
            payload = json.loads(self.rfile.read(length).decode("utf-8"))
        except Exception:
            self._send_json(400, {"ok": False, "error": "invalid json"})
            return
        if not isinstance(payload, dict):
            self._send_json(400, {"ok": False, "error": "invalid payload"})
            return
        try:
            result = self.server.bridge.handle_add(payload)
        except Exception:                           # 宿主逻辑异常，不回传凭据
            self._send_json(500, {"ok": False, "added": 0, "results": [],
                                  "error": "internal error"})
            return
        self._send_json(200, result)


class BrowserBridge:
    """本地桥接服务。

    :param port:     起始端口（None=默认 16788；0=由系统分配，供测试用）
    :param on_add:   回调 on_add(payload)->dict，由宿主（GUI）实现
    :param on_ping:  可选回调 on_ping()->dict，为 ping 附加状态信息
    """

    def __init__(self, port=None, on_add=None, on_ping=None, host="127.0.0.1"):
        self.host = host
        self.on_add = on_add
        self.on_ping = on_ping
        self.port = None
        self._server = None
        self._thread = None
        self._base_port = int(port) if port is not None else BRIDGE_DEFAULT_PORT

    def start(self):
        """启动服务（端口占用时自动顺延）。返回 self 便于链式调用。"""
        last_err = None
        for i in range(BRIDGE_PORT_TRIES):
            p = self._base_port + i
            try:
                srv = ThreadingHTTPServer((self.host, p), _Handler)
            except OSError as e:
                last_err = e
                continue
            srv.daemon_threads = True
            srv.bridge = self
            self._server = srv
            self.port = srv.server_address[1]     # p=0 时拿到系统分配的真实端口
            self._thread = threading.Thread(
                target=srv.serve_forever, kwargs={"poll_interval": 0.2},
                daemon=True, name="browser-bridge")
            self._thread.start()
            return self
        raise OSError("端口 %d-%d 都被占用：%s" % (
            self._base_port, self._base_port + BRIDGE_PORT_TRIES - 1, last_err))

    def stop(self):
        """停止服务（可重复调用）。"""
        srv, self._server = self._server, None
        if srv is not None:
            try:
                srv.shutdown()
            except Exception:
                pass
            try:
                srv.server_close()
            except Exception:
                pass

    def ping_info(self):
        info = {"ok": True, "app": "tdm", "bridge": BRIDGE_VERSION,
                "port": self.port}
        if self.on_ping is not None:
            try:
                extra = self.on_ping()
                if isinstance(extra, dict):
                    info.update(extra)
            except Exception:
                pass
        return info

    def handle_add(self, payload):
        if self.on_add is None:
            return {"ok": False, "added": 0, "results": [],
                    "error": "bridge not ready"}
        return self.on_add(payload)


if __name__ == "__main__":
    # 独立调试模式：不接入下载器，仅打印收到的请求
    _b = BrowserBridge(on_add=lambda p: {"ok": True, "added": 0, "results": [],
                                         "note": "调试模式，未接入下载器"})
    _b.start()
    print("bridge 调试模式已启动: http://127.0.0.1:%d/ping" % _b.port)
    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        _b.stop()
        print("已停止")
