"""FetchDock user settings and pending-task persistence (%APPDATA%/tdm_downloader)."""
import json
import os

from .proxy_detect import FOLLOW_SYSTEM, parse_proxy_config

APP_DATA_DIR = os.path.join(os.getenv("APPDATA", os.path.expanduser("~")),
                            "tdm_downloader")
CONFIG_PATH = os.path.join(APP_DATA_DIR, "settings.json")
TASKS_PATH = os.path.join(APP_DATA_DIR, "tasks.json")


def load_config(path=None):
    """读取界面设置（下载目录/线程/限速）。文件不存在或损坏时返回空字典。"""
    path = path or CONFIG_PATH
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def load_proxy_setting(path=None):
    """读取并规范化代理配置：""=跟随系统，"direct"=直连，其余为显式代理地址。"""
    return parse_proxy_config(load_config(path).get("proxy", FOLLOW_SYSTEM))


def save_config(cfg, path=None, data_dir=None):
    """保存界面设置；默认写入 CONFIG_PATH。失败时静默忽略。"""
    path = path or CONFIG_PATH
    directory = data_dir if data_dir is not None else os.path.dirname(path)
    try:
        os.makedirs(directory, exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            json.dump(cfg, f, ensure_ascii=False, indent=2)
    except Exception:
        pass


def load_tasks(path=None):
    """读取上次退出时尚未完成的任务。损坏的记录不会影响启动。"""
    path = path or TASKS_PATH
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, list) else []
    except Exception:
        return []


def save_tasks(tasks, path=None, data_dir=None):
    """原子写入未完成任务，避免程序意外退出时留下半个 JSON 文件。"""
    path = path or TASKS_PATH
    directory = data_dir if data_dir is not None else os.path.dirname(path)
    tmp = path + ".tmp"
    try:
        os.makedirs(directory, exist_ok=True)
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(tasks, f, ensure_ascii=False, indent=2)
        os.replace(tmp, path)
    except Exception:
        try:
            if os.path.exists(tmp):
                os.remove(tmp)
        except OSError:
            pass

