"""Windows GUI entry: prefer the video tools shipped alongside the application."""
import os

from fetchdock.paths import APP_ROOT

os.environ["PATH"] = str(APP_ROOT / "bin") + os.pathsep + os.environ.get("PATH", "")

from fetchdock.gui import run_gui

if __name__ == "__main__":
    run_gui()
