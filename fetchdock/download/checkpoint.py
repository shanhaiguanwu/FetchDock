"""Checkpoint metadata, resume recovery and cleanup helpers for DownloadTask."""
import json
import os
import time

from .net import hf_source_url, valid_download_url

META_SUFFIX = ".tdm.json"       # 断点续传元数据后缀
PART_SUFFIX = ".part"           # 旧版分片文件后缀（最终名 + .part.N），仅用于迁移
DATA_SUFFIX = ".tdm.part"       # 单一数据文件：所有分片按偏移写入其中
META_VERSION = 3                # 单文件偏移写入，进度仅在数据同步后提交


def checkpoint_bytes(task):
    """换源时会丢弃的已知进度，含还未进入分段下载的恢复记录。"""
    with task._lock:
        return max(task._resume_bytes + task._downloaded, sum(task._segment_downloaded.values()))


def data_path(task):
    """单一数据文件路径：所有分片按偏移写入其中，完成后重命名为目标文件。"""
    return task.final_path + DATA_SUFFIX


def legacy_parts(task):
    """旧版（<=2.0.4）遗留的 .part.N 分片路径，按分片序号排序。"""
    if not task.final_path:
        return []
    prefix = os.path.basename(task.final_path) + PART_SUFFIX + "."
    found = []
    try:
        for f in os.listdir(task.output_dir):
            if f.startswith(prefix) and f[len(prefix):].isdigit():
                found.append((int(f[len(prefix):]), os.path.join(task.output_dir, f)))
    except OSError:
        return []
    return [path for _idx, path in sorted(found)]


def has_parts(task):
    """是否已有可续传的数据（新数据文件或旧版分片）。"""
    if not task.final_path:
        return False
    if os.path.exists(task._data_path()):
        return True
    return bool(task._legacy_parts())


def meta_path(task):
    return task.final_path + META_SUFFIX


def save_meta(task, segments=None):
    """写入断点续传元数据。"""
    if not task.final_path:
        # 目标文件名尚未确定（探测/续链阶段）：暂不落盘，稍后 _plan 会写入
        return False
    meta = {
        "url": task.url,
        "filename": task.filename,
        "total": task.total,
        "threads": task.thread_limit if task._use_range else 1,
        "use_range": task._use_range,
        "degraded": task._degraded,
        "etag": getattr(task, "_etag", None),
        "source_url": task.source_url,
        "created": time.time(),
    }
    layout = task._segments if segments is None else segments
    if task._use_range and layout:
        meta["segments"] = layout
        # 各区间的已完成字节数：单文件偏移写入无法从文件大小推断，必须显式记录
        meta["downloaded"] = {str(idx): int(task._segment_downloaded.get(idx, 0))
                              for idx, _s, _e in layout}
        meta["format"] = META_VERSION
    tmp = task._meta_path() + ".tmp"
    try:
        if any(meta.get("downloaded", {}).values()):
            with open(task._data_path(), "r+b", buffering=0) as data:
                os.fsync(data.fileno())
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(meta, f)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, task._meta_path())
        return True
    except Exception as e:
        if segments is None:
            task._log("写元数据失败: %s" % e)
        return False


def load_meta(task):
    """先读取旧文件基准，换址后仍须用它校验，而不是丢弃断点身份。"""
    try:
        with open(task._meta_path(), "r", encoding="utf-8") as f:
            m = json.load(f)
    except Exception:
        return None
    if not isinstance(m, dict) or m.get("filename") != task.filename:
        return None
    return m


def restore_resume_identity(task, meta, min_threads, max_threads):
    if not meta or not task._has_parts():
        return
    task.total = meta.get("total")
    task._etag = meta.get("etag")
    task.threads = max(min_threads, min(int(meta.get("threads", task.threads)), max_threads))
    task._use_range = bool(meta.get("use_range", True))
    if "segments" in meta:
        task._restore_segment_layout(meta["segments"])
    elif task._use_range and type(task.total) is int and task.total > 0:
        # 旧元数据可能没有布局：按记录的线程数重建默认布局，进度表才能对上区间
        task._segments = task._default_layout(task.threads)
    else:
        task._segments = [(0, None, None)]
    # 旧版进度可能先于数据缓冲写入。保留区间和身份，但重新下载无法验证的字节。
    data = task._data_path()
    if meta.get("format") == META_VERSION and os.path.isfile(data):
        task._restore_progress(meta.get("downloaded"))
        size = os.path.getsize(data)
        for idx, start, _end in task._segments:
            task._segment_downloaded[idx] = min(task._segment_downloaded[idx], max(0, size - (start or 0)))
    else:
        task._restore_progress(None)
    source = meta.get("source_url")
    if not task.source_url:
        task.source_url = (hf_source_url(source or meta.get("url")) or
                           (source if valid_download_url(source) else None))


def default_layout(task, threads=None):
    threads = task.thread_limit if threads is None else threads
    chunk = (task.total + threads - 1) // threads
    return [(idx, start, min(start + chunk, task.total) - 1)
            for idx, start in enumerate(range(0, task.total, chunk))]


def restore_progress(task, downloaded):
    """从元数据恢复各区间进度；缺失或越界的值夹到 [0, 区间长度]。"""
    task._segment_downloaded = {}
    downloaded = downloaded if isinstance(downloaded, dict) else {}
    for idx, start, end in task._segments:
        length = (end - start + 1) if end is not None else None
        try:
            value = int(downloaded.get(str(idx), 0))
        except (TypeError, ValueError, OverflowError):
            value = 0
        value = max(0, value)
        if length is not None:
            value = min(value, length)
        task._segment_downloaded[idx] = value


def restore_segment_layout(task, layout):
    invalid = "断点分片布局无效，已保留现有分片"
    if not task._use_range or type(task.total) is not int or not isinstance(layout, list):
        raise IOError(invalid)
    next_start = 0
    ids = set()
    segments = []
    for segment in layout:
        if (not isinstance(segment, list) or len(segment) != 3
                or any(type(value) is not int for value in segment)):
            raise IOError(invalid)
        idx, start, end = segment
        if idx < 0 or idx in ids or start != next_start or not start <= end < task.total:
            raise IOError(invalid)
        ids.add(idx)
        next_start = end + 1
        segments.append((idx, start, end))
    if not segments or next_start != task.total:
        raise IOError(invalid)
    task._segments = segments


def cleanup(task, *, strict=False):
    """删除数据文件、旧版分片、元数据与合并临时文件。"""
    if not task.final_path:
        return
    candidates = [task._data_path(), task._meta_path(), task._meta_path() + ".tmp",
                  task.final_path + ".tdm.tmp"] + task._legacy_parts()
    for path in candidates:
        try:
            os.remove(path)
        except FileNotFoundError:
            pass
        except OSError:
            if strict:
                raise

