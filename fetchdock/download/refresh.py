"""Download URL refresh hooks used when a source link expires."""
import os
import subprocess
from .net import valid_download_url


def run_refresh_hook(hook, old_url, log=None):
    """调用续链回调，返回新的下载地址；失败返回 None。"""
    if hook is None:
        return None
    try:
        new_url = hook(old_url)
    except Exception as e:
        if log:
            log("续链命令执行失败: %s" % e)
        return None
    new_url = new_url.strip() if isinstance(new_url, str) else ""
    if valid_download_url(new_url):
        return new_url
    if log:
        log("续链命令未返回有效地址（需输出以 http:// 或 https:// 开头的地址）")
    return None


def make_command_refresh(command, timeout=180):
    """把命令行封装成续链回调：取其 stdout 最后一行为新的下载地址。

    命令经系统 shell 执行（Windows 为 cmd.exe）；旧地址通过环境变量
    TDM_EXPIRED_URL 传入，便于脚本直接复用。
    """
    def _hook(old_url):
        env = dict(os.environ)
        env["TDM_EXPIRED_URL"] = old_url or ""
        # Windows 下避免弹出黑色控制台小窗（GUI 场景静默执行）
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        proc = subprocess.run(command, shell=True, capture_output=True,
                              timeout=timeout, env=env, creationflags=flags)
        out = (proc.stdout or b"").decode("utf-8", "replace")
        lines = [ln.strip() for ln in out.splitlines() if ln.strip()]
        if proc.returncode != 0:
            err = (proc.stderr or b"").decode("utf-8", "replace").strip()
            raise RuntimeError("续链命令退出码 %s：%s"
                               % (proc.returncode, err[-200:] or "无错误输出"))
        if lines and valid_download_url(lines[-1]):
            return lines[-1]
        return None
    return _hook

