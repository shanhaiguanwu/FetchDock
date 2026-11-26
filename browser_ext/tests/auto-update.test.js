const test = require("node:test");
const assert = require("node:assert/strict");
const { attach } = require("../auto-update");

function setup({ loaded = "2.0.2", disk = "2.0.3", desktop = "2.0.3", busy = false, offline = false } = {}) {
  let reloads = 0, listener, requests = [], active = busy;
  const event = { addListener() {} };
  const chrome = {
    runtime: { getURL: file => "chrome-extension://fixture/" + file,
      getManifest: () => ({ version: loaded }), reload() { reloads++; },
      onInstalled: event, onStartup: event },
    alarms: { async get() { return {}; }, async create() {}, onAlarm: { addListener(fn) { listener = fn; } } }
  };
  const updater = attach(chrome, async () => offline ? null : { ok: true, app: "tdm", extension_version: desktop },
    () => active, async (url, options) => {
      requests.push({ url, options });
      return { ok: true, async json() { return { version: disk }; } };
    });
  return { ...updater, requests, reloads: () => reloads, setBusy(value) { active = value; }, alarm: () => listener({ name: "fetchdock-extension-update" }) };
}

test("reloads exactly once when disk and restarted desktop have the new version", async () => {
  const update = setup();
  await update.check(); await update.check();
  assert.equal(update.reloads(), 1);
  assert.equal(update.requests[0].url, "chrome-extension://fixture/manifest.json");
  assert.equal(update.requests[0].options.cache, "no-store");
});

test("does not reload stale directories, partial updates, downgrades or offline desktops", async () => {
  for (const options of [{ disk: "2.0.2" }, { disk: "2.0.1" }, { disk: "invalid" },
    { desktop: "2.0.2" }, { offline: true }, { disk: "2.0.2.0" }]) {
    const update = setup(options);
    await update.check();
    assert.equal(update.reloads(), 0, JSON.stringify(options));
  }
});

test("waits until in-flight bridge submissions complete", async () => {
  const update = setup({ busy: true });
  await update.check();
  assert.equal(update.reloads(), 0);
  update.setBusy(false);
  await update.check();
  assert.equal(update.reloads(), 1);
});

test("creates a persistent alarm only when it is missing", async () => {
  const created = [];
  const event = { addListener() {} };
  attach({ runtime: { onInstalled: event, onStartup: event }, alarms: {
    async get() { return undefined; }, async create(name, options) { created.push({ name, options }); },
    onAlarm: event
  } }, async () => null, () => false);
  await new Promise(resolve => setImmediate(resolve));
  assert.deepEqual(created, [{ name: "fetchdock-extension-update", options: { periodInMinutes: 1 } }]);
});
