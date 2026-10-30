const test = require("node:test");
const assert = require("node:assert/strict");
const vm = require("node:vm");
const fs = require("node:fs");
const path = require("node:path");

function loadBackground(missingHost = false) {
  let ready = false, launches = 0, onMessage;
  const posts = [];
  const event = { addListener() {} };
  const chrome = {
    runtime: { id: "test", onConnect: event, onMessage: { addListener(handler) { onMessage = handler; } }, onInstalled: event, onStartup: event,
      getURL: x => "chrome-extension://test/" + x,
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
    storage: { sync: { async get(defaults) { return defaults; } }, session: {} },
    cookies: { async getAll() { return [{ name: "session", value: "fake" }]; } },
    notifications: { create() {} },
    contextMenus: { onClicked: event, removeAll() {}, create() {} },
    action: { onClicked: event },
    webRequest: { onBeforeRequest: event, onHeadersReceived: event },
    tabs: { onUpdated: event, onRemoved: event }
  };
  const sandbox = { chrome, importScripts() {}, URL, TextEncoder, AbortController, setTimeout, clearTimeout,
    TDMShared: require("../shared"), TDMClient: require("../tdm-client"),
    TDMCloud: { attach() {} }, // This suite isolates the existing downloader transport.
    async fetch(url, options) {
      if (url.endsWith("/ping")) {
        if (!ready) throw new Error("offline");
        return { ok: true, json: async () => ({ ok: true, app: "tdm", bridge: "1.0" }) };
      }
      const body = JSON.parse(options.body);
      posts.push(body);
      return { ok: true, json: async () => ({ ok: true, added: body.items.length,
        results: body.items.map(x => ({ ok: true, url: x.url })) }) };
    }
  };
  sandbox.self = sandbox;
  vm.runInNewContext(fs.readFileSync(path.join(__dirname, "../background.js"), "utf8") +
    "\nglobalThis.testAPI = { sendItems };", sandbox);
  return { ...sandbox.testAPI, posts, launches: () => launches,
    message: sender => new Promise(resolve => onMessage({ type: "launchForLinkSwift" }, sender, resolve)) };
}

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
