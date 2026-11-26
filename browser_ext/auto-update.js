/* Reload an unpacked extension only after its installed files and desktop agree. */
(function (root, factory) {
  if (typeof module === "object" && module.exports) module.exports = factory();
  else root.TDMAutoUpdate = factory();
})(typeof self !== "undefined" ? self : this, function () {
  const alarmName = "fetchdock-extension-update";
  function version(value) {
    if (!/^\d{1,5}(?:\.\d{1,5}){2,3}$/.test(value || "")) return null;
    const parts = value.split(".").map(Number);
    if (parts.some(n => n > 65535)) return null;
    while (parts.length < 4) parts.push(0);
    return parts;
  }
  function newer(disk, loaded) {
    const a = version(disk), b = version(loaded);
    if (!a || !b) return false;
    for (let i = 0; i < 4; i++) {
      if (a[i] !== b[i]) return a[i] > b[i];
    }
    return false;
  }
  function attach(chrome, readDesktop, isBusy, fetchFile = fetch) {
    let reloading = false, checking = false;
    async function check() {
      if (reloading || checking || isBusy()) return;
      checking = true;
      try {
        const response = await fetchFile(chrome.runtime.getURL("manifest.json"), { cache: "no-store" });
        if (!response.ok) return;
        const disk = await response.json();
        if (!newer(disk.version, chrome.runtime.getManifest().version)) return;
        const desktop = await readDesktop();
        if (!desktop || !desktop.ok || desktop.app !== "tdm" ||
            desktop.extension_version !== disk.version || isBusy()) return;
        reloading = true;
        chrome.runtime.reload();
      } catch (_) {
        // Offline, partially installed files, or another loaded directory: retry next alarm.
      } finally { checking = false; }
    }
    async function schedule() {
      if (!await chrome.alarms.get(alarmName)) {
        await chrome.alarms.create(alarmName, { periodInMinutes: 1 });
      }
    }
    chrome.alarms.onAlarm.addListener(alarm => { if (alarm.name === alarmName) check(); });
    chrome.runtime.onInstalled.addListener(() => { schedule().catch(() => {}); });
    chrome.runtime.onStartup.addListener(() => { schedule().catch(() => {}); check(); });
    schedule().catch(() => {});
    return { check };
  }
  return { attach };
});
