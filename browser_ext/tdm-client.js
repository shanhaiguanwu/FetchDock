/* Local task transport, shared with the bundled LinkSwift userscript. */
(function (root, factory) {
  if (typeof module === "object" && module.exports) module.exports = factory();
  else root.TDMClient = factory();
})(typeof self !== "undefined" ? self : this, function () {
  "use strict";
  function create(request, launch) {
    let port = 0, status = null, starting = null;
    async function probe(p) {
      try {
        const data = await request("http://127.0.0.1:" + p + "/ping", { timeout: 350 });
        if (data && data.ok && data.app === "tdm" && data.bridge) return { port: p, data };
      } catch (_) { /* try next local port */ }
      return null;
    }
    async function find() {
      const first = port || 16788;
      const others = Array.from({ length: 10 }, (_, i) => 16788 + i).filter(p => p !== first);
      const found = await probe(first) || (await Promise.all(others.map(probe))).find(Boolean);
      port = found?.port || 0;
      status = found?.data || null;
      return port;
    }
    async function ensure() {
      if (starting) return starting;
      starting = (async () => {
        const available = await find();
        if (available) return available;
        if (!launch) throw new Error("下载器未启动，请打开下载器并开启浏览器增强。");
        const result = await launch();
        if (!result || !result.ok) throw new Error("启动失败，请检查本机启动器安装和浏览器增强设置。");
        port = result.port;
        const launched = await find();
        if (!launched) throw new Error("下载器启动后未就绪，请查看下载器窗口。");
        return launched;
      })();
      try { return await starting; } finally { starting = null; }
    }
    async function push(items, options) {
      options = options || {};
      if (!Array.isArray(items) || !items.length) throw new Error("没有可提交的任务。");
      // Build and validate all batches before the first POST.
      const batches = [];
      let batch = [];
      let reconnectToken;
      const source = options.source || "browser-extension";
      const body = list => JSON.stringify({ source,
        skip_check: options.skip_check === true,
        ...(options.defer_precheck ? { defer_precheck: true } : {}),
        ...(reconnectToken ? { reconnect_token: reconnectToken } :
          options.directory_request ? { directory_request: options.directory_request } : {}),
        items: list });
      for (const item of items) {
        let url;
        try { url = new URL(item.url); } catch (_) { throw new Error("任务地址无效。"); }
        if (!/^https?:$/.test(url.protocol)) throw new Error("任务必须使用 HTTP/HTTPS。");
        if (new TextEncoder().encode(body([item])).length > 7 * 1024 * 1024) throw new Error("单个任务过大。");
        if (batch.length === 50 || new TextEncoder().encode(body([...batch, item])).length > 7 * 1024 * 1024) {
          batches.push(batch); batch = [];
        }
        batch.push(item);
      }
      if (batch.length) batches.push(batch);
      const p = await ensure();
      if (items.length === 1 && (source === "browser-extension" || source === "cloud-extension")) {
        reconnectToken = status?.reconnect_token;
      }
      if (!reconnectToken && options.directory_request && status?.choose_directory !== true) {
        throw new Error("当前桌面版不支持逐次选择目录，请更新 FetchDock。");
      }
      const results = [];
      let added = 0;
      for (let i = 0; i < batches.length; i++) {
        let data;
        try {
          data = await request("http://127.0.0.1:" + p + "/add", {
            method: "POST", body: body(batches[i]), timeout: 15000
          });
          if (!data || data.ok !== true || !Array.isArray(data.results) ||
              data.results.length !== batches[i].length ||
              data.results.some(r => !r || typeof r.ok !== "boolean") ||
              data.added !== data.results.filter(r => r.ok).length) throw new Error("unconfirmed");
        } catch (_) {
          // A timed-out POST may already be accepted. Never automatically resend it.
          const uncertain = batches[i].map(() => ({ ok: false, uncertain: true,
            message: "提交结果未确认，请先查看下载器，避免重复提交。" }));
          const unsent = batches.slice(i + 1).flat().map(() => ({ ok: false, message: "尚未提交" }));
          return { ok: false, added, uncertain: true, results: results.concat(uncertain, unsent),
            error: "部分提交结果未确认，请先查看下载器。" };
        }
        added += data.added;
        results.push(...data.results);
      }
      const outcome = { ok: true, added, results };
      if (added && reconnectToken) outcome.awaiting_reconnect = true;
      else if (added && options.directory_request) outcome.awaiting_directory = true;
      return outcome;
    }
    return { find, ensure, push, getStatus: () => status };
  }
  return { create };
});
