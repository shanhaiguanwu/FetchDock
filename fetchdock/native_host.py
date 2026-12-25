"""FetchDock native host: fixed GUI launch and bounded cloud API requests."""
import base64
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

from .paths import APP_ROOT as ROOT

HOST_NAME = "com.tdm.downloader"
WINDOWS_BROWSERS = {"edge": r"Microsoft\Edge", "chrome": r"Google\Chrome"}
BROWSER_LABELS = {"chrome": "Google Chrome", "edge": "Microsoft Edge"}
_HEX_TO_EXT_ID = str.maketrans("0123456789abcdef", "abcdefghijklmnop")
_EXT_ID_RE = re.compile(r"[a-p]{32}")
_ORIGIN_RE = re.compile(r"chrome-extension://[a-p]{32}/")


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
                from .cloud_request import stream_request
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


def extension_id_from_key(key):
    """Derive Chrome/Edge extension ID from a manifest Base64 DER public key."""
    if not isinstance(key, str):
        raise ValueError("manifest key must be a base64 string")
    cleaned = "".join(key.split())
    if not cleaned:
        raise ValueError("manifest key is empty")
    try:
        der = base64.b64decode(cleaned, validate=True)
    except Exception as exc:
        raise ValueError("invalid base64 manifest key") from exc
    if not der:
        raise ValueError("manifest key decoded to empty bytes")
    digest = hashlib.sha256(der).hexdigest()[:32]
    return digest.translate(_HEX_TO_EXT_ID)


def manifest_extension_id(manifest_path=None):
    """Read manifest.json and return the fixed key-derived extension ID, or None."""
    path = Path(manifest_path) if manifest_path is not None else (ROOT / "browser_ext" / "manifest.json")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    key = data.get("key")
    if not isinstance(key, str) or not key.strip():
        return None
    try:
        return extension_id_from_key(key)
    except ValueError:
        return None


def unpacked_extension_id(path):
    # Chromium hashes the raw Windows path (UTF-16LE) after uppercasing its drive.
    value = str(path)
    if len(value) >= 2 and value[1] == ":":
        value = value[0].upper() + value[1:]
    digest = hashlib.sha256(value.encode("utf-16-le", errors="surrogatepass")).hexdigest()[:32]
    return digest.translate(_HEX_TO_EXT_ID)


def extension_dir(root=None):
    return (Path(root) if root is not None else ROOT) / "browser_ext"


def native_host_path(root=None):
    base = Path(root) if root is not None else ROOT
    if getattr(sys, "frozen", False):
        return base / "FetchDockNative.exe"
    return base / "native_host.py"


def expected_launcher_path(root=None):
    base = Path(root) if root is not None else ROOT
    if getattr(sys, "frozen", False):
        return (base / "FetchDockNative.exe").resolve()
    return (base / ".native-host" / "launch.cmd").resolve()


def bridge_paths(root=None):
    return {
        "native_host_path": str(native_host_path(root)),
        "extension_dir": str(extension_dir(root)),
    }


def primary_extension_id(root=None):
    ext_dir = extension_dir(root)
    return manifest_extension_id(ext_dir / "manifest.json") or unpacked_extension_id(ext_dir)


def default_extension_ids(root=None):
    ext_dir = extension_dir(root)
    manifest = ext_dir / "manifest.json"
    if not manifest.is_file():
        return []
    ids = []
    fixed = manifest_extension_id(manifest)
    if fixed:
        ids.append(fixed)
    legacy = unpacked_extension_id(ext_dir)
    if legacy not in ids:
        ids.append(legacy)
    return ids


def _read_existing_origins(manifest_path):
    try:
        data = json.loads(Path(manifest_path).read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, ValueError):
        return []
    if not isinstance(data, dict):
        return []
    raw = data.get("allowed_origins")
    if not isinstance(raw, list):
        return []
    return [item for item in raw if isinstance(item, str) and _ORIGIN_RE.fullmatch(item)]


def _same_path(left, right):
    if not left or not right:
        return False
    try:
        a = os.path.normcase(os.path.normpath(str(Path(left).resolve())))
        b = os.path.normcase(os.path.normpath(str(Path(right).resolve())))
        return a == b
    except OSError:
        return (os.path.normcase(os.path.normpath(str(left)))
                == os.path.normcase(os.path.normpath(str(right))))


def inspect_registration(browser=None, root=None):
    """Inspect HKCU Native Messaging Host registration for Chrome and Edge."""
    base = Path(root) if root is not None else ROOT
    ext_dir = extension_dir(base)
    fixed_id = manifest_extension_id(ext_dir / "manifest.json")
    primary_id = fixed_id or unpacked_extension_id(ext_dir)
    expected_manifest = (base / ".native-host" / (HOST_NAME + ".json")).resolve()
    expected_launcher = expected_launcher_path(base)
    expected_origin = "chrome-extension://%s/" % primary_id
    targets = (browser,) if browser else ("chrome", "edge")
    browsers = {}
    if os.name != "nt":
        for name in targets:
            browsers[name] = {
                "label": BROWSER_LABELS.get(name, name),
                "status": "unsupported",
                "status_text": "仅支持 Windows",
                "registered_path": "",
                "detail": "当前系统不支持 Windows 注册表自检。",
            }
    else:
        import winreg
        manifest_data = None
        manifest_error = ""
        if expected_manifest.is_file():
            try:
                parsed = json.loads(expected_manifest.read_text(encoding="utf-8"))
                if isinstance(parsed, dict):
                    manifest_data = parsed
                else:
                    manifest_error = "本地启动器清单格式无效"
            except (OSError, UnicodeDecodeError, ValueError):
                manifest_error = "本地启动器清单无法读取或已损坏"
        else:
            manifest_error = "缺少本地启动器清单文件"
        for name in targets:
            browser_key = WINDOWS_BROWSERS[name]
            reg_path = r"Software\%s\NativeMessagingHosts\%s" % (browser_key, HOST_NAME)
            registered = ""
            try:
                with winreg.OpenKey(winreg.HKEY_CURRENT_USER, reg_path) as key:
                    value, _ = winreg.QueryValueEx(key, "")
                    registered = value.strip() if isinstance(value, str) else ""
            except OSError:
                registered = ""
            if not registered:
                info = {
                    "status": "unregistered",
                    "status_text": "未注册",
                    "registered_path": "",
                    "detail": "尚未注册本机启动器，点击「一键注册 / 修复」即可完成。",
                }
            elif not _same_path(registered, expected_manifest):
                info = {
                    "status": "stale",
                    "status_text": "指向旧路径",
                    "registered_path": registered,
                    "detail": "当前注册指向其他目录：%s" % registered,
                }
            elif manifest_data is None:
                info = {
                    "status": "stale",
                    "status_text": "配置需修复",
                    "registered_path": registered,
                    "detail": manifest_error,
                }
            elif not _same_path(manifest_data.get("path"), expected_launcher):
                info = {
                    "status": "stale",
                    "status_text": "指向旧路径",
                    "registered_path": registered,
                    "detail": "启动器目标不匹配当前程序：%s" % (manifest_data.get("path") or "空"),
                }
            elif expected_origin not in _read_existing_origins(expected_manifest):
                info = {
                    "status": "stale",
                    "status_text": "指向旧路径",
                    "registered_path": registered,
                    "detail": "启动器清单缺少当前扩展 ID，点击「一键注册 / 修复」更新。",
                }
            else:
                info = {
                    "status": "ok",
                    "status_text": "已注册且匹配当前路径",
                    "registered_path": registered,
                    "detail": str(expected_launcher),
                }
            info["label"] = BROWSER_LABELS.get(name, name)
            browsers[name] = info
    return {
        "extension_dir": str(ext_dir),
        "extension_id": primary_id,
        "extension_id_fixed": fixed_id is not None,
        "manifest_path": str(expected_manifest),
        "launcher_path": str(expected_launcher),
        "browsers": browsers,
    }


def install(extension_ids=None, browser=None):
    if os.name != "nt":
        raise SystemExit("当前安装器支持 Windows Chrome/Edge。")
    ids = list(extension_ids or [])
    if not ids:
        ids = default_extension_ids(ROOT)
    else:
        fixed = manifest_extension_id(ROOT / "browser_ext" / "manifest.json")
        if fixed and fixed not in ids:
            ids.append(fixed)
    if not ids or any(not _EXT_ID_RE.fullmatch(value) for value in ids):
        raise SystemExit("请提供扩展设置页显示的 32 位扩展 ID。")
    import winreg
    import tkinter  # Fail before registering an interpreter unable to run the GUI.
    directory = ROOT / ".native-host"
    directory.mkdir(exist_ok=True)
    if getattr(sys, "frozen", False):
        launcher = expected_launcher_path(ROOT)
    else:
        launcher = directory / "launch.cmd"
        # cmd expands percent signs even inside quotes.
        python = sys.executable.replace("%", "%%")
        script = str(ROOT / "native_host.py").replace("%", "%%")
        launcher.write_text('@echo off\nchcp 65001 >nul\n"%s" -u "%s" %%*\n' % (python, script),
                            encoding="utf-8")
    manifest_path = directory / (HOST_NAME + ".json")
    origins = {"chrome-extension://%s/" % value for value in ids}
    if manifest_path.exists():
        origins.update(_read_existing_origins(manifest_path))
    manifest = {"name": HOST_NAME, "description": "Start the local multi-thread downloader",
                "path": str(launcher), "type": "stdio", "allowed_origins": sorted(origins)}
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    browser_keys = (WINDOWS_BROWSERS[browser],) if browser else WINDOWS_BROWSERS.values()
    for browser_key in browser_keys:
        with winreg.CreateKey(winreg.HKEY_CURRENT_USER,
                              r"Software\%s\NativeMessagingHosts\%s" % (browser_key, HOST_NAME)) as key:
            winreg.SetValueEx(key, "", 0, winreg.REG_SZ, str(manifest_path))
    print("已为当前用户注册浏览器启动器，无需管理员权限。")
    return manifest_path


def main():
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
