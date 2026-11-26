/* Isolated-world relay for the bundled cloud adapter. */
(function () {
  "use strict";
  const url = new URL(location.href);
  if (!window.TDMShared.isLinkSwiftPage(url.href) &&
      !(url.hostname === "openapi.baidu.com" && url.pathname.startsWith("/oauth/"))) return;
  if (window !== window.top) return;
  const requests = new Map();
  let authorizedUntil = 0, transaction = false;
  document.addEventListener("click", event => {
    if (event.isTrusted && event.target && event.target.closest &&
        event.target.closest('[action="tdmpush"], .pl-button-mode[data-mode="tdm"]')) {
      authorizedUntil = Date.now() + 120000;
    }
  }, true);
  chrome.runtime.onMessage.addListener((msg, sender, respond) => {
    if (msg?.type !== "pushCloudSelection" || sender.id !== chrome.runtime.id) return;
    const button = document.querySelector('.pl-button-mode[data-mode="tdm"]');
    if (msg.pageUrl !== location.href || !button || !window.TDMShared.isLinkSwiftPage(location.href)) {
      respond({ ok: false, error: "网盘推送尚未就绪，请刷新页面或进入文件列表后重试。" });
      return;
    }
    // This message comes from the browser menu; the button's synthetic click is untrusted.
    authorizedUntil = Date.now() + 120000;
    button.click();
    respond({ ok: true });
  });
  const reply = (id, value) => window.postMessage({ channel: "TDM_CLOUD_RESULT", id, ...value }, location.origin);
  window.addEventListener("message", event => {
    const msg = event.data;
    if (event.source !== window || event.origin !== location.origin ||
        !msg || msg.channel !== "TDM_CLOUD" || typeof msg.id !== "string" || msg.id.length > 80) return;
    if (msg.op === "abort") {
      const port = requests.get(msg.request);
      if (port) { port.disconnect(); requests.delete(msg.request); }
      return;
    }
    if (msg.op === "request") {
      if (requests.size >= 12 || requests.has(msg.id)) {
        reply(msg.id, { type: "error", error: "请求过多，请稍后重试。" }); return;
      }
      const port = chrome.runtime.connect({ name: "tdm-cloud-request" });
      requests.set(msg.id, port);
      port.onMessage.addListener(value => {
        reply(msg.id, value);
        if (value.type === "end" || value.type === "error") {
          requests.delete(msg.id); port.disconnect();
        }
      });
      port.onDisconnect.addListener(() => {
        const error = chrome.runtime.lastError;
        if (requests.delete(msg.id)) reply(msg.id, { type: "error", error: "网盘后台请求已中断。" });
      });
      port.postMessage(msg.options);
      return;
    }
    if (!["init", "save", "ensure", "push", "open"].includes(msg.op)) return;
    if ((msg.op === "ensure" || (msg.op === "push" && !transaction)) &&
        (!authorizedUntil || Date.now() > authorizedUntil)) {
      reply(msg.id, { result: { ok: false, error: "请点击网盘推送按钮后重试。" } }); return;
    }
    if (msg.op === "push") { transaction = false; authorizedUntil = 0; }
    chrome.runtime.sendMessage({ type: "cloudRPC", op: msg.op, key: msg.key,
      value: msg.value, items: msg.items, url: msg.url }, result => {
      const error = chrome.runtime.lastError;
      if (msg.op === "ensure") transaction = !error && result?.ok === true;
      reply(msg.id, { result: error ? { ok: false, error: "扩展已更新，请刷新网盘页面。" } : result });
    });
  });
  window.postMessage({ channel: "TDM_CLOUD_READY" }, location.origin);
})();
