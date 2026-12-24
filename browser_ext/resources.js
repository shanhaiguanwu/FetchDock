/**
 * 多线程下载器助手 · 资源页面逻辑
 * ==================================
 * 展示当前标签页的「可下载资源」：
 *   - DOM 扫描结果（链接/图片/视频标签）
 *   - 网络嗅探结果（页面加载过程中出现的媒体/文件请求）
 * 勾选后一键发送到本机下载器。
 */
(function () {
  "use strict";

  var S = window.TDMShared;
  var $ = function (id) { return document.getElementById(id); };
  var browserOnly = chrome.runtime.getManifest?.().permissions?.includes("nativeMessaging") === false;

  var tabId = 0;
  var allItems = [];      // 全部资源（已去重）
  var filtered = [];      // 过滤后
  var pageUrl = "";
  var loading = false;
  var sending = false;
  var refreshPending = false;
  var scanNotice = "";

  // 分组的展示顺序
  var GROUP_ORDER = ["stream", "video", "audio", "image", "archive",
    "doc", "app", "model", "file"];

  // ---- 下载器任务面板：轮询 /tasks，操作走 /action ----
  var TASK_POLL_MS = 2000;
  var taskTimer = 0;
  var taskBusy = false;
  var tasksVisible = false;
  var STATE_LABEL = { idle: "等待", probing: "探测中", running: "下载中", paused: "已暂停",
    merging: "合并中", done: "已完成", error: "出错", expired: "已过期", cancelled: "已取消",
    queued: "排队中" };

  function initTaskPanel() {
    $("tasks-toggle").addEventListener("click", function () {
      tasksVisible = !tasksVisible;
      this.textContent = tasksVisible ? "收起" : "展开";
      this.setAttribute("aria-expanded", tasksVisible ? "true" : "false");
      $("tasks-body").hidden = !tasksVisible;
    });
    $("tasks-refresh").addEventListener("click", pollTasks);
    pollTasks();
  }

  function pollTasks() {
    clearTimeout(taskTimer);
    if (document.hidden) { taskTimer = setTimeout(pollTasks, TASK_POLL_MS); return; }
    chrome.runtime.sendMessage({ type: "listTasks" }, function (resp) {
      var panel = $("tasks-panel");
      var body = $("tasks-body");
      if (!resp || !resp.ok) {
        // 下载器离线：保持面板隐藏（标题行的状态胶囊已经在提示）；其他错误显示原因
        panel.hidden = !resp || resp.error === "bridge offline";
        body.textContent = panel.hidden ? "" : "无法读取下载器任务：" + (resp.error || "");
        $("tasks-count").textContent = "";
        taskTimer = setTimeout(pollTasks, TASK_POLL_MS);
        return;
      }
      var tasks = resp.tasks || [];
      panel.hidden = false;
      $("tasks-count").textContent = tasks.length ? tasks.length + " 项" : "";
      renderTasks(tasks);
      taskTimer = setTimeout(pollTasks, TASK_POLL_MS);
    });
  }

  function renderTasks(tasks) {
    var body = $("tasks-body");
    body.innerHTML = "";
    if (!tasks.length) {
      var e = document.createElement("div");
      e.className = "tasks-empty";
      e.textContent = "下载器当前没有任务。";
      body.appendChild(e);
      return;
    }
    for (var i = 0; i < tasks.length; i++) body.appendChild(buildTaskRow(tasks[i]));
  }

  function buildTaskRow(t) {
    var row = document.createElement("div");
    row.className = "task-row state-" + (t.state || "");
    row.dataset.id = t.id;

    var info = document.createElement("div");
    info.className = "task-info";
    var head = document.createElement("div");
    head.className = "task-head";
    var name = document.createElement("div");
    name.className = "task-name";
    name.textContent = t.name || "（未命名）";
    name.title = t.name || "";
    head.appendChild(name);
    var stateLabel = STATE_LABEL[t.state] || t.state || "";
    if (stateLabel) {
      var state = document.createElement("span");
      state.className = "badge badge-outline dot task-state";
      state.dataset.state = t.state || "idle";
      state.textContent = stateLabel;
      head.appendChild(state);
    }
    var bar = document.createElement("div");
    bar.className = "task-bar";
    var fill = document.createElement("div");
    fill.className = "task-bar-fill";
    fill.style.width = Math.round((t.progress || 0) * 100) + "%";
    bar.appendChild(fill);
    var meta = document.createElement("div");
    meta.className = "task-meta";
    meta.textContent = (STATE_LABEL[t.state] || t.state || "") +
      (t.total ? " · " + S.formatSize(t.downloaded || 0) + " / " + S.formatSize(t.total) :
        (t.downloaded ? " · " + S.formatSize(t.downloaded) : "")) +
      (t.speed && t.state === "running" ? " · " + S.formatSize(t.speed) + "/s" : "");
    info.appendChild(head);
    info.appendChild(bar);
    info.appendChild(meta);
    if (t.error) {
      var err = document.createElement("div");
      err.className = "task-error";
      err.textContent = t.error;
      info.appendChild(err);
    }

    var ops = document.createElement("div");
    ops.className = "task-ops";
    var canPause = t.state === "running" || t.state === "probing";
    var canResume = t.state === "paused" || t.state === "error" || t.state === "expired";
    if (canPause) ops.appendChild(taskButton("暂停", "pause", t.id));
    if (canResume) ops.appendChild(taskButton("继续", "resume", t.id, true));
    if (canPause || canResume) ops.appendChild(taskButton("取消", "cancel", t.id));
    if (t.state === "done") ops.appendChild(taskButton("打开", "open", t.id));

    row.appendChild(info);
    row.appendChild(ops);
    return row;
  }

  function taskButton(label, action, id, primary) {
    var b = document.createElement("button");
    b.type = "button";
    b.className = "btn-mini" + (primary ? " primary" : "");
    b.textContent = label;
    b.addEventListener("click", function () { runTaskAction(id, action, b); });
    return b;
  }

  function runTaskAction(id, action, button) {
    if (taskBusy) return;
    taskBusy = true;
    var old = button.textContent;
    button.disabled = true;
    button.textContent = "…";
    chrome.runtime.sendMessage({ type: "taskAction", id: id, action: action }, function (resp) {
      taskBusy = false;
      button.disabled = false;
      button.textContent = old;
      if (chrome.runtime.lastError || !resp) {
        setFooter("操作失败：扩展后台无响应。", "err");
      } else if (resp.ok) {
        setFooter(resp.message || "操作成功。", "ok");
      } else {
        setFooter("操作失败：" + (resp.error || ""), "err");
      }
      pollTasks();
    });
  }

  function init() {
    var m = location.search.match(/[?&]tab=(\d+)/);
    tabId = m ? parseInt(m[1], 10) : 0;
    $("filter").addEventListener("input", render);
    $("resource-type").addEventListener("change", render);
    document.addEventListener("visibilitychange", function () {
      if (!document.hidden) load();
    });
    chrome.storage?.onChanged.addListener(function (changes, area) {
      if (area === "session" && changes["sniff:" + tabId] && !document.hidden) load();
    });
    $("sel-all").addEventListener("click", function () {
      setCheckedAll(true);
    });
    $("sel-none").addEventListener("click", function () {
      setCheckedAll(false);
    });
    $("reload").addEventListener("click", load);
    $("send").addEventListener("click", send);
    if (browserOnly) {
      $("bridge-status").hidden = true;
      $("blob-hint").textContent = "此页面含有分段播放的媒体。列表仅显示可直接下载的文件。";
    } else {
      $("send-location").hidden = false;
      checkBridge();
      initTaskPanel();
    }
    updateSendBtn();
    load();
  }

  function checkBridge() {
    var pill = $("bridge-status");
    chrome.runtime.sendMessage({ type: "pingBridge" }, function (resp) {
      if (resp && resp.ok) {
        pill.textContent = "下载器在线（端口 " + resp.port + "）";
        pill.className = "bridge-pill on";
      } else {
        pill.textContent = "下载器未启动";
        pill.className = "bridge-pill off";
      }
    });
  }

  function load() {
    if (loading || sending) {
      refreshPending = true;
      return;
    }
    refreshPending = false;
    loading = true;
    var empty = $("empty");
    empty.textContent = "正在扫描…";
    empty.hidden = false;
    $("list").textContent = "";
    updateSendBtn();
    chrome.runtime.sendMessage({ type: "getResources", tabId: tabId }, function (resp) {
      loading = false;
      if (!resp?.ok) {
        allItems = [];
        filtered = [];
        empty.textContent = resp?.error ||
          "扫描失败：请刷新原网页，确认扩展可以访问该网站，再重新扫描。";
        $("scan-hint").textContent = "";
        $("blob-hint").hidden = true;
        updateSendBtn();
        if (refreshPending) load();
        return;
      }
      var old = new Map(allItems.map(function (item) { return [item.url, item]; }));
      if (pageUrl && resp.pageUrl && pageUrl !== resp.pageUrl) {
        old.clear();
      }
      allItems = (resp.merged || []).filter(function (item) {
        return !browserOnly || (item.category !== "stream" && S.classify(item.url) !== "stream");
      });
      for (var item of allItems) {
        var previous = old.get(item.url);
        item._checked = !!previous?._checked;
        item._uncertain = !!previous?._uncertain;
      }
      pageUrl = resp.pageUrl || pageUrl;
      $("page-title").textContent = resp.title || pageUrl;
      $("page-title").title = pageUrl;
      $("blob-hint").hidden = !resp.blobHint;
      scanNotice = [resp.error, resp.limited ? "部分资源达到扫描上限，仅显示已收集的结果。" : ""]
        .filter(Boolean).join(" ");
      render();
      if (refreshPending) load();
    });
  }

  function render() {
    if (loading) return;
    var keyword = $("filter").value.trim().toLowerCase();
    var view = $("resource-type").value;
    $("scan-hint").textContent = scanNotice;
    filtered = allItems.filter(function (item) {
      var media = ["stream", "video", "audio"].includes(item.category);
      switch (view) {
        case "primary": if (!(item.primary ?? (item.category !== "image"))) return false; break;
        case "media": if (!media) return false; break;
        case "files": if (media || item.category === "image") return false; break;
        case "image": if (item.category !== "image") return false; break;
      }
      return !keyword || (item.name || "").toLowerCase().includes(keyword) ||
        item.url.toLowerCase().includes(keyword);
    });

    var list = $("list");
    list.textContent = "";
    var empty = $("empty");
    empty.hidden = filtered.length > 0;
    if (!filtered.length) {
      empty.textContent = keyword ? "没有符合筛选条件的资源。" :
        allItems.length ? "当前分类没有资源，可以切换到「全部资源」。" :
        "暂未发现可下载资源。若网页需要点击下载或播放，请操作后再返回此页。";
    }
    for (var category of GROUP_ORDER) {
      var items = filtered.filter(function (item) { return (item.category || "file") === category; });
      if (items.length) list.appendChild(buildGroup(category, items));
    }
    updateSendBtn();
  }

  function buildGroup(cat, arr) {
    var sec = document.createElement("section");
    sec.className = "group";

    var head = document.createElement("div");
    head.className = "group-head";
    var h2 = document.createElement("h2");
    h2.textContent = S.CAT_LABEL[cat] || cat;
    var cnt = document.createElement("span");
    cnt.className = "count";
    cnt.textContent = arr.length + " 项";
    var all = document.createElement("button");
    all.type = "button";
    all.className = "btn btn-ghost btn-sm group-all";
    all.textContent = "本组全选";
    all.addEventListener("click", function () {
      for (var k = 0; k < arr.length; k++) {
        if (!arr[k]._uncertain) arr[k]._checked = true;
      }
      render();
    });
    head.appendChild(h2);
    head.appendChild(cnt);
    head.appendChild(all);
    sec.appendChild(head);

    for (var j = 0; j < arr.length; j++) {
      sec.appendChild(buildItem(arr[j], cat));
    }
    return sec;
  }

  function buildItem(it, cat) {
    var row = document.createElement("label");
    row.className = "item";

    var cb = document.createElement("input");
    cb.type = "checkbox";
    cb.checked = !!it._checked;
    cb.disabled = !!it._uncertain;
    cb.addEventListener("change", function () {
      it._checked = cb.checked;
      updateSendBtn();
    });

    var info = document.createElement("div");
    info.className = "info";
    var name = document.createElement("div");
    name.className = "name";
    name.textContent = it.name || S.filenameFromUrl(it.url);
    var url = document.createElement("div");
    url.className = "url";
    url.textContent = new URL(it.url).hostname;
    info.appendChild(name);
    info.appendChild(url);

    var meta = document.createElement("div");
    meta.className = "meta";
    if (it.size) {
      var sz = document.createElement("span");
      sz.className = "badge size";
      sz.textContent = S.formatSize(it.size);
      meta.appendChild(sz);
    }
    var from = document.createElement("span");
    from.className = "badge " + (it.from === "sniff" ? "sniff" : "dom");
    from.textContent = it._uncertain ? "提交待确认" :
      it.from === "both" ? "页面与嗅探" : it.from === "sniff" ? "网络嗅探" : "页面";
    meta.appendChild(from);
    var extension = S.getExt(it.name || "") || S.getExt(it.url);
    if (extension) {
      var format = document.createElement("span");
      format.className = "badge";
      format.textContent = extension.toUpperCase();
      meta.appendChild(format);
    }

    row.appendChild(cb);
    row.appendChild(info);
    row.appendChild(meta);

    var copy = document.createElement("button");
    copy.type = "button";
    copy.className = "btn btn-outline btn-sm item-copy";
    copy.textContent = "复制";
    copy.title = "复制链接地址";
    copy.addEventListener("click", function (event) {
      event.preventDefault();   // 不触发外层 label 的勾选行为
      copyText(it.url, copy);
    });
    row.appendChild(copy);
    return row;
  }

  /** 复制文本到剪贴板，按钮短暂显示「已复制」；失败时保持原样。 */
  function copyText(text, button) {
    var label = button.textContent;
    function done() {
      button.textContent = "已复制";
      setTimeout(function () { button.textContent = label; }, 1200);
    }
    function fallback() {
      try {
        var area = document.createElement("textarea");
        area.value = text;
        area.setAttribute("readonly", "");
        area.style.position = "fixed";
        area.style.opacity = "0";
        document.body.appendChild(area);
        area.select();
        if (document.execCommand("copy")) done();
        document.body.removeChild(area);
      } catch (_) { /* 复制失败时按钮保持原样 */ }
    }
    if (navigator.clipboard && navigator.clipboard.writeText) {
      navigator.clipboard.writeText(text).then(done, fallback);
    } else {
      fallback();
    }
  }

  function setCheckedAll(v) {
    for (var item of v ? filtered : allItems) {
      if (!item._uncertain) item._checked = v;
    }
    render();
  }

  function checkedItems() {
    return allItems.filter(function (item) { return item._checked && !item._uncertain; });
  }

  function updateSendBtn() {
    var n = checkedItems().length;
    var hidden = n - filtered.filter(function (item) { return item._checked; }).length;
    var label = browserOnly ? "下载选中资源" : "发送到 FetchDock";
    $("send").textContent = n ? label + "（" + n + "）" : label;
    $("count-hint").textContent = loading ? "" : "显示 " + filtered.length + " / " + allItems.length +
      " 项 · 已选 " + n + " 项" + (hidden > 0 ? "（" + hidden + " 项不在当前列表）" : "");
    $("send").disabled = loading || sending || !n;
    $("reload").disabled = loading || sending;
    $("sel-all").disabled = loading || sending || !filtered.length;
    $("sel-none").disabled = loading || sending || !n;
  }

  function send() {
    var items = checkedItems();
    if (!items.length) {
      setFooter("没有勾选任何资源。", "err");
      return;
    }
    if (loading || sending) return;
    sending = true;
    updateSendBtn();
    setFooter(browserOnly ? "正在添加 " + items.length + " 项到浏览器下载…" :
      "正在发送 " + items.length + " 个任务到下载器…", "");
    chrome.runtime.sendMessage({
      type: "sendToDownloader",
      referer: pageUrl,
      check: false,            // 用户明确勾选的资源不做「网页链接」预检
      ...(browserOnly ? {} : { saveLocation: $("send-location").value }),
      items: items.map(function (it) {
        return { url: it.url, filename: it.name || "" };
      }),
    }, function (resp) {
      sending = false;
      if (refreshPending) setTimeout(load, 0);
      updateSendBtn();
      if (browserOnly) {
        var browserResults = resp?.results || [];
        var started = 0;
        for (var i = 0; i < browserResults.length; i++) {
          if (!browserResults[i].ok) continue;
          items[i]._checked = false;
          started++;
        }
        var failed = items.length - started;
        var failure = browserResults.find(function (r) { return !r.ok; });
        var status = "已加入浏览器下载 " + started + " 项";
        if (failed) status += "，未能添加 " + failed + " 项（" +
          (failure?.message || "扩展后台无响应") + "）";
        setFooter(status + "。", failed ? "err" : "ok");
        render();
        return;
      }
      if (!resp) {
        setFooter("发送失败：扩展后台无响应。", "err");
        return;
      }
      if (resp.error === "bridge offline") {
        setFooter("发送失败：下载器未启动，请先打开 FetchDock。", "err");
        checkBridge();
        return;
      }
      var results = resp.results || [];
      var okN = results.filter(function (r) { return r.ok; }).length;
      var badN = results.length - okN;
      for (var i = 0; i < items.length; i++) {
        if (results[i]?.ok || results[i]?.uncertain) items[i]._checked = false;
        if (results[i]?.uncertain) items[i]._uncertain = true;
      }
      render();
      if (resp.uncertain) {
        setFooter("已确认提交 " + okN + " 项，其余提交结果未确认；请先查看下载器，避免重复添加。", "err");
      } else if (resp.ok && badN === 0 && okN > 0) {
        var notice = "已发送 " + okN + " 个任务到下载器，去下载器窗口查看进度吧。";
        if (resp.awaiting_reconnect) notice = "请在 FetchDock 确认回接旧任务。";
        else if (resp.awaiting_directory) notice = "请在 FetchDock 为这 " + okN + " 项选择下载目录。";
        setFooter(notice, "ok");
      } else if (okN > 0) {
        setFooter("已发送 " + okN + " 个，失败 " + badN + " 个（" +
          (results.find(function (r) { return !r.ok; }).message || "") + "）", "err");
      } else {
        setFooter("全部发送失败：" +
          (results[0] && results[0].message || resp.error || "未知原因"), "err");
      }
    });
  }

  function setFooter(msg, cls) {
    var f = document.querySelector("footer");
    f.textContent = msg;
    f.className = cls || "";
  }

  init();
})();
