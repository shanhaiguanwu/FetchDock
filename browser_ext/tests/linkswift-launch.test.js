const test = require("node:test");
const assert = require("node:assert/strict");
const vm = require("node:vm");
const fs = require("node:fs");
const path = require("node:path");
const shared = require("../shared.js");
const source = fs.readFileSync(path.join(__dirname, "../linkswift-launch.js"), "utf8");

function bridge(url = "https://pan.baidu.com/disk/main", response = { ok: true, port: 16788 }) {
  const listeners = {}, clicks = [], sent = [], replies = [];
  const location = new URL(url);
  const window = { TDMShared: shared,
    addEventListener(type, handler) { listeners[type] = handler; },
    postMessage(data, origin) { replies.push({ data, origin }); }
  };
  window.top = window;
  const chrome = { runtime: { sendMessage(data, callback) { sent.push(data); callback(response); } } };
  vm.runInNewContext(source, { window, location, chrome,
    document: { addEventListener(type, handler) { clicks.push(handler); } } });
  const request = (overrides = {}) => listeners.message && listeners.message({
    source: window, origin: location.origin,
    data: { type: "TDM_LINKSWIFT_LAUNCH", id: "12345678-1234-1234-1234-123456789012" }, ...overrides
  });
  const click = (trusted = true) => clicks.forEach(handler => handler({
    isTrusted: trusted, target: { closest: () => ({}) }
  }));
  return { sent, replies, request, click };
}

test("only supported cloud origins pass the shared allowlist", () => {
  for (const host of ["pan.baidu.com", "yun.baidu.com", "www.alipan.com", "www.aliyundrive.com",
    "yun.139.com", "caiyun.139.com", "cloud.189.cn", "pan.xunlei.com", "www.guangyapan.com",
    "pan.quark.cn", "drive.uc.cn", "www.123pan.com", "www.123pan.cn", "www.123684.com",
    "www.123865.com", "www.123952.com", "www.123912.com"]) {
    assert.equal(shared.isLinkSwiftPage("https://" + host + "/"), true, host);
  }
  for (const url of ["https://evil.example/", "https://pan.baidu.com.evil.example/",
    "https://evil123pan.com/", "file:///pan.baidu.com/", "not a url"]) {
    assert.equal(shared.isLinkSwiftPage(url), false, url);
  }
});

test("trusted push click permits one launch-only request and consumes its authorization", () => {
  const api = bridge();
  api.request();
  assert.equal(api.sent.length, 0);
  api.click(false); api.request();
  assert.equal(api.sent.length, 0);
  api.click(); api.request(); api.request();
  assert.equal(api.sent.length, 1);
  assert.equal(JSON.stringify(api.sent[0]), '{"type":"launchForLinkSwift"}');
  assert.ok(api.replies.some(x => x.data.status === "starting"));
  assert.ok(api.replies.some(x => x.data.status === "ready" && x.data.port === 16788));
  assert.equal(api.replies.at(-1).data.status, "gesture_required");
});

test("foreign messages and unsupported pages cannot launch, failures expose no host details", () => {
  const api = bridge(undefined, { ok: false, error: "private OS details" });
  api.click();
  api.request({ source: {} });
  api.request({ origin: "https://evil.example" });
  assert.equal(api.sent.length, 0);
  api.request();
  assert.equal(api.replies.at(-1).data.status, "error");
  assert.ok(!JSON.stringify(api.replies).includes("private OS details"));
  const unsupported = bridge("https://evil.example/");
  unsupported.click(); unsupported.request();
  assert.equal(unsupported.sent.length, 0);
});
