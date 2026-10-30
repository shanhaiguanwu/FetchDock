# -*- coding: utf-8 -*-
"""
HF 续链小工具（配套「多线程下载器」的 --refresh-cmd / GUI「续链命令」）
=====================================================================
作用：Hugging Face 的下载链接是「临时签名链接」（有效期约 1 小时）。
     大文件没下完链接就会失效（HTTP 403）。本工具输入一个已过期的 HF
     链接，输出一个全新的同文件链接（打印在最后一行，供下载器取用）。

用法：
  # 手动使用
  python hf_link.py "<已过期的链接>"
  # 下载器续链模式（旧链接由下载器通过环境变量 TDM_EXPIRED_URL 传入）
  python hf_link.py

原理：
  1. 从旧链接解析出文件名（response-content-disposition 参数）；
  2. 先查本地映射表 hf_link_map.json（文件名 -> 仓库::文件路径）；
     查不到则用 HF 搜索接口自动定位（按文件名精确匹配，成功后自动记入映射表）；
  3. 请求 https://huggingface.co/{仓库}/resolve/main/{路径}?download=true
     并跟随 302 重定向，拿到全新的 CDN 签名链接后打印；
     主站不可用时自动改用 hf-mirror.com。

可选参数：
  --proxy URL          通过代理访问（如 http://127.0.0.1:7897）
  --no-map             忽略本地映射表，强制走自动搜索
  --repo R --file F    直接指定仓库与文件路径（跳过查找步骤）

退出码：0=成功；1=定位/解析失败；2=不是 HF 链接或缺少输入。
"""
import argparse
import json
import os
import re
import sys
import urllib.parse
import urllib.request

try:
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
except Exception:
    pass

HERE = os.path.dirname(os.path.abspath(__file__))
MAP_PATH = os.path.join(HERE, "hf_link_map.json")

RESOLVE_HOSTS = ["huggingface.co", "hf-mirror.com"]
TIMEOUT = 30
HF_HOST_MARKERS = ("huggingface.co", "hf.co", "hf-mirror.com")

# 从文件名尾部剥离这些"套路词"后再搜索（提高关键词质量）
_NOISE_TOKENS = {
    "vae", "lora", "gguf", "safetensors",
    "bf16", "fp16", "fp32", "fp8", "fp8_e4m3fn", "int8", "int4",
    "w4a8", "w8a8", "q2_k", "q3_k", "q4_k", "q5_k", "q6_k", "q8_0",
    "q2", "q3", "q4", "q5", "q6", "q8",
    "convrot", "turbo", "fused", "refdelta", "distilled",
}


def log(msg):
    """人类可读信息走 stderr（下载器只取 stdout 最后一行当链接）。"""
    sys.stderr.write(str(msg) + "\n")
    sys.stderr.flush()


def is_hf_url(url):
    try:
        host = urllib.parse.urlparse(url).netloc.lower()
    except Exception:
        return False
    return any(m in host for m in HF_HOST_MARKERS)


def filename_from_url(url):
    """从旧链接解析目标文件名：优先 response-content-disposition，其次路径末段。"""
    try:
        qs = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)
    except Exception:
        qs = {}
    cd = (qs.get("response-content-disposition") or [""])[0]
    if cd:
        cd = urllib.parse.unquote(cd)
        m = re.search(r"filename\*\s*=\s*(?:UTF-8|utf-8)''([^;]+)", cd)
        if m:
            return urllib.parse.unquote(m.group(1).strip().strip('"'))
        m = re.search(r'filename\s*=\s*"?([^";]+)"?', cd)
        if m:
            return urllib.parse.unquote(m.group(1).strip())
    name = os.path.basename(urllib.parse.urlparse(url).path)
    name = urllib.parse.unquote(name or "")
    if name and "." in name and not re.fullmatch(r"[0-9a-fA-F]{32,}", name):
        return name
    return ""


# -------------------- 本地映射表 --------------------

def load_map():
    try:
        with open(MAP_PATH, "r", encoding="utf-8") as f:
            data = json.load(f)
        files = data.get("files", {})
        return dict(files) if isinstance(files, dict) else {}
    except Exception:
        return {}


def save_map_entry(filename, repo, path):
    try:
        data = {"files": load_map()}
        data["files"][filename] = "%s::%s" % (repo, path)
        tmp = MAP_PATH + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
        os.replace(tmp, MAP_PATH)
        log("（已记入映射表，下次可直接命中：%s）" % MAP_PATH)
    except Exception as e:
        log("（提示：映射表写入失败，不影响本次使用：%s）" % e)


# -------------------- 网络 --------------------

def make_opener(proxy=""):
    handlers = []
    if proxy:
        handlers.append(urllib.request.ProxyHandler({"http": proxy, "https": proxy}))
    return urllib.request.build_opener(*handlers)


def http_get_json(opener, url):
    req = urllib.request.Request(url, headers={"User-Agent": "tdm-hf-link/1.0"})
    with opener.open(req, timeout=TIMEOUT) as resp:
        return json.loads(resp.read().decode("utf-8", "replace"))


def search_queries(filename):
    """由文件名生成搜索关键词（去掉尾部套路词，如 vae/bf16/quant）。"""
    stem = filename.rsplit(".", 1)[0]
    parts = stem.split("_")
    while len(parts) > 1 and parts[-1].lower() in _NOISE_TOKENS:
        parts.pop()
    base = "_".join(parts) or stem
    out, seen = [], set()
    for cand in (stem, base, base.replace("_", "-")):
        key = cand.lower()
        if cand and key not in seen:
            seen.add(key)
            out.append(cand)
    return out[:3]


def locate_repo(opener, filename):
    """自动搜索定位文件名所在仓库。返回 (repo, path) 或 None。

    先搜 models、再搜 datasets；按下载量排序，逐个仓库拉取文件树精确匹配。
    """
    checked = set()
    for query in search_queries(filename):
        for kind in ("models", "datasets"):
            try:
                url = ("https://huggingface.co/api/%s?search=%s&limit=12"
                       % (kind, urllib.parse.quote(query)))
                items = http_get_json(opener, url)
            except Exception as e:
                log("  搜索失败（%s：%s）：%s" % (kind, query, e))
                continue
            if not isinstance(items, list) or not items:
                continue
            items = sorted(items, key=lambda m: m.get("downloads") or 0, reverse=True)
            for m in items[:8]:
                rid = m.get("id")
                if not rid or rid in checked:
                    continue
                checked.add(rid)
                try:
                    turl = ("https://huggingface.co/api/%s/%s/tree/main?recursive=true"
                            % (kind, rid))
                    tree = http_get_json(opener, turl)
                except Exception:
                    continue
                for x in tree:
                    if (x.get("type") == "file"
                            and os.path.basename(x.get("path", "")) == filename):
                        repo = rid if kind == "models" else "datasets/" + rid
                        return repo, x["path"]
    return None


def resolve_fresh_url(opener, repo, path, hosts):
    """请求 resolve 接口并跟随重定向，返回全新的签名链接。"""
    last_err = None
    for host in hosts:
        if repo.startswith("datasets/"):
            url = "https://%s/datasets/%s/resolve/main/%s?download=true" % (
                host, repo[len("datasets/"):], path)
        else:
            url = "https://%s/%s/resolve/main/%s?download=true" % (host, repo, path)
        url = url.replace(" ", "%20")
        try:
            req = urllib.request.Request(url, method="HEAD",
                                         headers={"User-Agent": "tdm-hf-link/1.0"})
            with opener.open(req, timeout=TIMEOUT) as resp:
                final = resp.geturl()
                if resp.status == 200 and final.startswith("http"):
                    return final
                last_err = "解析结果异常（状态 %s）" % resp.status
        except Exception as e:
            last_err = str(e)
            log("  %s 解析失败：%s" % (host, e))
    if last_err:
        log("全部解析失败：%s" % last_err)
    return None


# -------------------- 主流程 --------------------

def main():
    ap = argparse.ArgumentParser(
        description="HF 续链小工具：把过期的 Hugging Face 下载链接换成新链接")
    ap.add_argument("url", nargs="?", default="",
                    help="旧的 HF 链接（缺省时读取环境变量 TDM_EXPIRED_URL）")
    ap.add_argument("--proxy", default="", help="代理地址，如 http://127.0.0.1:7897")
    ap.add_argument("--no-map", action="store_true", help="忽略映射表，强制自动搜索")
    ap.add_argument("--repo", default="", help="直接指定仓库，如 Comfy-Org/Qwen-Image-2.1")
    ap.add_argument("--file", dest="path", default="", help="直接指定文件路径，如 vae/x.safetensors")
    args = ap.parse_args()

    old_url = args.url.strip() or os.environ.get("TDM_EXPIRED_URL", "").strip()
    if not old_url:
        log("缺少旧链接：请作为参数传入，或由下载器通过 TDM_EXPIRED_URL 提供。")
        return 2
    if not is_hf_url(old_url):
        log("这不是 Hugging Face 链接，本工具不处理（退出）。")
        return 2

    filename = filename_from_url(old_url)
    if not filename:
        log("无法从链接中解析文件名，无法续链。")
        return 2
    log("目标文件：%s" % filename)

    opener = make_opener(args.proxy)

    repo, path = "", ""
    if args.repo and args.path:
        repo, path = args.repo, args.path
        log("使用指定的仓库/路径：%s / %s" % (repo, path))
    else:
        if not args.no_map:
            entry = load_map().get(filename)
            if entry and "::" in entry:
                repo, path = entry.split("::", 1)
                log("映射表命中：%s / %s" % (repo, path))
        if not repo:
            log("映射表未命中，正在 HF 搜索定位（可能需要十几秒）...")
            found = locate_repo(opener, filename)
            if not found:
                log("自动搜索未能定位该文件所在的仓库。")
                return 1
            repo, path = found
            log("自动定位成功：%s / %s" % (repo, path))
            save_map_entry(filename, repo, path)

    final_url = resolve_fresh_url(opener, repo, path, RESOLVE_HOSTS)
    if not final_url:
        return 1
    log("已生成新的下载链接（有效期约 1 小时）")
    print(final_url)          # 最后一行 = 新链接（下载器取最后一行）
    return 0


if __name__ == "__main__":
    sys.exit(main())
