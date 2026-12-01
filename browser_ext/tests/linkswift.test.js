const test = require("node:test");
const assert = require("node:assert/strict");
const vm = require("node:vm");
const fs = require("node:fs");
const path = require("node:path");

function loadScript(options = {}) {
  const requests = [], logs = [], pageMessages = [], clicks = [], timers = [], listeners = new Set();
  let ready = !options.offline, launches = 0, popupWork;
  const handlers = {};
  const sandbox = { URL, URLSearchParams, TextEncoder, crypto: require("node:crypto").webcrypto,
    setTimeout: options.manualTimers ? (callback, delay) => {
      const timer = { callback, delay }; timers.push(timer); return timer;
    } : setTimeout,
    clearTimeout: options.manualTimers ? timer => { timer.cleared = true; } : clearTimeout,
    atob, btoa, escape, unescape, document: { addEventListener(type, handler) { clicks.push(handler); } },
    navigator: { userAgent: "BrowserUA" },
    location: { origin: "https://pan.baidu.com", host: "pan.baidu.com", href: "https://pan.baidu.com/disk/main" },
    GM_info: { script: {} },
    $: () => ({ on(event, selector, handler) { handlers[selector] = handler; return this; } }),
    console: { info: (...args) => logs.push(args), error: (...args) => logs.push(args), clear() {} },
    Swal: { mixin: () => ({ fire() {} }), close() {}, showLoading() {},
      fire(settings) { if (settings && settings.willOpen) popupWork = settings.willOpen(); } },
    GM_xmlhttpRequest(options) {
      requests.push(options);
      if (!ready) { options.onerror(); return { abort() {} }; }
      const body = options.data && JSON.parse(options.data);
      options.onload({ status: 200, response: body ? {
        ok: true, added: body.items.length, results: body.items.map(() => ({ ok: true }))
      } : { ok: true, app: "tdm", bridge: "1.0" } });
      return { abort() {} };
    }
  };
  const page = { console: sandbox.console, TDMShared: require("../shared.js") };
  sandbox.window = page; sandbox.self = page; sandbox.unsafeWindow = page;
  page.top = page;
  page.addEventListener = (type, handler) => listeners.add(handler);
  page.removeEventListener = (type, handler) => listeners.delete(handler);
  page.postMessage = (data, origin) => {
    pageMessages.push(data);
    for (const handler of [...listeners]) handler({ source: page, origin, data });
  };
  sandbox.chrome = { runtime: { sendMessage(message, callback) {
    assert.equal(message.type, "launchForLinkSwift");
    launches++;
    if (options.hang) return;
    if (options.launchFails) callback({ ok: false });
    else { ready = true; callback({ ok: true, port: 16788 }); }
  } } };
  if (options.bridge) vm.runInNewContext(fs.readFileSync(path.join(__dirname, "../linkswift-launch.js"), "utf8"), sandbox);
  const script = fs.readFileSync(path.join(__dirname, "../../upstream/LinkSwift-adapter/LinkSwift.user.js"), "utf8")
    .replace("\tmain.init();", "globalThis.testAPI = { download, temp, base, safeLogValue, requestDownloaderLaunch };");
  vm.runInNewContext(script, sandbox);
  return { ...sandbox.testAPI, requests, logs, pageMessages, timers, listeners, handlers,
    waitPopup: () => popupWork,
    launches: () => launches,
    click: () => clicks.forEach(handler => handler({ isTrusted: true, target: { closest: () => ({}) } })) };
}

function selectFile(api) {
  api.temp.files = [[{ name: "文件.bin", url: "https://cdn.example/a?token=fake", size: 12 }], {
    get: { dir: () => false, name: x => x.name, link: x => x.url, size: x => x.size },
    headers: { Cookie: "session=fake", "User-Agent": "PanUA" }
  }];
}

test("actual LinkSwift mapping keeps special UA, Cookie, empty Referer and skips folders", async () => {
  const { download, temp, requests } = loadScript();
  temp.files = [[{ dir: true }, { name: "文件.m3u8", url: "https://cdn.example/a?token=fake", size: 12 }], {
    get: { dir: x => !!x.dir, name: x => x.name, link: x => x.url, size: x => x.size },
    headers: { "User-Agent": "PanUA", Cookie: "session=fake", Referer: "" }
  }];
  temp.mode = "tdm";
  await download.showResult();
  const request = requests.find(x => x.method === "POST");
  const payload = JSON.parse(request.data);
  assert.equal(payload.items.length, 1);
  assert.equal(payload.items[0].filename, "文件.m3u8");
  assert.equal(payload.items[0].kind, "http");
  assert.equal(payload.items[0].headers.Cookie, "session=fake");
  assert.equal(payload.items[0].headers["User-Agent"], "PanUA");
  assert.equal(payload.items[0].headers.Referer, "");
  assert.equal(request.anonymous, true);
  assert.equal(request.withCredentials, false);
  assert.equal(request.headers.Cookie, undefined);
});

test("actual LinkSwift logger hides query tokens and payload objects", () => {
  const { base, logs } = loadScript();
  base.console.info("https://cdn.example/a?access_token=fake-secret", { Cookie: "session=fake" });
  const output = JSON.stringify(logs);
  assert.ok(!output.includes("fake-secret"));
  assert.ok(!output.includes("session=fake"));
  assert.ok(output.includes("cdn.example/a"));
});

test("missing LinkSwift result fails before local submission", async () => {
  const { download, requests } = loadScript();
  await assert.rejects(download.sendTdm());
  assert.equal(requests.length, 0);
});

test("offline LinkSwift uses the real page bridge to launch then posts exactly once", async () => {
  const api = loadScript({ offline: true, bridge: true });
  selectFile(api); api.click();
  const result = await api.download.sendTdm();
  assert.equal(result.added, 1);
  assert.equal(api.launches(), 1);
  assert.equal(api.requests.filter(x => x.method === "POST").length, 1);
  const messages = JSON.stringify(api.pageMessages);
  assert.ok(!messages.includes("session=fake"));
  assert.ok(!messages.includes("token=fake"));
  assert.ok(!messages.includes("cdn.example"));
});

test("startup failure never submits or reveals native error details", async () => {
  const api = loadScript({ offline: true, bridge: true, launchFails: true });
  selectFile(api); api.click();
  await assert.rejects(api.download.sendTdm(), /无法启动下载器/);
  assert.equal(api.requests.filter(x => x.method === "POST").length, 0);
  assert.equal(api.launches(), 1);
});

test("missing extension and stalled startup time out and remove the reply listener", async () => {
  const missing = loadScript({ manualTimers: true });
  const first = missing.requestDownloaderLaunch();
  missing.timers.find(x => x.delay === 1500).callback();
  await assert.rejects(first, /重新加载扩展/);
  assert.equal(missing.listeners.size, 0);
  const stalled = loadScript({ bridge: true, hang: true, manualTimers: true });
  stalled.click();
  const second = stalled.requestDownloaderLaunch();
  stalled.timers.find(x => x.delay === 25000).callback();
  await assert.rejects(second, /启动下载器超时/);
  assert.equal(stalled.listeners.size, 1); // only the installed extension's listener remains
});

test("one-click menu starts the downloader before resolving a large cloud selection", async () => {
  const api = loadScript({ offline: true, bridge: true });
  api.base.addPageListener();
  let resolved = false;
  api.temp.main = { async getLink() {
    assert.equal(api.launches(), 1);
    resolved = true;
  } };
  api.click();
  await api.handlers[".pl-button-mode"]({ currentTarget: { dataset: { mode: "tdm" } } });
  await api.waitPopup();
  assert.equal(resolved, true);
  assert.equal(api.requests.filter(x => x.method === "POST").length, 0);
});
