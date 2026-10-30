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

  var tabId = 0;
  var allItems = [];      // 全部资源（已去重）
  var filtered = [];      // 过滤后
  var pageUrl = "";
  var hasSent = false;

  // 分组的展示顺序
  var GROUP_ORDER = ["stream", "video", "audio", "image", "archive",
    "doc", "app", "model", "file"];

  function init() {
    var m = location.search.match(/[?&]tab=(\d+)/);
    tabId = m ? parseInt(m[1], 10) : 0;
    $("filter").addEventListener("input", render);
    $("sel-all").addEventListener("click", function () {
      setCheckedAll(true);
    });
    $("sel-none").addEventListener("click", function () {
      setCheckedAll(false);
    });
    $("reload").addEventListener("click", load);
    $("send").addEventListener("click", send);
    checkBridge();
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
    var empty = $("empty");
    empty.textContent = "正在扫描…";
    empty.hidden = false;
    $("list").innerHTML = "";
    hasSent = false;
    chrome.runtime.sendMessage({ type: "getResources", tabId: tabId },
      function (resp) {
        if (!resp || !resp.ok) {
          empty.textContent = resp && resp.error || "扫描失败：无法读取页面资源（该页面可能不允许扩展访问）。";
          return;
        }
        allItems = resp.merged || [];
        pageUrl = resp.pageUrl || "";
        $("page-title").textContent = resp.title
          ? resp.title + " — " + pageUrl
          : pageUrl;
        $("blob-hint").hidden = !resp.blobHint;
        render();
      });
  }

  function render() {
    var kw = ($("filter").value || "").trim().toLowerCase();
    filtered = allItems.filter(function (it) {
      if (!kw) return true;
      return (it.name || "").toLowerCase().indexOf(kw) >= 0 ||
        (it.url || "").toLowerCase().indexOf(kw) >= 0;
    });

    var list = $("list");
    list.innerHTML = "";
    var empty = $("empty");

    if (!filtered.length) {
      empty.hidden = false;
      empty.textContent = allItems.length
        ? "没有符合筛选条件的资源。"
        : "这一页暂未发现可下载资源。\n（流媒体视频请先点播放几秒，再点「重新扫描」）";
      empty.style.whiteSpace = "pre-line";
      $("count-hint").textContent = "";
      return;
    }
    empty.hidden = true;

    var groups = {};
    for (var i = 0; i < filtered.length; i++) {
      var it = filtered[i];
      var g = it.category || "file";
      if (!groups[g]) groups[g] = [];
      groups[g].push(it);
    }

    var shown = 0;
    for (var gi = 0; gi < GROUP_ORDER.length; gi++) {
      var cat = GROUP_ORDER[gi];
      var arr = groups[cat];
      if (!arr || !arr.length) continue;
      shown += arr.length;
      list.appendChild(buildGroup(cat, arr));
    }

    var domCount = 0, sniffCount = 0;
    for (var k = 0; k < filtered.length; k++) {
      if (filtered[k].from === "sniff") sniffCount++; else domCount++;
    }
    $("count-hint").textContent =
      "共 " + filtered.length + " 项（页面元素 " + domCount +
      " / 网络嗅探 " + sniffCount + "）";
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
    var mini = document.createElement("button");
    mini.className = "btn-mini";
    mini.textContent = "本组全选";
    mini.addEventListener("click", function () {
      for (var i = 0; i < arr.length; i++) arr[i]._checked = true;
      render();
    });
    head.appendChild(h2);
    head.appendChild(cnt);
    head.appendChild(mini);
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
    cb.checked = it._checked !== false;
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
    url.textContent = it.url;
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
    from.textContent = it.from === "sniff" ? "嗅探" : "页面";
    meta.appendChild(from);
    if (it.category === "stream") {
      var hot = document.createElement("span");
      hot.className = "badge hot";
      hot.textContent = "流媒体";
      meta.appendChild(hot);
    }

    row.appendChild(cb);
    row.appendChild(info);
    row.appendChild(meta);
    return row;
  }

  function setCheckedAll(v) {
    for (var i = 0; i < filtered.length; i++) {
      filtered[i]._checked = v;
    }
    render();
  }

  function checkedItems() {
    var out = [];
    for (var i = 0; i < allItems.length; i++) {
      if (allItems[i]._checked !== false) out.push(allItems[i]);
    }
    return out;
  }

  function updateSendBtn() {
    var n = checkedItems().length;
    $("send").textContent = n ? "发送到下载器（" + n + "）" : "发送到下载器";
  }

  function send() {
    var items = checkedItems();
    if (!items.length) {
      setFooter("没有勾选任何资源。", "err");
      return;
    }
    if (hasSent) {
      setFooter("本次已发送过，如需再发请重新勾选或点「重新扫描」。", "err");
      return;
    }
    $("send").disabled = true;
    setFooter("正在发送 " + items.length + " 个任务到下载器…", "");
    chrome.runtime.sendMessage({
      type: "sendToDownloader",
      referer: pageUrl,
      check: false,            // 用户明确勾选的资源不做「网页链接」预检
      items: items.map(function (it) {
        return { url: it.url, filename: it.name || "" };
      }),
    }, function (resp) {
      $("send").disabled = false;
      if (!resp) {
        setFooter("发送失败：扩展后台无响应。", "err");
        return;
      }
      if (resp.error === "bridge offline") {
        setFooter("发送失败：下载器未启动，请先打开「多线程下载器」程序。", "err");
        checkBridge();
        return;
      }
      var results = resp.results || [];
      var okN = results.filter(function (r) { return r.ok; }).length;
      var badN = results.length - okN;
      hasSent = okN > 0 || !!resp.uncertain;
      if (resp.uncertain) {
        setFooter("已确认提交 " + okN + " 项，其余提交结果未确认；请先查看下载器，避免重复添加。", "err");
      } else if (resp.ok && badN === 0 && okN > 0) {
        setFooter("已发送 " + okN + " 个任务到下载器，去下载器窗口查看进度吧。", "ok");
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
