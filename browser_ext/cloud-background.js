/* Privileged cloud operations. The page never receives browser cookie storage. */
(function (root, factory) {
  if (typeof module === "object" && module.exports) module.exports = factory();
  else root.TDMCloud = factory();
})(typeof self !== "undefined" ? self : this, function () {
  "use strict";
  function senderOK(chrome, shared, sender) {
    if (sender.id !== chrome.runtime.id || !sender.tab || sender.frameId !== 0) return false;
    try {
      const url = new URL(sender.url);
      return shared.isLinkSwiftPage(sender.url) ||
        (url.protocol === "https:" && url.hostname === "openapi.baidu.com" && url.pathname.startsWith("/oauth/"));
    } catch (_) { return false; }
  }
  function addPugs(headers, cookies) {
    const pugs = cookies.find(cookie => cookie.name === "__pugs");
    if (!pugs) return;
    const key = Object.keys(headers).find(key => key.toLowerCase() === "cookie") || "Cookie";
    const rest = String(headers[key] || "").split(";").map(part => part.trim())
      .filter(part => part && !part.startsWith("__pugs="));
    headers[key] = rest.concat("__pugs=" + pugs.value).join("; ");
  }
  function attach(chrome, shared, transport) {
    chrome.runtime.onMessage.addListener((msg, sender, respond) => {
      if (!msg || msg.type !== "cloudRPC") return;
      if (!senderOK(chrome, shared, sender)) { respond({ ok: false }); return; }
      (async () => {
        if (msg.op === "init") {
          const stored = await chrome.storage.local.get("cloudUI");
          return { ok: true, values: stored.cloudUI || {} };
        }
        if (msg.op === "save") {
          // Only non-secret appearance preferences persist. Access tokens stay in page memory.
          if (!["setting_ui_theme"].includes(msg.key)) return { ok: true };
          const stored = await chrome.storage.local.get("cloudUI");
          await chrome.storage.local.set({ cloudUI: { ...(stored.cloudUI || {}), [msg.key]: msg.value } });
          return { ok: true };
        }
        if (msg.op === "ensure") return { ok: true, port: await transport.ensure() };
        if (msg.op === "open") {
          const url = new URL(msg.url);
          if (url.protocol !== "https:" || url.hostname !== "openapi.baidu.com" ||
              url.pathname !== "/oauth/2.0/authorize") throw new Error("invalid auth URL");
          await chrome.tabs.create({ url: url.href, active: true });
          return { ok: true };
        }
        if (msg.op === "push") {
          if (!Array.isArray(msg.items) || msg.items.length > 5000) throw new Error("invalid items");
          const items = msg.items.map(item => ({ ...item, headers: { ...(item.headers || {}) }, kind: "http" }));
          // Quark share authentication may set an HttpOnly __pugs cookie on its API host.
          // Add it only to Quark download tasks; do not expose Set-Cookie to the page world.
          if (new URL(sender.url).hostname === "pan.quark.cn") {
            const cookies = await chrome.cookies.getAll({ url: "https://drive-social-api.quark.cn/" });
            for (const item of items) {
              const host = new URL(item.url).hostname;
              if (host !== "quark.cn" && !host.endsWith(".quark.cn")) continue;
              const targetCookies = await chrome.cookies.getAll({ url: item.url });
              const key = Object.keys(item.headers).find(key => key.toLowerCase() === "cookie") || "Cookie";
              const parts = String(item.headers[key] || "").split(";").map(part => part.trim()).filter(Boolean);
              const names = new Set(parts.map(part => part.split("=")[0].trim()));
              // Download tasks need the target's HttpOnly login cookies too, not just __pugs.
              for (const cookie of targetCookies) {
                if (names.has(cookie.name)) continue;
                parts.push(cookie.name + "=" + cookie.value); names.add(cookie.name);
              }
              if (parts.length) item.headers[key] = parts.join("; ");
              addPugs(item.headers, cookies);
            }
          }
          return transport.push(items,
                                { source: "cloud-extension", skip_check: true });
        }
        return { ok: false };
      })().then(respond).catch(() => respond({ ok: false,
        error: "网盘操作失败，请检查本机启动器、自动启动开关和登录状态。" }));
      return true;
    });
    chrome.runtime.onConnect.addListener(port => {
      if (port.name !== "tdm-cloud-request") return;
      if (!senderOK(chrome, shared, port.sender)) { port.disconnect(); return; }
      let native, started = false, closed = false, completed = false;
      const send = value => { if (!closed) port.postMessage(value); };
      port.onDisconnect.addListener(() => { closed = true; if (native) native.disconnect(); });
      port.onMessage.addListener(async options => {
        if (started) return;
        started = true;
        try {
          const url = new URL(options.url);
          if (!/^https?:$/.test(url.protocol) || url.username || url.password ||
              !["GET", "POST", "HEAD"].includes(options.method)) throw new Error("invalid request");
          const cookies = options.anonymous ? [] : await chrome.cookies.getAll({ url: url.href });
          if (options.headers && (typeof options.headers !== "object" || Array.isArray(options.headers)))
            throw new Error("invalid headers");
          const headers = { ...(options.headers || {}) };
          // A page cannot read HttpOnly __pugs and may otherwise submit an empty override.
          if (new URL(port.sender.url).hostname === "pan.quark.cn" &&
              (url.hostname === "quark.cn" || url.hostname.endsWith(".quark.cn"))) addPugs(headers, cookies);
          if (closed) return;
          native = chrome.runtime.connectNative("com.tdm.downloader");
          native.onMessage.addListener(async event => {
            if (event.type === "end") {
              completed = true;
              // Apply server cookie changes only within the caller's cloud family.
              for (const cookie of event.cookies || []) {
                const host = String(cookie.domain || "").replace(/^\./, "");
                // The native cookie jar has already restricted domains to this cloud family.
                if (!/^[a-z0-9.-]+$/i.test(host) || host.includes("..") || options.anonymous) continue;
                try {
                  const { hostOnly, remove, ...details } = cookie;
                  const url = "https://" + host + (cookie.path || "/");
                  if (remove) await chrome.cookies.remove({ url, name: cookie.name });
                  else {
                    if (hostOnly) delete details.domain;
                    await chrome.cookies.set({ ...details, url });
                  }
                } catch (_) { /* An expired or unsupported cookie must not erase the API result. */ }
              }
              send({ type: "end" });
              native.disconnect();
            } else send(event);
          });
          native.onDisconnect.addListener(() => {
            const failure = chrome.runtime.lastError;
            if (!completed && !closed) send({ type: "error", error: "本机网盘请求中断，请检查启动器安装。" });
          });
          native.postMessage({ action: "cloud_request", page: port.sender.url,
            url: url.href, method: options.method, headers,
            data: options.data, cookies });
        } catch (_) { send({ type: "error", error: "网盘请求失败，请检查启动器安装和目标地址。" }); }
      });
    });
  }
  return { attach, senderOK };
});
