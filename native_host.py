"""FetchDock native host: fixed GUI launch and bounded cloud API requests."""
import contextlib
import hashlib
import json
import os
from pathlib import Path
import re
import struct
import subprocess
import sys
import time
import urllib.request

HOST_NAME = "com.tdm.downloader"
ROOT = Path(sys.executable if getattr(sys, "frozen", False) else __file__).resolve().parent
WINDOWS_BROWSERS = {"edge": r"Microsoft\Edge", "chrome": r"Google\Chrome"}


@contextlib.contextmanager
def windows_mutex(name, timeout=15000):
    if os.name != "nt":
        yield
        return
    import ctypes
    from ctypes import wintypes
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateMutexW.argtypes = [wintypes.LPVOID, wintypes.BOOL, wintypes.LPCWSTR]
    kernel.CreateMutexW.restype = wintypes.HANDLE
    kernel.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    kernel.ReleaseMutex.argtypes = [wintypes.HANDLE]
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    handle = kernel.CreateMutexW(None, False, name)
    if not handle:
        raise RuntimeError("无法创建启动锁")
    acquired = False
    try:
        acquired = kernel.WaitForSingleObject(handle, timeout) in (0, 0x80)
        if not acquired:
            raise RuntimeError("下载器已运行或正在启动，请检查浏览器增强是否开启")
        yield
    finally:
        if acquired:
            kernel.ReleaseMutex(handle)
        kernel.CloseHandle(handle)


def find_bridge():
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    for port in range(16788, 16798):
        try:
            with opener.open("http://127.0.0.1:%d/ping" % port, timeout=0.15) as response:
                data = json.loads(response.read(4096))
            if data.get("ok") and data.get("app") == "tdm" and data.get("bridge"):
                return port
        except Exception:
            continue
    return 0


def launch_downloader():
    with windows_mutex(r"Local\TdmDownloaderLaunch"):
        port = find_bridge()
        if port:
            return {"ok": True, "port": port}
        if getattr(sys, "frozen", False):
            command = [str(ROOT / "FetchDock.exe")]
        else:
            executable = Path(sys.executable).with_name("pythonw.exe")
            if not executable.exists():
                executable = Path(sys.executable)
            command = [str(executable), str(ROOT / "gui.py")]
        env = dict(os.environ, TDM_BROWSER_START="1")
        process = subprocess.Popen(command,
                                   cwd=str(ROOT), env=env,
                                   stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                   stderr=subprocess.DEVNULL,
                                   creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0)
        deadline = time.monotonic() + 12
        while time.monotonic() < deadline:
            port = find_bridge()
            if port:
                return {"ok": True, "port": port}
            if process.poll() is not None:
                break
            time.sleep(0.2)
        return {"ok": False, "error": "启动未就绪；若下载器已打开，请开启浏览器增强后重试。"}


def read_exact(stream, size):
    chunks = bytearray()
    while len(chunks) < size:
        chunk = stream.read(size - len(chunks))
        if not chunk:
            raise ValueError("incomplete message")
        chunks.extend(chunk)
    return bytes(chunks)


def serve(input_stream, output_stream):
    def emit(result):
        data = json.dumps(result, ensure_ascii=False).encode("utf-8")
        output_stream.write(struct.pack("=I", len(data)) + data)
        output_stream.flush()

    try:
        length = struct.unpack("=I", read_exact(input_stream, 4))[0]
        if not 0 < length <= 2 * 1024 * 1024:
            raise ValueError("invalid size")
        message = json.loads(read_exact(input_stream, length))
        if isinstance(message, dict) and message.get("action") == "cloud_request":
            try:
                from cloud_request import stream_request
                stream_request(message, emit)
            except (BrokenPipeError, ConnectionResetError):
                return
            except Exception:
                emit({"type": "error", "error": "网盘请求失败，请检查登录状态、网络或本机启动器。"})
            return
        if not isinstance(message, dict) or message != {"action": "launch"}:
            raise ValueError("invalid action")
        result = launch_downloader()
    except Exception:
        result = {"ok": False, "error": "本机启动失败，请检查安装或浏览器增强设置。"}
    emit(result)


def unpacked_extension_id(path):
    # Chromium hashes the raw Windows path (UTF-16LE) after uppercasing its drive.
    value = str(path)
    if len(value) >= 2 and value[1] == ":":
        value = value[0].upper() + value[1:]
    digest = hashlib.sha256(value.encode("utf-16-le", errors="surrogatepass")).hexdigest()[:32]
    return digest.translate(str.maketrans("0123456789abcdef", "abcdefghijklmnop"))


def install(extension_ids, browser=None):
    if os.name != "nt":
        raise SystemExit("当前安装器支持 Windows Chrome/Edge。")
    if not extension_ids and (ROOT / "browser_ext" / "manifest.json").is_file():
        extension_ids = [unpacked_extension_id(ROOT / "browser_ext")]
    if not extension_ids or any(not re.fullmatch("[a-p]{32}", value) for value in extension_ids):
        raise SystemExit("请提供扩展设置页显示的 32 位扩展 ID。")
    import winreg
    import tkinter  # Fail before registering an interpreter unable to run the GUI.
    directory = ROOT / ".native-host"
    directory.mkdir(exist_ok=True)
    if getattr(sys, "frozen", False):
        launcher = Path(sys.executable).resolve()
    else:
        launcher = directory / "launch.cmd"
        # cmd expands percent signs even inside quotes.
        python = sys.executable.replace("%", "%%")
        script = str(Path(__file__).resolve()).replace("%", "%%")
        launcher.write_text('@echo off\nchcp 65001 >nul\n"%s" -u "%s" %%*\n' % (python, script),
                            encoding="utf-8")
    manifest_path = directory / (HOST_NAME + ".json")
    origins = {"chrome-extension://%s/" % value for value in extension_ids}
    if manifest_path.exists():
        origins.update(json.loads(manifest_path.read_text(encoding="utf-8")).get("allowed_origins", []))
    manifest = {"name": HOST_NAME, "description": "Start the local multi-thread downloader",
                "path": str(launcher), "type": "stdio", "allowed_origins": sorted(origins)}
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    browser_keys = (WINDOWS_BROWSERS[browser],) if browser else WINDOWS_BROWSERS.values()
    for browser_key in browser_keys:
        with winreg.CreateKey(winreg.HKEY_CURRENT_USER,
                              r"Software\%s\NativeMessagingHosts\%s" % (browser_key, HOST_NAME)) as key:
            winreg.SetValueEx(key, "", 0, winreg.REG_SZ, str(manifest_path))
    print("已为当前用户注册浏览器启动器，无需管理员权限。")


if __name__ == "__main__":
    if "--install" in sys.argv:
        import argparse
        parser = argparse.ArgumentParser()
        parser.add_argument("--install", nargs="*", metavar="EXTENSION_ID")
        parser.add_argument("--browser", choices=WINDOWS_BROWSERS)
        args = parser.parse_args()
        install(args.install, browser=args.browser)
    else:
        if os.name == "nt":
            import msvcrt
            msvcrt.setmode(sys.stdin.fileno(), os.O_BINARY)
            msvcrt.setmode(sys.stdout.fileno(), os.O_BINARY)
        serve(sys.stdin.buffer, sys.stdout.buffer)
