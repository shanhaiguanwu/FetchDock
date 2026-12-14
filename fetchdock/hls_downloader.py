# -*- coding: utf-8 -*-
"""
HLS (m3u8) 流下载模块
====================
- 解析主播放列表（Master Playlist）并选择最高码率媒体流
- 解析媒体播放列表（Media Playlist），下载全部 TS 分片
- 支持 AES-128 加密解密（EXT-X-KEY METHOD=AES-128）
    * 需要 pycryptodome（pip install pycryptodome），缺失时给出明确提示
- 地址过期自动续链：分片地址过期自动刷新播放列表重试；
  播放列表本身过期时，可配置续链命令（refresh 回调）换新地址
- 合并：全部 TS 分片拼接为 .ts 文件；
    若检测到系统 ffmpeg，则自动转封装为 .mp4（-c copy，不重新编码）；
    否则仅输出 .ts 文件并提示安装 ffmpeg。

依赖：标准库 + 可选 pycryptodome
"""

import os
import re
import sys
import time
import shutil
import struct
import tempfile
import threading
import subprocess
import urllib.parse
import urllib.request
from .diagnostics import failure_kind
from .transfer import redact_log

from .downloader import (DEFAULT_UA, SOCKET_TIMEOUT, CancelledError, FragmentSlots,
                        sanitize_filename, http_open, unique_filename,
                        UrlExpiredError, is_expiry_error, run_refresh_hook)

try:
    from Crypto.Cipher import AES
    HAS_CRYPTO = True
except ImportError:
    HAS_CRYPTO = False

KEY_METHOD_RE = re.compile(r'#EXT-X-KEY:METHOD=([^,\r\n]+)(?:,.*?URI="([^"]*)")?(?:,.*?IV=([^,\r\n]+))?')
SEGMENT_RE = re.compile(r'^([^#\s].*)$', re.MULTILINE)
MEDIA_SEQ_RE = re.compile(r'#EXT-X-MEDIA-SEQUENCE:(\d+)')
VARIANT_RE = re.compile(
    r'#EXT-X-STREAM-INF:.*?BANDWIDTH=(\d+).*?\r?\n([^\r\n]+)')


def detect_ffmpeg():
    """检测系统是否安装 ffmpeg，返回可执行文件路径或 None。"""
    return shutil.which("ffmpeg")


class HlsDownloader:
    """
    HLS 下载任务（异步，start() 后内部线程执行）。

    状态：idle/probing/running/merging/done/error/cancelled
    """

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
        self._cancel_evt = threading.Event()
        self._pause_evt = threading.Event()
        self._pause_evt.set()
        self._worker = None
        self._lock = threading.Lock()
        self._media_url = url        # 媒体播放列表地址（分片相对路径基于它解析）
        self._key_cache = {}         # AES 密钥缓存（避免同一密钥反复请求）
        self._downloaded = 0
        self._total = None          # 分片总字节数（估算）
        self._speed = 0.0
        self._last_time = time.time()
        self._last_bytes = 0
        self._segment_count = 0
        self._segment_done = 0

    # -------------------- 对外接口 --------------------

    def set_thread_limit(self, limit):
        self.max_workers = max(1, int(limit))
        self._fragment_slots.set_limit(self.max_workers)

    def start(self):
        os.makedirs(self.output_dir, exist_ok=True)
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
            return ([("HLS", self._segment_done, self._segment_count, "片")]
                    if self._segment_count else [])

    def get_stats(self):
        now = time.time()
        with self._lock:
            d = self._downloaded
            t = self._total
        if now - self._last_time >= 0.5:
            self._speed = (d - self._last_bytes) / (now - self._last_time)
            self._last_bytes = d
            self._last_time = now
        progress = min(1.0, d / t) if t else 0.0
        eta = ((t - d) / self._speed) if (self._speed > 0 and t and d < t) else None
        return {"state": self.state, "filename": self.filename, "url": self.url,
                "downloaded": d, "total": t, "progress": progress,
                "speed": self._speed, "eta": eta, "error": self.error,
                "final_path": self.final_path}

    # -------------------- 内部 --------------------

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

    def _fetch_text(self, url, referer=None):
        """下载文本（m3u8/mpd/key 等）。"""
        headers = {"User-Agent": DEFAULT_UA, "Accept": "*/*"}
        if referer:
            headers["Referer"] = referer
        headers.update(self.extra_headers)
        req = urllib.request.Request(url, headers=headers)
        with http_open(req, proxy=self.proxy) as resp:
            return resp.read().decode("utf-8", "replace")

    def _resolve(self, base_url, ref):
        """把播放列表里的相对 URL 解析为绝对 URL。"""
        return urllib.parse.urljoin(base_url, ref)

    def _check_cancel(self):
        if self._cancel_evt.is_set():
            raise CancelledError()
        self._pause_evt.wait()

    # -------------------- 主流程 --------------------

    def _run(self):
        try:
            self._set_state("probing")
            self._log("解析播放列表: %s" % self.url)
            segments, key_info, media_seq, media_url = self._load_playlist_with_expiry()
            self._media_url = media_url
            if not self.filename:
                base = os.path.splitext(os.path.basename(urllib.parse.urlparse(self.url).path))[0]
                self.filename = unique_filename(self.output_dir, (base or "hls_download") + ".mp4")
            self._set_state("running")

            # 估算总量（HEAD 探测每个分片太慢，用首个分片长度估算）
            try:
                first = self._fetch_segment(self._resolve(self._media_url, segments[0]),
                                            key_info, media_seq, 0, dry=True)
                est = len(first) * len(segments)
                with self._lock:
                    self._total = est
            except CancelledError:
                raise
            except Exception as e:
                self._log("首个分片预取失败（不影响下载，继续）: %s" % e)

            merged_ts = self._download_all(segments, key_info, media_seq)
            if self._cancel_evt.is_set():
                raise CancelledError()

            self._set_state("merging")
            ffmpeg = detect_ffmpeg()
            if ffmpeg:
                out = os.path.join(self.output_dir, self.filename)
                self._run_ffmpeg(ffmpeg, merged_ts, out)
                self.final_path = out
                self._log("ffmpeg 转封装完成: %s" % out)
            else:
                # 无 ffmpeg：保留 TS 拼接文件，文件名改为 .ts
                ts_out = os.path.splitext(self.filename)[0] + ".ts"
                os.replace(merged_ts, os.path.join(self.output_dir, ts_out))
                self.final_path = os.path.join(self.output_dir, ts_out)
                self._log("未检测到 ffmpeg，已输出 TS 拼接文件: %s"
                          % os.path.join(self.output_dir, ts_out))
                self._log("提示：安装 ffmpeg 后可转封装为 MP4")
            self._set_state("done")
        except CancelledError:
            self._log("已取消")
            self._set_state("cancelled")
        except Exception as e:
            self.failure_kind = failure_kind(e)
            self.error = str(e)
            if is_expiry_error(e):
                self._set_state("expired")
                self._log("HLS 源地址已过期: %s（可提供新地址后继续）" % e)
            else:
                self._set_state("error")
                self._log("HLS 下载失败: %s" % e)

    # -------------------- 解析 --------------------

    def _pick_variant(self, master_text):
        """从主播放列表选择 BANDWIDTH 最高的变体 URL。"""
        best_url, best_bw = None, -1
        for m in VARIANT_RE.finditer(master_text):
            bw = int(m.group(1))
            u = m.group(2).strip()
            if bw > best_bw:
                best_bw, best_url = bw, u
        if not best_url:
            raise ValueError("主播放列表中没有可用的媒体流")
        return best_url

    def _parse_media_playlist(self, text):
        """解析媒体播放列表，返回 (分段URL列表, key信息dict|None, media_seq)。"""
        lines = text.splitlines()
        segments = []
        key_info = None
        media_seq = 0
        for line in lines:
            line = line.strip()
            if not line:
                continue
            if line.startswith("#EXT-X-MEDIA-SEQUENCE"):
                m = MEDIA_SEQ_RE.search(line)
                if m:
                    media_seq = int(m.group(1))
            elif line.startswith("#EXT-X-KEY"):
                m = KEY_METHOD_RE.search(line)
                if m:
                    method = m.group(1)
                    if method == "AES-128":
                        key_uri = m.group(2)
                        iv_hex = m.group(3)
                        key_info = {"uri": key_uri, "iv_hex": iv_hex, "method": "AES-128"}
                    elif method == "NONE":
                        key_info = None
                    else:
                        self._log("不支持的加密方式 %s，按未加密处理" % method)
                        key_info = None
            elif not line.startswith("#"):
                segments.append(line)
        return segments, key_info, media_seq

    def _load_playlist(self):
        """拉取主/媒体播放列表，返回 (分片URL列表, key信息, media_seq, 媒体列表地址)。"""
        text = self._fetch_text(self.url)
        media_url = self.url
        if "#EXT-X-STREAM-INF" in text:
            variant_url = self._pick_variant(text)
            self._log("选择最高码率媒体流: %s" % variant_url)
            media_url = self._resolve(self.url, variant_url)
            text = self._fetch_text(media_url)
        segments, key_info, media_seq = self._parse_media_playlist(text)
        if not segments:
            raise ValueError("播放列表中未找到任何分片")
        return segments, key_info, media_seq, media_url

    def _load_playlist_with_expiry(self):
        """拉取播放列表；若因链接过期失败且配置了续链命令，换新地址后重试一次。"""
        try:
            return self._load_playlist()
        except Exception as e:
            if not is_expiry_error(e):
                raise
            new_url = run_refresh_hook(self._refresh_hook, self.url, self._log)
            if not new_url:
                raise UrlExpiredError("播放列表地址已过期或失效（%s）" % e)
            self._log("播放列表地址疑似过期，已通过续链获取新地址: %s" % new_url)
            self.url = new_url
            return self._load_playlist()

    # -------------------- 密钥与解密 --------------------

    def _get_key(self, playlist_url, key_info):
        """获取 AES-128 密钥字节（同一密钥只下载一次）。"""
        key_url = self._resolve(playlist_url, key_info["uri"])
        with self._lock:
            cached = self._key_cache.get(key_url)
        if cached is not None:
            return cached
        self._log("下载 AES 密钥: %s" % key_url)
        key_headers = {"User-Agent": DEFAULT_UA}
        key_headers.update(self.extra_headers)
        req = urllib.request.Request(key_url, headers=key_headers)
        with http_open(req, proxy=self.proxy) as resp:
            data = resp.read()
        with self._lock:
            self._key_cache[key_url] = data
        return data

    def _segment_iv(self, key_info, seq):
        """构造分片 IV：优先使用 EXT-X-KEY 中的 IV，否则用分片序号。"""
        if key_info and key_info.get("iv_hex"):
            try:
                return bytes.fromhex(key_info["iv_hex"])
            except ValueError:
                pass
        return struct.pack(">QQ", 0, seq)   # 96 位序号 IV（高 32 位 0）

    def _decrypt_aes128(self, data, key, iv):
        """AES-128-CBC 解密并去除 PKCS7 填充。"""
        if not HAS_CRYPTO:
            raise RuntimeError(
                "需要 pycryptodome 支持 AES-128 解密，请执行: pip install pycryptodome")
        cipher = AES.new(key, AES.MODE_CBC, iv)
        plain = cipher.decrypt(data)
        pad = plain[-1] if plain else 0
        if 1 <= pad <= 16:
            plain = plain[:-pad]
        return plain

    # -------------------- 分片下载 --------------------

    def _fetch_segment(self, seg_url, key_info, seq, num, dry=False):
        """下载（可选解密）单个 TS 分片；dry=True 时仅取数据用于估算大小。"""
        seg_headers = {"User-Agent": DEFAULT_UA}
        seg_headers.update(self.extra_headers)
        req = urllib.request.Request(seg_url, headers=seg_headers)
        with http_open(req, proxy=self.proxy) as resp:
            data = resp.read()
        if key_info and key_info.get("method") == "AES-128":
            key = self._get_key(self._media_url, key_info)
            iv = self._segment_iv(key_info, seq + num)
            data = self._decrypt_aes128(data, key, iv)
        if not dry:
            with self._lock:
                self._downloaded += len(data)
                self._segment_done += 1
        return data

    def _download_all(self, segments, key_info, media_seq):
        """并发下载全部分片并拼接为临时 TS 文件。

        若分片下载失败（常见于签名地址过期），自动刷新播放列表获取新
        地址后重试失败的分片；播放列表本身过期时可走续链命令换新地址。
        """
        tmp_dir = self.output_dir
        n = len(segments)
        with self._lock:
            self._segment_count = n
            self._segment_done = 0
        results = [None] * n
        refreshes = 0

        while True:
            pending = [i for i in range(n)
                       if results[i] is None
                       or (isinstance(results[i], tuple) and results[i][0] == "ERR")]
            if not pending:
                break
            def work(i):
                try:
                    self._fragment_slots.acquire()
                    self._check_cancel()
                    seg_url = self._resolve(self._media_url, segments[i])
                    data, last_err = None, None
                    for attempt in range(3):  # 分片偶发超时重试（最多 3 次，退避）
                        try:
                            data = self._fetch_segment(seg_url, key_info, media_seq, i)
                            break
                        except Exception as e:
                            last_err = e
                            if attempt < 2:
                                time.sleep(1.0 * (attempt + 1))
                    if data is None:
                        raise last_err or IOError("分片 %d 下载失败" % i)
                    results[i] = data
                except Exception as e:
                    results[i] = ("ERR", str(e))
                finally:
                    self._fragment_slots.release()

            workers = [threading.Thread(target=work, args=(i,), daemon=True)
                       for i in pending]
            for w in workers:
                w.start()
            for w in workers:
                w.join()

            if self._cancel_evt.is_set():
                raise CancelledError()

            failed = [i for i in range(n)
                      if isinstance(results[i], tuple) and results[i][0] == "ERR"]
            if not failed:
                break
            if refreshes >= 5:
                raise IOError("有 %d 个分片下载失败（已尝试刷新播放列表 %d 次）: 分片序号 %s"
                              % (len(failed), refreshes, failed[:5]))
            refreshes += 1
            self._log("检测到 %d 个分片下载失败，尝试刷新播放列表获取新地址（第 %d 次）..."
                      % (len(failed), refreshes))
            try:
                new_segments, new_key, new_seq, new_media = self._load_playlist_with_expiry()
            except UrlExpiredError:
                raise
            except Exception as e:
                raise IOError("刷新播放列表失败: %s" % e)
            if len(new_segments) != n:
                raise IOError("播放列表已变化（分片数 %d -> %d），为避免文件损坏已停止；"
                              "请重新下载。" % (n, len(new_segments)))
            if new_seq != media_seq:
                raise IOError("播放列表序号变化（%s -> %s），可能不是同一内容的点播流；"
                              "请重新下载。" % (media_seq, new_seq))
            segments = new_segments
            key_info = new_key
            self._media_url = new_media
            self._log("已获取新的分片地址，继续下载剩余 %d 个分片" % len(failed))

        descriptor, merged_path = tempfile.mkstemp(prefix=".hls_merge_", suffix=".ts", dir=tmp_dir)
        with os.fdopen(descriptor, "wb") as out:
            for i, r in enumerate(results):
                if r is None:
                    raise IOError("分片 %d 未返回数据" % i)
                if isinstance(r, tuple) and r[0] == "ERR":
                    raise IOError("分片 %d 下载失败: %s" % (i, r[1]))
                out.write(r)
                self._check_cancel()
        return merged_path

    # -------------------- ffmpeg --------------------

    def _run_ffmpeg(self, ffmpeg, in_path, out_path):
        """ffmpeg -c copy 转封装（不重新编码，速度快质量无损）。"""
        cmd = [ffmpeg, "-y", "-i", in_path, "-c", "copy", "-bsf:a", "aac_adtstoasc", out_path]
        self._log("运行 ffmpeg: %s" % " ".join(cmd))
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=1800)
        if proc.returncode != 0:
            # 部分播放器/TS 需要 adtstoasc，去掉该滤镜重试一次
            cmd2 = [ffmpeg, "-y", "-i", in_path, "-c", "copy", out_path]
            proc2 = subprocess.run(cmd2, capture_output=True, text=True, timeout=1800)
            if proc2.returncode != 0:
                raise RuntimeError("ffmpeg 转封装失败: %s" % (proc2.stderr[-500:] or "unknown"))
        try:
            os.remove(in_path)
        except OSError:
            pass
