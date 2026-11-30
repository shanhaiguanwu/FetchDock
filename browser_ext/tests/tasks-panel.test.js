const test = require("node:test");
const assert = require("node:assert/strict");
const vm = require("node:vm");
const fs = require("node:fs");
const path = require("node:path");
const { JSDOM, VirtualConsole } = require("jsdom");
const root = path.join(__dirname, "..");
const read = name => fs.readFileSync(path.join(root, name), "utf8");

// ---------------------------------------------------------------------------
// background.js: listTasks / taskAction 消息处理器
// ---------------------------------------------------------------------------

function loadBackground({ online = true, actionReply } = {}) {
  let onMessage;
  const calls = [];
  const chrome = {
    runtime: { id: "test", onConnect: { addListener() {} }, onInstalled: { addListener() {} },
      onStartup: { addListener() {} },
      onMessage: { addListener(handler) { onMessage = handler; } },
      getURL: x => "chrome-extension://test/" + x,
      getManifest: () => require("../manifest.json"),
      sendNativeMessage(host, message, callback) { callback({ ok: false }); } },
    storage: { sync: { async get(d) { return d; } }, session: { async get() { return {}; }, async set() {} } },
    cookies: { async getAll() { return []; } }, notifications: { create() {} },
    contextMenus: { onClicked: { addListener() {} }, removeAll(done) { done(); }, create() {} },
    action: { onClicked: { addListener() {} } },
    permissions: { onAdded: { addListener() {} }, onRemoved: { addListener() {} } },
    webRequest: { onBeforeRequest: { addListener() {} }, onHeadersReceived: { addListener() {} } },
    tabs: { onUpdated: { addListener() {} }, onRemoved: { addListener() {} }, async sendMessage() {} },
  };
  const sandbox = { chrome, importScripts() {}, URL, TextEncoder, AbortController, setTimeout, clearTimeout,
    TDMShared: require("../shared"), TDMClient: require("../tdm-client"),
    TDMCloud: { attach() {} }, TDMAutoUpdate: { attach() {} },
    async fetch(url, options) {
      calls.push({ url, method: options.method || "GET", body: options.body ? JSON.parse(options.body) : null });
      if (url.endsWith("/ping")) {
        if (!online) throw new Error("offline");
        return { ok: true, json: async () => ({ ok: true, app: "tdm", bridge: "1.1" }) };
      }
      if (url.endsWith("/tasks")) {
        return { ok: true, json: async () => ({ ok: true, app: "tdm", bridge: "1.1", time: 1,
          tasks: [{ id: "abc123def456", name: "model.bin", state: "running", progress: 0.5 }] }) };
      }
      if (url.endsWith("/action")) {
        if (actionReply) return { ok: true, json: async () => actionReply };
        return { ok: true, json: async () => ({ ok: true, message: "done" }) };
      }
      throw new Error("unexpected url " + url);
    } };
  sandbox.self = sandbox;
  vm.runInNewContext(read("background.js"), sandbox);
  const send = (msg, sender) => new Promise(resolve => {
    const kept = onMessage(msg, sender, resolve);
    assert.equal(kept, true, "handler must keep the channel open");
  });
  return { calls, send, own: { id: "test", url: chrome.runtime.getURL("resources.html") } };
}

test("listTasks returns the bridge snapshot to the extension's own pages only", async () => {
  const background = loadBackground();
  const result = await background.send({ type: "listTasks" }, background.own);
  assert.equal(result.ok, true);
  assert.equal(result.tasks[0].id, "abc123def456");
  assert.equal(background.calls.at(-1).url, "http://127.0.0.1:16788/tasks");
  assert.equal(background.calls.at(-1).method, "GET");
  assert.equal(background.calls.at(-1).body, null);

  for (const sender of [{ id: "other", url: "chrome-extension://other/resources.html" },
    { id: "test", url: "https://evil.test/" }, { id: "test" }]) {
    const reply = await background.send({ type: "listTasks" }, sender);
    assert.equal(reply.ok, false);
    assert.equal(reply.error, "forbidden");
  }
  assert.equal(background.calls.filter(c => c.url.endsWith("/tasks")).length, 1);
});

test("taskAction validates id and action, then POSTs them to the bridge", async () => {
  const background = loadBackground();
  const result = await background.send({ type: "taskAction", id: "abc123def456", action: "pause" }, background.own);
  assert.equal(result.ok, true);
  const call = background.calls.at(-1);
  assert.equal(call.url, "http://127.0.0.1:16788/action");
  assert.equal(call.method, "POST");
  assert.equal(call.body.id, "abc123def456");
  assert.equal(call.body.action, "pause");
  assert.equal(Object.keys(call.body).length, 2);

  for (const bad of [{ id: "ABC", action: "pause" }, { id: "abc", action: "pause" },
    { id: "../x", action: "pause" }, { id: "abc123def456", action: "delete" },
    { id: "abc123def456", action: "PAUSE" }, { id: 12, action: "pause" }, { id: "abc123def456" }]) {
    const reply = await background.send({ type: "taskAction", ...bad }, background.own);
    assert.equal(reply.ok, false);
    assert.equal(reply.error, "bad request");
  }
  assert.equal(background.calls.filter(c => c.url.endsWith("/action")).length, 1);
  const foreign = await background.send({ type: "taskAction", id: "abc123def456", action: "pause" },
    { id: "test", url: "https://evil.test/" });
  assert.equal(foreign.ok, false);
  assert.equal(foreign.error, "bad request");
});

test("taskAction relays host failure messages without rewriting them", async () => {
  const background = loadBackground({ actionReply: { ok: false, error: "task not found" } });
  const result = await background.send({ type: "taskAction", id: "abc123def456", action: "resume" }, background.own);
  assert.equal(result.ok, false);
  assert.equal(result.error, "task not found");
});

test("both handlers report an offline downloader instead of launching it", async () => {
  const background = loadBackground({ online: false });
  const a = await background.send({ type: "listTasks" }, background.own);
  assert.equal(a.error, "bridge offline");
  const b = await background.send({ type: "taskAction", id: "abc123def456", action: "pause" }, background.own);
  assert.equal(b.error, "bridge offline");
  assert.equal(background.calls.filter(c => /\/(tasks|action)$/.test(c.url)).length, 0);
});

// ---------------------------------------------------------------------------
// resources 页面：任务面板
// ---------------------------------------------------------------------------

function openPage(t) {
  const errors = [], pending = [];
  const console = new VirtualConsole();
  console.on("jsdomError", error => errors.push(error.message));
  // pretendToBeVisual: document.hidden=false，任务面板才会轮询（隐藏标签页不轮询是设计行为）
  const dom = new JSDOM(read("resources.html"), {
    url: "https://extension.test/resources.html?tab=123",
    runScripts: "outside-only", virtualConsole: console, pretendToBeVisual: true
  });
  t.after(() => dom.window.close());
  const w = dom.window;
  w.chrome = { runtime: { lastError: undefined,
    sendMessage(message, callback) { pending.push({ message, callback }); } } };
  w.eval(read("shared.js"));
  w.eval(read("resources.js"));
  return {
    w, errors, pending,
    reply(type, response) {
      const index = pending.findIndex(entry => entry.message.type === type);
      assert.notEqual(index, -1, "missing request: " + type);
      const request = pending.splice(index, 1)[0];
      request.callback(response);
      return request.message;
    }
  };
}

const TASKS = [
  { id: "a1", name: "running.bin", state: "running", progress: 0.5, downloaded: 200, total: 400, speed: 100 },
  { id: "b2", name: "paused.bin", state: "paused", progress: 0.25, downloaded: 100, total: 400 },
  { id: "c3", name: "done.bin", state: "done", progress: 1, downloaded: 400, total: 400 },
  { id: "d4", name: "error.bin", state: "error", error: "HTTP 403 [REDACTED]", downloaded: 10 },
  { id: "e5", name: "expired.bin", state: "expired", error: "链接已过期" },
  { id: "f6", name: "queued.bin", state: "queued", progress: 0 },
];

test("task panel stays hidden until the bridge answers, then renders state-specific buttons", t => {
  const page = openPage(t), doc = page.w.document;
  page.reply("pingBridge", { ok: true, port: 16788 });
  page.reply("getResources", { ok: true, merged: [] });
  assert.equal(doc.getElementById("tasks-panel").hidden, true);
  const request = page.reply("listTasks", { ok: true, tasks: TASKS });
  assert.equal(request.type, "listTasks");
  assert.equal(doc.getElementById("tasks-panel").hidden, false);
  assert.match(doc.getElementById("tasks-count").textContent, /6 项/);
  const rows = doc.querySelectorAll("#tasks-body .task-row");
  assert.equal(rows.length, 6);
  const buttons = id => Array.from(doc.querySelector(`.task-row[data-id="${id}"]`).querySelectorAll("button"))
    .map(b => b.textContent);
  assert.deepEqual(buttons("a1"), ["暂停", "取消"]);
  assert.deepEqual(buttons("b2"), ["继续", "取消"]);
  assert.deepEqual(buttons("c3"), ["打开"]);
  assert.deepEqual(buttons("d4"), ["继续", "取消"]);
  assert.deepEqual(buttons("e5"), ["继续", "取消"]);
  assert.deepEqual(buttons("f6"), []);
  assert.match(doc.querySelector('.task-row[data-id="a1"] .task-meta').textContent, /下载中 · 200 B \/ 400 B · 100 B\/s/);
  assert.match(doc.querySelector('.task-row[data-id="d4"] .task-error').textContent, /403/);
  assert.equal(doc.querySelector('.task-row[data-id="a1"] .task-bar-fill').style.width, "50%");
  assert.deepEqual(page.errors, []);
});

test("task panel sends taskAction with the clicked id and action and reports the host reply", t => {
  const page = openPage(t), doc = page.w.document;
  page.reply("pingBridge", { ok: true, port: 16788 });
  page.reply("getResources", { ok: true, merged: [] });
  page.reply("listTasks", { ok: true, tasks: TASKS });
  const row = doc.querySelector('.task-row[data-id="a1"]');
  const pause = Array.from(row.querySelectorAll("button")).find(b => b.textContent === "暂停");
  pause.click();
  assert.equal(pause.disabled, true);
  assert.equal(pause.textContent, "…");
  const request = page.reply("taskAction", { ok: true, message: "已暂停" });
  assert.equal(request.id, "a1");
  assert.equal(request.action, "pause");
  assert.equal(pause.disabled, false);
  assert.equal(pause.textContent, "暂停");
  assert.match(doc.querySelector("footer").textContent, /已暂停/);
  // 失败回复原样展示，不吞掉错误
  const resume = Array.from(doc.querySelector('.task-row[data-id="b2"]').querySelectorAll("button"))
    .find(b => b.textContent === "继续");
  resume.click();
  page.reply("taskAction", { ok: false, error: "并行任务已达上限" });
  assert.match(doc.querySelector("footer").textContent, /操作失败：并行任务已达上限/);
  // 操作后立即刷新一次快照
  const refresh = page.pending.find(entry => entry.message.type === "listTasks");
  assert.ok(refresh, "action triggers an immediate refresh");
});

test("task panel hides itself when the downloader is offline and shows other failures", t => {
  const page = openPage(t), doc = page.w.document;
  page.reply("pingBridge", { ok: false });
  page.reply("getResources", { ok: true, merged: [] });
  page.reply("listTasks", { ok: false, error: "bridge offline" });
  assert.equal(doc.getElementById("tasks-panel").hidden, true, "offline keeps the panel out of the way");
  assert.equal(doc.getElementById("empty").hidden, false);
  assert.match(doc.getElementById("empty").textContent, /暂未发现/);
  // 非离线错误：显示并说明原因
  doc.getElementById("tasks-refresh").click();
  page.reply("listTasks", { ok: false, error: "bridge error" });
  assert.equal(doc.getElementById("tasks-panel").hidden, false);
  assert.match(doc.getElementById("tasks-body").textContent, /无法读取下载器任务：bridge error/);
  assert.deepEqual(page.errors, []);
});

test("task panel can be collapsed and renders an empty state", t => {
  const page = openPage(t), doc = page.w.document;
  page.reply("pingBridge", { ok: true, port: 16788 });
  page.reply("getResources", { ok: true, merged: [] });
  page.reply("listTasks", { ok: true, tasks: [] });
  assert.match(doc.getElementById("tasks-body").textContent, /当前没有任务/);
  assert.equal(doc.getElementById("tasks-count").textContent, "");
  const toggle = doc.getElementById("tasks-toggle");
  toggle.click();
  assert.equal(doc.getElementById("tasks-body").hidden, true);
  assert.equal(toggle.textContent, "展开");
  assert.equal(toggle.getAttribute("aria-expanded"), "false");
  toggle.click();
  assert.equal(doc.getElementById("tasks-body").hidden, false);
  doc.getElementById("tasks-refresh").click();
  const request = page.reply("listTasks", { ok: true, tasks: [] });
  assert.equal(request.type, "listTasks");
});
