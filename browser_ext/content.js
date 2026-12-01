/**
 * 多线程下载器助手 · 页面资源扫描（content script）
 * ====================================================
 * 仅在扩展请求时扫描当前页面 DOM，收集可下载资源：
 *   文件链接 / 图片 / 视频 / 音频 / 预加载资源
 * 真正的「流媒体地址」（m3u8/mpd）由后台的网络嗅探负责。
 */
(function () {
  "use strict";

  var S = window.TDMShared;
  if (!S) return;

  chrome.runtime.onMessage.addListener(function (msg, sender, sendResponse) {
    if (!msg || msg.type !== "tdm-scan") return;
    try {
      sendResponse(scanPage());
    } catch (e) {
      sendResponse({ ok: false, error: String(e) });
    }
  });

  function toAbs(u) {
    if (!u || !u.trim()) return "";
    try {
      return new URL(u, document.baseURI).href;
    } catch (e) {
      return "";
    }
  }

  function usable(url) {
    return /^https?:/i.test(url);
  }

  function scanPage() {
    var out = [];
    var seen = {};
    var blobHint = false;
    var LIMIT = 500;

    function add(url, category, name, primary) {
      if (!usable(url) || seen[url] || out.length >= LIMIT) return;
      seen[url] = true;
      out.push({
        url: url,
        category: category || S.classify(url),
        name: name || S.filenameFromUrl(url),
        size: 0,
        from: "dom",
        primary: primary,
      });
    }

    // 1) 文件链接（按扩展名识别；或带 download 属性的链接）
    var links = document.querySelectorAll("a[href]");
    for (var i = 0; i < links.length && out.length < LIMIT; i++) {
      var a = links[i];
      var original = toAbs(a.getAttribute("href"));
      var href = S.resolveDownloadUrl(original);
      if (!usable(href)) continue;
      var cat = S.classify(href);
      var hasDl = a.hasAttribute("download");
      if (S.isDownloadable(href) || hasDl) {
        var dlName = (a.getAttribute("download") || "").trim();
        add(href, cat, dlName, true);
      }
    }

    // shortcut: scan rendered Hub files only; use paginated Hub listing for whole-repository downloads.
    if (location.hostname === "huggingface.co" &&
        /^\/(?:datasets\/|spaces\/)?[^/]+\/[^/]+\/tree\//.test(location.pathname)) {
      return { ok: true, resources: out, blobHint: false, limited: out.length === LIMIT,
        pageUrl: location.href, title: document.title || "" };
    }

    // 2) 视频 / 音频（含 <source> 子元素；blob: 说明是 MSE 流，交给嗅探）
    var medias = document.querySelectorAll("video, audio");
    for (var k = 0; k < medias.length && out.length < LIMIT; k++) {
      var v = medias[k];
      function mediaCategory(url) {
        return S.classify(url) === "stream" ? "stream" : v.tagName.toLowerCase();
      }
      var vsrc = toAbs(v.currentSrc || v.getAttribute("src") || "");
      if (vsrc && vsrc.indexOf("blob:") === 0) blobHint = true;
      if (usable(vsrc)) add(vsrc, mediaCategory(vsrc), "", true);
      var sources = v.querySelectorAll("source[src]");
      for (var m = 0; m < sources.length && out.length < LIMIT; m++) {
        var ssrc = toAbs(sources[m].getAttribute("src"));
        if (usable(ssrc)) add(ssrc, mediaCategory(ssrc), "", true);
      }
    }

    // 3) 图片（跳过小图标）
    var imgs = document.querySelectorAll("img");
    for (var j = 0; j < imgs.length && out.length < LIMIT; j++) {
      var img = imgs[j];
      var src = toAbs(img.currentSrc || img.getAttribute("data-src") ||
        img.getAttribute("data-original") || img.getAttribute("src") || "");
      if (!usable(src)) continue;
      var w = img.naturalWidth || img.width || 0;
      if (w > 0 && w < 64) continue;
      add(src, "image", "", false);
    }

    // 4) 预加载资源
    var pres = document.querySelectorAll(
      'link[rel="preload"][href], link[as="video"][href], link[as="audio"][href]');
    for (var n = 0; n < pres.length && out.length < LIMIT; n++) {
      var href2 = toAbs(pres[n].getAttribute("href"));
      if (usable(href2) && S.isDownloadable(href2)) {
        add(href2, S.classify(href2), "", false);
      }
    }

    return {
      ok: true,
      resources: out,
      blobHint: blobHint,
      limited: out.length === LIMIT,
      pageUrl: location.href,
      title: document.title || "",
    };
  }
})();
