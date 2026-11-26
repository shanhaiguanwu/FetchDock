const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const { JSDOM, VirtualConsole } = require("jsdom");
const root = path.join(__dirname, "..");
const read = name => fs.readFileSync(path.join(root, name), "utf8");
function event() { const handlers = []; return { addListener(fn) { handlers.push(fn); }, fire(value) { handlers.forEach(fn => fn(value)); } }; }
async function until(check, message) {
  const deadline = Date.now() + 5000;
  while (Date.now() < deadline) { if (check()) return; await new Promise(resolve => setTimeout(resolve, 20)); }
  throw new Error(message);
}

test("packaged adapter pushes the Vue selection through the toolbar and browser menu", async () => {
  const errors = [], calls = [], submitted = [];
  const vc = new VirtualConsole();
  vc.on("jsdomError", error => { if (error.type === "unhandled exception") errors.push(error.message); });
  const dom = new JSDOM('<html><head></head><body><div class="wp-s-agile-tool-bar__header"></div><div class="wp-s-core-pan"></div></body></html>', {
    url: "https://pan.baidu.com/disk/main", runScripts: "outside-only", pretendToBeVisual: true, virtualConsole: vc
  });
  const w = dom.window;
  w.structuredClone = structuredClone;
  w.TextDecoder = TextDecoder; w.TextEncoder = TextEncoder;
  w.matchMedia = () => ({ matches: false, addListener() {}, removeListener() {} });
  w.scrollTo = () => {};
  const files = [{ fs_id: 123, isdir: 0, server_filename: "fixture.bin", size: 7 }];
  w.document.querySelector(".wp-s-core-pan").__vue__ = { selectedList: files };
  let starts = 0, onMessage, toolbarClick = false;
  w.chrome = { runtime: {
    id: "test",
    onMessage: { addListener(handler) { onMessage = handler; } },
    sendMessage(msg, callback) {
      if (msg.op === "init") callback({ ok: true, values: {} });
      else if (msg.op === "ensure") { starts++; callback({ ok: true, port: 16788 }); }
      else if (msg.op === "push") {
        submitted.push(...msg.items);
        callback({ ok: true, added: msg.items.length, results: msg.items.map(() => ({ ok: true })) });
      } else callback({ ok: true });
    },
    connect() {
      const onMessage = event(), onDisconnect = event();
      let closed = false;
      return { onMessage, onDisconnect, disconnect() { closed = true; onDisconnect.fire(); },
        postMessage(options) {
          calls.push(options);
          queueMicrotask(() => {
            const auth = options.url.includes("openapi.baidu.com");
            const response = auth ? "" : JSON.stringify({ errno: 0, list: files.map(x => ({ ...x, dlink: "https://d.pcs.baidu.com/file" })) });
            onMessage.fire({ type: "headers", status: 200, statusText: "OK",
              finalUrl: auth ? "https://openapi.baidu.com/oauth/2.0/login_success#access_token=fake-token" : options.url,
              responseHeaders: "Content-Type: application/json\r\n" });
            if (closed) return;
            onMessage.fire({ type: "data", data: Buffer.from(response).toString("base64") });
            onMessage.fire({ type: "end" });
          });
        }
      };
    }
  } };
  // jsdom has no physical input source; emulate only the content bridge's trusted-click boundary.
  const add = w.document.addEventListener.bind(w.document);
  w.document.addEventListener = (type, handler, options) => add(type,
    type === "click" && options === true ? e => handler({ isTrusted: toolbarClick, target: e.target }) : handler, options);
  const replies = new Map();
  w.postMessage = (data, origin) => queueMicrotask(() => {
    if (data.channel === "TDM_CLOUD_RESULT") replies.set(data.id, data.result);
    w.dispatchEvent(new w.MessageEvent("message", { data, origin, source: w }));
  });
  const menu = (url, senderId = "test") => {
    let reply;
    onMessage({ type: "pushCloudSelection", pageUrl: url }, { id: senderId }, result => { reply = result; });
    return reply;
  };
  try {
    w.eval(read("shared.js")); w.eval(read("cloud-content.js"));
    w.document.addEventListener = add;
    w.eval(read("cloud-runtime.js")); w.eval(read("cloud/linkswift.js"));
    await until(() => w.document.querySelector('[data-mode="tdm"]'), "cloud push button was not injected: " + errors.join(";"));
    assert.equal(w.GM_xmlhttpRequest, undefined);
    assert.equal(w.GM_getValue, undefined);
    assert.equal(w.document.querySelector('[data-mode="api"]'), null);
    assert.equal(menu(w.location.href + "#another-folder").ok, false);
    assert.equal(menu(w.location.href, "unrelated"), undefined);
    w.postMessage({ channel: "TDM_CLOUD", op: "ensure", id: "untrusted" }, w.location.origin);
    await until(() => replies.has("untrusted"), "unauthorized push received no response");
    assert.equal(replies.get("untrusted").ok, false);
    assert.equal(starts, 0);

    toolbarClick = true;
    w.document.querySelector('[data-mode="tdm"]').click();
    toolbarClick = false;
    await until(() => submitted.length, "cloud selection was not submitted: " + errors.join(";"));
    assert.equal(starts, 1);
    assert.equal(submitted[0].filename, "fixture.bin");
    assert.match(submitted[0].url, /access_token=fake-token/);
    assert.equal(submitted[0].kind, "http");
    assert.ok(submitted[0].headers["User-Agent"]);
    assert.ok(calls.some(x => x.url.includes("filemetas")));

    files.splice(0, 1,
      { fs_id: 124, isdir: 0, server_filename: "menu-one.bin", size: 11 },
      { fs_id: 125, isdir: 0, server_filename: "menu-two.bin", size: 12 });
    assert.equal(menu(w.location.href).ok, true);
    await until(() => submitted.length === 3, "browser menu selection was not submitted: " + errors.join(";"));
    assert.equal(starts, 2);
    assert.deepEqual(submitted.slice(1).map(file => file.filename), ["menu-one.bin", "menu-two.bin"]);
    assert.deepEqual(errors, []);
  } finally { w.close(); }
});

test("manifest ships cloud code and dependencies locally for all nine platforms", () => {
  const manifest = JSON.parse(read("manifest.json"));
  const main = manifest.content_scripts.find(x => x.world === "MAIN");
  for (const host of ["pan.baidu.com", "www.alipan.com", "yun.139.com", "cloud.189.cn", "pan.xunlei.com",
    "www.guangyapan.com", "pan.quark.cn", "drive.uc.cn", "www.123pan.com"]) {
    const page = "https://" + host + (host.includes("alipan") ? "/drive" : host.includes("189") ? "/web/home" : "/disk/main");
    assert.ok(main.matches.some(pattern => new RegExp("^" + pattern.replace(/[.+?^${}()|[\]\\]/g, "\\$&").replace(/\*/g, ".*") + "$").test(page)), host);
  }
  for (const file of main.js) assert.ok(fs.existsSync(path.join(root, file)));
  const source = read("cloud/linkswift.js");
  assert.ok(!source.includes("new Function("));
  assert.ok(source.includes("jQuery v3.6.0"));
  assert.ok(source.includes("const GM_xmlhttpRequest"));
  assert.ok(!source.includes("const tdmTransport = self.TDMClient"));
});

test("all nine bundled adapters can read selected files from page-owned Vue and React state", async () => {
  const dom = new JSDOM('<html><head></head><body><div class="wp-s-core-pan"></div><div class="main_file_list"></div><div class="c-file-list"></div><div class="SourceListItem__item--fixture"></div><div class="swangpan-file-list__root" data-ui="file-list"></div><div class="file-list"></div><div class="ant-table-wrapper"></div></body></html>', {
    url: "https://pan.baidu.com/disk/main", runScripts: "outside-only", virtualConsole: new VirtualConsole()
  });
  const w = dom.window;
  w.structuredClone = structuredClone; w.TextDecoder = TextDecoder;
  w.postMessage = (data, origin) => queueMicrotask(() => {
    if (data.channel === "TDM_CLOUD") w.dispatchEvent(new w.MessageEvent("message", {
      source: w, origin, data: { channel: "TDM_CLOUD_RESULT", id: data.id, result: { ok: true, values: {} } }
    }));
  });
  try {
    w.eval(read("cloud-runtime.js"));
    w.eval(read("cloud/linkswift.js").replace("\tmain.init();", "window.cloudFixture = { base, config, adapters: { $baidu, $aliyun, $mcloud, $tcloud, $xunlei, $guangya, $quark, $uc, $123pan } }"));
    await until(() => w.cloudFixture, "bundled fixture did not initialize");
    const { config, adapters } = w.cloudFixture;
    const selected = { fs_id: 1, fileId: "keep", fid: "keep", FileId: "keep", id: "keep" };
    const unselected = { fileId: "skip", fid: "skip", FileId: "skip", id: "skip" };
    w.document.querySelector(".wp-s-core-pan").__vue__ = { selectedList: [selected] };
    w.document.querySelector(".main_file_list").__vue__ = { selectList: [{ item: selected }] };
    w.document.querySelector(".c-file-list").__vue__ = { selectedList: [selected] };
    w.document.querySelector('[class*="SourceListItem__item--"]').__vue__ = { selected: ["keep"], info: selected };
    const props = { dataSource: [selected, unselected], selectedKeys: "keep", selectedItems: ["keep"],
      list: [selected, unselected], selectedRowKeys: ["keep"], rowSelection: { selectedRowKeys: ["keep"] } };
    for (const node of w.document.querySelectorAll(".file-list, .ant-table-wrapper, .swangpan-file-list__root")) {
      const parent = { type() {}, pendingProps: props, props };
      node.__reactFiber$fixture = { return: { type() {}, props, pendingProps: props, return: parent } };
    }
    const query = w.document.querySelector.bind(w.document);
    w.document.querySelector = selector => selector === config.$aliyun.mount.list ? query(".file-list") : query(selector);
    for (const [name, adapter] of Object.entries(adapters)) {
      const result = adapter.getSelectedList();
      assert.equal(result.length, 1, name);
      assert.equal(result[0].id, "keep", name);
    }
  } finally { w.close(); }
});
