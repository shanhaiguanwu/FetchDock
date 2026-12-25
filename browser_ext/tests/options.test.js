const assert = require("node:assert/strict");
const { readFileSync } = require("node:fs");
const { join } = require("node:path");
const { test } = require("node:test");
const { JSDOM } = require("jsdom");

const source = name => readFileSync(join(__dirname, "..", name), "utf8");

function loadOptions(sendMessage) {
  const dom = new JSDOM(source("options.html"), { runScripts: "outside-only" });
  dom.window.chrome = {
    permissions: { async contains() { return false; } },
    runtime: { id: "kbikgiajpdhmpbfapmkjfniffopgnpem", sendMessage },
    storage: {
      sync: {
        get(defaults, callback) { callback({ ...defaults }); },
        set(_values, callback) { if (callback) callback(); },
      },
    },
  };
  dom.window.eval(source("options.js"));
  return dom;
}

test("options page uses generic placeholder without hardcoded D-drive path when desktop is offline", () => {
  const dom = loadOptions((msg, callback) => {
    if (msg.type === "pingBridge") callback({ ok: false, port: 0 });
  });
  try {
    const doc = dom.window.document;
    const packaged = doc.getElementById("install-command-packaged").value;
    const sourceCmd = doc.getElementById("install-command").value;
    const note = doc.getElementById("detected-paths").textContent;
    assert.ok(!packaged.includes("D:\\Program Files\\FetchDock"));
    assert.ok(packaged.includes("<FetchDock安装目录>\\FetchDockNative.exe"));
    assert.ok(packaged.includes("kbikgiajpdhmpbfapmkjfniffopgnpem"));
    assert.equal(sourceCmd, "python native_host.py --install kbikgiajpdhmpbfapmkjfniffopgnpem");
    assert.match(note, /未检测到/);
  } finally {
    dom.window.close();
  }
});

test("options page fills actual packaged native_host_path returned by /ping", () => {
  const dom = loadOptions((msg, callback) => {
    if (msg.type === "pingBridge") {
      callback({
        ok: true,
        port: 16788,
        status: {
          native_host_path: "C:\\Tools\\FetchDock\\FetchDockNative.exe",
          extension_dir: "C:\\Tools\\FetchDock\\browser_ext",
        },
      });
    }
  });
  try {
    const doc = dom.window.document;
    assert.equal(
      doc.getElementById("install-command-packaged").value,
      '& "C:\\Tools\\FetchDock\\FetchDockNative.exe" --install kbikgiajpdhmpbfapmkjfniffopgnpem'
    );
    const note = doc.getElementById("detected-paths").textContent;
    assert.ok(note.includes("C:\\Tools\\FetchDock\\FetchDockNative.exe"));
    assert.ok(note.includes("C:\\Tools\\FetchDock\\browser_ext"));
  } finally {
    dom.window.close();
  }
});

test("options page fills source native_host.py path after clicking startDownloader", () => {
  const dom = loadOptions((msg, callback) => {
    if (msg.type === "pingBridge") {
      callback({ ok: false, port: 0 });
    } else if (msg.type === "startDownloader") {
      callback({
        ok: true,
        port: 16789,
        status: {
          native_host_path: "E:\\Work\\FetchDock\\native_host.py",
          extension_dir: "E:\\Work\\FetchDock\\browser_ext",
        },
      });
    }
  });
  try {
    const doc = dom.window.document;
    doc.getElementById("start-downloader").click();
    assert.equal(doc.getElementById("launch-status").textContent, "下载器已就绪");
    assert.equal(
      doc.getElementById("install-command").value,
      'python "E:\\Work\\FetchDock\\native_host.py" --install kbikgiajpdhmpbfapmkjfniffopgnpem'
    );
    assert.ok(!doc.getElementById("install-command-packaged").value.includes("D:\\Program Files"));
  } finally {
    dom.window.close();
  }
});
