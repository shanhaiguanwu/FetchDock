"""Windows GUI entry: prefer the video tools shipped alongside the application."""
import os
from pathlib import Path
import sys

root = Path(sys.executable).parent if getattr(sys, "frozen", False) else Path(__file__).resolve().parent.parent
os.environ["PATH"] = str(root / "bin") + os.pathsep + os.environ.get("PATH", "")

from gui import run_gui

if __name__ == "__main__":
    run_gui()
