/**
 * 多线程下载器助手 · 共用纯逻辑（无 chrome 依赖）
 * ================================================
 * - service worker（background.js）用 importScripts 加载
 * - content script 与资源页面通过 <script> 加载
 * - node 单测（tests/shared.test.js）直接 require
 */
(function (root, factory) {
  if (typeof module === "object" && module.exports) {
    module.exports = factory();
  } else {
    root.TDMShared = factory();
  }
})(typeof self !== "undefined" ? self : this, function () {
  "use strict";

  // 文件类别表（按扩展名）
  var CAT_VIDEO = ["mp4", "webm", "mkv", "mov", "avi", "flv", "m4v", "3gp", "ts",
    "m2ts", "wmv", "mpg", "mpeg", "rmvb", "f4v"];
  var CAT_AUDIO = ["mp3", "m4a", "aac", "flac", "wav", "ogg", "opus", "wma", "ape", "mka"];
  var CAT_STREAM = ["m3u8", "mpd"];
  var CAT_ARCHIVE = ["zip", "rar", "7z", "tar", "gz", "bz2", "xz", "iso", "cab", "tgz"];
  var CAT_DOC = ["pdf", "epub", "mobi", "azw3", "doc", "docx", "xls", "xlsx",
    "ppt", "pptx", "txt", "csv", "md", "srt", "ass"];
  var CAT_APP = ["exe", "msi", "apk", "ipa", "dmg", "pkg", "deb", "rpm",
    "appx", "appimage"];
  var CAT_MODEL = ["safetensors", "gguf", "onnx", "pt", "pth", "ckpt", "bin",
    "h5", "pb", "tflite", "mlmodel"];
  var CAT_IMAGE = ["png", "jpg", "jpeg", "gif", "webp", "svg", "avif", "bmp",
    "ico", "tiff"];

  /** 这些类别属于「明确的下载目标」（图片不算：网页上遍地是小图） */
  var DOWNLOADABLE_CATS = ["stream", "video", "audio", "archive", "doc", "app", "model"];

  var CAT_LABEL = {
    stream: "流媒体",
    video: "视频",
    audio: "音频",
    image: "图片",
    archive: "压缩包",
    doc: "文档",
    app: "软件安装包",
    model: "AI 模型",
    file: "其他文件",
  };

  /** 取 URL 路径的扩展名（小写，无点）。无法判断时返回 ""。 */
  function getExt(url) {
    try {
      var u = new URL(String(url), "http://placeholder.invalid/");
      var m = u.pathname.match(/\.([A-Za-z0-9]{1,16})$/);
      return m ? m[1].toLowerCase() : "";
    } catch (e) {
      return "";
    }
  }

  /** URL -> 类别（stream/video/audio/image/archive/doc/app/model/file） */
  function classify(url) {
    var e = getExt(url);
    if (CAT_STREAM.indexOf(e) >= 0) return "stream";
    if (CAT_VIDEO.indexOf(e) >= 0) return "video";
    if (CAT_AUDIO.indexOf(e) >= 0) return "audio";
    if (CAT_IMAGE.indexOf(e) >= 0) return "image";
    if (CAT_ARCHIVE.indexOf(e) >= 0) return "archive";
    if (CAT_DOC.indexOf(e) >= 0) return "doc";
    if (CAT_APP.indexOf(e) >= 0) return "app";
    if (CAT_MODEL.indexOf(e) >= 0) return "model";
    return "file";
  }

  function isDownloadable(url) {
    return DOWNLOADABLE_CATS.indexOf(classify(url)) >= 0 ||
      /^https?:\/\/huggingface\.co\/(?:datasets\/|spaces\/)?[^/]+\/[^/]+\/resolve\/[^/]+\/.+/.test(url);
  }

  function resolveDownloadUrl(value) {
    try {
      var url = new URL(value);
      if (url.hostname !== "huggingface.co" || !/^https?:$/.test(url.protocol) ||
          !/^\/(?:datasets\/|spaces\/)?[^/]+\/[^/]+\/(?:blob|resolve)\/[^/]+\/.+/.test(url.pathname)) return value;
      url.pathname = url.pathname.replace(/^(\/(?:datasets\/|spaces\/)?[^/]+\/[^/]+)\/blob\//, "$1/resolve/");
      url.searchParams.set("download", "true");
      url.hash = "";
      return url.href;
    } catch (_) { return value; }
  }

  /** 从 URL 推导文件名（解码 %xx；取不到时返回 "download"）。 */
  function filenameFromUrl(url) {
    try {
      var u = new URL(String(url), "http://placeholder.invalid/");
      var seg = u.pathname.split("/").pop() || "";
      try {
        seg = decodeURIComponent(seg);
      } catch (e2) {
        /* 保留原样 */
      }
      return seg || "download";
    } catch (e) {
      return "download";
    }
  }

  /** 字节数 -> 人类可读（0/空值返回空串）。 */
  function formatSize(n) {
    n = Number(n) || 0;
    if (n <= 0) return "";
    var units = ["B", "KB", "MB", "GB", "TB"];
    var v = n, i = 0;
    while (v >= 1024 && i < units.length - 1) {
      v /= 1024;
      i++;
    }
    return (i === 0 ? String(Math.round(v)) : v.toFixed(1)) + " " + units[i];
  }

  /** 按 url 去重（保留第一个）。 */
  function dedupeResources(list) {
    var seen = {}, out = [];
    for (var i = 0; i < (list || []).length; i++) {
      var it = list[i];
      if (!it || !it.url || seen[it.url]) continue;
      seen[it.url] = true;
      out.push(it);
    }
    return out;
  }

  /** 从一段文本里提取第一个 http/https 链接。 */
  function extractUrl(text) {
    if (!text) return "";
    var m = String(text).match(/https?:\/\/[^\s"'<>()[\]{}（）【】「」《》，。；：！？、]+/i);
    if (!m) return "";
    var url = m[0];
    var tail = ".,;:!?。，；：！？、）】」》’\"";
    while (url.length && tail.indexOf(url[url.length - 1]) >= 0) {
      url = url.slice(0, -1);
    }
    return url;
  }

  function isLinkSwiftPage(value) {
    try {
      var url = new URL(value);
      if (!/^https?:$/.test(url.protocol)) return false;
      return /^(?:(?:pan|yun)\.baidu\.com|www\.(?:aliyundrive|alipan)\.com|(?:yun|caiyun)\.139\.com|cloud\.189\.cn|pan\.xunlei\.com|www\.guangyapan\.com|pan\.quark\.cn|drive\.uc\.cn)$/.test(url.hostname) ||
        /^(?:[a-z0-9-]+\.)*(?:123pan\.(?:com|cn)|123(?:684|865|952|912)\.com)$/.test(url.hostname);
    } catch (_) { return false; }
  }

  return {
    isLinkSwiftPage: isLinkSwiftPage,
    getExt: getExt,
    classify: classify,
    isDownloadable: isDownloadable,
    resolveDownloadUrl: resolveDownloadUrl,
    filenameFromUrl: filenameFromUrl,
    formatSize: formatSize,
    dedupeResources: dedupeResources,
    extractUrl: extractUrl,
    CAT_LABEL: CAT_LABEL,
    DOWNLOADABLE_CATS: DOWNLOADABLE_CATS,
  };
});
