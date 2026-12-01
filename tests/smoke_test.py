# -*- coding: utf-8 -*-
"""多线程下载器 · 冒烟测试（项目内正式版）
============================================
覆盖：
  1. HTTP 多线程分段下载（非整除大小）+ MD5 校验 + 无残留
  2. 断点续传（中途强杀 → 重下 → MD5 校验）
  3. 代理负向：--proxy 指向不可用代理 → 必须失败（证明 proxy 参数真的生效）
  4. 代理正向：自建转发代理 → 下载成功 + 代理确实收到请求
  5. GUI 排队逻辑：最大同时任务数=1 时，第 2 个任务排队、第 1 个完成后自动启动
     （需要 tkinter；若用无 tkinter 的解释器运行则自动跳过）
  6. HTTP 下载源过期：续链命令自动换地址续传（服务器模拟"过期掐断连接"）
  7. 续链得到的新地址不是同一文件（大小不一致）-> 必须拒绝并保留分片
  8. HLS 分片地址过期：自动刷新播放列表后继续，输出内容校验
  9. DASH 分片地址过期：自动刷新 MPD 后继续，输出内容校验
 10. 服务器宣称支持 Range 实际返回 200 -> 自动降级单线程且结果正确
 11. GUI 过期弹窗流程：过期不占并行槽位、只弹一次、给新地址后自动完成
 12. DASH 时长解析回归（ISO8601 正则修复）
 13. 过期后续跑：重新运行时探测即 403 -> 续链命令换址后从断点续传
 14. 浏览器桥接服务：ping / 添加任务（带 Referer/Cookie）/ Content-Type 与
     Host 门禁 / CORS 预检（仅扩展来源放行）/ 端口占用自动顺延
 15. GUI 桥接任务流：扩展投递 -> 队列 -> 主线程添加任务 -> 下载完成；
     网页链接预检拒绝（text/html 不当作文件）
 16. 浏览器扩展静态检查：manifest 结构 / 全部 JS 语法（node --check）/
     shared.js 单元测试（node --test）
 17. GUI 桥接任务控制：/tasks 快照脱敏（不含 URL/请求头）且 ID 稳定；
     /action 跨线程投递到主线程执行；暂停/继续/取消状态机；open 仅对已完成且
     文件存在的任务生效；主线程繁忙时超时返回失败；未知 ID 不崩溃

运行：
  python -m tests.smoke_test
  # GUI 测试需要 tkinter —— 本机用系统 Python：
  D:/Dev/Path/Python/python.exe -m tests.smoke_test

说明：
  - 全程使用本地自建 HTTP 服务器（支持 Range），不访问外网。
  - 退出码 0 = 全部通过；1 = 有失败项。
"""
import hashlib, json, os, re, shutil, socket, subprocess, sys, tempfile, threading, time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse

sys.stdout.reconfigure(encoding="utf-8", errors="replace")

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PY = sys.executable

try:
    import tkinter  # noqa: F401
    HAS_TK = True
except Exception:
    HAS_TK = False

RESULTS = []


def record(name, ok, detail=""):
    RESULTS.append((name, ok, detail))
    print(("  [PASS] " if ok else "  [FAIL] ") + name + (("  | " + detail) if detail else ""))


def md5(path):
    h = hashlib.md5()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


# ---------------------------------------------------------------------------
# 测试环境：内容服务器（Range）+ 转发代理
# ---------------------------------------------------------------------------

WORKDIR = tempfile.mkdtemp(prefix="tdm_smoke_")
FILES = {
    "f1.bin": os.urandom(1024 * 1024 + 123),   # 1MB+123B，考验分片边界
    "f2.bin": os.urandom(1536 * 1024),         # 1.5MB，用于续传（配限速）
    "g1.bin": os.urandom(4096),                # 小文件（代理 / GUI 测试）
    "g2.bin": os.urandom(4096),
}
for name, data in FILES.items():
    with open(os.path.join(WORKDIR, name), "wb") as f:
        f.write(data)


class QuietServer(ThreadingHTTPServer):
    """测试用服务器：抑制连接中断/提前关闭产生的堆栈回显。"""

    def handle_error(self, request, client_address):
        pass


class ContentHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *a):
        pass

    def do_GET(self):
        name = os.path.basename(urlparse(self.path).path)
        path = os.path.join(WORKDIR, name)
        if name not in FILES or not os.path.exists(path):
            self.send_response(404)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        size = os.path.getsize(path)
        rng = self.headers.get("Range")
        with open(path, "rb") as f:
            if rng:
                import re
                m = re.match(r"bytes=(\d+)-(\d*)", rng)
                start = int(m.group(1))
                end = int(m.group(2)) if m.group(2) else size - 1
                end = min(end, size - 1)
                if start > end:
                    self.send_response(416)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                f.seek(start)
                body = f.read(end - start + 1)
                self.send_response(206)
                self.send_header("Content-Range", "bytes %d-%d/%d" % (start, end, size))
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Accept-Ranges", "bytes")
                self.end_headers()
                self.wfile.write(body)
            else:
                body = f.read()
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Accept-Ranges", "bytes")
                self.end_headers()
                self.wfile.write(body)


PROXY_HITS = []


class ForwardProxy(BaseHTTPRequestHandler):
    """最小可用转发代理：记录请求路径（绝对 URI）并转发（透传 Range 等头）。"""
    protocol_version = "HTTP/1.1"

    def log_message(self, *a):
        pass

    def do_GET(self):
        PROXY_HITS.append(self.path)
        import http.client
        u = urlparse(self.path)
        conn = http.client.HTTPConnection(u.hostname, u.port or 80, timeout=10)
        path = u.path or "/"
        if u.query:
            path += "?" + u.query
        fwd = {k: v for k, v in self.headers.items()
               if k.lower() not in ("proxy-connection", "connection", "host")}
        fwd["Host"] = u.hostname if not u.port else "%s:%d" % (u.hostname, u.port)
        conn.request("GET", path, headers=fwd)
        resp = conn.getresponse()
        body = resp.read()
        self.send_response(resp.status)
        for k, v in resp.getheaders():
            if k.lower() in ("content-length", "content-range", "accept-ranges",
                             "content-type", "content-disposition"):
                self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)
        conn.close()


content_srv = QuietServer(("127.0.0.1", 0), ContentHandler)
CPORT = content_srv.server_address[1]
threading.Thread(target=content_srv.serve_forever, daemon=True).start()

proxy_srv = QuietServer(("127.0.0.1", 0), ForwardProxy)
PPORT = proxy_srv.server_address[1]
threading.Thread(target=proxy_srv.serve_forever, daemon=True).start()


def run_dl(url, outdir, extra=(), stdin_null=False, env_extra=None, timeout=120):
    env = dict(os.environ, PYTHONIOENCODING="utf-8")
    if env_extra:
        env.update(env_extra)
    kwargs = {}
    if stdin_null:
        kwargs["stdin"] = subprocess.DEVNULL
    return subprocess.run(
        [PY, os.path.join(HERE, "tdm_downloader.py"),
         "--url", url, "--output", outdir, *extra],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
        timeout=timeout, cwd=HERE, env=env, **kwargs)


def last_line(s):
    lines = [l.strip() for l in s.splitlines() if l.strip()]
    return lines[-1] if lines else "(no stdout)"


# GUI 用例在独立子进程中运行（Tk 与主测试进程隔离，避免 Tcl/GC 跨线程崩溃）
GUI_RUNNER_SOURCE = '''
# -*- coding: utf-8 -*-
# GUI 单项测试运行器（独立进程）。用法:
#   python gui_case_runner.py <queue|expired|bridge> <项目目录> <appdata> <输出目录> <内容端口>
import json
import os
import shutil
import sys
import threading
import time
import urllib.error
import urllib.request


def run_queue(app, outdir, cp):
    app.max_tasks_var.set(1)
    app.threads_var.set(2)
    app.rate_var.set("200")
    app.proxy_var.set("")
    app.dir_var.set(outdir)
    app.url_var.set("http://127.0.0.1:%d/f1.bin" % cp)
    app._add_task()
    app.url_var.set("http://127.0.0.1:%d/f2.bin" % cp)
    app._add_task()
    states0 = [t.state for t in app.tasks]
    deadline = time.time() + 90
    states = states0
    while time.time() < deadline:
        app.update()
        time.sleep(0.05)
        states = [t.state for t in app.tasks]
        if all(s == "done" for s in states):
            break
    queued_seen = len(states0) == 2 and states0[1] == "queued"
    ok = queued_seen and all(s == "done" for s in states)
    return {"ok": ok, "detail": "初始=%s 最终=%s" % (states0, states)}


def run_expired(app, outdir, cp):
    app.max_tasks_var.set(3)
    app.threads_var.set(2)
    app.rate_var.set("0")
    app.proxy_var.set("")
    app.dir_var.set(outdir)
    task = app._make_task("http://127.0.0.1:%d/g1.bin" % cp, outdir, 2, 0, "http")
    app._register_task(task, "http", 0)
    task.state = "expired"
    task.error = "模拟：服务器返回 HTTP 403"
    before_cnt = app._running_count()
    calls = []

    def fake_prompt(t):
        calls.append(t)
        app._supply_new_url(t, "http://127.0.0.1:%d/g2.bin" % cp)

    app._prompt_new_url = fake_prompt
    app._handle_expired_tasks()
    prompted_once = len(calls) == 1
    app._handle_expired_tasks()
    no_reprompt = len(calls) == 1
    deadline = time.time() + 60
    while time.time() < deadline:
        app.update()
        time.sleep(0.05)
        if task.state == "done":
            break
    ok = prompted_once and no_reprompt and before_cnt == 0 and task.state == "done"
    return {"ok": ok,
            "detail": "弹窗一次=%s 不重复=%s 过期不占槽位=%s 最终=%s"
                      % (prompted_once, no_reprompt, before_cnt == 0, task.state)}


def run_bridge(app, outdir, cp):
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    app.max_tasks_var.set(3)
    app.threads_var.set(2)
    app.rate_var.set("0")
    app.proxy_var.set("")
    app.dir_var.set(outdir)

    # 起一个返回 text/html 的「网页服务器」：预检应把它识别为网页并拒绝
    class WebH(BaseHTTPRequestHandler):
        def do_GET(self):
            body = b"<html>hi</html>"
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *a):
            pass

    web_srv = ThreadingHTTPServer(("127.0.0.1", 0), WebH)
    threading.Thread(target=web_srv.serve_forever, daemon=True).start()
    web_port = web_srv.server_address[1]

    # 1) 预检拒绝：普通网页链接
    resp_web = app._bridge_on_add({
        "skip_check": False,
        "items": [{"url": "http://127.0.0.1:%d/index" % web_port}],
    })
    web_rejected = (resp_web.get("added") == 0
                    and resp_web["results"]
                    and resp_web["results"][0].get("reason") == "looks_like_page")

    # 2) 正常添加：带 Referer 与指定文件名，预检放行
    resp = app._bridge_on_add({
        "skip_check": False,
        "items": [{
            "url": "http://127.0.0.1:%d/g1.bin" % cp,
            "filename": "from_browser.bin",
            "referer": "http://example.com/page",
        }],
    })
    app._process_bridge_queue()
    n_tasks = len(app.tasks)
    task = app.tasks[0] if app.tasks else None
    added_ok = (resp.get("added") == 1 and n_tasks == 1)
    ref_ok = bool(task and getattr(task, "extra_headers", None)
                  and task.extra_headers.get("Referer") == "http://example.com/page")
    name_ok = bool(task and task.filename == "from_browser.bin")

    deadline = time.time() + 60
    while time.time() < deadline:
        app.update()
        time.sleep(0.05)
        if task and task.state == "done":
            break
    done_ok = bool(task and task.state == "done")
    file_ok = os.path.exists(os.path.join(outdir, "from_browser.bin"))
    try:
        web_srv.shutdown()
    except Exception:
        pass
    ok = web_rejected and added_ok and ref_ok and name_ok and done_ok and file_ok
    return {"ok": ok,
            "detail": "网页预检拒绝=%s 添加=%s Referer=%s 文件名=%s 完成=%s 文件=%s"
                      % (web_rejected, added_ok, ref_ok, name_ok, done_ok, file_ok)}


def run_bridge_control(app, outdir, cp):
    """GUI 层：任务快照脱敏 + 远程操作状态机 + 跨线程超时。

    /action 在真实运行时由桥接 HTTP 线程调用，主线程负责 pump 事件循环消费队列；
    测试必须复现这个线程模型，否则调用方会阻塞自己等待 Future。
    """

    def pump(sec):
        end = time.time() + sec
        while time.time() < end:
            app.update()
            time.sleep(0.02)

    def act(tid, action, wait=1.5):
        box = {}
        th = threading.Thread(target=lambda: box.__setitem__("r", app._bridge_on_action(tid, action)))
        th.start()
        pump(wait)
        th.join()
        return box.get("r") or {"ok": False, "error": "no result"}

    app.max_tasks_var.set(3)
    app.threads_var.set(2)
    app.rate_var.set("0")
    app.proxy_var.set("")
    app.dir_var.set(outdir)
    # 带签名查询串和 Cookie 的任务：快照里绝不能出现
    # 1 KB/s：4 KB 样本约需 4 秒，暂停/取消才能落在下载途中而不是完成后
    task = app._make_task("http://127.0.0.1:%d/g1.bin?signature=S3CRET" % cp, outdir, 2, 1, "http",
                          filename="ctl.bin", extra_headers={"Cookie": "sid=SESS"})
    app._register_task(task, "http", 0)
    task.state = "paused"

    # 1) ID 稳定 + 快照脱敏
    snap = app._bridge_task_list()
    tid = app._bridge_ids.get(id(task))
    row = next((r for r in snap if r.get("id") == tid), None)
    id_ok = bool(tid and row)
    stable = app._bridge_task_list()[0]["id"] == tid
    blob = json.dumps(snap)
    redacted = "S3CRET" not in blob and "SESS" not in blob and "127.0.0.1" not in blob
    fields_ok = set(row) == {"id", "name", "state", "kind", "dir", "downloaded", "total",
                              "progress", "speed", "eta", "error"} if row else False

    # 2) 状态机：paused -> resume -> running/paused -> pause -> resume -> cancel
    r_resume = act(tid, "resume", wait=0.6)
    deadline = time.time() + 5
    while time.time() < deadline and task.state not in ("running", "probing", "done", "paused"):
        app.update(); time.sleep(0.02)
    resumed_ok = r_resume.get("ok") and task.state in ("running", "probing", "done", "paused")
    r_pause = act(tid, "pause", wait=0.4)
    deadline = time.time() + 5
    while time.time() < deadline and task.state != "paused":
        app.update(); time.sleep(0.02)
    paused_at = task.downloaded_total()
    pump(0.8)
    paused_ok = (r_pause.get("ok") and task.state == "paused"
                 and task.downloaded_total() == paused_at)   # 暂停后进度冻结
    r_bad = act(tid, "open")
    open_refused = (not r_bad.get("ok")) and "尚未生成" in r_bad.get("error", "")
    r_pause_twice = act(tid, "pause")
    pause_twice_refused = not r_pause_twice.get("ok")
    r_cancel = act(tid, "cancel")
    cancel_ok = r_cancel.get("ok") and task.state == "cancelled"
    r_gone = act("f" * 12, "pause")
    gone_ok = (not r_gone.get("ok")) and "not found" in r_gone.get("error", "")

    # 3) open 对已完成任务生效（替换 startfile 避免真的打开）
    done = app._make_task("http://127.0.0.1:%d/g1.bin" % cp, outdir, 2, 0, "http", filename="done.bin")
    app._register_task(done, "http", 0)
    with open(os.path.join(outdir, "done.bin"), "wb") as fh:
        fh.write(b"x")
    done.state, done.final_path = "done", os.path.join(outdir, "done.bin")
    opened = []
    from fetchdock import gui as guimod
    real_start, guimod.os.startfile = guimod.os.startfile, lambda p: opened.append(p)
    try:
        r_open = act(app._bridge_ids[id(done)], "open")
    finally:
        guimod.os.startfile = real_start
    open_ok = r_open.get("ok") and opened == [done.final_path]

    # 4) 主线程繁忙：没人消费队列时，按 BRIDGE_ACTION_TIMEOUT 返回失败而不是永久阻塞
    app.BRIDGE_ACTION_TIMEOUT = 0.5
    t0 = time.time()
    r_busy = act(tid, "pause", wait=0)      # 不 pump：模拟主线程繁忙
    elapsed = time.time() - t0
    busy_ok = (not r_busy.get("ok")) and "繁忙" in r_busy.get("error", "") and 0.4 <= elapsed < 5
    # 超时后 Future 已取消，主线程稍后拿到它时跳过而不是崩溃
    app._process_bridge_actions()
    app.BRIDGE_ACTION_TIMEOUT = 8
    try:
        os.remove(os.path.join(outdir, "done.bin"))
    except OSError:
        pass
    ok = all([id_ok, stable, redacted, fields_ok, resumed_ok, paused_ok, open_refused,
              pause_twice_refused, cancel_ok, gone_ok, open_ok, busy_ok])
    return {"ok": ok,
            "detail": "ID稳定=%s 脱敏=%s 字段集=%s 继续=%s 暂停=%s open拒绝=%s 重复暂停拒绝=%s "
                      "取消=%s 未知ID=%s open=%s 超时=%s"
                      % (id_ok and stable, redacted, fields_ok, resumed_ok, paused_ok, open_refused,
                         pause_twice_refused, cancel_ok, gone_ok, open_ok, busy_ok)}


def run_aria2_rpc(app, outdir, cp):
    """GUI 层：aria2 兼容入口端到端（真实桥接 HTTP + 真实下载 + 主线程 pump）。"""

    def pump(sec):
        end = time.time() + sec
        while time.time() < end:
            app.update()
            time.sleep(0.02)

    def call(method, params=None, wait=15.0):
        """在后台线程发请求，主线程 pump —— 与真实运行时线程模型一致。"""
        box = {}

        def run():
            body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": method,
                               "params": params or []}).encode()
            req = urllib.request.Request("http://127.0.0.1:%d/jsonrpc" % app.bridge.port,
                                         data=body, method="POST",
                                         headers={"Content-Type": "application/json"})
            try:
                opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
                with opener.open(req, timeout=wait + 5) as r:
                    box.update(status=r.status, body=json.loads(r.read().decode("utf-8")))
            except urllib.error.HTTPError as e:
                box.update(status=e.code, body=json.loads(e.read().decode("utf-8")))
            except Exception as e:      # 连接失败等
                box.update(status=None, body={"error": {"message": repr(e)}})

        th = threading.Thread(target=run, daemon=True)
        th.start()
        deadline = time.time() + wait
        while time.time() < deadline and th.is_alive():
            app.update()
            time.sleep(0.02)
        th.join(1)
        return box.get("status"), box.get("body") or {"error": {"message": "no response"}}

    app.max_tasks_var.set(3)
    app.threads_var.set(2)
    app.rate_var.set("0")
    app.proxy_var.set("")
    app.dir_var.set(outdir)
    app.bridge_var.set(True)
    if getattr(app, "bridge", None) is None:
        app._start_bridge()
    pump(0.4)

    # 1) getVersion / getGlobalOption / getGlobalStat
    st, b = call("aria2.getVersion")
    version_ok = st == 200 and isinstance(b.get("result", {}).get("version"), str)
    st, b = call("aria2.getGlobalOption")
    option_ok = st == 200 and b["result"].get("dir") == outdir
    st, b = call("aria2.getGlobalStat")
    stat_ok = st == 200 and set(b["result"]) >= {"numActive", "numWaiting", "numStopped", "downloadSpeed"}

    # 2) addUri：GID 立即可查（aria2 语义），并真的下载到指定子目录
    sub = os.path.join(outdir, "rpcsub")
    st, b = call("aria2.addUri", [["http://127.0.0.1:%d/g1.bin" % cp],
                                  {"dir": "rpcsub", "out": "rpc.bin"}])
    gid = b.get("result")
    add_ok = st == 200 and isinstance(gid, str) and len(gid) >= 6
    st, b = call("aria2.tellStatus", [gid])
    immediate_ok = st == 200 and b.get("result", {}).get("gid") == gid
    deadline = time.time() + 15
    while time.time() < deadline:
        app.update()
        if os.path.exists(os.path.join(sub, "rpc.bin")):
            break
        time.sleep(0.02)
    pump(0.4)
    downloaded_ok = os.path.exists(os.path.join(sub, "rpc.bin")) and \
        os.path.getsize(os.path.join(sub, "rpc.bin")) == 4096
    st, b = call("aria2.tellStopped")
    completed_ok = st == 200 and any(t["gid"] == gid and t["status"] == "complete"
                                     for t in b.get("result", []))

    # 3) 控制：限速下 pause -> paused -> unpause -> remove，且 remove 不留残留
    app.rate_var.set("1")
    st, b = call("aria2.addUri", [["http://127.0.0.1:%d/g2.bin" % cp]])
    gid2 = b.get("result")
    pump(1.5)
    st, b = call("aria2.pause", [gid2])
    pause_ok = st == 200 and b.get("result") == gid2
    st, b = call("aria2.tellStatus", [gid2])
    pause_state_ok = b.get("result", {}).get("status") == "paused"
    st, b = call("aria2.unpause", [gid2])
    unpause_ok = st == 200 and b.get("result") == gid2
    pump(0.8)
    st, b = call("aria2.remove", [gid2])
    remove_ok = st == 200 and b.get("result") == gid2
    pump(0.6)
    st, b = call("aria2.tellStatus", [gid2])
    removed_state_ok = b.get("result", {}).get("status") == "removed"
    leftover = [n for n in os.listdir(outdir) if "g2.bin" in n]
    no_leftover_ok = not leftover
    app.rate_var.set("0")

    # 4) 鉴权：配置 rpc_secret 后无 token 被拒，带正确 token 通过
    app._cfg["rpc_secret"] = "tok"
    app._rpc = None
    try:
        st, b = call("aria2.getVersion")
        auth_reject_ok = st == 400 and b["error"]["code"] == 2
        st, b = call("aria2.getVersion", ["token:tok"])
        auth_pass_ok = st == 200 and "version" in b.get("result", {})
        st, b = call("aria2.addUri", [["http://127.0.0.1:%d/g1.bin" % cp]])
        auth_add_reject_ok = st == 400
    finally:
        app._cfg.pop("rpc_secret", None)
        app._rpc = None

    # 5) 非法路径被拒（不落到下载目录外）
    st, b = call("aria2.addUri", [["http://127.0.0.1:%d/g1.bin" % cp], {"out": "../../escape.bin"}])
    traversal_ok = b.get("error", {}).get("code") == 1
    st, b = call("aria2.addUri", [["http://127.0.0.1:%d/g1.bin" % cp], {"dir": "C:\\Windows"}])
    absdir_ok = b.get("error", {}).get("code") == 1

    # 6) 批量与 multicall
    batch = json.dumps([
        {"jsonrpc": "2.0", "id": 1, "method": "aria2.getVersion", "params": []},
        {"jsonrpc": "2.0", "id": 2, "method": "aria2.tellActive", "params": []},
    ]).encode()
    req = urllib.request.Request("http://127.0.0.1:%d/jsonrpc" % app.bridge.port, data=batch,
                                 method="POST", headers={"Content-Type": "application/json"})
    try:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(req, timeout=10) as r:
            bodies = json.loads(r.read().decode("utf-8"))
        batch_ok = [x["id"] for x in bodies] == [1, 2]
    except Exception:
        batch_ok = False
    st, b = call("system.multicall", [[{"methodName": "aria2.getVersion", "params": []}]])
    multicall_ok = st == 200 and "version" in b["result"][0][0]
    st, b = call("aria2.bogusMethod")
    unknown_ok = b.get("error", {}).get("code") == 1

    try:
        shutil.rmtree(sub, ignore_errors=True)
    except Exception:
        pass
    flags = [version_ok, option_ok, stat_ok, add_ok, immediate_ok, downloaded_ok, completed_ok,
             pause_ok, pause_state_ok, unpause_ok, remove_ok, removed_state_ok, no_leftover_ok,
             auth_reject_ok, auth_pass_ok, auth_add_reject_ok, traversal_ok, absdir_ok,
             batch_ok, multicall_ok, unknown_ok]
    return {"ok": all(flags),
            "detail": "版本=%s 选项=%s 统计=%s GID=%s 立即可查=%s 落盘=%s 完成态=%s "
                      "暂停=%s 暂停态=%s 继续=%s 移除=%s 移除态=%s 无残留=%s "
                      "鉴权拒=%s 鉴权通=%s 鉴权拒投递=%s 穿越拒=%s 绝对路径拒=%s "
                      "批量=%s multicall=%s 未知方法=%s"
                      % tuple(flags)}


def main():
    case = sys.argv[1]
    project_dir = sys.argv[2]
    appdata = sys.argv[3]
    outdir = sys.argv[4]
    cp = int(sys.argv[5])
    sys.path.insert(0, project_dir)

    from fetchdock import gui as guimod
    guimod.APP_DATA_DIR = appdata
    guimod.CONFIG_PATH = os.path.join(appdata, "settings.json")
    guimod.TASKS_PATH = os.path.join(appdata, "tasks.json")

    app = guimod.DownloaderApp()
    app.withdraw()
    result = {"ok": False, "detail": "未知用例: %s" % case}
    try:
        if case == "queue":
            result = run_queue(app, outdir, cp)
        elif case == "expired":
            result = run_expired(app, outdir, cp)
        elif case == "bridge":
            result = run_bridge(app, outdir, cp)
        elif case == "bridge_control":
            result = run_bridge_control(app, outdir, cp)
        elif case == "aria2_rpc":
            result = run_aria2_rpc(app, outdir, cp)
    finally:
        try:
            app.destroy()
        except Exception:
            pass
    sys.stdout.write("__RESULT__" + json.dumps(result, ensure_ascii=False) + "\\n")
    sys.stdout.flush()
    return 0 if result.get("ok") else 1


if __name__ == "__main__":
    sys.exit(main())
'''

GUI_RUNNER = os.path.join(WORKDIR, "gui_case_runner.py")
with open(GUI_RUNNER, "w", encoding="utf-8") as f:
    f.write(GUI_RUNNER_SOURCE)


def run_gui_case(case, appdata, outdir, cp):
    # 在独立子进程中运行一个 GUI 用例；返回 (完成进程, 解析出的结果字典或 None)
    os.makedirs(appdata, exist_ok=True)
    env = dict(os.environ, PYTHONIOENCODING="utf-8")
    r = subprocess.run(
        [PY, GUI_RUNNER, case, HERE, appdata, outdir, str(cp)],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
        timeout=240, cwd=HERE, env=env)
    res = None
    for line in r.stdout.splitlines():
        if line.startswith("__RESULT__"):
            try:
                res = json.loads(line[len("__RESULT__"):])
            except ValueError:
                res = None
    return r, res


# ---------------------------------------------------------------------------
# 测试 1：多线程分段下载
# ---------------------------------------------------------------------------

def test_multithread():
    print("=== 测试 1：HTTP 4 线程分段下载（1MB+123B） ===")
    out1 = os.path.join(WORKDIR, "out1")
    os.makedirs(out1, exist_ok=True)
    url = "http://127.0.0.1:%d/f1.bin" % CPORT
    r = run_dl(url, out1, ("--threads", "4"))
    print("  末尾输出:", last_line(r.stdout))
    p = os.path.join(out1, "f1.bin")
    ok_md5 = os.path.exists(p) and md5(p) == hashlib.md5(FILES["f1.bin"]).hexdigest()
    left = [f for f in os.listdir(out1) if ".part" in f or ".tdm.json" in f]
    record("多线程分段下载", ok_md5 and not left,
           "MD5 一致=%s 残留=%s" % (ok_md5, left or "无"))


# ---------------------------------------------------------------------------
# 测试 2：断点续传
# ---------------------------------------------------------------------------

def test_resume():
    print("=== 测试 2：中途强杀 -> 断点续传（1.5MB，限速 300KB/s） ===")
    out2 = os.path.join(WORKDIR, "out2")
    os.makedirs(out2, exist_ok=True)
    url = "http://127.0.0.1:%d/f2.bin" % CPORT
    env = dict(os.environ, PYTHONIOENCODING="utf-8")
    proc = subprocess.Popen(
        [PY, os.path.join(HERE, "tdm_downloader.py"),
         "--url", url, "--output", out2, "--threads", "2", "--max-rate", "300"],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, cwd=HERE, env=env)
    time.sleep(2.5)
    proc.kill()
    proc.wait()
    parts = sorted(f for f in os.listdir(out2) if ".part" in f)
    sizes = {f: os.path.getsize(os.path.join(out2, f)) for f in parts}
    meta = os.path.exists(os.path.join(out2, "f2.bin.tdm.json"))
    print("  强杀后分片:", sizes, "| 元数据:", meta)
    r2 = run_dl(url, out2, ("--threads", "2"))
    print("  续传末尾输出:", last_line(r2.stdout))
    p = os.path.join(out2, "f2.bin")
    ok = (len(parts) > 0 and all(v > 0 for v in sizes.values())
          and os.path.exists(p) and md5(p) == hashlib.md5(FILES["f2.bin"]).hexdigest())
    left = [f for f in os.listdir(out2) if ".part" in f or ".tdm.json" in f]
    record("断点续传正确性", ok and not left, "MD5 一致=%s 残留=%s" % (ok, left or "无"))


# ---------------------------------------------------------------------------
# 测试 3：代理负向（proxy 参数真的生效）
# ---------------------------------------------------------------------------

def test_proxy_negative():
    print("=== 测试 3：代理负向（--proxy 指向不可用端口 -> 必须失败） ===")
    out3 = os.path.join(WORKDIR, "out3")
    os.makedirs(out3, exist_ok=True)
    url = "http://127.0.0.1:%d/g1.bin" % CPORT
    # Isolate this assertion from Windows' system proxy bypass for loopback addresses.
    r = run_dl(url, out3, ("--threads", "2", "--proxy", "http://127.0.0.1:9"),
               env_extra={"no_proxy": "never.invalid", "NO_PROXY": "never.invalid"})
    print("  末尾输出:", last_line(r.stdout))
    failed = r.returncode != 0
    no_file = not os.path.exists(os.path.join(out3, "g1.bin"))
    record("代理负向（不可用代理必须失败）", failed and no_file,
           "exit=%d 未产出文件=%s" % (r.returncode, no_file))


# ---------------------------------------------------------------------------
# 测试 4：代理正向（下载经代理完成）
# ---------------------------------------------------------------------------

def test_proxy_positive():
    print("=== 测试 4：代理正向（经自建转发代理下载） ===")
    PROXY_HITS.clear()
    out4 = os.path.join(WORKDIR, "out4")
    os.makedirs(out4, exist_ok=True)
    url = "http://127.0.0.1:%d/g1.bin" % CPORT
    r = run_dl(url, out4, ("--threads", "2", "--proxy", "http://127.0.0.1:%d" % PPORT),
               env_extra={"no_proxy": "never.invalid", "NO_PROXY": "never.invalid"})
    print("  末尾输出:", last_line(r.stdout))
    p = os.path.join(out4, "g1.bin")
    ok_md5 = os.path.exists(p) and md5(p) == hashlib.md5(FILES["g1.bin"]).hexdigest()
    hit = any("g1.bin" in h for h in PROXY_HITS)
    print("  代理收到请求 %d 条，例: %s" % (len(PROXY_HITS), PROXY_HITS[:2]))
    record("代理正向（经代理下载 + 代理有记录）", ok_md5 and hit,
           "MD5 一致=%s 代理命中=%s" % (ok_md5, hit))


# ---------------------------------------------------------------------------
# 测试 5：GUI 排队逻辑
# ---------------------------------------------------------------------------

def test_gui_queue():
    print("=== 测试 5：GUI 排队（最大同时任务数=1，第 2 个任务应排队、随后自动启动） ===")
    if not HAS_TK:
        record("GUI 排队逻辑", True, "SKIP（当前解释器无 tkinter，用系统 Python 可测）")
        return
    out5 = os.path.join(WORKDIR, "out5")
    os.makedirs(out5, exist_ok=True)
    r, res = run_gui_case("queue", os.path.join(WORKDIR, "appdata"), out5, CPORT)
    if res is None:
        record("GUI 排队逻辑", False, "子进程未返回结果: %s" % last_line(r.stderr))
        return
    print("  子进程结果:", res.get("detail"))
    p1 = os.path.join(out5, "f1.bin")
    p2 = os.path.join(out5, "f2.bin")
    ok_files = (os.path.exists(p1) and os.path.exists(p2)
                and md5(p1) == hashlib.md5(FILES["f1.bin"]).hexdigest()
                and md5(p2) == hashlib.md5(FILES["f2.bin"]).hexdigest())
    ok = bool(res.get("ok")) and ok_files
    record("GUI 排队逻辑", ok,
           "%s 文件OK=%s" % (res.get("detail"), ok_files))


# ---------------------------------------------------------------------------
# 测试 6~12：下载源过期自动续链 / 降级 / 回归
# ---------------------------------------------------------------------------

SYS_PATH = os.path.join(os.environ.get("SystemRoot") or r"C:\Windows", "System32")
MIN_PATH_ENV = {"PATH": SYS_PATH}   # 让子进程找不到 ffmpeg（HLS/DASH 输出原始文件）

BIG = os.urandom(4 * 1024 * 1024)          # 过期测试用大文件（4MB）
SMALL_OTHER = os.urandom(100 * 1024)       # 与 BIG 大小不同（用于"换错地址"测试）
D1 = os.urandom(512 * 1024)                # 降级测试用文件
for _name, _data in (("big.bin", BIG), ("other.bin", SMALL_OTHER), ("d1.bin", D1)):
    with open(os.path.join(WORKDIR, _name), "wb") as f:
        f.write(_data)

# ---- 过期文件服务器（token 轮换 + 续链接口 + 掐断连接）----
EXP = {"token": "t1", "rotated": False, "served": 0, "h403": 0, "refresh": 0,
       "threshold": 1024 * 1024}


def exp_reset(threshold=1024 * 1024):
    EXP.update({"token": "t1", "rotated": False, "served": 0, "h403": 0,
                "refresh": 0, "threshold": threshold})


class ExpiryHandler(BaseHTTPRequestHandler):
    """模拟"临时授权链接"：token 轮换后旧 token 请求 403、进行中的连接被掐断。"""
    protocol_version = "HTTP/1.1"

    def log_message(self, *a):
        pass

    def do_GET(self):
        u = urlparse(self.path)
        q = {}
        for pair in (u.query or "").split("&"):
            if "=" in pair:
                k, v = pair.split("=", 1)
                q[k] = v
        port = self.server.server_address[1]

        if u.path == "/big.bin":
            if q.get("t") != EXP["token"]:
                EXP["h403"] += 1
                self._plain(403)
                return
            data = BIG
            rng = self.headers.get("Range")
            if rng:
                m = re.match(r"bytes=(\d+)-(\d*)", rng)
                start = int(m.group(1))
                end = int(m.group(2)) if m.group(2) else len(data) - 1
                end = min(end, len(data) - 1)
                if start > end:
                    self._plain(416)
                    return
                body = data[start:end + 1]
                self.send_response(206)
                self.send_header("Content-Range",
                                 "bytes %d-%d/%d" % (start, end, len(data)))
            else:
                body = data
                self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("Content-Type", "application/octet-stream")
            self.end_headers()
            self._stream(body, q.get("t"))
            return

        if u.path in ("/refresh", "/refresh_bad"):
            EXP["refresh"] += 1
            if u.path == "/refresh":
                link = "http://127.0.0.1:%d/big.bin?t=%s" % (port, EXP["token"])
            else:
                link = "http://127.0.0.1:%d/other.bin?t=%s" % (port, EXP["token"])
            body = link.encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return

        if u.path == "/other.bin":
            if q.get("t") != EXP["token"]:
                EXP["h403"] += 1
                self._plain(403)
                return
            self.send_response(200)
            self.send_header("Content-Length", str(len(SMALL_OTHER)))
            self.end_headers()
            self.wfile.write(SMALL_OTHER)
            return

        self._plain(404)

    def _plain(self, code):
        self.send_response(code)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def _stream(self, body, tok):
        """分块发送；若中途 token 已轮换，模拟 CDN 掐断连接。"""
        step = 65536
        for off in range(0, len(body), step):
            if EXP["token"] != tok:
                self.close_connection = True
                try:
                    self.connection.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass
                try:
                    self.connection.close()
                except OSError:
                    pass
                return
            try:
                self.wfile.write(body[off:off + step])
            except OSError:
                return
            EXP["served"] += len(body[off:off + step])
            if (not EXP["rotated"]) and EXP["served"] > EXP["threshold"]:
                EXP["rotated"] = True
                EXP["token"] = "t2"


expiry_srv = QuietServer(("127.0.0.1", 0), ExpiryHandler)
EPORT = expiry_srv.server_address[1]
threading.Thread(target=expiry_srv.serve_forever, daemon=True).start()

# 续链命令辅助脚本（模拟"获取新直链"的外部小工具）
REFRESH_HELPER = os.path.join(WORKDIR, "refresh_helper.py")
with open(REFRESH_HELPER, "w", encoding="utf-8") as f:
    f.write(
        "import sys, urllib.request\n"
        "port, endpoint = sys.argv[1], sys.argv[2]\n"
        "url = 'http://127.0.0.1:%s/%s' % (port, endpoint)\n"
        "opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))\n"
        "with opener.open(url, timeout=10) as r:\n"
        "    print(r.read().decode().strip())\n")


def refresh_cmd(endpoint="refresh"):
    """拼出 --refresh-cmd 的命令行（调用辅助脚本取新地址）。"""
    return '"%s" "%s" %d %s' % (PY, REFRESH_HELPER, EPORT, endpoint)


# ---- HLS 服务器（媒体列表动态生成带 token 的分片地址）----
HLS_SEGS = [os.urandom(16384) for _ in range(8)]
HLS = {"token": "h1", "served_segs": 0, "h403": 0, "playlist": 0, "rotated": False}


def hls_reset():
    HLS.update({"token": "h1", "served_segs": 0, "h403": 0, "playlist": 0,
                "rotated": False})


class HlsHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *a):
        pass

    def _send(self, body, ctype):
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Content-Type", ctype)
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        u = urlparse(self.path)
        q = {}
        for pair in (u.query or "").split("&"):
            if "=" in pair:
                k, v = pair.split("=", 1)
                q[k] = v
        if u.path == "/hls/master.m3u8":
            self._send(b"#EXTM3U\n#EXT-X-STREAM-INF:BANDWIDTH=800000\nmedia.m3u8\n",
                       "application/vnd.apple.mpegurl")
            return
        if u.path == "/hls/media.m3u8":
            HLS["playlist"] += 1
            lines = ["#EXTM3U", "#EXT-X-TARGETDURATION:1", "#EXT-X-MEDIA-SEQUENCE:0"]
            for i in range(len(HLS_SEGS)):
                lines.append("#EXTINF:1.0,")
                lines.append("seg%02d.ts?t=%s" % (i, HLS["token"]))
            self._send(("\n".join(lines) + "\n").encode(),
                       "application/vnd.apple.mpegurl")
            return
        if u.path.startswith("/hls/seg") and u.path.endswith(".ts"):
            if q.get("t") != HLS["token"]:
                HLS["h403"] += 1
                self.send_response(403)
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            idx = int(os.path.basename(u.path)[3:5])
            body = HLS_SEGS[idx]
            time.sleep(0.2)          # 模拟分片下载耗时
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            HLS["served_segs"] += 1
            if (not HLS["rotated"]) and HLS["served_segs"] >= 2:
                HLS["rotated"] = True
                HLS["token"] = "h2"
            return
        self.send_response(404)
        self.send_header("Content-Length", "0")
        self.end_headers()


hls_srv = QuietServer(("127.0.0.1", 0), HlsHandler)
HPORT = hls_srv.server_address[1]
threading.Thread(target=hls_srv.serve_forever, daemon=True).start()

# ---- DASH 服务器（MPD 动态生成带 token 的分片地址）----
DASH_INIT = os.urandom(2048)
DASH_SEGS = [os.urandom(8192) for _ in range(4)]
D = {"token": "d1", "served": 0, "h403": 0, "mpd": 0, "rotated": False}


def dash_reset():
    D.update({"token": "d1", "served": 0, "h403": 0, "mpd": 0, "rotated": False})


class DashHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *a):
        pass

    def do_GET(self):
        u = urlparse(self.path)
        q = {}
        for pair in (u.query or "").split("&"):
            if "=" in pair:
                k, v = pair.split("=", 1)
                q[k] = v
        if u.path == "/dash/manifest.mpd":
            D["mpd"] += 1
            tok = D["token"]
            body = (
                '<?xml version="1.0" encoding="utf-8"?>\n'
                '<MPD xmlns="urn:mpeg:dash:schema:mpd:2011" '
                'mediaPresentationDuration="PT4S">\n'
                '  <Period>\n'
                '    <AdaptationSet mimeType="video/mp4">\n'
                '      <SegmentTemplate initialization="init.m4s?t=%s" '
                'media="seg$Number$.m4s?t=%s" duration="1" timescale="1" '
                'startNumber="1"/>\n'
                '      <Representation id="v1" bandwidth="800000"/>\n'
                '    </AdaptationSet>\n'
                '  </Period>\n'
                '</MPD>\n' % (tok, tok)).encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Content-Type", "application/dash+xml")
            self.end_headers()
            self.wfile.write(body)
            return
        if u.path in ("/dash/init.m4s", "/dash/seg1.m4s", "/dash/seg2.m4s",
                      "/dash/seg3.m4s", "/dash/seg4.m4s"):
            if q.get("t") != D["token"]:
                D["h403"] += 1
                self.send_response(403)
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            if u.path == "/dash/init.m4s":
                body = DASH_INIT
            else:
                idx = int(re.search(r"seg(\d+)\.m4s", u.path).group(1)) - 1
                body = DASH_SEGS[idx]
                time.sleep(0.15)
                D["served"] += 1
                if (not D["rotated"]) and D["served"] >= 2:
                    D["rotated"] = True
                    D["token"] = "d2"
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        self.send_response(404)
        self.send_header("Content-Length", "0")
        self.end_headers()


dash_srv = QuietServer(("127.0.0.1", 0), DashHandler)
DPORT = dash_srv.server_address[1]
threading.Thread(target=dash_srv.serve_forever, daemon=True).start()

# ---- "宣称支持 Range 但返回 200" 的服务器（降级测试）----


class IgnoreRangeHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *a):
        pass

    def do_GET(self):
        u = urlparse(self.path)
        if os.path.basename(u.path) != "d1.bin":
            self.send_response(404)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        # 故意忽略 Range：永远 200 + 全量
        self.send_response(200)
        self.send_header("Content-Length", str(len(D1)))
        self.send_header("Accept-Ranges", "bytes")
        self.end_headers()
        try:
            self.wfile.write(D1)
        except OSError:
            pass


ignore_srv = QuietServer(("127.0.0.1", 0), IgnoreRangeHandler)
IPORT = ignore_srv.server_address[1]
threading.Thread(target=ignore_srv.serve_forever, daemon=True).start()


def test_http_auto_refresh():
    print("=== 测试 6：HTTP 下载源过期 -> 续链命令自动换地址续传（4MB） ===")
    exp_reset()
    out6 = os.path.join(WORKDIR, "out6")
    os.makedirs(out6, exist_ok=True)
    url = "http://127.0.0.1:%d/big.bin?t=t1" % EPORT
    r = run_dl(url, out6, ("--threads", "4", "--max-rate", "800",
                           "--refresh-cmd", refresh_cmd()),
               stdin_null=True, timeout=300)
    print("  末尾输出:", last_line(r.stdout))
    p = os.path.join(out6, "big.bin")
    ok_md5 = os.path.exists(p) and md5(p) == hashlib.md5(BIG).hexdigest()
    left = [f for f in os.listdir(out6) if ".part" in f or ".tdm.json" in f]
    print("  服务器统计: 403=%d 续链请求=%d 已轮换=%s"
          % (EXP["h403"], EXP["refresh"], EXP["rotated"]))
    ok = (ok_md5 and not left and EXP["h403"] > 0 and EXP["refresh"] >= 1
          and "自动切换" in r.stdout and r.returncode == 0)
    record("HTTP 过期自动续链（续链命令）", ok,
           "MD5一致=%s 403=%d 续链=%d 残留=%s exit=%d"
           % (ok_md5, EXP["h403"], EXP["refresh"], left or "无", r.returncode))


def test_http_refresh_mismatch():
    print("=== 测试 7：续链得到的新地址不是同一文件（大小不一致）-> 必须拒绝 ===")
    exp_reset()
    out7 = os.path.join(WORKDIR, "out7")
    os.makedirs(out7, exist_ok=True)
    url = "http://127.0.0.1:%d/big.bin?t=t1" % EPORT
    r = run_dl(url, out7, ("--threads", "4", "--max-rate", "800",
                           "--refresh-cmd", refresh_cmd("refresh_bad")),
               stdin_null=True, timeout=300)
    print("  末尾输出:", last_line(r.stdout))
    no_final = not os.path.exists(os.path.join(out7, "big.bin"))
    parts = [f for f in os.listdir(out7) if ".part" in f]
    print("  服务器统计: 403=%d 续链请求=%d | 分片保留=%d 个"
          % (EXP["h403"], EXP["refresh"], len(parts)))
    ok = (r.returncode == 3 and "大小不一致" in r.stdout and no_final
          and len(parts) > 0 and EXP["refresh"] >= 1)
    record("换址校验（大小不一致必须拒绝）", ok,
           "exit=%d 提示含大小不一致=%s 未产出成品=%s 分片保留=%d"
           % (r.returncode, "大小不一致" in r.stdout, no_final, len(parts)))


def test_hls_refresh():
    print("=== 测试 8：HLS 分片地址过期 -> 自动刷新播放列表后继续（8 分片） ===")
    hls_reset()
    out8 = os.path.join(WORKDIR, "out8")
    os.makedirs(out8, exist_ok=True)
    url = "http://127.0.0.1:%d/hls/master.m3u8" % HPORT
    r = run_dl(url, out8, ("--threads", "4"),
               stdin_null=True, env_extra=MIN_PATH_ENV, timeout=300)
    print("  末尾输出:", last_line(r.stdout))
    files = [f for f in os.listdir(out8) if f.endswith(".ts")]
    exp_md5 = hashlib.md5(b"".join(HLS_SEGS)).hexdigest()
    ok_md5 = len(files) == 1 and md5(os.path.join(out8, files[0])) == exp_md5
    no_tmp = not any(f.startswith(".hls_merge") for f in os.listdir(out8))
    print("  服务器统计: 播放列表请求=%d 403=%d 已轮换=%s"
          % (HLS["playlist"], HLS["h403"], HLS["rotated"]))
    ok = (r.returncode == 0 and ok_md5 and no_tmp and HLS["playlist"] >= 2
          and HLS["h403"] >= 1)
    record("HLS 播放列表过期自动刷新", ok,
           "退出码=%d 输出校验=%s 播放列表请求=%d 403=%d"
           % (r.returncode, ok_md5, HLS["playlist"], HLS["h403"]))


def test_dash_refresh():
    print("=== 测试 9：DASH 分片地址过期 -> 自动刷新 MPD 后继续（4 分片） ===")
    dash_reset()
    out9 = os.path.join(WORKDIR, "out11")
    os.makedirs(out9, exist_ok=True)
    url = "http://127.0.0.1:%d/dash/manifest.mpd" % DPORT
    r = run_dl(url, out9, ("--threads", "1"),
               stdin_null=True, env_extra=MIN_PATH_ENV, timeout=300)
    print("  末尾输出:", last_line(r.stdout))
    files = [f for f in os.listdir(out9) if f.startswith("dash_video_")]
    exp_md5 = hashlib.md5(DASH_INIT + b"".join(DASH_SEGS)).hexdigest()
    ok_md5 = len(files) == 1 and md5(os.path.join(out9, files[0])) == exp_md5
    print("  服务器统计: MPD 请求=%d 403=%d 已轮换=%s"
          % (D["mpd"], D["h403"], D["rotated"]))
    ok = (r.returncode == 0 and ok_md5 and D["mpd"] >= 2 and D["h403"] >= 1)
    record("DASH MPD 过期自动刷新", ok,
           "退出码=%d 输出校验=%s MPD请求=%d 403=%d"
           % (r.returncode, ok_md5, D["mpd"], D["h403"]))


def test_degrade():
    print("=== 测试 10：服务器宣称支持 Range 实际返回 200 -> 自动降级单线程 ===")
    out10 = os.path.join(WORKDIR, "out10")
    os.makedirs(out10, exist_ok=True)
    url = "http://127.0.0.1:%d/d1.bin" % IPORT
    r = run_dl(url, out10, ("--threads", "4"), stdin_null=True, timeout=180)
    p = os.path.join(out10, "d1.bin")
    ok_md5 = os.path.exists(p) and md5(p) == hashlib.md5(D1).hexdigest()
    left = [f for f in os.listdir(out10) if ".part" in f or ".tdm.json" in f]
    ok = ok_md5 and not left and r.returncode == 0
    record("Range 被忽略时自动降级", ok,
           "MD5一致=%s 残留=%s exit=%d" % (ok_md5, left or "无", r.returncode))


def test_gui_expired_flow():
    print("=== 测试 11：GUI 过期弹窗流（弹窗 -> 提供新地址 -> 自动续传完成） ===")
    if not HAS_TK:
        record("GUI 过期续传流程", True, "SKIP（当前解释器无 tkinter，用系统 Python 可测）")
        return
    out9 = os.path.join(WORKDIR, "out9")
    os.makedirs(out9, exist_ok=True)
    r, res = run_gui_case("expired", os.path.join(WORKDIR, "appdata2"), out9, CPORT)
    if res is None:
        record("GUI 过期续传流程", False, "子进程未返回结果: %s" % last_line(r.stderr))
        return
    print("  子进程结果:", res.get("detail"))
    p = os.path.join(out9, "g2.bin")
    file_ok = (os.path.exists(p)
               and md5(p) == hashlib.md5(FILES["g2.bin"]).hexdigest())
    ok = bool(res.get("ok")) and file_ok
    record("GUI 过期续传流程", ok,
           "%s 新地址文件OK=%s" % (res.get("detail"), file_ok))


def test_iso8601():
    print("=== 测试 12：DASH 时长解析回归（ISO8601 正则修复） ===")
    from fetchdock.dash_downloader import DashDownloader
    v1 = DashDownloader._iso8601_sec(None, "PT1H2M3.5S")
    v2 = DashDownloader._iso8601_sec(None, "PT30S")
    ok = (v1 is not None and abs(v1 - 3723.5) < 1e-6
          and v2 is not None and abs(v2 - 30.0) < 1e-6)
    record("DASH 时长解析回归", ok, "PT1H2M3.5S=%s PT30S=%s" % (v1, v2))


def test_resume_after_expiry():
    print("=== 测试 13：过期后续跑（重新运行时探测即 403 -> 自动续链续传） ===")
    exp_reset(threshold=300 * 1024)      # 只下 300KB 就轮换 token
    out13 = os.path.join(WORKDIR, "out13")
    os.makedirs(out13, exist_ok=True)
    url = "http://127.0.0.1:%d/big.bin?t=t1" % EPORT
    env = dict(os.environ, PYTHONIOENCODING="utf-8")

    # 第一次：下载一小段后强杀（此时服务器 token 已轮换，旧链接失效）
    proc = subprocess.Popen(
        [PY, os.path.join(HERE, "tdm_downloader.py"),
         "--url", url, "--output", out13, "--threads", "2", "--max-rate", "300"],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, cwd=HERE, env=env)
    deadline = time.time() + 20
    while time.time() < deadline and not EXP["rotated"]:
        time.sleep(0.2)
    time.sleep(0.5)
    proc.kill()
    proc.wait()
    parts = [f for f in os.listdir(out13) if ".part" in f]
    print("  第一次（强杀）后: 已轮换=%s 分片=%d 个" % (EXP["rotated"], len(parts)))

    # 第二次：同一旧链接重新运行（探测即 403）→ 续链命令换新地址 → 断点续传
    r = run_dl(url, out13, ("--threads", "2", "--max-rate", "800",
                            "--refresh-cmd", refresh_cmd()),
               stdin_null=True, timeout=300)
    print("  末尾输出:", last_line(r.stdout))
    p = os.path.join(out13, "big.bin")
    ok_md5 = os.path.exists(p) and md5(p) == hashlib.md5(BIG).hexdigest()
    left = [f for f in os.listdir(out13) if ".part" in f or ".tdm.json" in f]
    ok = (EXP["rotated"] and len(parts) > 0 and ok_md5 and not left
          and r.returncode == 0 and "自动切换" in r.stdout)
    record("过期后续跑（探测 403 自动续链）", ok,
           "轮换=%s 分片=%d MD5一致=%s 残留=%s exit=%d"
           % (EXP["rotated"], len(parts), ok_md5, left or "无", r.returncode))


# ---------------------------------------------------------------------------
# 主流程
# ---------------------------------------------------------------------------

def test_bridge():
    print("=== 测试 14：浏览器桥接服务（扩展 -> 下载器） ===")
    import http.client
    import socket as _socket
    from fetchdock.browser_bridge import BrowserBridge

    received = []

    def fake_add(payload):
        results = []
        for it in (payload.get("items") or []):
            received.append(it)
            results.append({"url": it.get("url"), "ok": True, "reason": "",
                            "message": "已提交下载"})
        return {"ok": True, "added": len(results), "results": results}

    b = BrowserBridge(port=0, on_add=fake_add,
                      on_ping=lambda: {"tasks_total": 3})
    b.start()
    port = b.port
    details = []
    ok_all = True

    def http_req(method, path, body=None, headers=None, host_override=None):
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
        hdrs = dict(headers or {})
        if host_override:
            hdrs["Host"] = host_override
        conn.request(method, path, body=body, headers=hdrs)
        resp = conn.getresponse()
        data = resp.read()
        hd = dict(resp.getheaders())
        conn.close()
        try:
            obj = json.loads(data.decode("utf-8"))
        except Exception:
            obj = None
        return resp.status, hd, obj

    try:
        # 1) ping（含宿主附加状态）
        st, hd, obj = http_req("GET", "/ping")
        c1 = (st == 200 and obj and obj.get("app") == "tdm"
              and obj.get("tasks_total") == 3)
        details.append("ping=%s" % c1)
        ok_all = ok_all and c1

        # 2) POST /add 正常（Referer/Cookie 完整送达）
        payload = {"skip_check": True, "items": [
            {"url": "https://example.com/a.bin", "filename": "a.bin",
             "referer": "https://example.com/page", "cookie": "k=v; x=y"}]}
        st, hd, obj = http_req("POST", "/add",
                               body=json.dumps(payload).encode("utf-8"),
                               headers={"Content-Type": "application/json"})
        c2 = (st == 200 and obj and obj.get("added") == 1
              and len(received) == 1
              and received[0].get("referer") == "https://example.com/page"
              and received[0].get("cookie") == "k=v; x=y")
        details.append("add=%s" % c2)
        ok_all = ok_all and c2

        # 3) Content-Type 门禁（普通网页发不出的请求形态）
        st, hd, obj = http_req("POST", "/add", body=b"x=1",
                               headers={"Content-Type": "text/plain"})
        c3 = (st == 415 and len(received) == 1)
        details.append("ctype_gate=%s" % c3)
        ok_all = ok_all and c3

        # 4) Host 门禁（防 DNS rebinding）
        st, hd, obj = http_req("GET", "/ping",
                               host_override="evil.example.com")
        c4 = (st == 403)
        details.append("host_gate=%s" % c4)
        ok_all = ok_all and c4

        # 5) CORS：普通网页来源的预检不给放行头；扩展来源给
        st, hd, obj = http_req("OPTIONS", "/add",
                               headers={"Origin": "https://evil.example.com"})
        no_acao = ("Access-Control-Allow-Origin" not in hd)
        st2, hd2, obj2 = http_req("OPTIONS", "/add",
                                  headers={"Origin": "chrome-extension://abc123"})
        has_acao = (hd2.get("Access-Control-Allow-Origin")
                    == "chrome-extension://abc123")
        c5 = (st == 204 and no_acao and st2 == 204 and has_acao)
        details.append("cors=%s" % c5)
        ok_all = ok_all and c5

        # 6) 非法 JSON body
        st, hd, obj = http_req("POST", "/add", body=b"not json",
                               headers={"Content-Type": "application/json"})
        c6 = (st == 400)
        details.append("bad_body=%s" % c6)
        ok_all = ok_all and c6
    finally:
        b.stop()

    # 7) 停止后连不上
    stopped = False
    try:
        http_req("GET", "/ping")
    except Exception:
        stopped = True
    details.append("stopped=%s" % stopped)
    ok_all = ok_all and stopped

    # 8) 端口占用自动顺延
    blocker = _socket.socket()
    excl = getattr(_socket, "SO_EXCLUSIVEADDRUSE", None)
    if excl is not None:
        try:
            blocker.setsockopt(_socket.SOL_SOCKET, excl, 1)
        except OSError:
            pass
    blocker.bind(("127.0.0.1", 0))
    blocker.listen(1)
    blocked_port = blocker.getsockname()[1]
    b2 = BrowserBridge(port=blocked_port, on_add=fake_add)
    try:
        b2.start()
        c8 = (b2.port != blocked_port)
    except OSError:
        c8 = False
    finally:
        try:
            b2.stop()
        except Exception:
            pass
        blocker.close()
    details.append("port_fallback=%s" % c8)
    ok_all = ok_all and c8

    record("浏览器桥接服务（ping/add/门禁/CORS/顺延）", ok_all, " ".join(details))


def test_gui_bridge():
    print("=== 测试 15：GUI 桥接任务流（扩展 -> 队列 -> 任务） ===")
    if not HAS_TK:
        record("GUI 桥接任务流", True, "SKIP（当前解释器无 tkinter，用系统 Python 可测）")
        return
    appdata = os.path.join(WORKDIR, "appdata_bridge")
    outdir = os.path.join(WORKDIR, "out_bridge")
    os.makedirs(outdir, exist_ok=True)
    r, res = run_gui_case("bridge", appdata, outdir, CPORT)
    if res is None:
        record("GUI 桥接任务流", False,
               "子进程未返回结果: %s" % last_line(r.stderr))
        return
    record("GUI 桥接任务流", bool(res.get("ok")), res.get("detail", ""))


def test_gui_aria2_rpc():
    """aria2 兼容 JSON-RPC 入口：投递/查询/控制/鉴权/路径安全/批量。"""
    print("=== 测试 19：aria2 兼容 RPC 入口（AriaNg 可直接接入） ===")
    if not HAS_TK:
        record("aria2 兼容 RPC 入口", True, "SKIP（当前解释器无 tkinter，用系统 Python 可测）")
        return
    appdata = tempfile.mkdtemp(prefix="rpc-app-")
    outdir = tempfile.mkdtemp(prefix="rpc-out-")
    try:
        proc, res = run_gui_case("aria2_rpc", appdata, outdir, CPORT)
        if res is None:
            record("aria2 兼容 RPC 入口", False,
                   "子进程未返回结果（exit=%s）：%s" % (proc.returncode, last_line(proc.stdout or proc.stderr)))
        else:
            record("aria2 兼容 RPC 入口", bool(res.get("ok")), res.get("detail") or res.get("error", ""))
    finally:
        shutil.rmtree(appdata, ignore_errors=True)
        shutil.rmtree(outdir, ignore_errors=True)


def test_gui_bridge_control():
    print("=== 测试 17：GUI 桥接任务控制（/tasks 快照 + /action 状态机） ===")
    if not HAS_TK:
        record("GUI 桥接任务控制", True, "SKIP（当前解释器无 tkinter，用系统 Python 可测）")
        return
    appdata = os.path.join(WORKDIR, "appdata_bridge_ctl")
    outdir = os.path.join(WORKDIR, "out_bridge_ctl")
    os.makedirs(outdir, exist_ok=True)
    r, res = run_gui_case("bridge_control", appdata, outdir, CPORT)
    if res is None:
        record("GUI 桥接任务控制", False, "子进程未返回结果: %s" % last_line(r.stderr))
        return
    record("GUI 桥接任务控制", bool(res.get("ok")), res.get("detail", ""))


def test_ext_static():
    print("=== 测试 16：浏览器扩展静态检查 ===")
    ext_dir = os.path.join(HERE, "browser_ext")
    if not os.path.isdir(ext_dir):
        record("浏览器扩展静态检查", False, "browser_ext 目录不存在")
        return
    ok = True
    details = []

    # 1) manifest 结构 + 引用的文件都存在
    try:
        with open(os.path.join(ext_dir, "manifest.json"), encoding="utf-8") as f:
            man = json.load(f)
        sw = (man.get("background") or {}).get("service_worker", "")
        cs_js = []
        for cs in (man.get("content_scripts") or []):
            cs_js = cs_js + (cs.get("js") or [])
        icons = list((man.get("icons") or {}).values())
        ref_ok = (os.path.exists(os.path.join(ext_dir, sw))
                  and all(os.path.exists(os.path.join(ext_dir, p)) for p in cs_js)
                  and all(os.path.exists(os.path.join(ext_dir, p)) for p in icons))
        m_ok = (man.get("manifest_version") == 3 and ref_ok
                and "contextMenus" in (man.get("permissions") or []))
        details.append("manifest=%s" % m_ok)
        ok = ok and m_ok
    except Exception as e:
        details.append("manifest 解析失败(%r)" % e)
        ok = False

    # 2) node 语法检查 + shared.js 单元测试（找不到 node 时跳过）
    node = shutil.which("node")
    if not node:
        import glob as _glob
        for pat in (r"D:\Dev\Path\NodeJS\node.exe",
                    r"C:\Users\48163\.workbuddy\binaries\node\versions\*\node.exe"):
            found = sorted(_glob.glob(pat))
            if found:
                node = found[-1]
                break
    if not node:
        details.append("node 未找到, JS 检查 SKIP")
    else:
        js_files = [f for f in ("background.js", "content.js", "shared.js",
                                "resources.js", "options.js")
                    if os.path.exists(os.path.join(ext_dir, f))]
        bad = []
        for f in js_files:
            rr = subprocess.run([node, "--check", os.path.join(ext_dir, f)],
                                capture_output=True, text=True, timeout=60)
            if rr.returncode != 0:
                bad.append(f)
        syntax_ok = not bad
        details.append("js_syntax=%s%s"
                       % (syntax_ok, ("(bad:%s)" % bad) if bad else ""))
        ok = ok and syntax_ok

        test_file = os.path.join(ext_dir, "tests", "shared.test.js")
        if os.path.exists(test_file):
            rr = subprocess.run([node, "--test", test_file],
                                capture_output=True, text=True, timeout=120,
                                cwd=ext_dir, encoding="utf-8", errors="replace")
            unit_ok = (rr.returncode == 0)
            m = re.search(r"# pass (\d+)", rr.stdout or "")
            npass = m.group(1) if m else "?"
            details.append("shared_unit=%s(%s)"
                           % ("pass" if unit_ok else "FAIL", npass))
            ok = ok and unit_ok

    record("浏览器扩展静态检查（manifest/JS/单测）", ok, " ".join(details))


def test_direct_proxy():
    print("=== 测试 17：强制直连（proxy=direct 忽略环境变量代理） ===")
    # 用干净的子进程：环境变量里埋一个不可用的代理，验证
    #   1) proxy="direct" 能正常下载（忽略环境变量）
    #   2) 不指定 proxy 访问**回环地址**时也直连（本机/内网永不交给代理）
    #   3) 不指定 proxy 访问**外部地址**时仍会走环境变量代理（陷阱本身有效）
    code = (
        "import sys, urllib.request\n"
        "sys.path.insert(0, r'%s')\n"
        "from fetchdock.downloader import http_open\n"
        "url = 'http://127.0.0.1:%d/g1.bin'\n"
        "req = urllib.request.Request(url, headers={'Range': 'bytes=0-0'})\n"
        "try:\n"
        "    with http_open(req, timeout=8, proxy='direct') as r:\n"
        "        print('direct', len(r.read(1)))\n"
        "except Exception as e:\n"
        "    print('direct_err', type(e).__name__)\n"
        "req2 = urllib.request.Request(url, headers={'Range': 'bytes=0-0'})\n"
        "try:\n"
        "    with http_open(req2, timeout=5) as r:\n"
        "        print('loopback_ok', len(r.read(1)))\n"
        "except Exception:\n"
        "    print('loopback_blocked')\n"
        "req3 = urllib.request.Request('http://93.184.216.34/x')\n"
        "try:\n"
        "    with http_open(req3, timeout=3) as r:\n"
        "        print('external_reached')\n"
        "except Exception:\n"
        "    print('external_blocked')\n"
    ) % (HERE, CPORT)
    env = dict(os.environ,
               http_proxy="http://127.0.0.1:1",
               https_proxy="http://127.0.0.1:1",
               HTTP_PROXY="http://127.0.0.1:1",
               HTTPS_PROXY="http://127.0.0.1:1")
    try:
        r = subprocess.run([PY, "-c", code], capture_output=True,
                           text=True, timeout=90, env=env,
                           cwd=HERE, encoding="utf-8", errors="replace")
        out = r.stdout or ""
        direct_ok = ("direct 1" in out)
        loopback_ok = ("loopback_ok 1" in out)
        trap_ok = ("external_blocked" in out)
        ok = direct_ok and loopback_ok and trap_ok
        record("强制直连（proxy=direct）", ok,
               "direct可下载=%s 回环自动直连=%s 外部仍走代理=%s"
               % (direct_ok, loopback_ok, trap_ok))
    except Exception as e:
        record("强制直连（proxy=direct）", False, "子进程失败: %r" % e)


def main():
    print("多线程下载器 冒烟测试 | Python:", PY)
    print("工作目录:", WORKDIR)
    print()
    test_multithread()
    test_resume()
    test_proxy_negative()
    test_proxy_positive()
    test_gui_queue()
    test_http_auto_refresh()
    test_http_refresh_mismatch()
    test_hls_refresh()
    test_dash_refresh()
    test_resume_after_expiry()
    test_degrade()
    test_gui_expired_flow()
    test_iso8601()
    test_bridge()
    test_gui_bridge()
    test_gui_bridge_control()
    test_gui_aria2_rpc()
    test_ext_static()
    test_direct_proxy()
    print()
    print("===== 汇总 =====")
    npass = sum(1 for _, ok, _ in RESULTS if ok)
    for name, ok, detail in RESULTS:
        print(("  PASS  " if ok else "  FAIL  ") + name)
    print("合计 %d 项：PASS %d / FAIL %d" % (len(RESULTS), npass, len(RESULTS) - npass))

    content_srv.shutdown()
    proxy_srv.shutdown()
    expiry_srv.shutdown()
    hls_srv.shutdown()
    dash_srv.shutdown()
    ignore_srv.shutdown()
    shutil.rmtree(WORKDIR, ignore_errors=True)
    print("临时目录已清理")
    return 0 if npass == len(RESULTS) else 1


if __name__ == "__main__":
    sys.exit(main())
