const test = require("node:test");
const assert = require("node:assert/strict");
const cloud = require("../cloud-background");
const shared = require("../shared");
function event() { const handlers = []; return { addListener(fn) { handlers.push(fn); }, fire(value) { handlers.forEach(fn => fn(value)); } }; }
function fixture(url) {
  let messageHandler, connectHandler;
  const native = { onMessage: event(), onDisconnect: event(), disconnect() {}, posted: [], postMessage(x) { this.posted.push(x); } };
  const saved = [], tasks = [];
  const chrome = { runtime: { id: "test", onMessage: { addListener(fn) { messageHandler = fn; } },
    onConnect: { addListener(fn) { connectHandler = fn; } }, connectNative: () => native },
    storage: { local: {
      async get() { return { cloudUI: { setting_ui_theme: { color: "#123456" } } }; },
      async set(x) { saved.push(x); }
    } },
    cookies: { async getAll() { return [{ name: "__pugs", value: "fake-http-only" }]; },
      async set(x) { saved.push(x); }, async remove(x) { saved.push({ removed: x.name }); } },
    tabs: { async create(x) { saved.push(x); } }
  };
  cloud.attach(chrome, shared, { async ensure() { return 16788; }, async push(items) {
    tasks.push(...items); return { ok: true, added: items.length, results: items.map(() => ({ ok: true })) };
  } });
  const sender = { id: "test", tab: {}, frameId: 0, url: url || "https://pan.baidu.com/disk/main" };
  return { chrome, native, saved, tasks, sender,
    rpc: (op, data = {}, from = sender) => new Promise(resolve => messageHandler({ type: "cloudRPC", op, ...data }, from, resolve)),
    connect() {
      const values = [];
      const port = { name: "tdm-cloud-request", sender, onMessage: event(), onDisconnect: event(),
        disconnect() {}, postMessage(value) { values.push(value); } };
      connectHandler(port);
      return { port, values };
    }
  };
}

test("cloud settings persist appearance but never access tokens", async () => {
  const f = fixture();
  assert.equal((await f.rpc("init")).values.setting_ui_theme.color, "#123456");
  await f.rpc("save", { key: "baidu_access_token", value: "private-token" });
  assert.equal(f.saved.length, 0);
  await f.rpc("save", { key: "setting_ui_theme", value: { color: "#abcdef" } });
  assert.equal(f.saved.length, 1);
  assert.equal((await f.rpc("ensure", {}, { ...f.sender, frameId: 1 })).ok, false);
  assert.equal((await f.rpc("open", { url: "https://evil.example/" })).ok, false);
});

test("integrated push preserves headers and attaches Quark share cookie only to Quark", async () => {
  const f = fixture("https://pan.quark.cn/list");
  const result = await f.rpc("push", { items: [
    { url: "https://download.quark.cn/a", headers: { Cookie: "session=fake", "User-Agent": "PanUA" } },
    { url: "https://example.com/a", headers: {} }
  ] });
  assert.equal(result.added, 2);
  assert.equal(f.tasks[0].headers.Cookie, "session=fake; __pugs=fake-http-only");
  assert.equal(f.tasks[0].headers["User-Agent"], "PanUA");
  assert.equal(f.tasks[0].kind, "http");
  assert.equal(f.tasks[1].headers.Cookie, undefined);
});

test("Quark file downloads receive target login cookies as well as the share cookie", async () => {
  const f = fixture("https://pan.quark.cn/s/fixture");
  const download = "https://dl-c-zb-u.drive.quark.cn/fixture/file";
  const lookups = [];
  f.chrome.cookies.getAll = async ({ url }) => {
    lookups.push(url);
    if (url === "https://drive-social-api.quark.cn/")
      return [{ name: "__pugs", value: "share-http-only" }];
    if (url === download) return [
      { name: "__puus", value: "login-http-only", httpOnly: true },
      { name: "session", value: "browser-session" }
    ];
    throw new Error("unexpected cookie target");
  };
  const result = await f.rpc("push", { items: [
    { url: download, headers: { cookie: "session=page-session; __pugs=stale", "User-Agent": "PanUA", Referer: "" } },
    { url: "https://quark.cn.evil.example/file", headers: {} }
  ] });
  assert.equal(result.ok, true);
  assert.deepEqual(lookups, ["https://drive-social-api.quark.cn/", download]);
  assert.equal(f.tasks[0].headers.cookie, "session=page-session; __puus=login-http-only; __pugs=share-http-only");
  assert.equal(f.tasks[0].headers["User-Agent"], "PanUA");
  assert.equal(f.tasks[0].headers.Referer, "");
  assert.equal(f.tasks[1].headers.Cookie, undefined);
  assert.ok(!JSON.stringify(result).includes("login-http-only"));
});

test("native response chunks relay while cookie updates stay out of the page messages", async () => {
  const f = fixture();
  const { port, values } = f.connect();
  port.onMessage.fire({ url: "https://pan.baidu.com/api", method: "GET", headers: { "User-Agent": "PanUA" } });
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(f.native.posted[0].action, "cloud_request");
  assert.equal(f.native.posted[0].page, f.sender.url);
  f.native.onMessage.fire({ type: "headers", status: 200 });
  f.native.onMessage.fire({ type: "data", data: "e30=" });
  f.native.onMessage.fire({ type: "end", cookies: [
    { name: "session", value: "new-secret", domain: "pan.baidu.com", path: "/", hostOnly: true, sameSite: "strict" },
    { name: "old", domain: "pan.baidu.com", path: "/", remove: true }
  ] });
  await new Promise(resolve => setImmediate(resolve));
  assert.deepEqual(values.map(x => x.type), ["headers", "data", "end"]);
  assert.ok(!JSON.stringify(values).includes("new-secret"));
  assert.equal(f.saved[0].value, "new-secret");
  assert.equal(f.saved[0].domain, undefined);
  assert.equal(f.saved[0].sameSite, "strict");
  assert.equal(f.saved[1].removed, "old");
});

test("Quark share passes browser HttpOnly login cookies to native code, not page headers", async () => {
  for (const anonymous of [false, true]) {
    const f = fixture("https://pan.quark.cn/s/fixture");
    const login = { name: "__puus", value: "fixture-login", domain: ".quark.cn", httpOnly: true };
    const lookups = [];
    f.chrome.cookies.getAll = async query => { lookups.push(query.url); return [login]; };
    const { port, values } = f.connect();
    port.onMessage.fire({ url: "https://drive-social-api.quark.cn/download", method: "POST",
      headers: { Cookie: "__pugs=share-token" }, anonymous });
    await new Promise(resolve => setImmediate(resolve));
    assert.deepEqual(lookups, anonymous ? [] : ["https://drive-social-api.quark.cn/download"]);
    assert.deepEqual(f.native.posted[0].cookies, anonymous ? [] : [login]);
    assert.equal(f.native.posted[0].headers.Cookie, "__pugs=share-token");
    assert.ok(!JSON.stringify(values).includes("fixture-login"));
  }
});

test("Quark API replaces empty HttpOnly cookie overrides only for authenticated Quark requests", async () => {
  for (const [source, target, anonymous, expected] of [
    ["https://pan.quark.cn/list", "https://drive-social-api.quark.cn/share", false, "session=fake; __pugs=fake-http-only"],
    ["https://pan.quark.cn/list", "https://drive-social-api.quark.cn/share", true, "session=fake; __pugs="],
    ["https://pan.quark.cn/list", "https://quark.cn.evil.example/share", false, "session=fake; __pugs="],
    ["https://pan.baidu.com/disk/main", "https://drive-social-api.quark.cn/share", false, "session=fake; __pugs="]
  ]) {
    const f = fixture(source), { port, values } = f.connect();
    const headers = { cookie: "session=fake; __pugs=", "User-Agent": "PanUA" };
    port.onMessage.fire({ url: target, method: "POST", headers, anonymous });
    await new Promise(resolve => setImmediate(resolve));
    assert.equal(f.native.posted[0].headers.cookie, expected);
    assert.equal(f.native.posted[0].headers["User-Agent"], "PanUA");
    assert.equal(headers.cookie, "session=fake; __pugs=");
    assert.ok(!JSON.stringify(values).includes("fake-http-only"));
  }
});
