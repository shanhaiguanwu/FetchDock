/** Share the appearance preference between extension pages. */
(async function () {
  "use strict";

  const key = "fetchdock_theme";
  const root = document.documentElement;
  const button = document.getElementById("theme-toggle");
  const storage = chrome.storage.local;

  function apply(theme) {
    root.dataset.theme = theme === "light" ? "light" : "dark";
    button.textContent = root.dataset.theme === "light" ? "切换到浅黑" : "切换到象牙白";
  }

  let observedChange = false;
  chrome.storage.onChanged.addListener((changes, area) => {
    if (area === "local" && changes[key]) {
      observedChange = true;
      apply(changes[key].newValue);
    }
  });

  try {
    const saved = await storage.get(key);
    if (!observedChange) apply(saved[key]);
  } catch (error) {
    console.warn("无法读取 FetchDock 外观设置。", error);
  }

  button.disabled = false;
  let saving = false;
  button.addEventListener("click", async () => {
    if (saving) return;
    const theme = root.dataset.theme === "light" ? "dark" : "light";
    apply(theme);
    saving = true;
    try {
      await storage.set({ [key]: theme });
      button.removeAttribute("title");
    } catch (error) {
      button.title = "外观设置保存失败，本次切换仍然生效。";
      console.warn(button.title, error);
    } finally {
      saving = false;
    }
  });
})();
