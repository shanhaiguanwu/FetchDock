const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const { create } = require("../tdm-client.js");
const items = count => Array.from({ length: count }, (_, i) => ({
  url: "https://example.com/file?signature=fake" + i, filename: "文件" + i,
  headers: { Cookie: "session=fake", "User-Agent": "PanUA", Referer: "" }, kind: "http"
}));
const ping = { ok: true, app: "tdm", bridge: "1.0" };

test("51 items split into 50 + 1 with headers preserved", async () => {
  const batches = [];
  const client = create(async (url, opts) => {
    if (url.endsWith("/ping")) return ping;
    const body = JSON.parse(opts.body);
    batches.push(body);
    return { ok: true, added: body.items.length, results: body.items.map(() => ({ ok: true })) };
  });
  const result = await client.push(items(51), { source: "linkswift", skip_check: true });
  assert.equal(result.added, 51);
  assert.deepEqual(batches.map(x => x.items.length), [50, 1]);
  assert.equal(batches[0].items[0].headers.Cookie, "session=fake");
  assert.equal(batches[0].items[0].headers.Referer, "");
  assert.equal(batches[0].items[0].kind, "http");
});

test("an active browser reconnect pairs a single manual push, never the tail of a batch", async () => {
  const token = "a".repeat(32);
  const batches = [];
  const client = create(async (url, opts) => {
    if (url.endsWith("/ping")) return { ...ping, reconnect_token: token, choose_directory: true };
    const body = JSON.parse(opts.body);
    batches.push(body);
    return { ok: true, added: body.items.length, results: body.items.map(() => ({ ok: true })) };
  });
  const result = await client.push(items(1), { source: "cloud-extension", directory_request: "a-choice" });
  assert.equal(result.awaiting_reconnect, true);
  assert.equal(result.awaiting_directory, undefined);
  assert.equal(batches[0].reconnect_token, token);
  assert.equal(batches[0].directory_request, undefined);
  assert.equal(batches[0].items[0].headers.Cookie, "session=fake");

  const batch = await client.push(items(51), { directory_request: "a-choice" });
  assert.equal(batch.awaiting_directory, true);
  assert.deepEqual(batches.slice(1).map(body => body.items.length), [50, 1]);
  assert.ok(batches.slice(1).every(body => !body.reconnect_token && body.directory_request === "a-choice"));
});

test("partial failure is counted, HTTP success does not imply all items accepted", async () => {
  const client = create(async url => url.endsWith("/ping") ? ping : {
    ok: true, added: 1, results: [{ ok: true }, { ok: false, message: "invalid" }]
  });
  const result = await client.push(items(2));
  assert.equal(result.added, 1);
  assert.equal(result.results.filter(x => !x.ok).length, 1);
});

test("POST timeout never retries or sends remaining batches", async () => {
  let posts = 0;
  const client = create(async url => {
    if (url.endsWith("/ping")) return ping;
    posts++; throw new Error("sensitive exception");
  });
  const result = await client.push(items(51));
  assert.equal(posts, 1);
  assert.equal(result.uncertain, true);
  assert.equal(result.results.filter(x => x.uncertain).length, 50);
  assert.equal(result.results[50].message, "尚未提交");
  assert.ok(!JSON.stringify(result).includes("sensitive exception"));
});

test("truncated server response is unconfirmed", async () => {
  const client = create(async url => url.endsWith("/ping") ? ping : { ok: true, added: 1, results: [{ ok: true }] });
  assert.equal((await client.push(items(2))).uncertain, true);
});

test("launches once for concurrent requests and scans past unrelated services", async () => {
  let ready = false, launches = 0;
  const client = create(async url => {
    if (ready && url.includes(":16789/")) return ping;
    return { ok: true, app: "unrelated" };
  }, async () => { launches++; ready = true; return { ok: true, port: 16789 }; });
  assert.deepEqual(await Promise.all([client.ensure(), client.ensure()]), [16789, 16789]);
  assert.equal(launches, 1);
});

test("invalid items reject before any POST, byte limit splits large headers", async () => {
  let posts = 0;
  const client = create(async (url, opts) => {
    if (url.endsWith("/ping")) return ping;
    posts++;
    const batch = JSON.parse(opts.body).items;
    return { ok: true, added: batch.length, results: batch.map(() => ({ ok: true })) };
  });
  await assert.rejects(client.push([{ url: "javascript:bad" }]));
  assert.equal(posts, 0);
  const large = items(2).map(x => ({ ...x, headers: { Cookie: "字".repeat(1400000) } }));
  assert.equal((await client.push(large)).added, 2);
  assert.equal(posts, 2);
});

test("LinkSwift embeds the tested transport and all platform exits use the shared dispatcher", () => {
  const script = fs.readFileSync(path.join(__dirname, "../../upstream/LinkSwift-adapter/LinkSwift.user.js"), "utf8");
  const client = fs.readFileSync(path.join(__dirname, "../tdm-client.js"), "utf8").trim();
  assert.ok(script.includes(client));
  assert.equal((script.match(/await download.showResult\(\);/g) || []).length, 12);
  assert.equal((script.match(/data-mode="tdm"/g) || []).length, 14);
  assert.ok(script.includes('kind: "http"'));
  assert.ok(!script.includes("console.info(e, temp"));
});
