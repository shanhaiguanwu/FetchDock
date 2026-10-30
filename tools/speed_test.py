# -*- coding: utf-8 -*-
"""下载速度诊断工具
====================
判断「下载慢」到底慢在哪：你的宽带？下载源？还是代理？

用法：
  python tools/speed_test.py
      测本机带宽基准 + 默认测一下 HuggingFace 国内镜像的速度
  python tools/speed_test.py --url "https://某个下载地址"
      测指定地址：单连接 vs 4 连接
  python tools/speed_test.py --url "https://..." --proxy http://127.0.0.1:7897
      额外用代理再测一遍，对比代理是否拖慢

原理：不保存文件，只对目标地址发「范围请求」限时拉取若干秒，
统计平均速度（多连接时每个连接拉文件的不同区段，与真实下载方式一致）。

仅使用标准库。
"""
import argparse
import threading
import time
import urllib.request

DUR = 8.0                     # 每项测试时长（秒）
STEP = 64 * 1024 * 1024       # 多连接时每个连接错开 64MB
CHUNK = 65536

UA_CURL = "curl/8.4.0"        # 清华镜像会拒绝浏览器 UA
UA_BROWSER = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
              "(KHTML, like Gecko) Chrome/155.0.0.0 Safari/537.36")

BENCH_URL = ("https://mirrors.tuna.tsinghua.edu.cn/ubuntu-releases/24.04/"
             "ubuntu-24.04.5-live-server-amd64.iso")
DEFAULT_TARGET = ("https://hf-mirror.com/Comfy-Org/Qwen-Image-2.1/resolve/main/"
                  "vae/qwen_image_2.1_vae_bf16.safetensors")


def _worker(url, proxy, dur, out, idx, ua):
    if proxy is None:
        handlers = [urllib.request.ProxyHandler({})]     # 强制直连
    else:
        handlers = [urllib.request.ProxyHandler({"http": proxy, "https": proxy})]
    opener = urllib.request.build_opener(*handlers)
    req = urllib.request.Request(url, headers={
        "User-Agent": ua,
        "Range": "bytes=%d-" % (idx * STEP),
    })
    t0 = time.time()
    got = 0
    err = ""
    try:
        with opener.open(req, timeout=20) as r:
            while time.time() - t0 < dur:
                chunk = r.read(CHUNK)
                if not chunk:
                    break
                got += len(chunk)
    except Exception as e:
        err = str(e)[:80]
    dt = max(time.time() - t0, 0.001)
    out[idx] = (got / dt, err)


def measure(url, proxy=None, conns=1, ua=UA_BROWSER, dur=DUR):
    """返回 (总速度 B/s, 每连接速度列表, 错误信息)"""
    out = [None] * conns
    ts = [threading.Thread(target=_worker, args=(url, proxy, dur, out, i, ua))
          for i in range(conns)]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    speeds = [o[0] for o in out if o]
    errs = [o[1] for o in out if o and o[1]]
    return sum(speeds), speeds, (errs[0] if errs else "")


def mb(bps):
    return bps / 1048576.0


def probe(url, ua=UA_BROWSER):
    """先探测地址是否可用（1 字节请求）。返回 (ok, 说明)。"""
    req = urllib.request.Request(url, headers={
        "User-Agent": ua, "Range": "bytes=0-0"})
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(req, timeout=20) as r:
            ctype = r.headers.get("Content-Type", "?")
            return True, ctype
    except Exception as e:
        return False, str(e)[:100]


def main():
    ap = argparse.ArgumentParser(description="下载速度诊断")
    ap.add_argument("--url", default=DEFAULT_TARGET,
                    help="要测的下载地址（默认测 HuggingFace 国内镜像的一个模型文件）")
    ap.add_argument("--proxy", default="",
                    help="额外用这个代理再测一遍（如 http://127.0.0.1:7897）")
    args = ap.parse_args()

    print("=" * 62)
    print("下载速度诊断（每项限时 %.0f 秒，不保存文件）" % DUR)
    print("=" * 62)

    # ---- 1. 本机带宽基准 ----
    print("\n[1/3] 测量你的网络带宽基准（国内高速镜像）…")
    base1, _, e1 = measure(BENCH_URL, None, 1, UA_CURL)
    base4, _, e4 = measure(BENCH_URL, None, 4, UA_CURL)
    if base1 <= 0:
        print("      基准源不可用（%s），跳过基准判断" % (e1 or "未知"))
        baseline = None
    else:
        print("      单连接 %.2f MB/s ｜ 4 连接 %.2f MB/s" % (mb(base1), mb(base4)))
        baseline = max(base1, base4)
        print("      → 你当前网络可取用的总带宽约 %.2f MB/s（≈ %.0f Mbps）"
              % (mb(baseline), mb(baseline) * 8))

    # ---- 2. 目标地址 ----
    print("\n[2/3] 测量目标地址…")
    ok, info = probe(args.url)
    if not ok:
        print("      地址不可用：%s" % info)
        print("      （如果是带时效签名的链接，可能已过期；请换新链接再测）")
        return
    t1, s1, te1 = measure(args.url, None, 1)
    if t1 <= 0:
        print("      单连接失败：%s" % (te1 or "未知"))
        return
    t4, s4, _te4 = measure(args.url, None, 4)
    print("      单连接 %.2f MB/s ｜ 4 连接 %.2f MB/s" % (mb(t1), mb(t4)))

    proxy_line = ""
    if args.proxy:
        p1, _, pe = measure(args.url, args.proxy, 1)
        if p1 > 0:
            print("      走代理 %.2f MB/s（%s）" % (mb(p1), args.proxy))
            proxy_line = "代理速度 %.2f MB/s" % mb(p1)
        else:
            print("      走代理失败（%s）" % (pe or "未知"))

    # ---- 3. 结论 ----
    print("\n[3/3] 结论")
    ratio_multi = t4 / t1 if t1 > 0 else 0
    if baseline:
        pct = t1 / baseline * 100
        print("      · 目标单连接速度 = 你网络上限的 %.0f%%" % pct)
    print("      · 4 连接 / 单连接 = %.2f 倍（%.2f → %.2f MB/s）"
          % (ratio_multi, mb(t1), mb(t4)))

    if baseline and t1 >= baseline * 0.75:
        print("      → 【瓶颈在你的网络带宽】单线程就把带宽吃满了，加线程不会更快。")
        print("        建议：用测速网站确认宽带套餐；若套餐远高于此，检查路由器 / 改用有线 /")
        print("        避开共享网络的高峰时段。")
    elif ratio_multi >= 1.5:
        print("      → 【该服务器限制单连接速度、允许多连接叠加】多线程有效，")
        print("        请把下载器线程数调到 4 以上。")
    elif ratio_multi >= 1.15:
        print("      → 多线程有轻微提升（+%.0f%%），可以适度增加线程数。"
              % ((ratio_multi - 1) * 100))
    else:
        print("      → 【该服务器对总带宽限速】加线程没有额外空间，")
        print("        速度已到该源给你的上限；换源 / 换时段可能更快。")

    if proxy_line:
        print("      · 代理对比：%s（若明显低于直连，说明代理是瓶颈）" % proxy_line)


if __name__ == "__main__":
    main()
