"""Filename sanitizing and inference helpers."""
import os
import re
import urllib.parse

ILLEGAL_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
# Windows 不允许作为文件名主体的保留设备名（不带扩展名也拒绝）
WINDOWS_RESERVED_NAMES = frozenset(
    {"CON", "PRN", "AUX", "NUL", "CONIN$", "CONOUT$"}
    | {prefix + digit for prefix in ("COM", "LPT") for digit in "123456789¹²³"})
# 常见双扩展名归档：截断时把整段后缀当作扩展名保留
DOUBLE_EXT_RE = re.compile(r"\.[A-Za-z0-9]{1,4}\.(?:bz2?|gz|lzma|lzo|xz|z|zst)$", re.IGNORECASE)
MAX_FILENAME_LENGTH = 200


def split_stem_ext(name):
    """把文件名切成 (主体, 扩展名)，双扩展名（.tar.gz 等）作为整体保留。"""
    match = DOUBLE_EXT_RE.search(name)
    if match:
        return name[:match.start()], name[match.start():]
    stem, ext = os.path.splitext(name)
    if not stem:          # 只有扩展名（如 ".gitignore"）：整体视为无扩展名
        return name, ""
    return stem, ext


def sanitize_filename(name):
    """清洗文件名，生成 Windows/Linux 均可落盘的名字。

    顺序：非法字符与路径分隔符替换为 _ -> 剥离控制符、首尾空白与结尾的点
    -> 拒绝 . 与 .. -> 保留设备名前置 _ -> 限长并保留扩展名。
    空结果返回 ""，由调用方决定兜底名。
    """
    # 先剥离首尾空白与控制符，避免被替换成 _ 后残留在两端
    cleaned = (name or "").strip().rstrip(". ")
    cleaned = ILLEGAL_CHARS.sub("_", cleaned).rstrip(". ")
    if cleaned in ("", ".", ".."):
        return ""
    stem, ext = split_stem_ext(cleaned)
    if cleaned.partition(".")[0].rstrip(" ").upper() in WINDOWS_RESERVED_NAMES:
        cleaned, stem = "_" + cleaned, "_" + stem
    if len(cleaned) > MAX_FILENAME_LENGTH:
        keep = MAX_FILENAME_LENGTH - len(ext)
        cleaned = (stem[:max(1, keep)] + ext) if keep > 0 else stem[:MAX_FILENAME_LENGTH]
        cleaned = cleaned.rstrip(". ")
    return cleaned


def parse_content_disposition(cd):
    """从 Content-Disposition 响应头解析文件名，优先 RFC 5987 filename*。"""
    if not cd:
        return None
    m = re.search(r"filename\*\s*=\s*(?:UTF-8|utf-8)''([^;]+)", cd)
    if m:
        try:
            return urllib.parse.unquote(m.group(1).strip().strip('"'))
        except Exception:
            return m.group(1).strip().strip('"')
    m = re.search(r'filename\s*=\s*"?([^";]+)"?', cd)
    if m:
        return m.group(1).strip()
    return None


def infer_filename(url, cd=None, fallback="download"):
    """推断保存文件名：Content-Disposition > URL 路径最后一段 > 兜底名。"""
    name = parse_content_disposition(cd)
    if name:
        return sanitize_filename(name) or fallback
    path = urllib.parse.urlparse(url).path
    base = os.path.basename(path)
    if base:
        try:
            base = urllib.parse.unquote(base)
        except Exception:
            pass
        base = sanitize_filename(base)
        if base and base != "/":
            return base
    return fallback


def unique_filename(directory, name, *, reserved=()):
    """若目标文件已存在则自动重命名：name (1).ext、name (2).ext ...（保留双扩展名）"""
    base, ext = split_stem_ext(name)
    candidate, i = name, 0
    while candidate.casefold() in reserved or os.path.exists(os.path.join(directory, candidate)):
        i += 1
        suffix = " (%d)" % i
        ending = suffix + ext[:MAX_FILENAME_LENGTH - len(suffix) - 1]
        candidate = base[:MAX_FILENAME_LENGTH - len(ending)] + ending
    return candidate

