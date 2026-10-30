/**
 * 多线程下载器助手 · shared.js 单元测试
 * 运行：node --test tests/shared.test.js
 */
"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const S = require("../shared.js");

test("classify：主要文件类别", () => {
  assert.equal(S.classify("https://a.com/x.mp4"), "video");
  assert.equal(S.classify("https://a.com/x.m3u8"), "stream");
  assert.equal(S.classify("https://a.com/v/x.mpd"), "stream");
  assert.equal(S.classify("https://a.com/x.mp3"), "audio");
  assert.equal(S.classify("https://a.com/x.safetensors"), "model");
  assert.equal(S.classify("https://a.com/x.gguf"), "model");
  assert.equal(S.classify("https://a.com/x.zip"), "archive");
  assert.equal(S.classify("https://a.com/x.7z"), "archive");
  assert.equal(S.classify("https://a.com/x.pdf"), "doc");
  assert.equal(S.classify("https://a.com/x.docx"), "doc");
  assert.equal(S.classify("https://a.com/x.exe"), "app");
  assert.equal(S.classify("https://a.com/x.png"), "image");
});

test("classify：大小写、查询串与哈希路径", () => {
  assert.equal(S.classify("https://a.com/X.MP4?token=abc"), "video");
  assert.equal(S.classify("https://a.com/download.php?id=1"), "file");
  assert.equal(S.classify("https://a.com/page"), "file");
  assert.equal(S.classify("https://a.com/"), "file");
});

test("isDownloadable：只认明确目标（图片不算）", () => {
  assert.equal(S.isDownloadable("https://a.com/x.zip"), true);
  assert.equal(S.isDownloadable("https://a.com/x.m3u8"), true);
  assert.equal(S.isDownloadable("https://a.com/index.html"), false);
  assert.equal(S.isDownloadable("https://a.com/pic.jpg"), false);
});

test("filenameFromUrl：中文、编码与空路径", () => {
  assert.equal(
    S.filenameFromUrl("https://a.com/pa%20th/%E6%A8%A1%E5%9E%8B.safetensors"),
    "模型.safetensors");
  assert.equal(S.filenameFromUrl("https://a.com/dir/"), "download");
  assert.equal(S.filenameFromUrl("https://a.com/a.zip?x=1"), "a.zip");
});

test("formatSize", () => {
  assert.equal(S.formatSize(0), "");
  assert.equal(S.formatSize(-1), "");
  assert.equal(S.formatSize(999), "999 B");
  assert.equal(S.formatSize(1024), "1.0 KB");
  assert.equal(S.formatSize(1536 * 1024), "1.5 MB");
  assert.equal(S.formatSize(675509688), "644.2 MB");
});

test("dedupeResources：按 url 去重保留首个", () => {
  const r = S.dedupeResources([
    { url: "a", from: "dom" },
    { url: "b" },
    { url: "a", from: "sniff" },
  ]);
  assert.deepEqual(r.map((x) => x.url), ["a", "b"]);
  assert.equal(r[0].from, "dom");
});

test("extractUrl：从文本提取首个链接", () => {
  assert.equal(
    S.extractUrl("看这个 https://example.com/a.zip 下载"),
    "https://example.com/a.zip");
  assert.equal(S.extractUrl("（https://example.com/b）。"), "https://example.com/b");
  assert.equal(S.extractUrl("没有链接"), "");
  assert.equal(S.extractUrl(""), "");
});

test("resolveDownloadUrl converts only Hugging Face file routes and preserves revisions and queries", () => {
  for (const prefix of ["org/model", "datasets/org/data", "spaces/org/app"]) {
    assert.equal(S.resolveDownloadUrl("https://huggingface.co/" + prefix + "/blob/dev%2Fbranch/folder/config.json?x=1#L2"),
      "https://huggingface.co/" + prefix + "/resolve/dev%2Fbranch/folder/config.json?x=1&download=true");
  }
  for (const url of ["https://example.test/org/model/blob/main/file.bin",
    "https://huggingface.co.evil.test/org/model/blob/main/file.bin",
    "https://huggingface.co/org/model/tree/main", "not a url"]) {
    assert.equal(S.resolveDownloadUrl(url), url);
  }
});
