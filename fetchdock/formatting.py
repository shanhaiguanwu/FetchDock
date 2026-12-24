"""Display formatting and task-state helpers for the desktop UI."""

STATE_CN = {
    "idle": "空闲", "probing": "探测中", "running": "下载中",
    "paused": "已暂停", "merging": "合并中", "done": "已完成",
    "queued": "排队中", "expired": "源已过期",
    "error": "失败", "cancelled": "已取消",
}


def state_label(state):
    return STATE_CN.get(state, state)


def in_progress(state):
    """进行中：正在传输（含探测与合并），不含排队。"""
    return state in ("probing", "running", "merging")


def human_size(n):
    """字节数转人类可读。"""
    try:
        n = float(n)
    except (TypeError, ValueError):
        return "-"
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024 or unit == "TB":
            return "%.1f %s" % (n, unit)
        n /= 1024
    return "-"


def human_eta(sec):
    if sec is None:
        return "-"
    sec = int(sec)
    h, m, s = sec // 3600, (sec % 3600) // 60, sec % 60
    if h:
        return "%d:%02d:%02d" % (h, m, s)
    return "%02d:%02d" % (m, s)

