"""Shared constants and lightweight task placeholders for desktop UI modules."""
CANCELLABLE_STATES = ("queued", "running", "paused", "probing", "error", "expired")
LIVE_STYLES = {"running": "BadgePrimary.TLabel", "probing": "BadgePrimary.TLabel",
               "merging": "BadgePrimary.TLabel", "done": "BadgeSuccess.TLabel",
               "error": "BadgeDestructive.TLabel", "expired": "BadgeDestructive.TLabel"}


class PendingTask:
    """aria2.addUri 已返回 GID、但主线程尚未注册任务时的占位（只读展示用）。"""

    def __init__(self, gid, url, name):
        self.id, self.url, self.name = gid, url, name


def download_limit(value, fallback, upper):
    try:
        return max(1, min(upper, int(value)))
    except (TypeError, ValueError, OverflowError):
        return fallback
