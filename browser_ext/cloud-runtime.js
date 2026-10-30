/* Page-world adapters for the bundled LinkSwift code; privileged work stays in the background. */
(function (root, factory) {
  if (typeof module === "object" && module.exports) module.exports = factory();
  else root.TDMCloudRuntime = factory();
})(typeof self !== "undefined" ? self : this, function () {
  "use strict";
  function create(page, resources) {
    const pending = new Map(), values = new Map();
    const id = () => page.crypto.randomUUID();
    const post = msg => page.postMessage({ channel: "TDM_CLOUD", ...msg }, page.location.origin);
    function finish(key, error, result) {
      const entry = pending.get(key);
      if (!entry) return;
      pending.delete(key); clearTimeout(entry.timer);
      if (entry.options) {
        if (error) entry.options.onerror?.({ status: 0, statusText: "请求失败", message: error });
      } else if (error) entry.reject(new Error(error));
      else entry.resolve(result);
    }
    function rpc(op, data = {}) {
      const key = id();
      return new Promise((resolve, reject) => {
        const timer = setTimeout(() => finish(key, "操作超时，请先查看下载器后再重试。"), 120000);
        pending.set(key, { resolve, reject, timer });
        post({ id: key, op, ...data });
      });
    }
    page.addEventListener("message", event => {
      const msg = event.data;
      // Privileged extension messages may hide their source; keep origin and request checks.
      if ((event.source !== page && event.source !== null) || event.origin !== page.location.origin || !msg) return;
      if (msg.channel === "TDM_CLOUD_READY") {
        for (const [key, entry] of pending) if (entry.init) post({ id: key, op: "init" });
        return;
      }
      if (msg.channel !== "TDM_CLOUD_RESULT") return;
      const entry = pending.get(msg.id);
      if (!entry) return;
      if (!entry.options) {
        if (msg.result?.ok === false && !Array.isArray(msg.result.results)) finish(msg.id, msg.result.error || "网盘操作失败，请检查扩展设置。");
        else finish(msg.id, null, msg.result);
        return;
      }
      const options = entry.options;
      if (msg.type === "headers") {
        entry.response = { status: msg.status, statusText: msg.statusText,
          finalUrl: msg.finalUrl, responseHeaders: msg.responseHeaders };
        options.onreadystatechange?.({ ...entry.response, readyState: 2 });
      } else if (msg.type === "data") {
        const bytes = Uint8Array.from(atob(msg.data), ch => ch.charCodeAt(0));
        entry.chunks.push(bytes); entry.loaded += bytes.length;
        options.onprogress?.({ loaded: entry.loaded, total: entry.loaded, lengthComputable: false });
      } else if (msg.type === "end") {
        const bytes = new Uint8Array(entry.loaded);
        let offset = 0;
        for (const chunk of entry.chunks) { bytes.set(chunk, offset); offset += chunk.length; }
        const text = new TextDecoder().decode(bytes);
        let response = text;
        if (options.responseType === "json") { try { response = JSON.parse(text); } catch (_) { response = null; } }
        else if (options.responseType === "arraybuffer") response = bytes.buffer;
        else if (options.responseType === "blob") response = new Blob([bytes]);
        pending.delete(msg.id); clearTimeout(entry.timer);
        options.onload?.({ ...entry.response, response, responseText: text, readyState: 4 });
      } else if (msg.type === "error") finish(msg.id, "网盘请求失败，请检查本机启动器和网络。");
    });
    function request(options) {
      const key = id();
      const timer = setTimeout(() => {
        const entry = pending.get(key);
        if (!entry) return;
        pending.delete(key); post({ id: id(), op: "abort", request: key });
        (options.ontimeout || options.onerror)?.({ status: 0, statusText: "请求超时" });
      }, options.timeout || 45000);
      pending.set(key, { options, timer, chunks: [], loaded: 0 });
      queueMicrotask(() => {
        if (!pending.has(key)) return;
        options.onloadstart?.();
        post({ id: key, op: "request", options: {
          url: String(options.url), method: (options.method || "GET").toUpperCase(),
          headers: options.headers || {}, data: options.data,
          anonymous: options.anonymous === true
        } });
      });
      return { abort() {
        if (!pending.delete(key)) return;
        clearTimeout(timer); post({ id: id(), op: "abort", request: key });
        options.onabort?.({ status: 0, statusText: "已中止" });
      } };
    }
    return {
      rpc, request,
      async init() {
        const key = id();
        const result = await new Promise((resolve, reject) => {
          const timer = setTimeout(() => finish(key, "网盘扩展初始化失败，请刷新页面。"), 10000);
          pending.set(key, { resolve, reject, timer, init: true });
          post({ id: key, op: "init" });
        });
        for (const [name, value] of Object.entries(result?.values || {})) values.set(name, value);
      },
      getValue(name) { return values.has(name) ? structuredClone(values.get(name)) : undefined; },
      setValue(name, value) {
        values.set(name, structuredClone(value));
        if (name === "setting_ui_theme") rpc("save", { key: name, value }).catch(() => {});
      },
      deleteValue(name) { values.delete(name); },
      getResourceText(name) { return resources[name] || ""; }
    };
  }
  return { create };
});
