const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const { JSDOM, VirtualConsole } = require("jsdom");
const root = path.join(__dirname, "..");
const read = name => fs.readFileSync(path.join(root, name), "utf8");

function openPage(t) {
  const errors = [], pending = [];
  const console = new VirtualConsole();
  console.on("jsdomError", error => errors.push(error.message));
  const dom = new JSDOM(read("resources.html"), {
    url: "https://extension.test/resources.html?tab=123",
    runScripts: "outside-only", virtualConsole: console
  });
  t.after(() => dom.window.close());
  const w = dom.window;
  w.chrome = { runtime: { sendMessage(message, callback) { pending.push({ message, callback }); } } };
  w.eval(read("shared.js"));
  w.eval(read("resources.js"));
  return {
    w, errors,
    reply(type, response) {
      const index = pending.findIndex(entry => entry.message.type === type);
      assert.notEqual(index, -1, "missing request: " + type);
      const request = pending.splice(index, 1)[0];
      request.callback(response);
      return request.message;
    }
  };
}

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
  const filter = doc.getElementById("filter");
  filter.value = "missing";
  filter.dispatchEvent(new w.Event("input"));
  assert.equal(doc.getElementById("empty").hidden, false);
  assert.match(doc.getElementById("empty").textContent, /没有符合筛选条件/);
  filter.value = "";
  filter.dispatchEvent(new w.Event("input"));
  doc.getElementById("send").click();
  const request = page.reply("sendToDownloader", { ok: true, results: [{ ok: true }] });
  assert.equal(request.items[0].url, "https://example.test/file.zip");
  assert.equal(request.referer, "https://example.test/downloads");
  assert.match(doc.querySelector("footer").textContent, /已发送 1 个任务/);
  assert.deepEqual(page.errors, []);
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
