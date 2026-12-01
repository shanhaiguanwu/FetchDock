// Run: node tests/format_test.cjs (requires Python/tkinter, jsdom, ffmpeg and yt-dlp).
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const http = require('node:http');
const cp = require('node:child_process');
const vm = require('node:vm');
const crypto = require('node:crypto');
const { JSDOM } = require('jsdom');
const root = path.resolve(__dirname, '..');
const read = file => fs.readFileSync(path.join(root, 'browser_ext', file), 'utf8');
const S = require('../browser_ext/shared');
const catalog = [...read('shared.js').matchAll(/var CAT_(\w+) = (\[[\s\S]*?\]);/g)]
  .flatMap(match => JSON.parse(match[2]).map(ext => ({ ext, category: match[1].toLowerCase() })));
const reportDir = path.join(root, '.hallmark');
fs.mkdirSync(reportDir, { recursive: true });
const work = fs.mkdtempSync(path.join(reportDir, 'formats-'));
const media = path.join(work, 'media'), downloads = path.join(work, 'downloads');
fs.mkdirSync(media); fs.mkdirSync(downloads);
const py = process.env.FETCHDOCK_TEST_PYTHON || 'python';
const bin = path.join(root, 'bin');
const env = { ...process.env, APPDATA: path.join(work, 'appdata'),
  PATH: bin + path.delimiter + process.env.PATH, PYTHONIOENCODING: 'utf-8' };
const ffmpeg = path.join(bin, process.platform === 'win32' ? 'ffmpeg.exe' : 'ffmpeg');
const ffprobe = path.join(bin, process.platform === 'win32' ? 'ffprobe.exe' : 'ffprobe');
const digest = data => crypto.createHash('sha256').update(data).digest('hex');
const fixtures = new Map(catalog.filter(row => row.category !== 'stream')
  .map(row => ['/files/fixture.' + row.ext, Buffer.from('FetchDock byte-preservation test\n' + row.ext + '\n' + '0123456789'.repeat(500))]));
fixtures.set('/files/config.json', Buffer.from('{"fixture":true}\n'));
fixtures.set('/files/LICENSE', Buffer.from('FetchDock extensionless download test\n'));
let submitted = false;
const server = http.createServer((req, res) => {
  const url = new URL(req.url, 'http://localhost');
  let data = fixtures.get(url.pathname);
  if (!data && url.pathname.startsWith('/media/')) {
    const file = path.join(media, path.basename(url.pathname));
    if (fs.existsSync(file) && fs.statSync(file).isFile()) data = fs.readFileSync(file);
  }
  if (!data) { res.writeHead(404); res.end(); return; }
  const types = { '.m3u8': 'application/vnd.apple.mpegurl', '.mpd': 'application/dash+xml',
    '.html': 'text/html', '.mp4': 'video/mp4' };
  const headers = { 'Content-Type': types[path.extname(url.pathname)] || 'application/octet-stream',
    'Accept-Ranges': 'bytes' };
  let start = 0, end = data.length - 1;
  const range = /^bytes=(\d+)-(\d*)$/.exec(req.headers.range || '');
  if (range) {
    start = Number(range[1]); end = range[2] ? Math.min(Number(range[2]), end) : end;
    if (start > end) { res.writeHead(416); res.end(); return; }
    headers['Content-Range'] = `bytes ${start}-${end}/${data.length}`;
  }
  headers['Content-Length'] = end - start + 1;
  res.writeHead(range ? 206 : 200, headers);
  res.end(req.method === 'HEAD' ? undefined : data.subarray(start, end + 1));
});

function ff(args) {
  const result = cp.spawnSync(ffmpeg, ['-hide_banner', '-loglevel', 'error', '-y', ...args],
    { cwd: media, env, encoding: 'utf8', timeout: 30000, windowsHide: true });
  assert.equal(result.status, 0, result.stderr || result.error?.message);
}
function scan(html, url) {
  const dom = new JSDOM(html, { url, runScripts: 'outside-only' });
  let listener, result;
  dom.window.chrome = { runtime: { onMessage: { addListener(fn) { listener = fn; } } } };
  dom.window.eval(read('shared.js')); dom.window.eval(read('content.js'));
  listener({ type: 'tdm-scan' }, {}, value => { result = value; });
  dom.window.close();
  assert.equal(result.ok, true);
  return Array.from(result.resources);
}
const childCode = String.raw`
import json, os, sys, time
from fetchdock import gui
from fetchdock.video_downloader import VideoDownloader
out, video_url, expected = sys.argv[1], sys.argv[2], int(sys.argv[3])
app = gui.DownloaderApp()
logs = []
original_log = app._log
def capture_log(message):
    logs.append(str(message))
    original_log(message)
app._log = capture_log
video = VideoDownloader(video_url, out, max_workers=2, proxy='direct')
video.start()
started = time.monotonic()
print(json.dumps({'ready': app.bridge.port}), flush=True)
def check():
    terminal = ('done', 'error', 'expired', 'cancelled')
    if (len(app.tasks) >= expected and all(t.state in terminal for t in app.tasks)
            and video.state in terminal) or time.monotonic() - started > 100:
        rows = [{'url': t.url, 'state': t.state, 'path': t.final_path, 'error': t.error} for t in app.tasks]
        rows.append({'url': video.url, 'state': video.state, 'path': video.final_path, 'error': video.error, 'engine': 'yt-dlp'})
        print(json.dumps({'tasks': rows, 'logs': logs[-15:], 'queued': app._bridge_queue.qsize()}), flush=True)
        app._on_close()
    else:
        app.after(100, check)
app.after(100, check)
app.mainloop()
`;

async function main() {
  assert.equal(catalog.length, 83, 'update coverage when the declared format catalog changes');
  await new Promise(resolve => server.listen(0, '127.0.0.1', resolve));
  const base = 'http://127.0.0.1:' + server.address().port;
  let child;
  try {
    ff(['-f', 'lavfi', '-i', 'testsrc=size=160x90:rate=10', '-f', 'lavfi', '-i',
      'sine=frequency=1000:sample_rate=44100', '-t', '1.5', '-c:v', 'libx264', '-pix_fmt',
      'yuv420p', '-g', '5', '-c:a', 'aac', '-shortest', 'sample.mp4']);
    ff(['-i', 'sample.mp4', '-c', 'copy', '-hls_time', '0.5', '-hls_list_size', '0',
      '-hls_segment_filename', 'plain%03d.ts', 'plain.m3u8']);
    fs.writeFileSync(path.join(media, 'aes.key'), crypto.randomBytes(16));
    fs.writeFileSync(path.join(media, 'keyinfo'), base + '/media/aes.key\n' + path.join(media, 'aes.key').replaceAll('\\', '/') + '\n');
    ff(['-i', 'sample.mp4', '-c', 'copy', '-hls_time', '0.5', '-hls_list_size', '0',
      '-hls_key_info_file', 'keyinfo', '-hls_segment_filename', 'encrypted%03d.ts', 'encrypted.m3u8']);
    ff(['-i', 'sample.mp4', '-c', 'copy', '-f', 'dash', '-seg_duration', '0.5', 'manifest.mpd']);
    fixtures.set('/media/master.m3u8', Buffer.from('#EXTM3U\n#EXT-X-STREAM-INF:BANDWIDTH=200000\nplain.m3u8\n'));
    fixtures.set('/video.html', Buffer.from('<html><head><title>FetchDock yt-dlp fixture</title></head><body><video controls src="' + base + '/media/sample.mp4"></video></body></html>'));

    const fixtureUrl = row => base + (row.ext === 'm3u8' ? '/media/plain.m3u8' : row.ext === 'mpd'
      ? '/media/manifest.mpd' : '/files/fixture.' + row.ext);
    const html = catalog.map(row => row.category === 'image'
      ? '<img width="200" src="' + fixtureUrl(row) + '">'
      : '<a href="' + fixtureUrl(row) + '">file</a>').join('');
    const items = scan(html, base + '/index.html');
    for (const row of catalog) {
      assert.equal(S.classify(fixtureUrl(row)), row.category, row.ext + ' classification');
      assert.equal(S.classify(base + '/fixture.' + row.ext.toUpperCase() + '?token=fake#fragment'), row.category);
      assert.ok(items.some(item => item.url === fixtureUrl(row) && item.category === row.category), row.ext + ' scanning');
    }
    const hubBase = 'https://huggingface.co/fixture/model';
    const hub = scan(catalog.map(row => '<a href="' + hubBase + '/blob/main/file.' + row.ext + '">file</a>').join(''), hubBase + '/tree/main');
    assert.equal(hub.length, catalog.length);
    assert.ok(hub.every(item => item.url.includes('/resolve/main/')));
    items.push({ url: base + '/media/encrypted.m3u8' }, { url: base + '/media/master.m3u8' },
      { url: base + '/files/config.json' }, { url: base + '/files/LICENSE' });

    const settings = path.join(env.APPDATA, 'tdm_downloader');
    fs.mkdirSync(settings, { recursive: true });
    fs.writeFileSync(path.join(settings, 'settings.json'), JSON.stringify({ dir: downloads,
      proxy: 'direct', threads: 2, max_tasks: 8, browser_bridge: true }));
    child = cp.spawn(py, ['-u', '-c', childCode, downloads, base + '/video.html', String(items.length)],
      { cwd: root, env, windowsHide: true, stdio: ['ignore', 'pipe', 'pipe'] });
    let output = '', stderr = '', readyResolve, readyReject;
    const ready = new Promise((resolve, reject) => { readyResolve = resolve; readyReject = reject; });
    child.stdout.on('data', chunk => {
      output += chunk;
      for (const line of output.split('\n')) {
        try { const message = JSON.parse(line); if (message.ready) readyResolve(message.ready); } catch (_) {}
      }
    });
    child.stderr.on('data', chunk => { stderr += chunk; });
    const exited = new Promise((resolve, reject) => {
      child.on('error', reject);
      child.on('exit', code => { readyReject(new Error('GUI exited before ready: ' + stderr)); resolve(code); });
    });
    const port = await ready;
    console.log('Isolated GUI port:', port);
    const event = { addListener() {} };
    const chrome = {
      runtime: { id: 'test', getManifest: () => JSON.parse(read('manifest.json')),
        onInstalled: event, onStartup: event, onMessage: event },
      storage: { sync: { async get(defaults) { return { ...defaults, tdm_send_cookies: false }; } } },
      notifications: { create() {} }, contextMenus: { onClicked: event }, action: { onClicked: event },
      webRequest: { onBeforeRequest: event, onHeadersReceived: event }, tabs: { onUpdated: event, onRemoved: event }
    };
    const batches = [];
    const sandbox = { chrome, importScripts() {}, URL, TextEncoder, AbortController, setTimeout, clearTimeout,
      TDMShared: S, TDMClient: require('../browser_ext/tdm-client'), TDMCloud: { attach() {} }, TDMAutoUpdate: { attach() {} },
      async fetch(url, options) {
        if (new URL(url).port !== String(port)) throw new Error('isolated test bridge only');
        if (options.method === 'POST') batches.push(JSON.parse(options.body).items.length);
        return fetch(url, options);
      } };
    sandbox.self = sandbox;
    vm.runInNewContext(read('background.js') + '\nglobalThis.sendTest = sendItems;', sandbox);
    const pushed = await sandbox.sendTest(items.map(item => ({ url: item.url })), base + '/index.html', { check: false });
    assert.equal(pushed.added, items.length, JSON.stringify(pushed));
    console.log('Submitted:', pushed.added, 'batches:', batches.join('+'));
    submitted = true;
    assert.deepEqual(batches, [50, items.length - 50]);
    assert.equal(await exited, 0, stderr);
    const result = output.split('\n').map(line => { try { return JSON.parse(line); } catch (_) { return {}; } }).find(x => x.tasks);
    assert.ok(result, 'GUI must return final task states');
    if (result.tasks.length !== items.length + 1) console.log('GUI diagnostic:', JSON.stringify(result), stderr);
    assert.equal(result.tasks.length, items.length + 1, 'every submitted task must reach the isolated GUI');
    const rows = result.tasks.map(task => {
      const pathname = new URL(task.url).pathname;
      const row = { format: path.extname(pathname).slice(1) || 'extensionless', ...task };
      if (task.state !== 'done' || !task.path || !fs.existsSync(task.path)) return { ...row, passed: false };
      if (task.engine !== 'yt-dlp' && fixtures.has(pathname) && !pathname.endsWith('.m3u8')) {
        return { ...row, check: 'SHA-256', passed: digest(fs.readFileSync(task.path)) === digest(fixtures.get(pathname)) };
      }
      const probe = cp.spawnSync(ffprobe, ['-v', 'error', '-show_entries', 'stream=codec_type', '-of', 'json', task.path],
        { env, encoding: 'utf8', timeout: 10000, windowsHide: true });
      let streams = [];
      try { streams = JSON.parse(probe.stdout).streams || []; } catch (_) {}
      return { ...row, check: 'ffprobe audio+video', passed: probe.status === 0 &&
        streams.some(x => x.codec_type === 'video') && streams.some(x => x.codec_type === 'audio') };
    });
    const report = { declaredFormats: catalog.length, scanned: catalog.length, hubScanned: hub.length,
      submitted: pushed.added, batches, passed: rows.filter(x => x.passed).length,
      failed: rows.filter(x => !x.passed), rows, catalog, work };
    fs.writeFileSync(path.join(work, 'results.json'), JSON.stringify(report, null, 2));
    console.log(JSON.stringify({ ...report, rows: undefined, catalog: undefined }, null, 2));
    assert.equal(report.failed.length, 0, 'download matrix has failures');
  } finally {
    if (child && child.exitCode === null) child.kill();
    server.closeAllConnections();
    await new Promise(resolve => server.close(resolve));
  }
}
main().catch(error => { console.error(error.stack); console.error('Test output:', work, 'submitted:', submitted); process.exitCode = 1; });
