const test = require("node:test");
const assert = require("node:assert/strict");
const vm = require("node:vm");
const fs = require("node:fs");
const path = require("node:path");
const cloud = require("../cloud-background");
const shared = require("../shared");
const read = name => fs.readFileSync(path.join(__dirname, "..", name), "utf8");

test("adapter reports the init failure reason in the warning text, without relying on extra console arguments", async () => {
  const warnings = [];
  const bootstrap = read("cloud/linkswift.js").split("    const oldJQuery =")[0] + "})();";
  await vm.runInNewContext(bootstrap, {
    window: { TDMCloudRuntime: { create: () => ({
      async init() { throw new Error("fixture initialization timeout"); }
    }) } },
    console: { warn(...args) { warnings.push(args); } }
  });
  assert.equal(warnings.length, 1);
  assert.equal(warnings[0].length, 1);
  assert.match(warnings[0][0], /网盘助手初始化失败：fixture initialization timeout/);
});

function fixture({ hiddenSource = false, backgroundError = false } = {}) {
  const origin = "https://pan.quark.cn";
  const location = new URL(origin + "/s/e9e2c82db2ce#/list/share");
  const timers = new Set(), listeners = [], calls = [], posted = [];
  const document = { addEventListener() {} };
  const page = { location, crypto: require("node:crypto").webcrypto };
  const isolated = { location, TDMShared: shared };
  isolated.top = isolated;
  const deliver = (data, origin, source) => {
    for (const listener of listeners) queueMicrotask(() => listener({ data, origin, source }));
  };
  page.addEventListener = (type, listener) => listeners.push(event => listener({
    ...event, source: event.source === "page" ? page : event.source === "isolated" ?
      (hiddenSource ? null : page) : event.source
  }));
  isolated.addEventListener = (type, listener) => listeners.push(event => listener({
    ...event, source: ["page", "isolated"].includes(event.source) ? isolated : event.source
  }));
  page.postMessage = (data, target) => {
    assert.equal(target, origin);
    posted.push(data);
    deliver(data, origin, "page");
  };
  isolated.postMessage = (data, target) => {
    assert.equal(target, origin);
    deliver(data, origin, "isolated");
  };
  const messageHandlers = [];
  const chrome = { runtime: { id: "fixture", onMessage: {
    addListener(listener) { messageHandlers.push(listener); }
  }, onConnect: { addListener() {} }, sendMessage(message, respond) {
    calls.push(message);
    for (const listener of messageHandlers) listener(message, {
      id: "fixture", tab: { id: 1 }, frameId: 0, url: location.href
    }, respond);
  } }, storage: { local: { async get() {
    if (backgroundError) throw new Error("fixture storage failure");
    return { cloudUI: { setting_ui_theme: { color: "#123456" } } };
  } } } };
  cloud.attach(chrome, shared, {});
  const sandbox = { module: { exports: {} }, structuredClone,
    setTimeout(callback) { const timer = { callback }; timers.add(timer); return timer; },
    clearTimeout(timer) { timers.delete(timer); }
  };
  vm.runInNewContext(read("cloud-runtime.js"), sandbox);
  const api = sandbox.module.exports.create(page, {});
  return { api, calls, timers, deliver, posted,
    relay() { vm.runInNewContext(read("cloud-content.js"), {
      window: isolated, location, document, chrome, URL, console
    }); },
    async drain() { await new Promise(resolve => setImmediate(resolve)); },
    expire() { for (const timer of [...timers]) timer.callback(); }
  };
}

for (const hiddenSource of [false, true]) {
  for (const relayFirst of [false, true]) {
    test(`Quark init reaches the real background (hidden source=${hiddenSource}, relay first=${relayFirst})`, async () => {
      const f = fixture({ hiddenSource });
      if (relayFirst) { f.relay(); await f.drain(); }
      const initialized = f.api.init();
      if (!relayFirst) { await f.drain(); f.relay(); }
      await f.drain();
      f.expire();
      await initialized;
      assert.equal(f.api.getValue("setting_ui_theme").color, "#123456");
      assert.ok(f.calls.some(message => message.type === "cloudRPC" && message.op === "init"));
      assert.equal(f.timers.size, 0);
    });
  }
}

test("cloud init still rejects foreign origins and other window sources", async () => {
  const f = fixture({ hiddenSource: true });
  const initialized = f.api.init();
  await f.drain();
  const initialPosts = f.posted.length;
  f.deliver({ channel: "TDM_CLOUD_READY" }, "https://evil.example", null);
  f.deliver({ channel: "TDM_CLOUD_READY" }, "https://pan.quark.cn", {});
  await f.drain();
  assert.equal(f.posted.length, initialPosts);
  f.relay(); await f.drain(); f.expire();
  await initialized;
});

test("cloud init replies must match both origin and the pending request ID", async () => {
  const f = fixture({ hiddenSource: true });
  let settled = false;
  const initialized = f.api.init().then(() => { settled = true; });
  const id = f.posted[0].id;
  const result = { ok: true, values: { setting_ui_theme: { color: "untrusted" } } };
  f.deliver({ channel: "TDM_CLOUD_RESULT", id, result }, "https://evil.example", null);
  f.deliver({ channel: "TDM_CLOUD_RESULT", id, result }, "https://pan.quark.cn", {});
  f.deliver({ channel: "TDM_CLOUD_RESULT", id: "unrelated", result }, "https://pan.quark.cn", null);
  await f.drain();
  assert.equal(settled, false);
  assert.equal(f.timers.size, 1);
  f.relay(); await f.drain(); f.expire();
  await initialized;
  assert.equal(f.api.getValue("setting_ui_theme").color, "#123456");
});

test("background failure rejects initialization and clears its timer", async () => {
  const f = fixture({ backgroundError: true });
  f.relay();
  const rejected = assert.rejects(f.api.init(), /网盘操作失败/);
  await f.drain(); f.expire(); await rejected;
  assert.equal(f.timers.size, 0);
});
