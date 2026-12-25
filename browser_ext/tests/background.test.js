const test = require("node:test");
const assert = require("node:assert/strict");
const vm = require("node:vm");
const fs = require("node:fs");
const path = require("node:path");

function loadBackground(missingHost = false, scanReply = { ok: true, resources: [] }, captureReply = null,
  permissionGranted = captureReply !== null, browserOnly = false, saveLocation = "default", directorySupport = true) {
  let ready = false, launches = 0, onMessage, onFilename, beforeRequest, headersReceived;
  let permissionAdded, permissionRemoved;
  const posts = [];
  const canceled = [], started = [], scripts = [];
  const menus = [], tabMessages = [], notifications = [];
  const event = { addListener() {} };
  const downloads = {
    onDeterminingFilename: {
      hasListener() { return !!onFilename; },
      addListener(fn) { onFilename = fn; },
      removeListener() { onFilename = undefined; },
    },
    async search() { return [{ state: "in_progress", danger: "safe" }]; },
    async cancel(id) { canceled.push(id); },
    async download(options) {
      if (options.url.endsWith("failed.zip")) throw new Error("下载被阻止");
      started.push(options);
      return started.length;
    },
  };
  const chrome = {
    runtime: { id: "test", onConnect: event, onMessage: { addListener(handler) { onMessage = handler; } }, onInstalled: event, onStartup: event,
      getURL: x => "chrome-extension://test/" + x,
      getManifest: () => browserOnly ? { permissions: ["downloads"] } : require("../manifest.json"),
      sendNativeMessage(host, message, callback) {
        assert.equal(host, "com.tdm.downloader");
        assert.equal(message.action, "launch");
        launches++;
        if (missingHost) chrome.runtime.lastError = { message: "private OS details" };
        else ready = true;
        callback({ ok: true, port: 16788 });
        delete chrome.runtime.lastError;
      }
    },
    storage: { sync: { async get(defaults) { return { ...defaults, tdm_save_location: saveLocation }; } },
      session: { async get() { return {}; }, async set() {} } },
    cookies: { async getAll() { return [{ name: "session", value: "fake" }]; } },
    notifications: { create(...args) { notifications.push(args.at(-1)); } },
    contextMenus: { onClicked: event, removeAll(done) { menus.length = 0; done(); },
      create(menu) { menus.push(menu); } },
    action: { onClicked: event },
    downloads: permissionGranted ? downloads : undefined,
    permissions: {
      onAdded: { addListener(fn) { permissionAdded = fn; } },
      onRemoved: { addListener(fn) { permissionRemoved = fn; } },
    },
    webRequest: {
      onBeforeRequest: { addListener(fn) { beforeRequest = fn; } },
      onHeadersReceived: { addListener(fn) { headersReceived = fn; } },
    },
    tabs: { onUpdated: event, onRemoved: event, async sendMessage(...args) {
      tabMessages.push(args);
      if (scanReply === null) throw new Error("Receiving end does not exist");
      return scanReply;
    } }
  };
  const sandbox = { chrome, importScripts(...names) { scripts.push(...names); }, URL, TextEncoder, AbortController, setTimeout, clearTimeout,
    crypto: require("node:crypto"),
    TDMShared: require("../shared"), TDMClient: require("../tdm-client"),
    TDMCloud: { attach() {} }, // This suite isolates the existing downloader transport.
    TDMAutoUpdate: { attach() {} },
    async fetch(url, options) {
      if (url.endsWith("/ping")) {
        if (!ready) throw new Error("offline");
        return { ok: true, json: async () => ({
          ok: true, app: "tdm", bridge: "1.0", download_capture: captureReply !== null, choose_directory: directorySupport,
          native_host_path: "C:\\Apps\\FetchDock\\FetchDockNative.exe",
          extension_dir: "C:\\Apps\\FetchDock\\browser_ext",
        }) };
      }
      const body = JSON.parse(options.body);
      posts.push(body);
      if (body.source === "browser-auto-capture") {
        return { ok: true, json: async () => captureReply };
      }
      return { ok: true, json: async () => ({ ok: true, added: body.items.length,
        results: body.items.map(x => ({ ok: true, url: x.url })) }) };
    }
  };
  sandbox.self = sandbox;
  vm.runInNewContext(fs.readFileSync(path.join(__dirname, "../background.js"), "utf8") +
    "\nglobalThis.testAPI = { sendItems, maybeRecord, setupMenus, handleMenuClick };", sandbox);
  return { ...sandbox.testAPI, posts, launches: () => launches,
    canceled, menus, tabMessages, notifications, started, scripts,
    setCapturePermission(granted) {
      chrome.downloads = granted ? downloads : undefined;
      (granted ? permissionAdded : permissionRemoved)({ permissions: ["downloads"] });
    },
    response(url, responseHeaders, details = {}) {
      headersReceived({ tabId: 123, method: "GET", type: "xmlhttprequest", statusCode: 200,
        url, responseHeaders: Object.entries(responseHeaders).map(([name, value]) => ({ name, value })),
        ...details });
    },
    async capture(overrides = {}, method = "GET", redirect = false) {
      const url = "https://example.test/file";
      const finalUrl = redirect ? "https://cdn.example.test/file" : url;
      const request = { requestId: "1", type: "main_frame", tabId: 1, url, method };
      if (method) {
        beforeRequest(request);
        if (redirect) beforeRequest({ ...request, url: finalUrl, method: "GET" });
        headersReceived({ ...request, url: finalUrl, statusCode: 200, responseHeaders: [
          { name: "Content-Type", value: "application/zip" },
          { name: "Content-Length", value: "4096" },
        ] });
      }
      if (!onFilename) return;
      await new Promise(resolve => onFilename({ id: 14, url, finalUrl, danger: "safe",
        state: "in_progress", filename: "Downloads/file.zip", ...overrides }, resolve));
    },
    message: sender => new Promise(resolve => onMessage({ type: "launchForLinkSwift" }, sender, resolve)),
    request: (msg, sender = { id: "test", url: chrome.runtime.getURL("resources.html") }) =>
      new Promise(resolve => { if (!onMessage(msg, sender, resolve)) resolve(); }) };
}

test("destination preference shares a directory request across batches and can be overridden from the link menu", async () => {
  const ask = loadBackground(false, undefined, null, false, false, "ask");
  const tasks = Array.from({ length: 51 }, (_, i) => ({ url: "https://example.test/" + i + ".zip" }));
  assert.equal((await ask.sendItems(tasks)).awaiting_directory, true);
  assert.match(ask.posts[0].directory_request, /^[a-f0-9]{32}$/);
  assert.equal(ask.posts[1].directory_request, ask.posts[0].directory_request);
  assert.equal((await ask.request({ type: "sendToDownloader", items: tasks.slice(0, 1), saveLocation: "default" })).ok, true);
  assert.equal(ask.posts[2].directory_request, undefined);

  const defaults = loadBackground();
  const linkUrl = "https://example.test/one.zip";
  await defaults.handleMenuClick({ menuItemId: "tdm-dl-link", linkUrl });
  assert.equal(defaults.posts[0].directory_request, undefined);
  assert.equal(defaults.posts[0].defer_precheck, true);
  await defaults.handleMenuClick({ menuItemId: "tdm-dl-link-choose", linkUrl });
  assert.match(defaults.posts[1].directory_request, /^[a-f0-9]{32}$/);

  const oldDesktop = loadBackground(false, undefined, null, false, false, "ask", false);
  assert.equal((await oldDesktop.sendItems(tasks)).ok, false);
  assert.equal(oldDesktop.posts.length, 0);
});

test("auto capture asks the desktop to choose the directory before accepting the handoff", async () => {
  const result = { ok: true, added: 1, results: [{ ok: true }] };
  const background = loadBackground(false, undefined, result, true, false, "ask");
  await background.capture();
  assert.match(background.posts[0].directory_request, /^[a-f0-9]{32}$/);
  assert.deepEqual(background.canceled, [14]);
});

test("browser-only menus and batches use Edge downloads without initializing the native transport", async () => {
  const bg = loadBackground(true, undefined, null, true, true);
  bg.setupMenus();
  assert.deepEqual(bg.scripts, ["shared.js"]);
  assert.equal(bg.menus.find(menu => menu.id === "tdm-root").title, "FetchDock");
  assert.ok(!bg.menus.some(menu => menu.id === "tdm-push-cloud"));
  assert.ok((await bg.handleMenuClick({ menuItemId: "tdm-dl-link", linkUrl: "https://example.test/right.zip" })).ok);
  const items = ["https://example.test/failed.zip", "blob:https://example.test/file",
    "https://example.test/live.m3u8", "https://example.test/batch.zip"].map(url => ({ url }));
  assert.equal(await bg.request({ type: "sendToDownloader", items }, { id: "test", url: "https://example.test/" }), undefined);
  const result = await bg.request({ type: "sendToDownloader", items });
  assert.equal(JSON.stringify(result.results.map(item => item.ok)), "[false,false,false,true]");
  assert.equal(result.results[0].message, "下载被阻止");
  assert.deepEqual(bg.started.map(item => item.url), ["https://example.test/right.zip", "https://example.test/batch.zip"]);
  assert.ok(bg.started.every(item => item.conflictAction === "uniquify"));
  assert.equal(bg.launches(), 0);
  assert.equal(bg.posts.length, 0);
});

test("real extension background launches once then submits 51 selected tasks in two batches", async () => {
  const background = loadBackground();
  const tasks = Array.from({ length: 51 }, (_, i) => ({ url: "https://example.com/" + i,
    headers: { "User-Agent": "PanUA" } }));
  const result = await background.sendItems(tasks, "https://pan.example/", { check: false });
  assert.equal(result.added, 51);
  assert.equal(background.launches(), 1);
  assert.deepEqual(background.posts.map(x => x.items.length), [50, 1]);
  assert.equal(background.posts[0].items[0].cookie, "session=fake");
  assert.equal(background.posts[0].items[0].headers["User-Agent"], "PanUA");
});

test("native host error gives setup guidance and never submits", async () => {
  const background = loadBackground(true);
  const result = await background.sendItems([{ url: "https://example.com/a" }]);
  assert.equal(result.ok, false);
  assert.match(result.error, /设置页/);
  assert.ok(!result.error.includes("private OS details"));
  assert.equal(background.posts.length, 0);
});

test("background accepts launch-only messages from its supported top-level content script", async () => {
  const background = loadBackground();
  for (const sender of [
    { id: "other", tab: {}, frameId: 0, url: "https://pan.baidu.com/" },
    { id: "test", tab: {}, frameId: 1, url: "https://pan.baidu.com/" },
    { id: "test", frameId: 0, url: "https://pan.baidu.com/" },
    { id: "test", tab: {}, frameId: 0, url: "https://evil.example/" }
  ]) assert.equal((await background.message(sender)).ok, false);
  assert.equal(background.launches(), 0);
  assert.equal((await background.message({ id: "test", tab: {}, frameId: 0,
    url: "https://pan.baidu.com/disk/main" })).ok, true);
  assert.equal(background.launches(), 1);
  assert.equal(background.posts.length, 0);
});

test("right-clicking a Hugging Face preview submits the file URL to the downloader", async () => {
  const background = loadBackground();
  await background.sendItems([{ url: "https://huggingface.co/org/model/blob/main/config.json" }]);
  assert.equal(background.posts[0].items[0].url,
    "https://huggingface.co/org/model/resolve/main/config.json?download=true");
});

test("cloud menu uses the manifest's cloud pages and sends the click only to the top-level selection", async () => {
  const background = loadBackground(false, { ok: true });
  background.setupMenus();
  const id = "tdm-push-cloud";
  const menu = background.menus.find(x => x.id === id);
  assert.equal(menu.parentId, "tdm-root");
  assert.ok(menu.documentUrlPatterns.includes("*://pan.baidu.com/disk/main*"));
  assert.ok(menu.documentUrlPatterns.includes("*://pan.quark.cn/*"));
  assert.ok(!menu.documentUrlPatterns.includes("*://openapi.baidu.com/*"));
  assert.ok(!menu.documentUrlPatterns.includes("<all_urls>"));

  const pageUrl = "https://pan.baidu.com/disk/main#/folder";
  const tab = { id: 2, url: pageUrl };
  await background.handleMenuClick({ menuItemId: id, pageUrl, frameId: 1 }, tab);
  await background.handleMenuClick({ menuItemId: id, pageUrl: "https://example.test/" }, tab);
  assert.equal(background.tabMessages.length, 0);
  await background.handleMenuClick({ menuItemId: id, pageUrl, linkUrl: "https://example.test/" }, tab);
  const [[tabId, message, options]] = background.tabMessages;
  assert.equal(tabId, 2);
  assert.equal(message.type, "pushCloudSelection");
  assert.equal(message.pageUrl, pageUrl);
  assert.equal(options.frameId, 0);
  assert.equal(background.posts.length, 0);

  const missing = loadBackground(false, null);
  await missing.handleMenuClick({ menuItemId: id, pageUrl }, tab);
  assert.match(missing.notifications[0].message, /刷新/);
});

test("missing content scripts report a scan error instead of a successful empty list", async () => {
  const background = loadBackground(false, null);
  const result = await background.request({ type: "getResources", tabId: 123 });
  assert.equal(result.ok, false);
  assert.match(result.error, /刷新/);
});

test("resource scans include buffered network resources before the storage flush", async () => {
  const background = loadBackground(false, null);
  background.response("https://example.test/file.bin", { "content-type": "application/octet-stream" });
  const result = await background.request({ type: "getResources", tabId: 123 });
  assert.equal(result.ok, true);
  assert.equal(result.merged.length, 1);
  assert.equal(result.merged[0].url, "https://example.test/file.bin");
});

test("sniffer prefers usable GET attachments and ignores HTML, media fragments and POST responses", async () => {
  const source = "https://example.test/export?id=1";
  const background = loadBackground(false, { ok: true, resources: [
    { url: source, category: "file", name: "export", primary: true },
  ] });
  background.response(source, {
    "content-disposition": "attachment; filename*=UTF-8''%E6%8A%A5%E8%A1%A8.zip",
    "content-type": "application/zip",
    "content-length": "100",
    "content-range": "bytes 30-129/500",
  }, { type: "main_frame", statusCode: 206 });
  background.response("https://example.test/chunk.ts", { "content-type": "video/mp2t" });
  background.response("https://example.test/chunk.m4s", { "content-type": "video/mp4" });
  background.response("https://example.test/error.zip", { "content-type": "text/html" });
  background.response("https://example.test/post.zip", { "content-type": "application/zip" }, { method: "POST" });
  background.response("https://example.test/missing.zip", { "content-type": "application/zip" }, { statusCode: 404 });
  const result = await background.request({ type: "getResources", tabId: 123 });
  assert.equal(result.merged.length, 1);
  assert.equal(result.merged[0].name, "报表.zip");
  assert.equal(result.merged[0].size, 500);
  assert.equal(result.merged[0].category, "archive");
  assert.equal(result.merged[0].from, "both");
  assert.equal(result.merged[0].primary, true);
});

test("automatically hands an observed GET redirect to the desktop before canceling the browser download", async () => {
  const background = loadBackground(false, undefined, { ok: true, added: 1, results: [{ ok: true }] });
  await background.capture({}, "GET", true);
  assert.deepEqual(background.canceled, [14]);
  assert.deepEqual(background.posts, [{ source: "browser-auto-capture", expected_size: 4096,
    expected_mime: "application/zip", items: [{ url: "https://example.test/file",
      filename: "file.zip", kind: "http" }] }]);
});

test("leaves browser downloads in place when the desktop declines or cannot launch", async () => {
  for (const missingHost of [false, true]) {
    const background = loadBackground(missingHost, undefined, { ok: true, added: 0, results: [{ ok: false }] });
    await background.capture();
    assert.deepEqual(background.canceled, []);
    assert.equal(background.posts.length, missingHost ? 0 : 1);
  }
});

test("leaves unknown methods, POST redirects, installers, private and flagged downloads with the browser", async () => {
  const background = loadBackground(false, undefined, { ok: true, added: 1, results: [{ ok: true }] });
  for (const [overrides, method, redirect] of [[{}, null], [{}, "POST", true],
    [{ filename: "setup.exe" }], [{ incognito: true }], [{ danger: "file" }]]) {
    await background.capture(overrides, method, redirect);
  }
  assert.deepEqual(background.posts, []);
  assert.deepEqual(background.canceled, []);
});

test("download capture follows optional permissions without reloading the extension", async () => {
  const background = loadBackground(false, undefined, { ok: true, added: 1, results: [{ ok: true }] }, false);
  await background.capture();
  assert.equal(background.posts.length, 0);
  background.setCapturePermission(true);
  await background.capture();
  assert.deepEqual(background.canceled, [14]);
  background.setCapturePermission(false);
  await background.capture();
  assert.equal(background.posts.length, 1);
});

test("pingBridge and startDownloader return desktop paths only to extension own pages", async () => {
  const background = loadBackground();
  const started = await background.request({ type: "startDownloader" }, { id: "test", url: "chrome-extension://test/options.html" });
  assert.equal(started.ok, true);
  assert.equal(started.status.native_host_path, "C:\\Apps\\FetchDock\\FetchDockNative.exe");
  assert.equal(started.status.extension_dir, "C:\\Apps\\FetchDock\\browser_ext");

  const ownPing = await background.request({ type: "pingBridge" }, { id: "test", url: "chrome-extension://test/options.html" });
  assert.equal(ownPing.ok, true);
  assert.equal(ownPing.status.native_host_path, "C:\\Apps\\FetchDock\\FetchDockNative.exe");

  const foreignPing = await background.request({ type: "pingBridge" }, { id: "test", url: "https://example.test/" });
  assert.equal(foreignPing.ok, true);
  assert.equal(foreignPing.status, undefined);
});
