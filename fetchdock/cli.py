# -*- coding: utf-8 -*-
"""
多线程下载器 主入口（仿 TDM Fast）
==================================
用法：
  # 启动图形界面（推荐）
  python tdm_downloader.py

  # 命令行模式（无界面）
  python tdm_downloader.py --url https://example.com/file.zip --output D:/Downloads --threads 8
  python tdm_downloader.py --url https://example.com/live.m3u8 --output D:/Downloads --threads 16
  python tdm_downloader.py --url https://example.com/manifest.mpd --output D:/Downloads

  # 下载源过期自动续链（命令输出最后一行为新地址，可搭配任意取链小工具）
  python tdm_downloader.py --url https://example.com/file.zip --output D:/Downloads --refresh-cmd "python D:/tools/get_new_link.py"

命令行参数：
  --url       下载地址（http/https；自动识别 m3u8/mpd）
  --output    保存目录（默认当前目录）
  --threads   线程数 1-64（默认 8；HTTP 分段有效）
  --max-rate  限速 KB/s（0=不限，默认 0）
  --proxy     HTTP 代理（如 http://127.0.0.1:7897；默认空=不用）
  --refresh-cmd  下载源过期时自动续链的命令（输出最后一行为新地址）
  --kind      强制类型：http/hls/dash（默认自动识别）
  --gui       强制启动图形界面（即使给了 --url）
"""

import argparse
import os
import sys
import time

from .downloader import DownloadTask, MAX_THREADS, MIN_THREADS, make_command_refresh
from .hls_downloader import HlsDownloader
from .dash_downloader import DashDownloader


def human_size(n):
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


def detect_kind(url):
    low = url.lower().split("#", 1)[0].split("?", 1)[0]
    if low.endswith(".m3u8"):
        return "hls"
    if low.endswith(".mpd"):
        return "dash"
    from .video_downloader import is_video_url
    if is_video_url(url):
        return "video"
    return "http"


def build_task(url, out, threads, rate, kind, proxy="", refresh=None, on_log=None):
    """按类型创建下载任务对象。"""
    if kind == "hls":
        return HlsDownloader(url, out, max_workers=threads, proxy=proxy,
                             refresh=refresh, on_log=on_log)
    if kind == "dash":
        return DashDownloader(url, out, max_workers=threads, proxy=proxy,
                              refresh=refresh, on_log=on_log)
    if kind == "video":
        from .video_downloader import VideoDownloader
        return VideoDownloader(url, out, max_workers=threads, max_rate=rate,
                               proxy=proxy, on_log=on_log)
    return DownloadTask(url, out, threads=threads, max_rate=rate, proxy=proxy,
                        refresh=refresh, on_log=on_log)


def run_cli(url, out, threads, rate, kind, proxy="", refresh_cmd=""):
    """命令行进度模式：实时打印 进度/速度/剩余时间，Ctrl+C 安全取消。

    下载源过期时：配置了 --refresh-cmd 会自动续链；否则在当前终端提示粘贴
    新地址，随后从断点继续（已下载分片全部保留）。
    """
    hook = make_command_refresh(refresh_cmd) if (refresh_cmd or "").strip() else None
    task = build_task(url, out, threads, rate, kind, proxy,
                      refresh=hook, on_log=lambda m: print(m, flush=True))
    task.start()
    last_print = 0.0
    print("开始下载: %s" % url)
    print("保存目录: %s | 类型: %s | 线程: %d | 限速: %s KB/s | 代理: %s"
          % (out, kind.upper(), threads, rate, proxy or "不使用"))
    if hook:
        print("续链命令: %s" % refresh_cmd.strip())
    try:
        while True:
            # ---------- 监控直到进入终态 ----------
            while True:
                st = task.get_stats()
                now = time.time()
                terminal = st["state"] in ("done", "error", "cancelled", "expired")
                if terminal or now - last_print >= 0.5:
                    last_print = now
                    if terminal:
                        break
                    pct = "%.1f%%" % (st["progress"] * 100) if st["total"] else "-"
                    bar = _progress_bar(st["progress"])
                    sys.stdout.write("\r[%s] %s  %s / %s   %s/s  剩余 %s  状态:%s   "
                                     % (bar, pct, human_size(st["downloaded"]),
                                        human_size(st["total"]),
                                        human_size(st["speed"]), human_eta(st["eta"]),
                                        st["state"]))
                    sys.stdout.flush()
                time.sleep(0.1)

            if st["state"] != "expired":
                break

            # ---------- 下载源过期：提示换址或原地重试 ----------
            print()
            print("下载源已过期：%s" % (task.error or "未知原因"))
            print("已下载的分片均已保留，可更换新地址后从断点继续。")
            if hook:
                print("（已尝试自动续链命令，未获得可用地址）")
            if not (sys.stdin and getattr(sys.stdin, "isatty", lambda: False)()):
                print('提示：重新运行并附加 --refresh-cmd "命令" 可自动续链；'
                      "或在终端中再运行一次并手动粘贴新地址。")
                return 3
            try:
                ans = input("粘贴新的下载地址（回车=退出，输入 r = 原地重试）: ").strip()
            except EOFError:
                return 3
            if not ans:
                return 3
            if ans != "r":
                task.url = ans
                task.error = None
            task.resume()
            print("继续下载...")

        print()
        st = task.get_stats()
        if st["state"] == "done":
            print("完成: %s" % st["final_path"])
            return 0
        if st["state"] == "cancelled":
            print("已取消（分片已保留，可再次运行同一 URL 续传）")
            return 130
        print("失败: %s" % st.get("error"))
        return 1
    except KeyboardInterrupt:
        print("\n收到中断，正在取消（保留 .part 分片，可续传）...")
        try:
            task.cancel(keep_parts=True)
        except TypeError:
            task.cancel()
        return 130


def _progress_bar(ratio, width=30):
    ratio = max(0.0, min(1.0, ratio))
    filled = int(ratio * width)
    return "#" * filled + "-" * (width - filled)


def main():
    parser = argparse.ArgumentParser(
        prog="tdm_downloader", description="多线程下载器（仿 TDM Fast）")
    parser.add_argument("--url", help="下载地址")
    parser.add_argument("--output", default=".", help="保存目录（默认当前目录）")
    parser.add_argument("--threads", type=int, default=8,
                        help="线程数 1-%d（默认 8）" % MAX_THREADS)
    parser.add_argument("--max-rate", type=float, default=0,
                        help="限速 KB/s，0=不限（默认 0）")
    parser.add_argument("--proxy", default="",
                        help="HTTP 代理，如 http://127.0.0.1:7897（默认空=不用）")
    parser.add_argument("--refresh-cmd", default="",
                        help="下载源过期时自动续链的命令：取其输出最后一行为新的"
                             "下载地址（旧地址经环境变量 TDM_EXPIRED_URL 传入）")
    parser.add_argument("--kind", choices=["http", "hls", "dash", "video"], default="auto",
                        help="强制下载类型（默认自动识别）")
    parser.add_argument("--gui", action="store_true", help="强制启动图形界面")
    args = parser.parse_args()

    threads = max(MIN_THREADS, min(int(args.threads), MAX_THREADS))

    if args.gui or not args.url:
        # 启动图形界面（延迟导入，避免 CLI 环境无 tkinter 时崩溃）
        try:
            from .gui import run_gui
        except ImportError as e:
            print("无法加载图形界面: %s" % e)
            parser.print_help()
            return 1
        run_gui()
        return 0

    kind = args.kind if args.kind != "auto" else detect_kind(args.url)
    return run_cli(args.url, args.output, threads, args.max_rate, kind,
                   args.proxy, args.refresh_cmd)


if __name__ == "__main__":
    sys.exit(main())
