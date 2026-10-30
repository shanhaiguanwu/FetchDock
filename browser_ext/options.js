/** 多线程下载器助手 · 设置页逻辑（改动即存） */
(function () {
  "use strict";

  var DEFAULTS = { tdm_send_cookies: true, tdm_precheck: true, tdm_auto_start: true };

  chrome.storage.sync.get(DEFAULTS, function (v) {
    document.getElementById("send-cookies").checked = v.tdm_send_cookies !== false;
    document.getElementById("precheck").checked = v.tdm_precheck !== false;
    document.getElementById("auto-start").checked = v.tdm_auto_start !== false;
  });

  function save() {
    var payload = {
      tdm_send_cookies: document.getElementById("send-cookies").checked,
      tdm_precheck: document.getElementById("precheck").checked,
      tdm_auto_start: document.getElementById("auto-start").checked,
    };
    chrome.storage.sync.set(payload, function () {
      var el = document.getElementById("saved");
      el.style.visibility = "visible";
      setTimeout(function () { el.style.visibility = "hidden"; }, 1200);
    });
  }

  document.getElementById("send-cookies").addEventListener("change", save);
  document.getElementById("precheck").addEventListener("change", save);
  document.getElementById("auto-start").addEventListener("change", save);
  document.getElementById("install-command").value = "python native_host.py --install " + chrome.runtime.id;
  document.getElementById("install-command-packaged").value = '& "$env:LOCALAPPDATA\\Programs\\FetchDock\\FetchDockNative.exe" --install ' + chrome.runtime.id;
  document.getElementById("start-downloader").addEventListener("click", function () {
    var button = this, status = document.getElementById("launch-status");
    button.disabled = true;
    status.textContent = "正在启动…";
    chrome.runtime.sendMessage({ type: "startDownloader" }, function (response) {
      button.disabled = false;
      status.textContent = response && response.ok ? "下载器已就绪" :
        (response && response.error || "启动失败，请检查本机启动器安装。");
    });
  });
})();
