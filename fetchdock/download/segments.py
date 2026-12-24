"""Segment planning, preallocation, legacy migration and dynamic splitting for DownloadTask."""
import os
import shutil


def plan(task):
    """保留恢复的区间，否则为新旧任务生成初始区间；预分配数据文件。"""
    if not task._use_range or not task.total:
        task._segments = [(0, None, None)]
    elif not task._segments:
        task._segments = task._default_layout()
    task._restore_progress({str(k): v for k, v in task._segment_downloaded.items()})
    task._preallocate()
    migrated = task._migrate_legacy_parts() if task._use_range else []
    if not task._save_meta():
        raise IOError("无法保存分片布局，已保留现有分片")
    for path in migrated:
        try:
            os.remove(path)
        except OSError:
            pass


def preallocate(task, opener):
    """预检数据文件还需扩展的大小，保留已有分片空间。"""
    if not task.total:
        return
    path = task._data_path()
    current = os.path.getsize(path) if os.path.exists(path) else 0
    if current >= task.total:
        return
    need = task.total - current
    try:
        free = shutil.disk_usage(task.output_dir).free
    except OSError:
        free = None
    if free is not None and need > free:
        raise IOError("磁盘空间不足：还需要 %.1f MB，剩余 %.1f MB"
                      % (need / 1048576, free / 1048576))
    with opener(path, "r+b" if current else "wb+") as f:
        f.truncate(task.total)


def migrate_legacy_parts(task, opener, chunk_size):
    """补写旧分片的未提交部分，返回可在检查点提交后删除的原件。"""
    legacy = {int(path.rsplit(".", 1)[1]): path for path in task._legacy_parts()}
    if not legacy:
        return []
    task._log("检测到旧版分片，正在迁移到单文件布局…")
    migrated = []
    with opener(task._data_path(), "r+b") as out:
        for idx, start, end in task._segments:
            path = legacy.get(idx)
            if path is None:
                continue
            size = os.path.getsize(path)
            if size > end - start + 1:
                continue
            done = task._segment_downloaded[idx]
            if done < size:
                with opener(path, "rb") as fin:
                    fin.seek(done)
                    out.seek(start + done)
                    while done < size:
                        chunk = fin.read(min(chunk_size, size - done))
                        if not chunk or out.write(chunk) != len(chunk):
                            raise IOError("旧分片迁移未完成，已保留原件")
                        done += len(chunk)
                task._segment_downloaded[idx] = done
            migrated.append(path)
    return migrated


def split_active_segment(task, min_split_size):
    """持有进度锁时，将最大未完成区间的尾部交给空闲线程。"""
    if not task._use_range or not task._active_ends:
        return None
    victim = None
    largest = 0
    for position, (idx, start, end) in enumerate(task._segments):
        if idx not in task._active_ends:
            continue
        remaining = end - start + 1 - task._segment_downloaded[idx]
        if remaining > largest:
            victim = position, idx, start, end
            largest = remaining
    if largest < 2 * min_split_size:
        return None
    position, idx, start, end = victim
    split = end + 1 - largest // 2
    new_idx = max(part[0] for part in task._segments) + 1
    # 单文件布局下区间序号只是逻辑标识，不会与磁盘上的旧文件冲突。
    child = (new_idx, split, end)
    layout = task._segments[:]
    layout[position:position + 1] = [(idx, start, split - 1), child]
    # 新区间开始写入前，先持久化边界。重启才能按同一字节区间读分片。
    if not task._save_meta(layout):
        return None
    task._segments = layout
    task._active_ends[idx] = split - 1
    task._segment_downloaded[child[0]] = 0
    return child
