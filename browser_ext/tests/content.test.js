const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const { JSDOM } = require("jsdom");

function scan(t, html, url = "https://example.test/page") {
  const dom = new JSDOM(html, { url, runScripts: "outside-only" });
  t.after(() => dom.window.close());
  let listener, response;
  dom.window.chrome = { runtime: { onMessage: { addListener(fn) { listener = fn; } } } };
  for (const file of ["shared.js", "content.js"]) {
    dom.window.eval(fs.readFileSync(path.join(__dirname, "..", file), "utf8"));
  }
  listener({ type: "tdm-scan" }, {}, value => { response = value; });
  return response;
}

test("Hugging Face file lists resolve previews and include config, extensionless and weight files", t => {
  const result = scan(t, `<a href="/org/model/tree/main/subdir">subdir</a>
    <a href="/org/model/blob/main/config.json">config.json</a>
    <a href="/org/model/blob/main/LICENSE">LICENSE</a>
    <a href="/org/model/blob/main/weights.safetensors">weights</a>
    <a href="/org/model/resolve/main/weights.safetensors?download=true">download</a>
    <a href="/org/model/resolve/main/tokenizer.json?download=true">tokenizer</a>
    <img src="https://cdn.example.test/avatar.png" width="200">`,
    "https://huggingface.co/org/model/tree/main");
  assert.equal(result.ok, true);
  assert.deepEqual(Array.from(result.resources, item => item.url), [
    "https://huggingface.co/org/model/resolve/main/config.json?download=true",
    "https://huggingface.co/org/model/resolve/main/LICENSE?download=true",
    "https://huggingface.co/org/model/resolve/main/weights.safetensors?download=true",
    "https://huggingface.co/org/model/resolve/main/tokenizer.json?download=true"
  ]);
});

test("scanner ignores empty media sources and resolves lazy images against the document base", t => {
  const result = scan(t, `<base href="https://cdn.example.test/assets/">
    <img><video></video><audio src=""></audio>
    <img src="data:image/gif;base64,AA==" data-src="photo.jpg" width="200">
    <a href="file.zip">file</a>`);
  assert.deepEqual(Array.from(result.resources, item => item.url), [
    "https://cdn.example.test/assets/file.zip", "https://cdn.example.test/assets/photo.jpg"
  ]);
});
