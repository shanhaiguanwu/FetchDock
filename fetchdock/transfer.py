"""Browser task validation and log redaction; credentials remain intact for requests."""
import re
import urllib.parse


def redact_log(message, headers=None):
    text = str(message)
    for key, value in (headers or {}).items():
        if re.search(r"cookie|authorization|token|secret|api.key", key, re.I) and value:
            text = text.replace(str(value), "[REDACTED]")

    def hide_url(match):
        try:
            url = urllib.parse.urlsplit(match.group())
            host = url.netloc.rsplit("@", 1)[-1]
            return urllib.parse.urlunsplit((url.scheme, host, url.path,
                                           "[REDACTED]" if url.query else "", ""))
        except ValueError:
            return "[REDACTED URL]"

    text = re.sub(r'https?://[^\s\x00-\x20<>"\']+', hide_url, text)
    return re.sub(r"(?i)((?:cookie|authorization|x-api-key)\s*[:=]\s*)[^\r\n]+",
                  r"\1[REDACTED]", text)


def normalize_item(item):
    if not isinstance(item, dict):
        raise ValueError("任务必须是对象")
    url = item.get("url")
    if not isinstance(url, str) or re.search(r"[\x00-\x20\x7f]", url):
        raise ValueError("下载地址无效")
    try:
        parsed = urllib.parse.urlsplit(url)
        if parsed.scheme not in ("http", "https") or not parsed.hostname or parsed.username:
            raise ValueError()
        parsed.port
    except ValueError:
        raise ValueError("下载地址必须是有效的 HTTP/HTTPS 地址") from None
    name = item.get("filename", "")
    if not isinstance(name, str):
        raise ValueError("文件名必须是字符串")
    headers = item.get("headers", {})
    if not isinstance(headers, dict):
        raise ValueError("请求头必须是对象")
    headers = dict(headers)
    for field, header in (("referer", "Referer"), ("cookie", "Cookie")):
        value = item.get(field, "")
        if not isinstance(value, str):
            raise ValueError("请求头值必须是字符串")
        if value and not any(isinstance(k, str) and k.lower() == header.lower() for k in headers):
            headers[header] = value
    clean = {}
    for key, value in headers.items():
        if not isinstance(key, str) or not re.fullmatch(r"[!#$%&'*+.^_`|~0-9A-Za-z-]+", key):
            raise ValueError("请求头名称无效")
        if not isinstance(value, str) or re.search(r"[\x00-\x08\x0a-\x1f\x7f]", value):
            raise ValueError("请求头值无效")
        if key.lower() in {"host", "content-length", "connection", "transfer-encoding",
                           "range", "proxy-connection", "accept-encoding"}:
            continue
        normalized = "-".join(part.capitalize() for part in key.split("-"))
        clean[normalized] = value
    # Range offsets must refer to the uncompressed representation.
    clean["Accept-Encoding"] = "identity"
    kind = item.get("kind")
    if kind not in (None, "http"):
        raise ValueError("不支持指定的任务类型")
    return {"url": url, "filename": name.strip(), "extra_headers": clean,
            "kind": kind}
