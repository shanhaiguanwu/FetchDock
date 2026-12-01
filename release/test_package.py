"""Verify an installed bundle with isolated settings and real local media downloads."""
import functools
import hashlib
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import struct
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
import winreg
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from fetchdock.app_version import VERSION

app_dir, media_dir = map(lambda value: Path(value).resolve(), sys.argv[1:3])
work = Path(tempfile.mkdtemp(prefix="package-test-", dir=app_dir.parent))
downloads = work / "downloads"
downloads.mkdir()
settings = work / "appdata" / "tdm_downloader"
settings.mkdir(parents=True)
(settings / "settings.json").write_text(json.dumps({"dir": str(downloads), "threads": 2,
    "proxy": "direct", "max_tasks": 4, "browser_bridge": True, "bridge_port": 16795}), encoding="utf-8")
(settings / "preserve-on-uninstall.txt").write_text("user data must survive uninstall", encoding="utf-8")
env = dict(os.environ, APPDATA=str(work / "appdata"), PYTHONIOENCODING="utf-8", FETCHDOCK_TEST_NO_UPDATES="1")
opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

class Handler(SimpleHTTPRequestHandler):
    def log_message(self, *args):
        pass

server = ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(Handler, directory=str(media_dir)))
threading.Thread(target=server.serve_forever, daemon=True).start()
base = "http://127.0.0.1:%d/" % server.server_port

def native(message):
    data = json.dumps(message).encode()
    process = subprocess.run([str(app_dir / "FetchDockNative.exe")], env=env,
        input=struct.pack("=I", len(data)) + data, capture_output=True, timeout=20)
    assert process.returncode == 0, process.stderr.decode(errors="replace")
    size = struct.unpack("=I", process.stdout[:4])[0]
    assert len(process.stdout) == size + 4, "native stdout must contain exactly one binary frame"
    return json.loads(process.stdout[4:])

gui = subprocess.Popen([str(app_dir / "FetchDock.exe")], env=env, cwd=app_dir,
    creationflags=subprocess.CREATE_NO_WINDOW)
try:
    for _ in range(60):
        try:
            with opener.open("http://127.0.0.1:16795/ping", timeout=0.3) as response:
                assert json.load(response)["app"] == "tdm"
            break
        except Exception:
            assert gui.poll() is None, "packaged GUI exited before ready"
            time.sleep(0.2)
    else:
        raise AssertionError("packaged GUI bridge did not become ready")
    assert native({"invalid": True})["ok"] is False
    assert native({"action": "launch"})["ok"] is True

    registrations = {}
    for browser in (r"Google\Chrome", r"Microsoft\Edge"):
        key = r"Software\%s\NativeMessagingHosts\com.tdm.downloader" % browser
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key) as handle:
                registrations[key] = winreg.QueryValueEx(handle, "")[0]
        except FileNotFoundError:
            registrations[key] = None
    try:
        result = subprocess.run([str(app_dir / "FetchDockNative.exe"), "--install", "a" * 32],
            env=env, capture_output=True, timeout=15)
        assert result.returncode == 0, "packaged native registration failed"
        manifest = json.loads((app_dir / ".native-host/com.tdm.downloader.json").read_text(encoding="utf-8"))
        assert manifest["path"] == str(app_dir / "FetchDockNative.exe")
    finally:
        for key, original in registrations.items():
            if original is None:
                winreg.DeleteKey(winreg.HKEY_CURRENT_USER, key)
            else:
                with winreg.CreateKey(winreg.HKEY_CURRENT_USER, key) as handle:
                    winreg.SetValueEx(handle, "", 0, winreg.REG_SZ, original)

    payload = {"skip_check": True, "items": [
        {"url": base + "sample.mp4", "filename": "byte-check.safetensors"},
        {"url": base + "plain.m3u8"}, {"url": base + "encrypted.m3u8"},
        {"url": base + "manifest.mpd"}]}
    expected = ["byte-check.safetensors", "plain.mp4", "encrypted.mp4", "manifest.mp4"]
    # Encrypted fixture key URIs originally point at its generating test server.
    encrypted = media_dir / "encrypted.m3u8"
    original_playlist = encrypted.read_text(encoding="utf-8")
    import re
    encrypted.write_text(re.sub(r'URI="[^"]+"', 'URI="aes.key"', original_playlist), encoding="utf-8")
    try:
        request = urllib.request.Request("http://127.0.0.1:16795/add", data=json.dumps(payload).encode(),
            headers={"Content-Type": "application/json"})
        with opener.open(request, timeout=10) as response:
            assert json.load(response)["added"] == 4
        for _ in range(180):
            if all((downloads / name).exists() for name in expected):
                break
            time.sleep(0.25)
        assert all((downloads / name).exists() for name in expected), "packaged download did not complete"
    finally:
        encrypted.write_text(original_playlist, encoding="utf-8")
    assert hashlib.sha256((downloads / expected[0]).read_bytes()).digest() == hashlib.sha256((media_dir / "sample.mp4").read_bytes()).digest()
    for name in expected[1:]:
        probe = subprocess.run([str(app_dir / "bin/ffprobe.exe"), "-v", "error", "-show_entries",
            "stream=codec_type", "-of", "json", str(downloads / name)], capture_output=True, timeout=10)
        assert probe.returncode == 0
        tracks = {item["codec_type"] for item in json.loads(probe.stdout)["streams"]}
        assert {"video", "audio"}.issubset(tracks)
    for tool in ("ffmpeg", "ffprobe", "yt-dlp"):
        result = subprocess.run([str(app_dir / ("bin/%s.exe" % tool)), "--version" if tool == "yt-dlp" else "-version"], capture_output=True, timeout=10)
        assert result.returncode == 0
    assert json.loads((app_dir / "browser_ext/manifest.json").read_text(encoding="utf-8"))["version"] == VERSION
    print("PASS: installed GUI, binary native protocol, registration, HTTP bytes, HLS, AES-HLS, DASH, bundled tools, extension version")
    print("Isolated user data:", settings)
finally:
    gui.terminate()
    gui.wait(timeout=10)
    server.shutdown()
    server.server_close()
