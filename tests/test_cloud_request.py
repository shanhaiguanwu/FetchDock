import base64
import io
import json
import struct
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import patch

from fetchdock import cloud_request
from fetchdock import native_host


class CloudRequestTests(unittest.TestCase):
    def test_policy_scopes_network_access_to_the_callers_cloud(self):
        page = "https://pan.baidu.com/disk/main"
        self.assertTrue(cloud_request.allowed_url(page, "https://openapi.baidu.com/oauth/2.0/authorize"))
        for url in ["file:///secret", "https://example.com/a", "http://127.0.0.1/a",
                    "https://baidu.com.evil.example/a", "https://user:pass@pan.baidu.com/",
                    "https://pan.baidu.com:9999/a", "https://pan.baidu.com:bad/a",
                    "https://api.aliyundrive.com/a"]:
            self.assertFalse(cloud_request.allowed_url(page, url), url)
        self.assertFalse(cloud_request.allowed_url("https://evil.example/", "https://pan.baidu.com/"))

    def test_headers_cookies_body_status_and_streamed_binary_are_preserved(self):
        payload = bytes(range(256)) * 5000  # Larger than a single native message.
        captured = []

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                captured.append((dict(self.headers), self.rfile.read(int(self.headers["Content-Length"]))))
                self.send_response(403)
                self.send_header("Set-Cookie", "new=fake; Path=/; httponly; samesite=Strict")
                self.send_header("Set-Cookie", "gone=; Path=/; Max-Age=0")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        frames = []
        try:
            with patch.object(cloud_request, "allowed_url", return_value=True):
                cloud_request.stream_request({"page": "https://pan.baidu.com/",
                    "url": "http://127.0.0.1:%d/api" % server.server_port, "method": "POST",
                    "headers": {"User-Agent": "PanUA", "Referer": "https://pan.baidu.com/", "Origin": ""},
                    "data": "文件=fake", "cookies": [{"name": "session", "value": "fake",
                        "domain": "127.0.0.1", "path": "/", "hostOnly": True, "sameSite": "strict"},
                        {"name": "gone", "value": "old", "domain": "127.0.0.1", "path": "/", "hostOnly": True}]}, frames.append)
            self.assertEqual(frames[0]["status"], 403)
            self.assertNotIn("Set-Cookie", frames[0]["responseHeaders"])
            self.assertEqual(b"".join(base64.b64decode(x["data"]) for x in frames if x["type"] == "data"), payload)
            self.assertEqual(captured[0][0]["User-Agent"], "PanUA")
            self.assertIn("session=fake", captured[0][0]["Cookie"])
            self.assertEqual(captured[0][0]["Referer"], "https://pan.baidu.com/")
            self.assertEqual(captured[0][0]["Accept-Encoding"], "identity")
            self.assertEqual(captured[0][1], "文件=fake".encode())
            self.assertTrue(any(c["name"] == "new" and c["httpOnly"] for c in frames[-1]["cookies"]))
            changes = {c["name"]: c for c in frames[-1]["cookies"]}
            self.assertNotIn("session", changes)  # Do not rewrite unchanged browser cookies.
            self.assertTrue(changes["new"]["hostOnly"])
            self.assertEqual(changes["new"]["sameSite"], "strict")
            self.assertTrue(changes["gone"]["remove"])
            for frame in frames:
                self.assertLess(len(json.dumps(frame).encode()), 1024 * 1024)
        finally:
            server.shutdown(); server.server_close()

    def test_invalid_headers_and_methods_fail_before_network(self):
        base = {"page": "https://pan.baidu.com/", "url": "https://pan.baidu.com/api"}
        for bad in [{"method": "DELETE"}, {"headers": {"Cookie": "a\r\nHost: evil"}},
                    {"headers": {"bad:name": "x"}}, {"data": {"bad": "body"}}]:
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                cloud_request.stream_request({**base, **bad}, lambda _: None)

    def test_explicit_share_cookie_keeps_browser_login_cookies(self):
        captured = []

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                cookie = self.headers.get("Cookie", "")
                captured.append(cookie)
                if self.path == "/redirect":
                    self.send_response(302)
                    self.send_header("Location", "http://localhost:%d/api" % self.server.server_port)
                    self.end_headers()
                    return
                code = 0 if "__puus=browser-login" in cookie.split("; ") else 23018
                body = json.dumps({"code": code}).encode()
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        cookies = [{"name": name, "value": value, "domain": "127.0.0.1", "path": path,
                    "hostOnly": True, "httpOnly": True, "secure": secure}
                   for name, value, path, secure in [
                       ("__puus", "browser-login", "/", False),
                       ("__pugs", "old-share", "/", False),
                       ("other_path", "private", "/elsewhere", False),
                       ("secure_only", "private", "/", True)]]
        try:
            for headers, browser_cookies, expected_code in [
                ({"Cookie": "__pugs=share-token"}, cookies, 0),
                ({"cookie": "__pugs=share-token"}, cookies, 0),
                ({"Cookie": ""}, cookies, 0),
                ({}, cookies, 0),
                ({"Cookie": "__pugs=share-token"}, [], 23018),
            ]:
                with self.subTest(headers=headers, authenticated=bool(browser_cookies)):
                    frames = []
                    with patch.object(cloud_request, "allowed_url", return_value=True):
                        cloud_request.stream_request({"page": "https://pan.quark.cn/s/fixture",
                            "url": "http://127.0.0.1:%d/api" % server.server_port,
                            "headers": headers, "cookies": browser_cookies}, frames.append)
                    body = b"".join(base64.b64decode(f["data"]) for f in frames if f["type"] == "data")
                    self.assertEqual(json.loads(body)["code"], expected_code)
                    self.assertNotIn("other_path=", captured[-1])
                    self.assertNotIn("secure_only=", captured[-1])
                    if headers.get("Cookie") or headers.get("cookie"):
                        self.assertIn("__pugs=share-token", captured[-1])
                        self.assertNotIn("__pugs=old-share", captured[-1])
                    self.assertNotIn("browser-login", json.dumps(frames))
            frames = []
            with patch.object(cloud_request, "allowed_url", return_value=True):
                cloud_request.stream_request({"page": "https://pan.quark.cn/s/fixture",
                    "url": "http://127.0.0.1:%d/redirect" % server.server_port,
                    "headers": {"Cookie": "__pugs=share-token"}, "cookies": cookies}, frames.append)
            self.assertIn("__puus=browser-login", captured[-2])
            self.assertEqual(captured[-1], "")  # Do not forward merged credentials to another host.
        finally:
            server.shutdown(); server.server_close()

    def test_native_protocol_streams_cloud_messages_and_sanitizes_failures(self):
        def call(message):
            raw = json.dumps(message).encode()
            output = io.BytesIO()
            native_host.serve(io.BytesIO(struct.pack("=I", len(raw)) + raw), output)
            stream = io.BytesIO(output.getvalue())
            frames = []
            while (header := stream.read(4)):
                frames.append(json.loads(stream.read(struct.unpack("=I", header)[0])))
            return frames

        with patch.object(cloud_request, "stream_request", side_effect=lambda msg, emit:
                          [emit({"type": "headers", "status": 200}), emit({"type": "end", "cookies": []})]):
            self.assertEqual([x["type"] for x in call({"action": "cloud_request"})], ["headers", "end"])
        frames = call({"action": "cloud_request", "page": "https://pan.baidu.com/", "url": "file:///secret"})
        self.assertEqual(frames[0]["type"], "error")
        self.assertNotIn("file:///secret", json.dumps(frames))


if __name__ == "__main__":
    unittest.main()
