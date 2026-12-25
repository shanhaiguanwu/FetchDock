"""FetchDock user settings and pending-task persistence (%APPDATA%/tdm_downloader)."""
import json
import os
import sys

from .proxy_detect import FOLLOW_SYSTEM, parse_proxy_config

APP_DATA_DIR = os.path.join(os.getenv("APPDATA", os.path.expanduser("~")),
                            "tdm_downloader")
CONFIG_PATH = os.path.join(APP_DATA_DIR, "settings.json")
TASKS_PATH = os.path.join(APP_DATA_DIR, "tasks.json")

# 续链命令没有内置脚本。缺省必须留空，不能写入某台电脑上的解释器或脚本路径。
DEFAULT_REFRESH_CMD = ""
REFRESH_CMD_MISSING_HINT = "检测不到该脚本路径，可点击清空或重新选择"
_REFRESH_SCRIPT_SUFFIXES = (".py", ".ps1", ".bat", ".cmd", ".exe")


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


def refresh_cmd_from_config(cfg):
    """读取续链命令。缺省、空白或非字符串时一律返回空字符串。"""
    if not isinstance(cfg, dict):
        return DEFAULT_REFRESH_CMD
    value = cfg.get("refresh_cmd", DEFAULT_REFRESH_CMD)
    if not isinstance(value, str):
        return DEFAULT_REFRESH_CMD
    return value.strip()


def clear_refresh_config(cfg):
    """返回清空续链命令后的配置副本，不修改传入的字典。"""
    updated = dict(cfg or {})
    updated["refresh_cmd"] = DEFAULT_REFRESH_CMD
    return updated


def quote_command_arg(value):
    """用双引号包住参数，避免空格被 shell 拆开。"""
    return '"%s"' % str(value).replace('"', '\\"')


def python_interpreter_for_refresh(executable=None, frozen=None):
    """选择运行 .py 续链脚本的解释器。打包后的程序自身不是 Python，故退回 python。"""
    if executable is None:
        executable = sys.executable or ""
    if frozen is None:
        frozen = bool(getattr(sys, "frozen", False))
    name = os.path.basename(str(executable)).lower()
    if executable and not frozen and name.startswith("python"):
        return str(executable)
    return "python"


def build_refresh_command(script_path, interpreter=None):
    """把选中的 .py / .ps1 / .bat / .exe 拼成续链命令。空路径返回空字符串。"""
    path = _unwrap_path(script_path)
    if not path:
        return ""
    suffix = os.path.splitext(path)[1].lower()
    quoted_path = quote_command_arg(path)
    if suffix == ".py":
        if interpreter is None:
            runtime = python_interpreter_for_refresh()
        else:
            runtime = _unwrap_path(interpreter) or "python"
        return "%s %s" % (quote_command_arg(runtime), quoted_path)
    if suffix == ".ps1":
        return "powershell -NoProfile -File %s" % quoted_path
    return quoted_path


def split_command_tokens(command):
    """按空白拆分命令。双引号内的空格和反斜杠保持原样。"""
    text = "" if command is None else str(command)
    tokens = []
    current = []
    quoted = False
    index = 0
    length = len(text)
    while index < length:
        char = text[index]
        if quoted:
            if char == "\\" and index + 1 < length and text[index + 1] == '"':
                current.append('"')
                index += 2
                continue
            if char == '"':
                quoted = False
                index += 1
                continue
            current.append(char)
            index += 1
            continue
        if char == '"':
            quoted = True
            index += 1
            continue
        if char.isspace():
            if current:
                tokens.append("".join(current))
                current = []
            index += 1
            continue
        current.append(char)
        index += 1
    if current:
        tokens.append("".join(current))
    return tokens


def command_file_targets(command):
    """返回命令中像脚本或可执行文件的路径。"""
    return [token for token in split_command_tokens(command) if _is_refresh_file_target(token)]


def refresh_cmd_status(command, exists=None):
    """续链命令指向的脚本不存在时返回提示，否则返回空字符串。"""
    text = refresh_cmd_from_config({"refresh_cmd": command})
    if not text:
        return ""
    checker = exists or os.path.isfile
    for target in command_file_targets(text):
        try:
            found = bool(checker(target))
        except OSError:
            found = False
        if not found:
            return REFRESH_CMD_MISSING_HINT
    return ""


def refresh_cmd_help_text():
    """续链命令说明。示例只用占位脚本名，不写本机绝对路径。"""
    return (
        "部分下载地址是临时授权链接，过一段时间就会失效。\n"
        "续链命令在下载源过期时自动运行，并把新的下载地址打印在输出的最后一行。\n"
        "示例：python refresh_link.py\n"
        "也可点「选择脚本…」，选中 .py、.ps1、.bat 或 .exe 后自动填入命令。\n"
        "旧地址通过环境变量 TDM_EXPIRED_URL 传入。留空时，过期会在这里提示你粘贴新地址。"
    )


def _unwrap_path(path):
    text = ("" if path is None else str(path)).strip()
    if len(text) >= 2 and text[0] == text[-1] and text[0] in "\"'":
        return text[1:-1]
    return text


def _is_refresh_file_target(token):
    if not token or token.startswith("-"):
        return False
    return token.lower().endswith(_REFRESH_SCRIPT_SUFFIXES)

