"""Download and verify FetchDock updates from GitHub Releases."""
import ctypes
from ctypes import wintypes
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import urllib.error
import urllib.parse
import urllib.request

from .app_version import VERSION
from .proxy_detect import DIRECT, parse_proxy_config

REPOSITORY = "shanhaiguanwu/FetchDock"
API = "https://api.github.com/repos/" + REPOSITORY
TOKEN_FILE = Path(os.getenv("LOCALAPPDATA", Path.home())) / "FetchDock" / "github-token.dpapi"


class UpdateError(Exception):
    pass


def version_tuple(value):
    if not isinstance(value, str) or not re.fullmatch(r"\d{1,5}\.\d{1,5}\.\d{1,5}(?:\.\d{1,5})?", value):
        raise ValueError("Invalid update version")
    parts = tuple(map(int, value.split(".")))
    if max(parts) > 65535:
        raise ValueError("Invalid update version")
    return parts + (0,) * (4 - len(parts))


def protect(data, decrypt=False):
    class Blob(ctypes.Structure):
        _fields_ = [("size", wintypes.DWORD), ("data", ctypes.POINTER(ctypes.c_ubyte))]
    buffer = ctypes.create_string_buffer(data)
    source = Blob(len(data), ctypes.cast(buffer, ctypes.POINTER(ctypes.c_ubyte)))
    output = Blob()
    library = ctypes.WinDLL("crypt32", use_last_error=True)
    function = library.CryptUnprotectData if decrypt else library.CryptProtectData
    function.argtypes = [ctypes.POINTER(Blob), ctypes.c_void_p, ctypes.POINTER(Blob),
                         ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(Blob)]
    function.restype = wintypes.BOOL
    if not function(ctypes.byref(source), None, None, None, None, 1, ctypes.byref(output)):
        raise UpdateError("无法读取或保存 Windows 加密凭据，请重新配置更新凭据。")
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.LocalFree.argtypes = [ctypes.c_void_p]
    kernel.LocalFree.restype = ctypes.c_void_p
    try:
        return ctypes.string_at(output.data, output.size)
    finally:
        kernel.LocalFree(output.data)


def save_token(value, path=TOKEN_FILE):
    value = value.strip()
    if not value or any(character.isspace() for character in value):
        raise UpdateError("请输入有效的 GitHub 访问令牌。")
    encrypted = protect(value.encode("utf-8"))
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(dir=path.parent, suffix=".dpapi")
    try:
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(encrypted)
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def get_token(path=TOKEN_FILE):
    path = Path(path)
    if path.exists():
        return protect(path.read_bytes(), decrypt=True).decode("utf-8")
    git = shutil.which("git")
    if git:
        try:
            result = subprocess.run([git, "credential", "fill"],
                input="protocol=https\nhost=github.com\npath=" + REPOSITORY + ".git\n\n",
                capture_output=True, text=True, timeout=15,
                env=dict(os.environ, GIT_TERMINAL_PROMPT="0", GCM_INTERACTIVE="Never"),
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            fields = dict(line.split("=", 1) for line in result.stdout.splitlines() if "=" in line)
            if result.returncode == 0 and fields.get("password"):
                return fields["password"]
        except (OSError, subprocess.TimeoutExpired):
            pass
    raise UpdateError("GitHub 拒绝匿名访问，请在“更新凭据”中配置仅限此仓库的只读令牌。")


class SafeRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, request, fp, code, msg, headers, newurl):
        destination = urllib.parse.urlsplit(newurl)
        if destination.scheme != "https" or destination.netloc not in {
                "api.github.com", "release-assets.githubusercontent.com", "objects.githubusercontent.com"}:
            raise UpdateError("更新下载被重定向到非信任地址，已停止。")
        redirected = super().redirect_request(request, fp, code, msg, headers, newurl)
        if destination.hostname != "api.github.com":
            redirected.remove_header("Authorization")
        return redirected


def _opener(proxy=None):
    """按代理配置创建携带安全重定向的 opener：""=跟随系统，"direct"=直连，URL=显式代理。"""
    proxy = parse_proxy_config(proxy)
    handlers = [SafeRedirect()]
    if proxy == DIRECT:
        handlers.append(urllib.request.ProxyHandler({}))
    elif proxy:
        handlers.append(urllib.request.ProxyHandler({"http": proxy, "https": proxy}))
    return urllib.request.build_opener(*handlers)


def open_github(url, token=None, binary=False, proxy=None):
    parsed = urllib.parse.urlsplit(url)
    base = "/repos/" + REPOSITORY + "/releases"
    if (parsed.scheme != "https" or parsed.netloc != "api.github.com" or parsed.fragment
            or not (parsed.path == base or re.fullmatch(re.escape(base) + r"/assets/\d+", parsed.path))):
        raise UpdateError("更新请求地址无效。")
    headers = {"Accept": "application/octet-stream" if binary else "application/vnd.github+json",
        "User-Agent": "FetchDock/" + VERSION, "Cache-Control": "no-cache"}
    if token:
        headers["Authorization"] = "Bearer " + token
    request = urllib.request.Request(url, headers=headers)
    try:
        return _opener(proxy).open(request, timeout=60)
    except urllib.error.HTTPError as error:
        if error.code in (401, 403, 404):
            if token is None:
                rate_limited = (error.headers or {}).get("X-RateLimit-Remaining") == "0"
                error.close()
                try:
                    saved_token = get_token()
                except UpdateError:
                    if rate_limited:
                        raise UpdateError("GitHub 匿名访问已达限额，请稍后重试或配置更新凭据。") from None
                    raise
                return open_github(url, saved_token, binary, proxy=proxy)
            raise UpdateError("无法访问更新仓库，请检查 GitHub 凭据是否过期或缺少仓库 Contents 读取权限。") from None
        raise UpdateError("更新服务暂时不可用，请稍后重试。") from None
    except (urllib.error.URLError, TimeoutError):
        raise UpdateError("更新检查网络连接失败，请稍后重试。") from None


def select_release(releases, current=VERSION):
    candidates = []
    for release in releases:
        tag = release.get("tag_name", "")
        if release.get("draft") or release.get("prerelease") or not tag.startswith("FetchDock-v"):
            continue
        version = tag[len("FetchDock-v"):]
        try:
            parsed = version_tuple(version)
        except ValueError:
            continue
        if parsed <= version_tuple(current):
            continue
        name = "FetchDock-%s-windows-x64-setup.exe" % version
        assets = [asset for asset in release.get("assets", []) if asset.get("name") == name]
        if len(assets) != 1:
            continue
        asset = assets[0]
        digest = asset.get("digest", "")
        if (asset.get("state") != "uploaded" or not isinstance(digest, str) or not re.fullmatch(r"sha256:[0-9a-f]{64}", digest)
                or type(asset.get("id")) is not int or asset["id"] <= 0
                or type(asset.get("size")) is not int or not 0 < asset["size"] <= 2 * 1024**3):
            raise UpdateError("新版安装包缺少可信的大小或 SHA-256 信息，已停止更新。")
        candidates.append({"version": version, "name": name, "size": asset["size"],
            "sha256": digest[7:], "url": API + "/releases/assets/" + str(asset["id"])})
    return max(candidates, key=lambda item: version_tuple(item["version"]), default=None)


def check_release(current=VERSION, token=None, proxy=None):
    releases = []
    url = API + "/releases?per_page=100"
    while url:
        with open_github(url, token, proxy=proxy) as response:
            raw = response.read(8 * 1024**2 + 1)
            if len(raw) > 8 * 1024**2:
                raise UpdateError("更新元数据过大，已停止。")
            page = json.loads(raw)
            if not isinstance(page, list):
                raise UpdateError("更新服务返回了无效数据。")
            releases.extend(page)
            next_page = re.search(r'<([^>]+)>;\s*rel="next"', response.headers.get("Link", ""))
            url = next_page.group(1) if next_page else None
    return select_release(releases, current)


def verify_installer(path, release):
    path = Path(path)
    if not path.is_file() or path.stat().st_size != release["size"]:
        return False
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest() == release["sha256"]


def download_release(release, install_dir, token=None, proxy=None):
    cache = Path(install_dir) / ".updates"
    cache.mkdir(parents=True, exist_ok=True)
    for previous in cache.glob("download-*.part"):
        try:
            previous.unlink()
        except OSError:
            pass
    if release["name"] != "FetchDock-%s-windows-x64-setup.exe" % release["version"]:
        raise UpdateError("更新文件名无效。")
    version_tuple(release["version"])
    destination = cache / release["name"]
    if verify_installer(destination, release):
        return destination
    descriptor, temporary = tempfile.mkstemp(dir=cache, prefix="download-", suffix=".part")
    try:
        total = 0
        with os.fdopen(descriptor, "wb") as stream, open_github(release["url"], token, binary=True, proxy=proxy) as response:
            while chunk := response.read(1024**2):
                total += len(chunk)
                if total > release["size"]:
                    raise UpdateError("更新包大小与发布记录不一致，已停止。")
                stream.write(chunk)
        if not verify_installer(temporary, release):
            raise UpdateError("更新包完整性校验失败，未安装。")
        os.replace(temporary, destination)
        return destination
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def launch_installer(path, release, install_dir, parent_pid):
    root = Path(install_dir).resolve()
    path = Path(path).resolve()
    if (path.parent != root / ".updates" or path.name != release["name"]
            or not verify_installer(path, release)):
        raise UpdateError("安装前再次校验更新包失败。")
    quote = lambda value: "'" + str(value).replace("'", "''") + "'"
    executable = root / "FetchDock.exe"
    log = root / ".updates" / "install.log"
    failed = root / ".updates" / "failed-version.txt"
    arguments = ["/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART", "/NORESTARTAPPLICATIONS",
                 '/DIR="%s"' % root, '/LOG="%s"' % log]
    script = ("$ErrorActionPreference='Stop'; try { "
        "$parent=Get-Process -Id %d -ErrorAction SilentlyContinue; if($parent){$parent.WaitForExit()}; " % int(parent_pid)
        + "$result=Start-Process -FilePath " + quote(path) + " -WindowStyle Hidden -PassThru -Wait -ArgumentList @(" +
        ",".join(map(quote, arguments)) + "); if($result.ExitCode -ne 0){throw 'Update installer failed'}; "
        + "Remove-Item -LiteralPath " + quote(failed) + " -Force -ErrorAction SilentlyContinue; "
        + "Start-Process -FilePath " + quote(executable) + " -WorkingDirectory " + quote(root)
        + " } catch { $message=$_.Exception.Message; try { Set-Content -LiteralPath " + quote(failed)
        + " -Value " + quote(release["version"]) + " -Encoding ASCII; "
        + "$message | Out-File -LiteralPath " + quote(log) + " -Append } catch {}; "
        + "if(Test-Path -LiteralPath " + quote(executable) + "){Start-Process -FilePath " + quote(executable)
        + " -WorkingDirectory " + quote(root) + "}; exit 1 }")
    powershell = Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
    return subprocess.Popen([str(powershell), "-NoProfile", "-NonInteractive", "-Command", script],
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0), close_fds=True)
