const assert = require("node:assert/strict");
const { readFileSync } = require("node:fs");
const { join } = require("node:path");
const { test } = require("node:test");
const { JSDOM } = require("jsdom");

const source = name => readFileSync(join(__dirname, "..", name), "utf8");
const settle = () => new Promise(resolve => setImmediate(resolve));

test("extension settings restore and save the download location preference", () => {
  const dom = new JSDOM(source("options.html"), { runScripts: "outside-only" });
  let saved;
  dom.window.chrome = {
    permissions: { async contains() { return false; } },
    runtime: { id: "test" },
    storage: { sync: {
      get(defaults, callback) { callback({ ...defaults, tdm_save_location: "ask" }); },
      set(values, callback) { saved = values.tdm_save_location; callback(); },
    } },
  };
  try {
    dom.window.eval(source("options.js"));
    const field = dom.window.document.getElementById("save-location");
    assert.equal(field.disabled, false);
    assert.equal(field.value, "ask");
    field.value = "default";
    field.dispatchEvent(new dom.window.Event("change"));
    assert.equal(saved, "default");
  } finally {
    dom.window.close();
  }
});

test("both extension pages restore and share the reversible theme", async () => {
  const listeners = [];
  let saved = "light";
  const chrome = { storage: {
    local: {
      async get(key) { return { [key]: saved }; },
      async set(values) {
        const [key, value] = Object.entries(values)[0];
        saved = value;
        for (const listener of listeners) listener({ [key]: { newValue: value } }, "local");
      },
    },
    onChanged: { addListener(listener) { listeners.push(listener); } },
  } };

  const pages = ["options.html", "resources.html"].map(name => {
    const page = new JSDOM(source(name), { runScripts: "outside-only" });
    page.window.chrome = chrome;
    page.window.eval(source("theme.js"));
    return page;
  });
  try {
    await settle();
    const [options, resources] = pages.map(page => page.window.document);
    assert.equal(options.documentElement.dataset.theme, "light");
    assert.equal(resources.documentElement.dataset.theme, "light");

    options.getElementById("theme-toggle").click();
    await settle();
    assert.equal(saved, "dark");
    assert.equal(resources.documentElement.dataset.theme, "dark");

    resources.getElementById("theme-toggle").click();
    await settle();
    assert.equal(saved, "light");
    assert.equal(options.documentElement.dataset.theme, "light");
  } finally {
    pages.forEach(page => page.window.close());
  }
});
