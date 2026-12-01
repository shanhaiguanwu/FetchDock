"""Bounded cloud API requests for the extension; no executable browser commands."""
import base64
import http.cookiejar
import json
from pathlib import Path
import re
import urllib.error
import urllib.parse
import urllib.request
from .downloader import is_loopback_or_private

POLICY = json.loads(Path(__file__).with_name("cloud_policy.json").read_text(encoding="utf-8"))


def merge_request_cookies(request, jar):
    explicit_cookie = request.get_header("Cookie")
    if explicit_cookie is None:
        jar.add_cookie_header(request)
        return
    request.remove_header("Cookie")
    jar.add_cookie_header(request)
    parts = [part.strip() for part in explicit_cookie.split(";") if part.strip()]
    names = {part.partition("=")[0].strip() for part in parts}
    parts.extend(part.strip() for part in request.get_header("Cookie", "").split(";")
                 if part.strip() and part.partition("=")[0].strip() not in names)
    request.remove_header("Cookie")
    if parts:
        request.add_header("Cookie", "; ".join(parts))


def matches(host, domains):
    return any(host == domain or host.endswith("." + domain) for domain in domains)


def allowed_url(page, value):
    try:
        source = urllib.parse.urlsplit(page)
        url = urllib.parse.urlsplit(value)
        port = url.port
    except (ValueError, TypeError):
        return False
    if source.scheme not in ("https", "http") or url.scheme not in ("https", "http"):
        return False
    if url.username or url.password or port not in (None, 80, 443):
        return False
    group = next((domains for domains in POLICY.values() if matches(source.hostname or "", domains)), [])
    return bool(group and matches(url.hostname or "", group))


def stream_request(message, emit):
    page = message.get("page", "")
    url = message.get("url", "")
    if not isinstance(page, str) or not isinstance(url, str) or not allowed_url(page, url):
        raise ValueError("cloud target not allowed")
    method = message.get("method", "GET")
    if method not in ("GET", "POST", "HEAD"):
        raise ValueError("method not allowed")
    headers = message.get("headers", {})
    if not isinstance(headers, dict):
        raise ValueError("invalid headers")
    clean = {}
    for key, value in headers.items():
        if not isinstance(key, str) or not re.fullmatch(r"[!#$%&'*+.^_`|~0-9A-Za-z-]+", key):
            raise ValueError("invalid header name")
        if not isinstance(value, str) or re.search(r"[\x00-\x08\x0a-\x1f\x7f]", value):
            raise ValueError("invalid header value")
        if key.lower() not in {"host", "content-length", "transfer-encoding", "connection", "accept-encoding"}:
            clean[key] = value
    clean["Accept-Encoding"] = "identity"
    data = message.get("data")
    if data is not None and (not isinstance(data, str) or len(data.encode("utf-8")) > 1024 * 1024):
        raise ValueError("invalid body")
    jar = http.cookiejar.CookieJar()
    cookies = message.get("cookies", [])
    if not isinstance(cookies, list) or len(cookies) > 300:
        raise ValueError("invalid cookies")
    for cookie in cookies:
        domain = cookie.get("domain", "")
        if not isinstance(domain, str) or not matches(urllib.parse.urlsplit(url).hostname or "", [domain.lstrip(".")]):
            continue
        rest = {"HttpOnly": None} if cookie.get("httpOnly") else {}
        same_site = {"no_restriction": "none", "lax": "lax", "strict": "strict"}.get(cookie.get("sameSite"))
        if same_site:
            rest["SameSite"] = same_site
        jar.set_cookie(http.cookiejar.Cookie(0, cookie["name"], cookie["value"], None, False,
            domain, not cookie.get("hostOnly", False), domain.startswith("."), cookie.get("path", "/"), True,
            cookie.get("secure", False), cookie.get("expirationDate"), cookie.get("session", True),
            None, None, rest, False))

    def cookie_key(cookie):
        return cookie.domain, cookie.path, cookie.name

    def cookie_state(cookie):
        attrs = {key.lower(): value for key, value in cookie._rest.items()}
        return (cookie.value, cookie.expires, cookie.secure, cookie.domain_specified,
                "httponly" in attrs, str(attrs.get("samesite", "")).lower())

    initial = {cookie_key(cookie): cookie_state(cookie) for cookie in jar}

    class Redirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, req, fp, code, msg, hdrs, newurl):
            if not allowed_url(page, newurl):
                raise ValueError("redirect target not allowed")
            redirected = super().redirect_request(req, fp, code, msg, hdrs, newurl)
            if redirected and urllib.parse.urlsplit(req.full_url).hostname != urllib.parse.urlsplit(newurl).hostname:
                for key in list(redirected.headers):
                    if key.lower() in ("cookie", "authorization"):
                        redirected.remove_header(key)
            return redirected

    handlers = [Redirect(), urllib.request.HTTPCookieProcessor(jar)]
    if is_loopback_or_private(url):
        handlers.append(urllib.request.ProxyHandler({}))   # 本机/内网：不经系统代理
    opener = urllib.request.build_opener(*handlers)
    request = urllib.request.Request(url, data=data.encode("utf-8") if data is not None else None,
                                     headers=clean, method=method)
    merge_request_cookies(request, jar)
    try:
        response = opener.open(request, timeout=30)
    except urllib.error.HTTPError as error:
        response = error  # The adapters need platform HTTP error codes and bodies.
    with response:
        visible_headers = "\r\n".join("%s: %s" % (key, value) for key, value in response.headers.items()
                                    if key.lower() not in ("set-cookie", "set-cookie2"))
        emit({"type": "headers", "status": response.status, "statusText": response.reason,
              "finalUrl": response.url, "responseHeaders": visible_headers})
        total = 0
        while True:
            chunk = response.read(32768)
            if not chunk:
                break
            total += len(chunk)
            if total > 8 * 1024 * 1024:
                raise ValueError("API response exceeds 8 MiB")
            emit({"type": "data", "data": base64.b64encode(chunk).decode("ascii")})
    changed = []
    present = {cookie_key(cookie) for cookie in jar}
    for c in jar:
        if initial.get(cookie_key(c)) == cookie_state(c) or not allowed_url(page, "https://" + c.domain.lstrip(".") + "/"):
            continue
        cookie = {"name": c.name, "value": c.value, "domain": c.domain, "path": c.path,
                  "hostOnly": not c.domain_specified, "secure": c.secure,
                  "httpOnly": cookie_state(c)[4]}
        if c.expires is not None:
            cookie["expirationDate"] = c.expires
        same_site = {"none": "no_restriction", "lax": "lax", "strict": "strict"}.get(cookie_state(c)[-1])
        if same_site:
            cookie["sameSite"] = same_site
        changed.append(cookie)
    changed.extend({"name": name, "domain": domain, "path": path, "remove": True}
                   for domain, path, name in initial.keys() - present
                   if allowed_url(page, "https://" + domain.lstrip(".") + "/"))
    emit({"type": "end", "cookies": changed})
