/* A page can request only a launch, after a real click on a LinkSwift push button. */
(function () {
  "use strict";
  if (!window.TDMShared.isLinkSwiftPage(location.href) || window !== window.top) return;
  let authorizedUntil = 0;
  document.addEventListener("click", event => {
    if (event.isTrusted && event.target && typeof event.target.closest === "function" &&
        event.target.closest('[action="tdmpush"], .pl-button-mode[data-mode="tdm"]')) {
      authorizedUntil = Date.now() + 120000;
    }
  }, true);
  window.addEventListener("message", event => {
    const message = event.data;
    if (event.source !== window || event.origin !== location.origin ||
        !message || message.type !== "TDM_LINKSWIFT_LAUNCH" ||
        typeof message.id !== "string" || !/^[a-zA-Z0-9-]{16,64}$/.test(message.id)) return;
    const reply = (status, port) => window.postMessage({
      type: "TDM_LINKSWIFT_LAUNCH_RESULT", id: message.id, status,
      ...(status === "ready" ? { port } : {})
    }, location.origin);
    if (Date.now() > authorizedUntil || !authorizedUntil) {
      reply("gesture_required");
      return;
    }
    authorizedUntil = 0;
    reply("starting");
    try {
      chrome.runtime.sendMessage({ type: "launchForLinkSwift" }, response => {
        if (chrome.runtime.lastError || !response || !response.ok) reply("error");
        else reply("ready", response.port);
      });
    } catch (_) { reply("error"); }
  });
})();
