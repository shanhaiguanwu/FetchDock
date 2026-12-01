"""aria2 兼容 JSON-RPC 入口（最小子集），让 AriaNg 等前端把 FetchDock 当作 aria2 使用。

只实现投递、查询与控制所需的子集：
  aria2.getVersion / getGlobalOption / addUri / tellActive / tellWaiting / tellStopped /
  pause / unpause / remove / changeOption(仅接受 dir/out 以外字段并忽略) / system.multicall

设计边界（与 browser_bridge 的门禁一致）：
  - 仅由 BrowserBridge 路由，受同一套 Host/CORS 校验保护；本模块不监听端口。
  - addUri 的 dir/out 经过路径安全处理：拒绝 ..、绝对路径与盘符，只能落在默认下载目录内。
  - 解析与下载在宿主异步进行，addUri 立即返回一个 GID（与 aria2 一致）。
  - token: 前缀鉴权仅在宿主配置了 rpc_secret 时生效；为空则不鉴权（同 aria2 默认）。

仅使用标准库。
"""

import json
import re
import time
from secrets import token_hex

from .app_version import VERSION

JSONRPC_PARSE_ERROR = -32700
JSONRPC_INVALID_REQUEST = -32600
JSONRPC_INVALID_PARAMS = -32602
JSONRPC_METHOD_NOT_FOUND = -32601
ARIA2_ERROR = 1
UNAUTHORIZED = 2

MAX_REQUEST_BYTES = 2 * 1024 * 1024
UNAUTHORIZED_DELAY = 0.3         # 与 Ghost-Downloader-3 一致：鉴权失败时稍作延迟

ARIA2_STATUS = {                # 内部状态 -> aria2 status
    "probing": "active", "running": "active", "merging": "active",
    "queued": "waiting", "idle": "waiting", "paused": "paused",
    "error": "error", "expired": "error", "done": "complete", "cancelled": "removed",
}


class RpcError(Exception):
    """转为 aria2 风格错误响应的异常；message 会原样返回给前端。"""


# ---------------------------------------------------------------------------
# 请求解析
# ---------------------------------------------------------------------------

def error_response(rpc_id, code, message):
    return {"jsonrpc": "2.0", "id": rpc_id, "error": {"code": code, "message": message}}


def result_response(rpc_id, result):
    return {"jsonrpc": "2.0", "id": rpc_id, "result": result}


def parse_body(raw):
    """解析 JSON-RPC 请求体；支持批量（数组）。非法时返回错误响应或抛 RpcError。"""
    try:
        data = json.loads(raw.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        raise RpcError("Parse error.")
    if isinstance(data, list):
        if not data:
            raise RpcError("Invalid Request.")
        return data
    if not isinstance(data, dict):
        raise RpcError("Invalid Request.")
    return data


def http_status_for(response):
    """JSON-RPC 错误映射为 HTTP 状态：aria2 用 200/400/500。"""
    if isinstance(response, list) or "error" not in response:
        return 200
    code = response["error"]["code"]
    if code in (ARIA2_ERROR, UNAUTHORIZED, JSONRPC_INVALID_REQUEST, JSONRPC_INVALID_PARAMS):
        return 400
    return 500


# ---------------------------------------------------------------------------
# 参数处理
# ---------------------------------------------------------------------------

def split_token(params):
    """取出可选的 token:xxx 首参，返回 (token, 剩余参数)。"""
    if params and isinstance(params[0], str) and params[0].startswith("token:"):
        return params[0][len("token:"):], params[1:]
    return "", params


def check_auth(token, secret):
    if secret and token != secret:
        raise RpcError("Unauthorized")


def to_text(options, key):
    value = options.get(key) if isinstance(options, dict) else None
    return value if isinstance(value, str) else ""


def parse_headers(options):
    """aria2 的 header 字段是 "Name: value" 行列表；user-agent/referer 单独字段补齐。"""
    raw = options.get("header") if isinstance(options, dict) else None
    lines = [raw] if isinstance(raw, str) else [h for h in (raw or []) if isinstance(h, str)]
    headers = {}
    for line in lines:
        name, sep, value = line.partition(":")
        if sep and name.strip():
            headers[name.strip()] = value.strip()
    names = {name.lower() for name in headers}
    for aria_key, header in (("user-agent", "User-Agent"), ("referer", "Referer")):
        if (value := to_text(options, aria_key)) and header.lower() not in names:
            headers[header] = value
    return headers


def parse_target(options):
    """把 aria2 的 dir/out 翻译为 (子目录列表或 None, 文件名或 None)，拒绝越界路径。

    返回 (relative_dir, name)。relative_dir 为 None 表示默认目录。
    """
    out = to_text(options, "out")
    directory = to_text(options, "dir")
    if not directory and not out:
        return None, None
    # 任何形式的绝对路径（POSIX 根、UNC、盘符）都拒绝，即使后面被切分后看起来无害
    for raw_value in (out, directory):
        normalized = raw_value.replace("\\", "/")
        if normalized.startswith("/") or re.match(r"^[A-Za-z]:", normalized):
            raise RpcError("Invalid path.")
    # out 可能包含相对目录：aria2 允许 "sub/name.zip"
    combined = out.replace("\\", "/")
    parts_out = [p for p in combined.split("/") if p not in ("", ".")]
    parts_dir = [p for p in directory.replace("\\", "/").split("/") if p not in ("", ".")] if directory else []
    for part in parts_out + parts_dir:
        if part == ".." or re.match(r"^[A-Za-z]:$", part) or part.startswith("/") or "\x00" in part:
            raise RpcError("Invalid path.")
    if directory:
        # dir 必须是相对子目录；绝对路径一律拒绝
        if re.match(r"^[A-Za-z]:[\\/]", directory) or directory.startswith(("/", "\\")) or directory.startswith("//"):
            raise RpcError("Invalid dir.")
    if not parts_out:
        return (parts_dir or None), None
    is_dir_only = out.endswith(("/", "\\")) or out.endswith("/.")
    if is_dir_only:
        return (parts_dir + parts_out) or None, None
    return (parts_dir + parts_out[:-1]) or None, parts_out[-1]


def add_uri_params(params):
    """校验 addUri 参数，返回 (url, headers, relative_dir, name)。"""
    if not params or not isinstance(params[0], list):
        raise RpcError("The parameter at 0 has wrong type.")
    uris = [u for u in params[0] if isinstance(u, str) and re.match(r"^https?://", u)]
    if not uris:
        raise RpcError("URI is not provided.")
    options = params[1] if len(params) > 1 and isinstance(params[1], dict) else {}
    relative_dir, name = parse_target(options)
    return uris[0], parse_headers(options), relative_dir, name


# ---------------------------------------------------------------------------
# 响应构造
# ---------------------------------------------------------------------------

def task_to_status(row, default_dir):
    """把桥接任务快照行转为 aria2.tellStatus 结构（字段与 aria2 1.37 一致，长度均为字符串）。"""
    internal = row.get("state") or "idle"
    status = ARIA2_STATUS.get(internal, "waiting")
    total = int(row.get("total") or 0)
    downloaded = int(row.get("downloaded") or 0)
    # dir 是任务的绝对输出目录；没有时退回默认目录。只用于展示，不参与任何路径计算。
    shown_dir = row.get("dir") or default_dir
    path = "/".join(p for p in [shown_dir, row.get("name") or ""] if p)
    file_entry = {"index": "1", "path": path, "length": str(total),
                  "completedLength": str(downloaded), "selected": "true"}
    return {
        "gid": row.get("id"),
        "status": status,
        "totalLength": str(total),
        "completedLength": str(downloaded),
        "uploadLength": "0",
        "downloadSpeed": str(int(row.get("speed") or 0)),
        "uploadSpeed": "0",
        "connections": "0",
        "errorCode": "1" if status == "error" else "0",
        "errorMessage": row.get("error") or "",
        "dir": shown_dir,
        "files": [file_entry],
    }


TELL_FILTER = {
    "aria2.tellActive": ("active",),
    "aria2.tellWaiting": ("waiting", "paused"),
    "aria2.tellStopped": ("complete", "error", "removed"),
}


ACTION_FOR = {"pause": "pause", "unpause": "resume", "remove": "cancel"}


# ---------------------------------------------------------------------------
# 分发
# ---------------------------------------------------------------------------

class Aria2Service:
    """宿主注入四个回调：add_task(url, headers, relative_dir, name) -> gid；
    tasks() -> [row]；action(gid, action) -> dict；options() -> dict。"""

    def __init__(self, add_task, tasks, action, options, default_dir, secret=""):
        self.add_task = add_task
        self.tasks = tasks
        self.action = action
        self.options = options
        self.default_dir = default_dir
        self.secret = secret or ""

    def handle(self, raw):
        """处理请求体字节；返回 (http_status, response)。"""
        try:
            data = parse_body(raw)
            response = [self._dispatch(item) for item in data] if isinstance(data, list) else self._dispatch(data)
        except RpcError as exc:
            response = error_response(None, JSONRPC_PARSE_ERROR, str(exc))
        return http_status_for(response), response

    def _dispatch(self, request):
        if not isinstance(request, dict):
            return error_response(None, JSONRPC_INVALID_REQUEST, "Invalid Request.")
        rpc_id = request.get("id")
        method = request.get("method")
        params = request.get("params", [])
        if not isinstance(method, str):
            return error_response(rpc_id, JSONRPC_INVALID_REQUEST, "Invalid Request.")
        if not isinstance(params, list):
            return error_response(rpc_id, JSONRPC_INVALID_PARAMS, "Invalid params.")
        try:
            return result_response(rpc_id, self._call(method, params))
        except RpcError as exc:
            return error_response(rpc_id, ARIA2_ERROR if str(exc) != "Unauthorized" else UNAUTHORIZED,
                                  str(exc))

    def _call(self, method, params):
        token, params = split_token(params)
        if method == "system.multicall":
            return self._multicall(params)
        if method not in ("system.listMethods", "system.listNotifications"):
            check_auth(token, self.secret)
        if method == "aria2.getVersion":
            return {"version": VERSION, "enabledFeatures": ["HTTPS"]}
        if method == "aria2.getGlobalOption":
            return dict(self.options(), **{"dir": self.default_dir})
        if method == "aria2.getGlobalStat":
            rows = self.tasks() or []
            active = sum(1 for r in rows if ARIA2_STATUS.get(r.get("state")) == "active")
            waiting = sum(1 for r in rows if ARIA2_STATUS.get(r.get("state")) == "waiting")
            paused = sum(1 for r in rows if ARIA2_STATUS.get(r.get("state")) == "paused")
            stopped = len(rows) - active - waiting - paused
            return {"downloadSpeed": str(sum(int(r.get("speed") or 0) for r in rows)),
                    "uploadSpeed": "0", "numActive": str(active), "numWaiting": str(waiting),
                    "numStopped": str(stopped), "numPaused": str(paused)}
        if method == "aria2.addUri":
            return self._add_uri(params)
        if method in TELL_FILTER:
            wanted = TELL_FILTER[method]
            return [task_to_status(r, self.default_dir) for r in (self.tasks() or [])
                    if ARIA2_STATUS.get(r.get("state")) in wanted]
        if method == "aria2.tellStatus":
            if not params or not isinstance(params[0], str):
                raise RpcError("The parameter at 0 is required but missing.")
            row = next((r for r in (self.tasks() or []) if r.get("id") == params[0]), None)
            if row is None:
                raise RpcError("GID cannot be used for calling this method.")
            return task_to_status(row, self.default_dir)
        if method in ("aria2.pause", "aria2.unpause", "aria2.remove"):
            if not params or not isinstance(params[0], str):
                raise RpcError("The parameter at 0 is required but missing.")
            result = self.action(params[0], ACTION_FOR[method.split(".")[1]])
            if not result or not result.get("ok"):
                raise RpcError((result or {}).get("error") or "GID cannot be used for calling this method.")
            return params[0]
        if method == "aria2.changeOption":
            return "OK"        # 接受但忽略：FetchDock 的任务选项在桌面端管理
        if method == "aria2.changeGlobalOption":
            return "OK"
        if method == "aria2.purgeDownloadResult":
            return "OK"
        if method == "system.listMethods":
            return ["aria2.addUri", "aria2.tellActive", "aria2.tellWaiting", "aria2.tellStopped", "aria2.tellStatus",
                    "aria2.pause", "aria2.unpause", "aria2.remove", "aria2.getVersion", "aria2.getGlobalOption",
                    "aria2.getGlobalStat", "system.multicall", "system.listMethods", "system.listNotifications"]
        if method == "system.listNotifications":
            return []
        raise RpcError("No such method: %s" % method)

    def _multicall(self, params):
        if not params or not isinstance(params[0], list):
            raise RpcError("The parameter at 0 has wrong type.")
        results = []
        for call in params[0]:
            if not isinstance(call, dict) or call.get("methodName") == "system.multicall":
                results.append({"code": ARIA2_ERROR, "message": "Invalid call."})
                continue
            inner = call.get("params")
            try:
                results.append([self._call(call.get("methodName"), inner if isinstance(inner, list) else [])])
            except RpcError as exc:
                results.append({"code": ARIA2_ERROR, "message": str(exc)})
        return results

    def _add_uri(self, params):
        url, headers, relative_dir, name = add_uri_params(params)
        gid = self.add_task(url, headers, relative_dir, name)
        if not gid:
            raise RpcError("Failed to add task.")
        return gid


__all__ = ["Aria2Service", "RpcError", "error_response", "result_response", "parse_target",
           "parse_headers", "add_uri_params", "http_status_for", "VERSION", "ARIA2_STATUS"]
