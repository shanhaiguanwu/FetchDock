const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const { JSDOM, VirtualConsole } = require("jsdom");
const root = path.join(__dirname, "..");
const read = name => fs.readFileSync(path.join(root, name), "utf8");

function openPage(t, browserOnly = false) {
  const errors = [], pending = [];
  const console = new VirtualConsole();
  console.on("jsdomError", error => errors.push(error.message));
  const dom = new JSDOM(read("resources.html"), {
    url: "https://extension.test/resources.html?tab=123",
    runScripts: "outside-only", virtualConsole: console
  });
  t.after(() => dom.window.close());
  const w = dom.window;
  let storageChanged;
  w.chrome = {
    runtime: { sendMessage(message, callback) { pending.push({ message, callback }); } },
    storage: { onChanged: { addListener(callback) { storageChanged = callback; } } }
  };
  if (browserOnly) w.chrome.runtime.getManifest = () => ({ permissions: ["downloads"] });
  w.eval(read("shared.js"));
  w.eval(read("resources.js"));
  return {
    w, errors, pending,
    storageChanged(changes, area) { storageChanged(changes, area); },
    reply(type, response) {
      const index = pending.findIndex(entry => entry.message.type === type);
      assert.notEqual(index, -1, "missing request: " + type);
      const request = pending.splice(index, 1)[0];
      request.callback(response);
      return request.message;
    }
  };
}

test("browser-only resources submit checked files and retain only failures for retry", t => {
  const page = openPage(t, true), doc = page.w.document;
  assert.deepEqual(page.pending.map(entry => entry.message.type), ["getResources"]);
  page.reply("getResources", { ok: true, merged: [
    { url: "https://example.test/one.zip", category: "archive" },
    { url: "https://example.test/two.zip", category: "archive" },
    { url: "https://example.test/live.m3u8", category: "video" },
  ] });
  assert.equal(doc.querySelectorAll("#list input").length, 2);
  assert.equal(doc.querySelectorAll("#list input:checked").length, 0);
  doc.getElementById("sel-all").click();
  doc.getElementById("send").click();
  const request = page.reply("sendToDownloader", { ok: true, results: [
    { ok: true }, { ok: false, message: "下载被阻止" },
  ] });
  assert.equal(request.items.length, 2);
  assert.match(doc.querySelector("footer").textContent, /已加入浏览器下载 1 项，未能添加 1 项/);
  doc.getElementById("send").click();
  const retry = page.reply("sendToDownloader", { ok: true, results: [{ ok: true }] });
  assert.equal(retry.items.length, 1);
  assert.equal(retry.items[0].url, "https://example.test/two.zip");
  assert.deepEqual(page.errors, []);
});

test("resource page renders, filters and submits scanned files without removing its empty state", t => {
  const page = openPage(t), w = page.w, doc = w.document;
  page.reply("pingBridge", { ok: true, port: 16788 });
  page.reply("getResources", {
    ok: true, title: "Downloads", pageUrl: "https://example.test/downloads", blobHint: true,
    merged: [{ url: "https://example.test/file.zip", name: "file.zip", category: "archive", from: "dom" }]
  });
  assert.equal(doc.querySelectorAll("#list .item").length, 1);
  assert.equal(doc.getElementById("empty").hidden, true);
  assert.equal(doc.getElementById("blob-hint").hidden, false);
  assert.equal(doc.getElementById("send").disabled, true);
  assert.equal(doc.querySelectorAll("#list input:checked").length, 0);
  const filter = doc.getElementById("filter");
  filter.value = "missing";
  filter.dispatchEvent(new w.Event("input"));
  assert.equal(doc.getElementById("empty").hidden, false);
  assert.match(doc.getElementById("empty").textContent, /没有符合筛选条件/);
  filter.value = "";
  filter.dispatchEvent(new w.Event("input"));
  doc.querySelector("#list input").click();
  doc.getElementById("send").click();
  const request = page.reply("sendToDownloader", { ok: true, results: [{ ok: true }] });
  assert.equal(request.items[0].url, "https://example.test/file.zip");
  assert.equal(request.referer, "https://example.test/downloads");
  assert.match(doc.querySelector("footer").textContent, /已发送 1 个任务/);
  assert.deepEqual(page.errors, []);
});

test("recommended resources hide decoration and the open list discovers click-triggered files", t => {
  const page = openPage(t), w = page.w, doc = w.document;
  const file = { url: "https://example.test/one.zip", category: "archive", primary: true };
  const image = { url: "https://example.test/decorative.png", category: "image", primary: false };
  page.reply("getResources", { ok: true, merged: [file, image], pageUrl: "https://example.test/" });
  assert.equal(doc.querySelectorAll("#list input").length, 1);
  doc.querySelector("#list input").click();
  Object.defineProperty(doc, "hidden", { value: false });
  page.storageChanged({ "sniff:456": {} }, "session");
  assert.equal(page.pending.filter(entry => entry.message.type === "getResources").length, 0);
  page.storageChanged({ "sniff:123": {} }, "session");
  const buttonFile = { url: "https://example.test/export", name: "报表.zip", category: "archive", primary: true };
  page.reply("getResources", { ok: true, merged: [file, image, buttonFile], pageUrl: "https://example.test/" });
  assert.equal(doc.querySelectorAll("#list input").length, 2);
  assert.equal(doc.querySelectorAll("#list input:checked").length, 1);
  doc.getElementById("resource-type").value = "image";
  doc.getElementById("resource-type").dispatchEvent(new w.Event("change"));
  assert.equal(doc.querySelectorAll("#list input").length, 1);
  assert.match(doc.getElementById("count-hint").textContent, /1 项不在当前列表/);
  doc.getElementById("sel-none").click();
  assert.equal(doc.getElementById("send").disabled, true);
});

test("partial scans retain usable attachments and explain the unavailable page scan", t => {
  const page = openPage(t), doc = page.w.document;
  page.reply("getResources", {ok: true, error: "无法读取页面，请检查站点访问权限。",
    limited: true, merged: [{url: "https://example.test/export", name: "report.zip", category: "archive", primary: true}]});
  assert.equal(doc.querySelectorAll("#list .item").length, 1);
  assert.match(doc.getElementById("scan-hint").textContent, /站点访问权限/);
  assert.match(doc.getElementById("scan-hint").textContent, /扫描上限/);
});

test("resource page keeps scan status visible across empty results, failures and rescans", t => {
  const page = openPage(t), doc = page.w.document;
  page.reply("pingBridge", { ok: false });
  page.reply("getResources", { ok: true, merged: [] });
  assert.equal(doc.getElementById("empty").hidden, false);
  assert.match(doc.getElementById("empty").textContent, /暂未发现/);
  doc.getElementById("reload").click();
  assert.match(doc.getElementById("empty").textContent, /正在扫描/);
  page.reply("getResources", { ok: false });
  assert.match(doc.getElementById("empty").textContent, /扫描失败/);
  doc.getElementById("reload").click();
  const request = page.reply("getResources", { ok: true, merged: [] });
  assert.equal(request.tabId, 123);
  assert.match(doc.getElementById("empty").textContent, /暂未发现/);
  assert.deepEqual(page.errors, []);
});
