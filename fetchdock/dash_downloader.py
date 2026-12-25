# -*- coding: utf-8 -*-
"""
DASH (MPD) 流下载模块
=====================
- 解析 MPD（xml.etree.ElementTree，标准库）
- 挑选最高码率视频轨与音频轨（Representation）
- 支持 SegmentTemplate（$Number$ / $Time$ / $RepresentationID$）
- 下载 init 段 + 分片，拼接为视频/音频原始流
- 检测到 ffmpeg 时自动 mux 为 .mp4（-c copy）；否则保留轨道文件并提示
- 加密内容（ContentProtection / cenc）明确提示暂不支持
- 地址过期自动续链：分片地址过期自动刷新 MPD 重试；
  MPD 本身过期时可配置续链命令（refresh 回调）换新地址

依赖：标准库 + 可选 ffmpeg（系统命令）
"""

import os
import re
import math
import time
import threading
import subprocess
import urllib.parse
import urllib.request
from .diagnostics import failure_kind
from .paths import detect_ffmpeg
from .transfer import redact_log
import xml.etree.ElementTree as ET

from .downloader import (DEFAULT_UA, SOCKET_TIMEOUT, CancelledError, FragmentSlots,
                        unique_filename, DownloadTask, http_open,
                        UrlExpiredError, is_expiry_error, run_refresh_hook)

NS = "urn:mpeg:dash:schema:mpd:2011"


def local_name(tag):
    """去除 XML 命名空间前缀取本地标签名。"""
    return tag.rsplit("}", 1)[-1]


class DashDownloader:
    """DASH 下载任务（异步执行）。"""

    def __init__(self, url, output_dir, filename=None, max_workers=8,
                 on_log=None, on_state=None, proxy=None, refresh=None,
                 extra_headers=None):
        self.url = url
        self.output_dir = output_dir
        self.filename = filename or ""
        self.max_workers = max(1, int(max_workers))
        self._fragment_slots = FragmentSlots(self.max_workers)
        self.proxy = (proxy or "").strip() or None
        self.extra_headers = dict(extra_headers or {})
        self._refresh_hook = refresh
        self._on_log = on_log
        self._on_state = on_state
        self.state = "idle"
        self.error = None
        self.failure_kind = None
        self.final_path = None
        self.output_files = ()
        self._cancel_evt = threading.Event()
        self._pause_evt = threading.Event()
        self._pause_evt.set()
        self._worker = None
        self._lock = threading.Lock()
        self._downloaded = 0
        self._total = None
        self._speed = 0.0
        self._last_time = time.time()
        self._last_bytes = 0
        self._segment_counts = {}
        self._track_tasks = {}

    # -------------------- 对外接口 --------------------

    def set_thread_limit(self, limit):
        with self._lock:
            self.max_workers = max(1, int(limit))
            self._fragment_slots.set_limit(self.max_workers)
            for task in self._track_tasks.values():
                task.set_thread_limit(self.max_workers)

    def start(self):
        os.makedirs(self.output_dir, exist_ok=True)
        self._pause_evt.set()
        self._cancel_evt.clear()
        self._worker = threading.Thread(target=self._run, daemon=True)
        self._worker.start()

    def pause(self):
        if self.state in ("running", "probing"):
            self._set_state("paused")
            self._pause_evt.clear()

    def resume(self):
        if self.state == "paused":
            self._pause_evt.set()
            # 从任务列表恢复时没有旧的工作线程，需要重新创建下载流程。
            if self._worker is None or not self._worker.is_alive():
                self._cancel_evt.clear()
                self.error = None
                self.start()
            else:
                self._set_state("running")
        elif self.state in ("error", "expired"):
            self._cancel_evt.clear()
            self.error = None
            self.start()

    def cancel(self):
        self._cancel_evt.set()
        self._pause_evt.set()
        self._set_state("cancelled")

    def get_segments(self):
        with self._lock:
            counts = [(kind, tuple(count)) for kind, count in self._segment_counts.items()]
            tracks = list(self._track_tasks.items())
        names = {"video": "视频", "audio": "音频"}
        result = [(names[kind], done, total, "片") for kind, (done, total) in counts]
        for kind, task in tracks:
            result.extend((names[kind] + name, done, total, unit)
                          for name, done, total, unit in task.get_segments())
        return result

    def get_stats(self):
        now = time.time()
        with self._lock:
            d, t = self._downloaded, self._total
        if now - self._last_time >= 0.5:
            self._speed = (d - self._last_bytes) / (now - self._last_time)
            self._last_bytes, self._last_time = d, now
        progress = min(1.0, d / t) if t else 0.0
        eta = ((t - d) / self._speed) if (self._speed > 0 and t and d < t) else None
        return {"state": self.state, "filename": self.filename, "url": self.url,
                "downloaded": d, "total": t, "progress": progress,
                "speed": self._speed, "eta": eta, "error": self.error,
                "final_path": self.final_path}

    # -------------------- 内部工具 --------------------

    def _log(self, msg):
        if self._on_log:
            try:
                self._on_log("[%s] %s" % (time.strftime("%H:%M:%S"), redact_log(msg, self.extra_headers)))
            except Exception:
                pass

    def _set_state(self, s):
        self.state = s
        if self._on_state:
            try:
                self._on_state(s)
            except Exception:
                pass

    def _check_cancel(self):
        if self._cancel_evt.is_set():
            raise CancelledError()
        self._pause_evt.wait()

    def _fetch_binary(self, url):
        h = {"User-Agent": DEFAULT_UA}
        h.update(self.extra_headers)
        req = urllib.request.Request(url, headers=h)
        with http_open(req, proxy=self.proxy) as resp:
            return resp.read()

    def _fetch_text(self, url):
        h = {"User-Agent": DEFAULT_UA}
        h.update(self.extra_headers)
        req = urllib.request.Request(url, headers=h)
        with http_open(req, proxy=self.proxy) as resp:
            return resp.read().decode("utf-8", "replace")

    def _resolve(self, base, ref):
        return urllib.parse.urljoin(base, ref)

    def _load_mpd(self):
        """拉取并解析 MPD，返回根节点（同时刷新 parent_map）。"""
        text = self._fetch_text(self.url)
        try:
            root = ET.fromstring(text)
        except ET.ParseError as e:
            raise ValueError("MPD 解析失败: %s" % e)
        self._parent_map = {c: p for p in root.iter() for c in p}
        return root

    def _load_mpd_with_expiry(self):
        """拉取 MPD；若因链接过期失败且配置了续链命令，换新地址后重试一次。"""
        try:
            return self._load_mpd()
        except Exception as e:
            if not is_expiry_error(e):
                raise
            new_url = run_refresh_hook(self._refresh_hook, self.url, self._log)
            if not new_url:
                raise UrlExpiredError("MPD 地址已过期或失效（%s）" % e)
            self._log("MPD 地址疑似过期，已通过续链获取新地址: %s" % new_url)
            self.url = new_url
            return self._load_mpd()

    def _iso8601_sec(self, s):
        m = re.match(r"PT(?:(\d+)H)?(?:(\d+)M)?(?:(\d+(?:\.\d+)?)S)?", s or "")
        if not m:
            return None
        return float(m.group(1) or 0) * 3600 + float(m.group(2) or 0) * 60 + float(m.group(3) or 0)

    # -------------------- 主流程 --------------------

    def _run(self):
        try:
            with self._lock:
                self._segment_counts = {}
                self._track_tasks = {}
            self._set_state("probing")
            self._log("解析 MPD: %s" % self.url)
            root = self._load_mpd_with_expiry()
            self._check_encryption(root)

            video = self._pick_track(root, "video")
            audio = self._pick_track(root, "audio")
            if video is None and audio is None:
                raise ValueError("MPD 中未找到视频/音频轨道")

            if not self.filename:
                base = os.path.splitext(os.path.basename(urllib.parse.urlparse(self.url).path))[0]
                self.filename = unique_filename(self.output_dir, (base or "dash_download") + ".mp4")
            self._set_state("running")

            temps, total_est = [], 0
            if video:
                vf, n = self._download_track(root, video, "video")
                temps.append(vf)
                total_est += n
            if audio:
                af, n = self._download_track(root, audio, "audio")
                temps.append(af)
                total_est += n
            with self._lock:
                self._total = total_est
            if self._cancel_evt.is_set():
                raise CancelledError()

            self._set_state("merging")
            ffmpeg = detect_ffmpeg()
            if ffmpeg and temps:
                out = os.path.join(self.output_dir, self.filename)
                self._mux(ffmpeg, temps, out)
                self.final_path = out
                self._log("ffmpeg 合成完成: %s" % out)
            else:
                kept = []
                for i, tf in enumerate(temps):
                    role = "video" if i == 0 else "audio"
                    dest = os.path.join(self.output_dir, "dash_%s_%s" % (role, os.path.basename(tf)))
                    os.replace(tf, dest)
                    kept.append(dest)
                self.output_files = tuple(kept)
                self.final_path = " + ".join(kept)
                self._log("未检测到 ffmpeg，已保留音视频轨道: %s" % "、".join(kept))
                self._log("提示：安装 ffmpeg 后执行 ffmpeg -y -i video -i audio -c copy out.mp4")
            self._set_state("done")
        except CancelledError:
            self._log("已取消")
            self._set_state("cancelled")
        except Exception as e:
            self.failure_kind = failure_kind(e)
            self.error = str(e)
            if is_expiry_error(e):
                self._set_state("expired")
                self._log("DASH 源地址已过期: %s（可提供新地址后继续）" % e)
            else:
                self._set_state("error")
                self._log("DASH 下载失败: %s" % e)

    def _check_encryption(self, root):
        for el in root.iter():
            if local_name(el.tag) != "ContentProtection":
                continue
            scheme = el.attrib.get("schemeIdUri", "")
            kid = el.attrib.get("value", "")
            if scheme != "urn:mpeg:dash:mp4protection:2011" or (kid and kid != "cenc"):
                raise ValueError(
                    "该 MPD 使用 DRM 加密（scheme=%s），本工具暂不支持加密 DASH，"
                    "建议改用浏览器扩展或专用工具" % scheme)

    # -------------------- 轨道选择 --------------------

    def _pick_track(self, root, kind):
        """选择指定类型中带宽最高的 Representation。"""
        best, best_bw = None, -1
        for aset in root.iter():
            if local_name(aset.tag) != "AdaptationSet":
                continue
            mime = aset.attrib.get("mimeType", "")
            ctype = aset.attrib.get("contentType", "")
            if kind not in mime and kind not in ctype:
                continue
            tpl = seglist = None
            for ch in aset:
                ln = local_name(ch.tag)
                if ln == "SegmentTemplate":
                    tpl = ch
                elif ln == "SegmentList":
                    seglist = ch
            for rep in aset:
                if local_name(rep.tag) != "Representation":
                    continue
                bw = int(rep.attrib.get("bandwidth", 0))
                if bw > best_bw:
                    best_bw = bw
                    rep_tpl, rep_seglist = tpl, seglist
                    for ch in rep:
                        if local_name(ch.tag) == "SegmentTemplate":
                            rep_tpl = ch
                        elif local_name(ch.tag) == "SegmentList":
                            rep_seglist = ch
                    best = {"aset": aset, "rep": rep, "template": rep_tpl, "seglist": rep_seglist}
        return best

    def _substitute(self, tpl, rep_id, num=None, time_=None, base_url=None):
        s = tpl or ""
        s = s.replace("$RepresentationID$", rep_id)
        if num is not None:
            s = re.sub(r"\$Number(?:%(\d+)d)?\$", lambda m: format(num, (m.group(1) or "") + "d"), s)
        if time_ is not None:
            s = re.sub(r"\$Time(?:%(\d+)d)?\$", lambda m: format(time_, (m.group(1) or "") + "d"), s)
        if base_url and not s.startswith("http"):
            s = self._resolve(base_url, s)
        return s

    def _segment_count(self, root, tpl):
        """由 SegmentTimeline / duration + MPD 时长估算分片数。"""
        for ch in tpl:
            if local_name(ch.tag) == "SegmentTimeline":
                n = 0
                for s in ch:
                    if local_name(s.tag) == "S":
                        n += int(s.attrib.get("r", 0)) + 1
                if n > 0:
                    return n
        dur = int(tpl.attrib.get("duration", 0))
        ts = int(tpl.attrib.get("timescale", "1"))
        if dur > 0 and ts > 0:
            for el in root.iter():
                if local_name(el.tag) == "MPD":
                    secs = self._iso8601_sec(el.attrib.get("mediaPresentationDuration"))
                    if secs:
                        return max(1, math.ceil(secs * ts / dur))
        return 0

    # -------------------- 轨道下载 --------------------


    def _download_on_demand(self, track, kind, rep_id):
        """on-demand（SegmentBase / 直接 BaseURL）型 MPD：复用多线程分段下载。"""
        rep = track["rep"]
        base_url, node = None, rep
        while node is not None:
            for el in node:
                if local_name(el.tag) == "BaseURL":
                    base_url = el.text or ""
                    break
            if base_url is not None:
                break
            node = self._parent_map.get(node)
        if base_url is None:
            raise ValueError("仅支持 SegmentTemplate / 带 BaseURL 的 MPD（%s 轨缺少模板与 BaseURL）" % kind)
        url = self._resolve(self.url, base_url)
        self._log("%s 轨（on-demand 整文件）: %s" % (kind, url))

        tmp = os.path.join(self.output_dir, ".dash_%s_%s.tmp" % (kind, rep_id))
        task = DownloadTask(
            url=url,
            output_dir=self.output_dir,
            threads=self.max_workers,
            max_rate=0,
            filename=os.path.basename(tmp),
            on_log=self._log,
            proxy=self.proxy,
            refresh=self._refresh_hook,
            extra_headers=self.extra_headers or None,
        )
        with self._lock:
            task.set_thread_limit(self.max_workers)
            self._track_tasks[kind] = task
        task.start()
        while task.state not in ("done", "error", "cancelled", "expired"):
            self._check_cancel()
            time.sleep(0.2)
        if task.state == "expired":
            raise UrlExpiredError("%s 轨 on-demand 地址已过期: %s"
                                  % (kind, task.error or "未知"))
        if task.state != "done" or not task.final_path:
            raise IOError("%s 轨 on-demand 下载失败: %s" % (kind, task.error or "未知"))
        self._log("%s 轨下载完成: %s" % (kind, url))
        return task.final_path, task.total or 0

    def _build_segment_plan(self, root, track, kind):
        """由 MPD 生成分片计划，返回 (init 地址或 None, 分片地址列表)。"""
        rep, tpl = track["rep"], track["template"]
        rep_id = rep.attrib.get("id", kind)
        if tpl is None:
            raise ValueError("内部错误：on-demand 轨道不能生成分片计划")
        seg_tpl = tpl.attrib.get("media")
        init_tpl = tpl.attrib.get("initialization")
        if not seg_tpl:
            raise ValueError("%s 轨缺少 media 模板" % kind)
        duration = int(tpl.attrib.get("duration", 0))

        n_seg = self._segment_count(root, tpl)
        if n_seg <= 0:
            raise ValueError("无法确定分片数量（MPD 缺少时长信息）")
        self._log("%s 轨: %d 个分片" % (kind, n_seg))

        seg_urls = []
        if re.search(r"\$Time(?:%\d+d)?\$", seg_tpl):
            t = 0
            timeline = None
            for ch in tpl:
                if local_name(ch.tag) == "SegmentTimeline":
                    timeline = ch
                    break
            if timeline is not None:
                for s in timeline:
                    if local_name(s.tag) != "S":
                        continue
                    t = int(s.attrib.get("t", t))
                    for _ in range(int(s.attrib.get("r", 0)) + 1):
                        seg_urls.append(self._substitute(seg_tpl, rep_id, time_=t, base_url=self.url))
                        t += int(s.attrib["d"])
            else:
                for _ in range(n_seg):
                    seg_urls.append(self._substitute(seg_tpl, rep_id, time_=t, base_url=self.url))
                    t += duration
        else:
            start = int(tpl.attrib.get("startNumber", "1"))
            for i in range(n_seg):
                seg_urls.append(self._substitute(seg_tpl, rep_id, num=start + i, base_url=self.url))
        init_url = None
        if init_tpl:
            init_url = self._substitute(init_tpl, rep_id, base_url=self.url)
        return init_url, seg_urls

    def _download_track(self, root, track, kind):
        """下载单条轨道（init + 全部分片）；分片过期时自动刷新 MPD 续传。"""
        rep = track["rep"]
        rep_id = rep.attrib.get("id", kind)
        if track["template"] is None:
            return self._download_on_demand(track, kind, rep_id)

        init_url, seg_urls = self._build_segment_plan(root, track, kind)
        n = len(seg_urls)
        with self._lock:
            self._segment_counts[kind] = [0, n]
        data_list = [None] * (n + 1)     # [0] 为 init 段
        if not init_url:
            data_list[0] = b""
        refreshes = 0

        while True:
            pending = [i for i in range(n + 1)
                       if data_list[i] is None
                       or (isinstance(data_list[i], tuple) and data_list[i][0] == "ERR")]
            if not pending:
                break
            def work(i):
                try:
                    self._fragment_slots.acquire()
                    self._check_cancel()
                    u = init_url if i == 0 else seg_urls[i - 1]
                    data = self._fetch_binary(u)
                    data_list[i] = data
                    with self._lock:
                        self._downloaded += len(data)
                        if i > 0:
                            self._segment_counts[kind][0] += 1
                    if i == 0:
                        self._log("下载 init 段: %s" % u)
                except Exception as e:
                    data_list[i] = ("ERR", str(e))
                finally:
                    self._fragment_slots.release()

            ws = [threading.Thread(target=work, args=(i,), daemon=True)
                  for i in pending]
            for w in ws:
                w.start()
            for w in ws:
                w.join()
            if self._cancel_evt.is_set():
                raise CancelledError()

            failed = [i for i in range(n + 1)
                      if isinstance(data_list[i], tuple) and data_list[i][0] == "ERR"]
            if not failed:
                break
            if refreshes >= 5:
                raise IOError("%s 轨有 %d 个分片下载失败（已刷新 MPD %d 次）"
                              % (kind, len(failed), refreshes))
            refreshes += 1
            self._log("检测到 %d 个分片下载失败，尝试刷新 MPD 获取新地址（第 %d 次）..."
                      % (len(failed), refreshes))
            try:
                root2 = self._load_mpd_with_expiry()
                self._check_encryption(root2)
                track2 = self._pick_track(root2, kind)
                if track2 is None:
                    raise ValueError("刷新后的 MPD 中未找到 %s 轨" % kind)
                new_init, new_segs = self._build_segment_plan(root2, track2, kind)
            except UrlExpiredError:
                raise
            except Exception as e:
                raise IOError("刷新 MPD 失败: %s" % e)
            if len(new_segs) != n:
                raise IOError("MPD 已变化（分片数 %d -> %d），为避免文件损坏已停止；"
                              "请重新下载。" % (n, len(new_segs)))
            if new_init != init_url:
                init_url = new_init
                data_list[0] = None if init_url else b""
            seg_urls = new_segs
            self._log("已获取新的分片地址，继续下载剩余 %d 个分片" % len(failed))

        tmp = os.path.join(self.output_dir, ".dash_%s_%s.tmp" % (kind, rep_id))
        with open(tmp, "wb") as f:
            for i, item in enumerate(data_list):
                if item is None:
                    raise IOError("%s 分片 %d 未返回数据" % (kind, i))
                if isinstance(item, tuple) and item[0] == "ERR":
                    raise IOError("%s 分片 %d 下载失败: %s" % (kind, i, item[1]))
                f.write(item)
        return tmp, sum(len(x) for x in data_list if isinstance(x, (bytes, bytearray)))

    def _mux(self, ffmpeg, inputs, out):
        cmd = [ffmpeg, "-y"]
        for i in inputs:
            cmd += ["-i", i]
        cmd += ["-c", "copy", out]
        self._log("运行 ffmpeg: %s" % " ".join(cmd))
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=1800)
        if proc.returncode != 0:
            raise RuntimeError("ffmpeg 合成失败: %s" % (proc.stderr[-500:] or "unknown"))
        for i in inputs:
            try:
                os.remove(i)
            except OSError:
                pass
