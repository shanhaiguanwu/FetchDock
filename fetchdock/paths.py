import shutil
import sys
from pathlib import Path


APP_ROOT = (Path(sys.executable).resolve().parent if getattr(sys, "frozen", False)
            else Path(__file__).resolve().parents[1])


def detect_ffmpeg():
    """返回 ffmpeg 可执行文件路径：优先 APP_ROOT/bin，其次系统 PATH。"""
    bin_dir = APP_ROOT / "bin"
    for name in ("ffmpeg.exe", "ffmpeg"):
        candidate = bin_dir / name
        if candidate.is_file():
            return str(candidate)
    return shutil.which("ffmpeg")
