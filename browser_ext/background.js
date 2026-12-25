/**
 * 多线程下载器助手 · 后台逻辑（Manifest V3 service worker）
 * ============================================================
 * - 右键菜单：下载链接 / 图片 / 媒体，抓取本页可下载资源
 * - 网络嗅探：记录页面加载中出现的媒体/文件请求（mp4 / m3u8 / mpd / zip / pdf 等）
 * - 与下载器通信：本地桥接服务（127.0.0.1 的 16788-16797 端口）
 */
const browserOnly = !chrome.runtime.getManifest().permissions.includes("nativeMessaging");
importScripts("shared.js");
if (!browserOnly) importScripts("tdm-client.js", "cloud-background.js", "auto-update.js");

const S = self.TDMShared;
const BRIDGE_PORTS = [16788, 16789, 16790, 16791, 16792, 16793, 16794,
  16795, 16796, 16797];

// ===========================================================================
// 与下载器（本地桥接服务）通信
// ===========================================================================

let activeBridgeRequests = 0;
let activeCaptures = 0;
async function requestBridge(url, options) {
  activeBridgeRequests++;
  const ctrl = new AbortController();
  const timer = setTimeout(() => ctrl.abort(), options.timeout);
  try {
    const response = await fetch(url, {
      method: options.method || "GET",
      ...(options.body ? { body: options.body, headers: { "Content-Type": "application/json" } } : {}),
      signal: ctrl.signal, cache: "no-store",
    });
    if (!response.ok) throw new Error("下载器返回异常");
    return await response.json();
  } finally { clearTimeout(timer); activeBridgeRequests--; }
}
const transport = browserOnly ? null : self.TDMClient.create(requestBridge, async () => {
  const settings = await chrome.storage.sync.get({ tdm_auto_start: true });
  if (!settings.tdm_auto_start) throw new Error("下载器未启动，请打开下载器或在扩展设置中开启自动启动。");
  return new Promise((resolve, reject) => {
    chrome.runtime.sendNativeMessage("com.tdm.downloader", { action: "launch" }, response => {
      if (chrome.runtime.lastError) {
        reject(new Error("本机启动器不可用，请在扩展设置页查看一次性安装命令。"));
      } else resolve(response);
    });
  });
});
async function findBridgePort() { return transport.find(); }
async function directoryRequest(choice) {
  if (choice === "default") return "";
  if (choice !== "ask") {
    const settings = await chrome.storage.sync.get({ tdm_save_location: "default" });
    if (settings.tdm_save_location !== "ask") return "";
  }
  return crypto.randomUUID().replace(/-/g, "");
}
async function pushToDesktop(items, options) {
  const directory_request = await directoryRequest(options.saveLocation);
  return transport.push(items, { ...options, directory_request });
}
if (!browserOnly) {
  self.TDMCloud.attach(chrome, S, { ensure: transport.ensure, push: pushToDesktop });
  self.TDMAutoUpdate.attach(chrome, async () => {
    const port = await findBridgePort();
    return port ? transport.getStatus() : null;
  }, () => activeBridgeRequests > 0 || activeCaptures > 0);
}

// Match the download to an observed GET from its original URL through the response.
// DownloadItem itself does not expose the method, including POSTs followed by redirects.
const captureRequests = new Map();
const captureResponses = new Map();
const captureTypes = new Set(["archive", "model", "video", "audio", "doc", "image"]);
let captureEvents;

function rememberCapture(map, key, value) {
  map.delete(key);
  map.set(key, value);
  if (map.size > 256) map.delete(map.keys().next().value);
}

function recordCaptureRequest(details) {
  const first = captureRequests.get(details.requestId);
  rememberCapture(captureRequests, details.requestId, {
    url: first ? first.url : details.url,
    get: (!first || first.get) && details.method === "GET",
  });
}

function recordCaptureResponse(details, headers) {
  const request = captureRequests.get(details.requestId);
  if (!request || details.statusCode !== 200) return;
  captureRequests.delete(details.requestId);
  const key = JSON.stringify([request.url, details.url]);
  const previous = captureResponses.get(key);
  const encoding = headers["content-encoding"];
  const type = (headers["content-type"] || "").split(";", 1)[0].trim().toLowerCase();
  const size = Number(headers["content-length"]);
  const now = Date.now();
  // When concurrent requests share a URL, leave any ambiguous result with the browser.
  rememberCapture(captureResponses, key, {
    time: now, type, size, allowed: request.get && /^\d+$/.test(headers["content-length"] || "") &&
      Number.isSafeInteger(size) && size > 0 && !!type &&
      (!encoding || encoding.toLowerCase() === "identity") &&
      (!previous || now - previous.time > 10000 || previous.allowed && previous.size === size && previous.type === type),
  });
}

function onCaptureFilename(item, suggest) {
  const name = (item.filename || "").split(/[\\/]/).pop();
  const finalUrl = item.finalUrl || item.url;
  const response = captureResponses.get(JSON.stringify([item.url, finalUrl]));
  const mixed = (item.referrer || "").startsWith("https:") || item.url.startsWith("https:");
  if (item.incognito || item.byExtensionId || item.paused || item.danger !== "safe" ||
      item.state !== "in_progress" || !/^https?:\/\//i.test(item.url) ||
      !/^https?:\/\//i.test(finalUrl) || (mixed && finalUrl.startsWith("http:")) ||
      !name || !captureTypes.has(S.classify(encodeURIComponent(name))) || /\.(iso|cab)$/i.test(name) ||
      !response || !response.allowed || Date.now() - response.time > 10000) {
    suggest();
    return false;
  }

  // Chromium releases the filename decision after 15 seconds.
  const deadline = Date.now() + 14000;
  activeCaptures++;
  (async () => {
    try {
      const [port, directory_request] = await Promise.all([transport.ensure(), directoryRequest()]);
      const base = "http://127.0.0.1:" + port;
      const status = transport.getStatus();
      if (status?.download_capture !== true || (directory_request && status.choose_directory !== true)) return;
      const [current] = await chrome.downloads.search({ id: item.id });
      if (!current || current.state !== "in_progress" || current.paused || current.danger !== "safe" ||
          Date.now() + 7000 > deadline || !captureEvents) return;
      const result = await requestBridge(base + "/add", {
        method: "POST", timeout: 7000, body: JSON.stringify({
          source: "browser-auto-capture", expected_size: response.size, expected_mime: response.type,
          ...(directory_request ? { directory_request } : {}),
          items: [{ url: item.url, filename: name, kind: "http" }],
        }),
      });
      if (result.ok === true && result.added === 1 && result.results?.[0]?.ok === true) {
        const [latest] = await chrome.downloads.search({ id: item.id });
        if (!latest || latest.state !== "in_progress" || latest.danger !== "safe") return;
        await chrome.downloads.cancel(item.id);
        notify(directory_request ? "请在 FetchDock 选择下载目录：" + name : "FetchDock 已接管：" + name);
      }
    } catch (_) {
      // A failed or uncertain handoff leaves the browser's download running.
    } finally {
      activeCaptures--;
      suggest();
    }
  })();
  return true;
}

function registerCapture() {
  const event = chrome.downloads?.onDeterminingFilename;
  if (event && !event.hasListener(onCaptureFilename)) event.addListener(onCaptureFilename);
  captureEvents = event;
}
if (!browserOnly) {
  registerCapture();
  chrome.permissions?.onAdded.addListener(registerCapture);
  chrome.permissions?.onRemoved.addListener(permissions => {
    if (!permissions.permissions?.includes("downloads")) return;
    captureEvents?.removeListener(onCaptureFilename);
    captureEvents = undefined;
    captureRequests.clear();
    captureResponses.clear();
  });
}

/** 读取选项：是否附带 Cookie（默认开）。 */
async function getSendCookies() {
  try {
    const v = await chrome.storage.sync.get({ tdm_send_cookies: true });
    return v.tdm_send_cookies !== false;
  } catch (e) {
    return true;
  }
}

/** 读取选项：是否做安全检查（默认开）。 */
async function getPrecheck() {
  try {
    const v = await chrome.storage.sync.get({ tdm_precheck: true });
    return v.tdm_precheck !== false;
  } catch (e) {
    return true;
  }
}

const cookieCache = new Map(); // origin -> {t, v}（60 秒内复用）

/** 收集某 URL 的浏览器 Cookie（受选项控制；失败返回空串）。 */
async function collectCookies(url) {
  try {
    if (!(await getSendCookies())) return "";
    let key = url;
    try {
      key = new URL(url).origin;
    } catch (e) {
      /* 用原串作 key */
    }
    const now = Date.now();
    const hit = cookieCache.get(key);
    if (hit && now - hit.t < 60000) return hit.v;
    const cookies = await chrome.cookies.getAll({ url });
    const v = cookies && cookies.length
      ? cookies.map((c) => c.name + "=" + c.value).join("; ")
      : "";
    cookieCache.set(key, { t: now, v });
    return v;
  } catch (e) {
    return "";
  }
}

function notify(message, isError) {
  try {
    chrome.notifications.create({
      type: "basic",
      iconUrl: "icons/icon128.png",
      title: "FetchDock",
      message: String(message).slice(0, 250),
      priority: isError ? 2 : 0,
    });
  } catch (e) {
    /* 通知失败不影响主流程 */
  }
}

/**
 * 把资源列表发给下载器。
 * @param items   [{url, filename?}]
 * @param referer 来源页面 URL（防盗链用）
 * @param opts    {check: bool} 是否请求下载器做「网页链接」安全检查
 */
async function sendItems(items, referer, opts) {
  if (browserOnly) return downloadInBrowser(items);
  opts = opts || {};
  const clean = [];
  for (const it of items || []) {
    const url = S.resolveDownloadUrl(it && typeof it.url === "string" ? it.url : "");
    if (!/^https?:\/\//i.test(url)) continue;
    const headers = Object.assign({}, it.headers || {});
    const item = { url, filename: it.filename || "", headers };
    if (!Object.keys(headers).some(k => k.toLowerCase() === "referer")) item.referer = referer || "";
    if (!Object.keys(headers).some(k => k.toLowerCase() === "cookie")) {
      const cookie = await collectCookies(url);
      if (cookie) item.cookie = cookie;
    }
    clean.push(item);
  }
  if (!clean.length) return { ok: false, error: "没有有效的下载地址", results: [] };
  try {
    const skip_check = !(opts.check !== false && await getPrecheck());
    const data = await pushToDesktop(clean, {
      skip_check, defer_precheck: !skip_check, saveLocation: opts.saveLocation
    });
    reportResults(data);
    return data;
  } catch (e) {
    const error = e.message || "提交失败，请查看下载器。";
    notify(error, true);
    return { ok: false, error, results: [] };
  }
}

async function downloadInBrowser(items) {
  const results = [];
  for (const item of Array.isArray(items) ? items : []) {
    const url = S.resolveDownloadUrl(typeof item?.url === "string" ? item.url : "");
    if (!/^https?:\/\//i.test(url) || S.classify(url) === "stream") {
      results.push({ ok: false, url, message: "仅支持可直接下载的 HTTP(S) 文件" });
      continue;
    }
    try {
      await chrome.downloads.download({ url, conflictAction: "uniquify" });
      results.push({ ok: true, url });
    } catch (error) {
      results.push({ ok: false, url, message: error.message || "浏览器未能创建下载任务" });
    }
  }
  return { ok: results.some(result => result.ok), results };
}

function reportResults(data) {
  const results = (data && data.results) || [];
  const okList = results.filter((r) => r.ok);
  const badList = results.filter((r) => !r.ok);
  const parts = [];
  if (data.awaiting_reconnect) {
    parts.push("请在 FetchDock 确认回接旧任务");
  } else if (data.awaiting_directory) {
    parts.push("请在 FetchDock 选择下载目录");
  } else if (okList.length === 1) {
    const r = okList[0];
    parts.push("已提交：" + S.filenameFromUrl(r.url) +
      (r.size ? "（" + S.formatSize(r.size) + "）" : ""));
  } else if (okList.length > 1) {
    parts.push("已提交 " + okList.length + " 个任务");
  }
  if (badList.length) {
    let m = badList[0].message || badList[0].reason || "未知原因";
    if (badList.length > 1) {
      m += "（另有 " + (badList.length - 1) + " 个未添加）";
    }
    parts.push(m);
  }
  if (!parts.length) parts.push(data.error || "没有可提交的任务");
  notify(parts.join("；"), okList.length === 0);
}

// ===========================================================================
// 右键菜单
// ===========================================================================

function setupMenus() {
  chrome.contextMenus.removeAll(() => {
    chrome.contextMenus.create({
      id: "tdm-root", title: "FetchDock", contexts: ["all"],
    });
    chrome.contextMenus.create({
      id: "tdm-dl-link", parentId: "tdm-root",
      title: "下载此链接", contexts: ["link"],
    });
    chrome.contextMenus.create({
      id: "tdm-dl-image", parentId: "tdm-root",
      title: "下载此图片", contexts: ["image"],
    });
    chrome.contextMenus.create({
      id: "tdm-dl-media", parentId: "tdm-root",
      title: "下载此媒体（视频/音频）", contexts: ["video", "audio"],
    });
    chrome.contextMenus.create({
      id: "tdm-dl-selection", parentId: "tdm-root",
      title: "下载选中文本中的链接", contexts: ["selection"],
    });
    if (!browserOnly) {
      chrome.contextMenus.create({
        id: "tdm-dl-link-choose", parentId: "tdm-root",
        title: "下载此链接并选择目录…", contexts: ["link"],
      });
      const cloudScript = chrome.runtime.getManifest().content_scripts.find(
        (script) => script.js.includes("cloud-content.js")
      );
      chrome.contextMenus.create({
        id: "tdm-push-cloud", parentId: "tdm-root",
        title: "推送选中的网盘文件", contexts: ["all"],
        documentUrlPatterns: cloudScript.matches.filter((pattern) => pattern !== "*://openapi.baidu.com/*"),
      });
    }
    chrome.contextMenus.create({
      id: "tdm-sep", parentId: "tdm-root", type: "separator",
      contexts: ["all"],
    });
    chrome.contextMenus.create({
      id: "tdm-grab", parentId: "tdm-root",
      title: "抓取本页可下载资源…", contexts: ["all"],
    });
  });
}

chrome.runtime.onInstalled.addListener(setupMenus);
chrome.runtime.onStartup.addListener(setupMenus);

chrome.contextMenus.onClicked.addListener((info, tab) => {
  handleMenuClick(info, tab).then(data => {
    if (browserOnly && data) reportResults(data);
  }).catch((e) => {
    notify("操作失败：" + (e && e.message ? e.message : e), true);
  });
});

async function handleMenuClick(info, tab) {
  const pageUrl = info.frameUrl || info.pageUrl || (tab && tab.url) || "";
  switch (info.menuItemId) {
    case "tdm-root":
    case "tdm-grab":
      openResourcesPage(tab);
      return;
    case "tdm-push-cloud": {
      if (!Number.isInteger(tab?.id) || info.frameId > 0 || !S.isLinkSwiftPage(pageUrl)) return;
      const reply = await chrome.tabs.sendMessage(tab.id,
        { type: "pushCloudSelection", pageUrl }, { frameId: 0 }).catch(() => null);
      if (!reply?.ok) notify(reply?.error || "请刷新网盘页面后再试。", true);
      return;
    }
    case "tdm-dl-link":
    case "tdm-dl-link-choose":
      if (!info.linkUrl) {
        notify("没有识别到链接地址", true);
        return;
      }
      return sendItems([{ url: info.linkUrl }], pageUrl, {
        check: true, saveLocation: info.menuItemId === "tdm-dl-link-choose" ? "ask" : ""
      });
    case "tdm-dl-image":
      if (!info.srcUrl || !/^https?:/i.test(info.srcUrl)) {
        notify("这张图片没有可直接下载的地址", true);
        return;
      }
      return sendItems([{ url: info.srcUrl }], pageUrl, { check: false });
    case "tdm-dl-media":
      if (!info.srcUrl || !/^https?:/i.test(info.srcUrl)) {
        notify(browserOnly ? "该媒体没有可直接下载的文件地址。" :
          "该媒体是流式播放（blob），请点「抓取本页可下载资源…」从嗅探结果中获取真实地址", true);
        return;
      }
      return sendItems([{ url: info.srcUrl }], pageUrl, { check: false });
    case "tdm-dl-selection": {
      const url = S.extractUrl(info.selectionText || "");
      if (!url) {
        notify("选中的文本里没有找到网址", true);
        return;
      }
      return sendItems([{ url: url }], pageUrl, { check: true });
    }
    default:
      return;
  }
}

/** 打开「抓取本页可下载资源」页面。 */
function openResourcesPage(tab) {
  const tabId = tab && tab.id !== undefined ? tab.id : "";
  chrome.tabs.create({
    url: chrome.runtime.getURL("resources.html") + "?tab=" + tabId,
  });
}

// 点击工具栏图标 = 抓取当前页资源
chrome.action.onClicked.addListener((tab) => {
  openResourcesPage(tab);
});

// ===========================================================================
// 网络嗅探（webRequest 观察者模式，记录页面上的媒体/文件请求）
// ===========================================================================

const sniffBuf = new Map(); // tabId -> Map(url -> item)
const changedSniffTabs = new Set();
let flushTimer = null;

const SNIFF_LIMIT = 200;

function attachmentName(disposition) {
  const encoded = /(?:^|;)\s*filename\*\s*=\s*UTF-8'[^']*'([^;]+)/i.exec(disposition);
  if (encoded) {
    try { return decodeURIComponent(encoded[1].trim()); } catch (_) {}
  }
  const plain = /(?:^|;)\s*filename\s*=\s*(?:"([^"]*)"|([^;]+))/i.exec(disposition);
  return plain ? (plain[1] ?? plain[2]).trim() : "";
}

function maybeRecord(tabId, url, headers) {
  if (!/^https?:\/\//i.test(url)) return;
  // The desktop's bridge is not a page resource.
  if (/^http:\/\/127\.0\.0\.1:1679[0-7]\//.test(url) ||
      /^http:\/\/127\.0\.0\.1:1678[89]\//.test(url)) return;
  const type = (headers["content-type"] || "").split(";", 1)[0].trim().toLowerCase();
  const disposition = headers["content-disposition"] || "";
  const attachment = /^\s*attachment\b/i.test(disposition);
  const ext = S.getExt(url);
  if (/mpegurl|dash\+xml/.test(type) && S.classify(url) !== "stream") return;
  if (!attachment && (["ts", "m2ts", "m4s", "cmfv", "cmfa", "aac"].includes(ext) ||
      /^(?:video\/mp2t|video\/iso\.segment|audio\/iso\.segment)$/.test(type))) return;
  if (!attachment && /(?:html|javascript|json|text\/css)/.test(type)) return;
  const filename = attachment ? attachmentName(disposition).split(/[\\/]/).pop() : "";
  const urlCategory = S.classify(url);
  const media = /^(video|audio)\//.exec(type);
  const category = urlCategory === "stream" ? "stream" :
    (media?.[1] || S.classify(filename || url));
  if (!attachment && !media && !S.DOWNLOADABLE_CATS.includes(category)) return;
  const range = /^bytes \d+-\d+\/(\d+)$/i.exec(headers["content-range"] || "");
  const size = Number(range?.[1] || headers["content-length"]) || 0;
  let entries = sniffBuf.get(tabId);
  if (!entries) {
    entries = new Map();
    sniffBuf.set(tabId, entries);
  }
  const knownSize = size || entries.get(url)?.size || 0;
  entries.delete(url);
  entries.set(url, {
    url, category, size: knownSize, name: filename || S.filenameFromUrl(url),
    from: "sniff", primary: attachment || !!media || category === "stream",
    attachmentName: filename,
  });
  if (entries.size > SNIFF_LIMIT) entries.delete(entries.keys().next().value);
  changedSniffTabs.add(tabId);
  scheduleFlush();
}

function scheduleFlush() {
  if (flushTimer) return;
  flushTimer = setTimeout(async () => {
    flushTimer = null;
    const changed = Array.from(changedSniffTabs);
    changedSniffTabs.clear();
    for (const tabId of changed) {
      try {
        await flushTab(tabId);
      } catch (e) {
        /* 忽略单个 tab 的写入失败 */
      }
    }
  }, 600);
}

/** 把内存缓冲合并写入 chrome.storage.session（service worker 休眠不丢）。 */
async function flushTab(tabId) {
  const m = sniffBuf.get(tabId);
  if (!m) return;
  const key = "sniff:" + tabId;
  let cur = [];
  try {
    const got = await chrome.storage.session.get(key);
    cur = got[key] || [];
  } catch (e) {
    cur = [];
  }
  const merged = new Map();
  for (const it of cur) merged.set(it.url, it);
  for (const [u, it] of m) merged.set(u, it);
  let list = Array.from(merged.values());
  if (list.length > SNIFF_LIMIT) list = list.slice(-SNIFF_LIMIT);
  if (sniffBuf.get(tabId) === m) await chrome.storage.session.set({ [key]: list });
}

chrome.webRequest.onBeforeRequest.addListener(
  (d) => {
    if (captureEvents) recordCaptureRequest(d);
  },
  { urls: ["http://*/*", "https://*/*"], types: ["main_frame", "sub_frame", "media", "xmlhttprequest", "other"] }
);

chrome.webRequest.onHeadersReceived.addListener(
  (d) => {
    const h = {};
    for (const hd of d.responseHeaders || []) {
      h[(hd.name || "").toLowerCase()] = hd.value || "";
    }
    if (captureEvents) recordCaptureResponse(d, h);
    if (d.tabId < 0 || d.method !== "GET" || ![200, 206].includes(d.statusCode)) return;
    if ((d.type === "main_frame" || d.type === "sub_frame") &&
        !/^\s*attachment\b/i.test(h["content-disposition"] || "")) return;
    maybeRecord(d.tabId, d.url, h);
  },
  { urls: ["http://*/*", "https://*/*"], types: ["main_frame", "sub_frame", "media", "xmlhttprequest", "other"] },
  ["responseHeaders"]
);

// 页面新导航/关闭时清空该 tab 的记录
chrome.tabs.onUpdated.addListener((tabId, changeInfo) => {
  if (changeInfo.status === "loading") {
    sniffBuf.delete(tabId);
    chrome.storage.session.remove("sniff:" + tabId).catch(() => {});
  }
});

chrome.tabs.onRemoved.addListener((tabId) => {
  sniffBuf.delete(tabId);
  chrome.storage.session.remove("sniff:" + tabId).catch(() => {});
});

// ===========================================================================
// 消息接口（资源页面 / content script）
// ===========================================================================

chrome.runtime.onMessage.addListener((msg, sender, sendResponse) => {
  if (!msg || !msg.type) return;
  const isOwnPage = sender.id === chrome.runtime.id && sender.url &&
    sender.url.startsWith(chrome.runtime.getURL(""));
  if (browserOnly && (!isOwnPage || !["getResources", "sendToDownloader"].includes(msg.type))) return;

  if (msg.type === "launchForLinkSwift") {
    if (sender.id !== chrome.runtime.id || !sender.tab || sender.frameId !== 0 ||
        !S.isLinkSwiftPage(sender.url)) {
      sendResponse({ ok: false });
      return;
    }
    transport.ensure().then(port => sendResponse({ ok: true, port }))
      .catch(() => sendResponse({ ok: false }));
    return true;
  }

  if (msg.type === "startDownloader") {
    if (!isOwnPage) return;
    transport.ensure().then(port => sendResponse({ ok: true, port, status: transport.getStatus() }))
      .catch(e => sendResponse({ ok: false, error: e.message }));
    return true;
  }

  if (msg.type === "getResources") {
    if (!isOwnPage || !Number.isInteger(msg.tabId) || msg.tabId < 1) return;
    (async () => {
      const tabId = msg.tabId;
      let dom = [], blobHint = false, pageUrl = "", title = "";
      let scanned = false, limited = false;
      try {
        const r = await chrome.tabs.sendMessage(tabId, { type: "tdm-scan" });
        if (r && r.ok) {
          scanned = true;
          limited = !!r.limited;
          dom = r.resources || [];
          blobHint = !!r.blobHint;
          pageUrl = r.pageUrl || "";
          title = r.title || "";
        }
      } catch (e) {
        /* Report unavailable content scripts after checking network resources. */
      }
      let sniff = [];
      try {
        const key = "sniff:" + tabId;
        const got = await chrome.storage.session.get(key);
        sniff = got[key] || [];
      } catch (e) {
        sniff = [];
      }
      sniff = S.dedupeResources([].concat(
        Array.from((sniffBuf.get(tabId) || new Map()).values()), sniff));
      const merged = new Map(dom.map(item => [item.url, item]));
      for (const item of sniff) {
        const existing = merged.get(item.url);
        const classified = item.category === "stream" || existing?.category === "file";
        merged.set(item.url, existing ? {
          ...existing,
          name: item.attachmentName || existing.name,
          size: item.size || existing.size,
          category: classified ? item.category : existing.category,
          primary: !!(existing.primary || item.primary),
          from: "both",
        } : item);
      }
      sendResponse({
        ok: scanned || merged.size > 0, merged: Array.from(merged.values()), blobHint,
        limited: limited || sniff.length >= SNIFF_LIMIT,
        error: scanned ? "" : "无法读取页面，请刷新原网页后重试，并检查扩展的站点访问权限。",
        pageUrl: pageUrl, title: title,
        sniffCount: sniff.length, domCount: dom.length,
      });
    })();
    return true;
  }

  // 任务快照与远程操作：仅接受扩展自身页面，复用同一个桥接门禁。
  if (msg.type === "listTasks") {
    if (!isOwnPage) { sendResponse({ ok: false, error: "forbidden" }); return; }
    (async () => {
      const port = await findBridgePort();
      if (!port) { sendResponse({ ok: false, error: "bridge offline" }); return; }
      const data = await requestBridge("http://127.0.0.1:" + port + "/tasks", { timeout: 4000 });
      sendResponse(data || { ok: false, error: "no data" });
    })().catch(() => sendResponse({ ok: false, error: "bridge error" }));
    return true;
  }

  if (msg.type === "taskAction") {
    if (!isOwnPage || typeof msg.id !== "string" || !/^[0-9a-f]{6,32}$/.test(msg.id) ||
        ["pause", "resume", "cancel", "open"].indexOf(msg.action) < 0) {
      sendResponse({ ok: false, error: "bad request" });
      return;
    }
    (async () => {
      const port = await findBridgePort();
      if (!port) { sendResponse({ ok: false, error: "bridge offline" }); return; }
      const data = await requestBridge("http://127.0.0.1:" + port + "/action", {
        method: "POST", timeout: 12000, body: JSON.stringify({ id: msg.id, action: msg.action })
      });
      sendResponse(data || { ok: false, error: "no data" });
    })().catch(() => sendResponse({ ok: false, error: "bridge error" }));
    return true;
  }

  if (msg.type === "sendToDownloader") {
    (async () => {
      const data = await sendItems(msg.items || [], msg.referer || "",
        { check: !!msg.check, saveLocation: isOwnPage ? msg.saveLocation : "" });
      sendResponse(data || { ok: false, error: "send failed", results: [] });
    })();
    return true;
  }

  if (msg.type === "pingBridge") {
    (async () => {
      const port = await findBridgePort();
      const reply = { ok: !!port, port: port };
      if (port && isOwnPage) reply.status = transport.getStatus();
      sendResponse(reply);
    })();
    return true;
  }

  return undefined;
});
