/** 多线程下载器助手 · 设置页逻辑（改动即存） */
(function () {
  "use strict";

  var DEFAULTS = { tdm_send_cookies: true, tdm_precheck: true, tdm_auto_start: true, tdm_save_location: "default" };
  const saveLocation = document.getElementById("save-location");

  const capture = document.getElementById("capture-downloads");
  const captureStatus = document.getElementById("capture-status");
  const downloadPermission = { permissions: ["downloads"] };
  async function refreshCapture() {
    capture.checked = await chrome.permissions.contains(downloadPermission);
  }
  refreshCapture().then(() => { capture.disabled = false; }).catch(() => {
    captureStatus.textContent = "无法读取浏览器下载权限。";
  });
  capture.addEventListener("change", async function () {
    capture.disabled = true;
    captureStatus.textContent = "";
    try {
      const granted = capture.checked
        ? await chrome.permissions.request(downloadPermission)
        : await chrome.permissions.remove(downloadPermission);
      if (!granted) captureStatus.textContent = "浏览器未更改下载权限。";
    } catch (_) {
      captureStatus.textContent = "无法更改浏览器下载权限。";
    } finally {
      try { await refreshCapture(); } catch (_) { capture.checked = false; }
      capture.disabled = false;
    }
  });

  chrome.storage.sync.get(DEFAULTS, function (v) {
    document.getElementById("send-cookies").checked = v.tdm_send_cookies !== false;
    document.getElementById("precheck").checked = v.tdm_precheck !== false;
    document.getElementById("auto-start").checked = v.tdm_auto_start !== false;
    saveLocation.value = v.tdm_save_location === "ask" ? "ask" : "default";
    saveLocation.disabled = false;
  });

  function save() {
    var payload = {
      tdm_send_cookies: document.getElementById("send-cookies").checked,
      tdm_precheck: document.getElementById("precheck").checked,
      tdm_auto_start: document.getElementById("auto-start").checked,
      tdm_save_location: saveLocation.value,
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
  saveLocation.addEventListener("change", save);
  var DEFAULT_SOURCE_CMD = "python native_host.py --install " + chrome.runtime.id;
  var PLACEHOLDER_PACKAGED_CMD = '& "<FetchDock安装目录>\\FetchDockNative.exe" --install ' + chrome.runtime.id;

  function sanitizePath(value) {
    return String(value).replace(/"/g, "");
  }

  function applyDesktopPaths(status) {
    var sourceField = document.getElementById("install-command");
    var packagedField = document.getElementById("install-command-packaged");
    var pathNote = document.getElementById("detected-paths");
    var hostPath = status && typeof status.native_host_path === "string" ? status.native_host_path.trim() : "";
    var extDir = status && typeof status.extension_dir === "string" ? status.extension_dir.trim() : "";

    sourceField.value = DEFAULT_SOURCE_CMD;
    packagedField.value = PLACEHOLDER_PACKAGED_CMD;
    if (hostPath) {
      if (/\.py$/i.test(hostPath)) {
        sourceField.value = 'python "' + sanitizePath(hostPath) + '" --install ' + chrome.runtime.id;
      } else {
        packagedField.value = '& "' + sanitizePath(hostPath) + '" --install ' + chrome.runtime.id;
      }
    }
    if (pathNote) {
      if (hostPath || extDir) {
        var parts = [];
        if (hostPath) parts.push("启动器：" + hostPath);
        if (extDir) parts.push("扩展目录：" + extDir);
        pathNote.textContent = "已连接桌面端，命令已自动填入实际路径（" + parts.join("；") + "）。";
      } else {
        pathNote.textContent = "未检测到运行中的 FetchDock 桌面端，请先启动下载器，或将占位路径替换为实际安装目录。";
      }
    }
  }

  applyDesktopPaths(null);
  if (chrome.runtime && typeof chrome.runtime.sendMessage === "function") {
    chrome.runtime.sendMessage({ type: "pingBridge" }, function (response) {
      if (chrome.runtime.lastError) return;
      if (response && response.ok && response.status) {
        applyDesktopPaths(response.status);
      }
    });
  }

  document.getElementById("start-downloader").addEventListener("click", function () {
    var button = this, status = document.getElementById("launch-status");
    button.disabled = true;
    status.textContent = "正在启动…";
    chrome.runtime.sendMessage({ type: "startDownloader" }, function (response) {
      button.disabled = false;
      if (response && response.ok) {
        status.textContent = "下载器已就绪";
        if (response.status) applyDesktopPaths(response.status);
      } else {
        status.textContent = (response && response.error) || "启动失败，请检查本机启动器安装。";
      }
    });
  });

  // 复制按钮：只读取只读输入框的当前值，不参与任何保存逻辑
  Array.prototype.forEach.call(document.querySelectorAll("[data-copy]"), function (button) {
    button.addEventListener("click", function () {
      var field = document.getElementById(button.dataset.copy);
      if (!field) return;
      var label = button.textContent;
      function done() {
        button.textContent = "已复制";
        setTimeout(function () { button.textContent = label; }, 1200);
      }
      function fallback() {
        try {
          field.focus();
          field.select();
          if (document.execCommand && document.execCommand("copy")) done();
        } catch (_) { /* 复制失败时按钮保持原样 */ }
      }
      if (navigator.clipboard && navigator.clipboard.writeText) {
        navigator.clipboard.writeText(field.value).then(done, fallback);
      } else {
        fallback();
      }
    });
  });
})();
