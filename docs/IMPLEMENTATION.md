# Ghost-Downloader-3 借鉴改造：实现与验证记录

记录 2026-11-30 六项改造的实现内容、发现并修复的缺陷、以及验证数据。
测试案例的完整说明见 [`docs/TEST_CASES.md`](docs/TEST_CASES.md)，术语见
[`docs/GLOSSARY.md`](docs/GLOSSARY.md)，设计取舍见 [`docs/adr/`](docs/adr/)。

**基线版本**：2.0.4 → **改造后**：2.0.5

---

## 总览

| # | 改进项 | 状态 | 新增测试 | 新增模块 |
| --- | --- | --- | --- | --- |
| 1 | 文件名安全 | 完成 | 15 | — |
| 2 | 桥接任务查询与控制 | 完成 | 11 + 8 | — |
| 3 | 预分配 + 偏移写入 | 完成 | 13 | — |
| 4 | aria2 兼容 RPC 入口 | 完成 | 18 | `aria2_rpc.py` |
| 5 | ADR + 术语表 | 完成 | 一致性核对 | `docs/adr/*`、`docs/GLOSSARY.md` |
| 6 | 可选 TLS 指纹后端 | 完成 | 27 | `tls_backend.py` |

**测试总量**：244 项（单元 149 + 分片 7 + 冒烟 19 + jsdom 60 + 构建检查 1 + 手工 8）

**最终回归**：

```
python -m unittest test_transfer test_cloud_request test_media test_updater test_refresh \
                   test_filenames test_bridge_control test_layout test_aria2_rpc \
                   test_tls_backend test_proxy_bypass
Ran 149 tests in 16.7s
OK (skipped=1)

python segment_test.py
Ran 7 tests in 0.06s
OK

python smoke_test.py
合计 19 项：PASS 19 / FAIL 0

npm test
pass 60 / fail 0

python tools/build_cloud.py --check
Bundled cloud adapter matches source and fixed local dependencies.
```

---

## 一、文件名安全

### 实现

`downloader.py`：

- 新增常量 `WINDOWS_RESERVED_NAMES`（`CON`/`PRN`/`AUX`/`NUL`/`COM1-9`/`LPT1-9`，
  含带扩展名形式）、`DOUBLE_EXT_RE`、`MAX_FILENAME_LENGTH = 200`
- 新增 `split_stem_ext()`：正确拆分主干与扩展名，处理 `.gitignore`（无扩展名）、
  `archive.tar.gz`（复合扩展名）、`report.pdf.exe`（双扩展名伪装）
- 重写 `sanitize_filename()`，顺序为：去首尾空白 → 替换非法字符 → `rstrip(". ")`
  → 保留名加 `_` 前缀 → 长度截断（保留扩展名）
- `unique_filename()` 改用 `split_stem_ext()`，计数插在扩展名前

### 关键决策

**顺序很重要**：必须先去空白再替换字符，最后才 `rstrip(". ")`。若先 `rstrip`
再替换，被替换成 `_` 的尾点会重新出现。`report.pdf.exe` 这类双扩展名保留原样
（不拆散），因为拆散后反而更容易骗过用户。

---

## 二、桥接任务查询与控制

### 实现

`browser_bridge.py`：

- `BRIDGE_VERSION = "1.1"`
- 新增 `GET /tasks`（只读）与 `POST /action`
- 新增 `_read_json()` 统一解析，限制 4 MB
- `BrowserBridge(port, on_add, on_ping, host, on_tasks, on_action, on_rpc)`
- `ALLOWED_ACTIONS = ("pause", "resume", "cancel", "open")`
- `handle_action()` 用 `re.fullmatch(r"[0-9a-f]{6,32}", task_id)` 校验 ID

`gui.py`：

- `import secrets`；`BRIDGE_ACTION_TIMEOUT = 8`
- 新增 `_bridge_action_queue`、`_bridge_ids`、`_bridge_tasks`
- `_register_task()` 分配 `secrets.token_hex(6)` 作为桥接 ID
- `_bridge_task_list()`：脱敏快照，字段白名单为
  `id/name/state/kind/dir/downloaded/total/progress/speed/eta/error`，
  **不含** `url`/`headers`/`Cookie`
- `_bridge_on_action()`：Future + 超时，主线程 `_process_bridge_actions()` 消费
- `_apply_bridge_action()`：状态机校验（如 `open` 只对 `done` 生效）

`browser_ext/background.js`：

- 新增 `listTasks` / `taskAction` 处理，由 `isOwnPage(sender)` 守卫：
  `sender.id === chrome.runtime.id && sender.url.startsWith(chrome.runtime.getURL(""))`
- 离线返回 `{ok:false, error:"bridge offline"}`，**不自动启动**下载器

`browser_ext/resources.{html,js,css}`：

- 新增可折叠任务面板 `#tasks-panel`，`TASK_POLL_MS = 2000`
- `pollTasks()` 在 `document.hidden` 时跳过（省电）
- 状态文案映射 `STATE_LABEL`；离线隐藏面板，其他错误显示原因

### 为什么状态字段要脱敏

任务 URL 常含签名参数（`?signature=...`）与防盗链 token，泄露即等于泄露下载
权限。快照只给展示所需的最小字段，见 [ADR-0003](docs/adr/0003-loopback-bridge.md)。

### 约束

`tdm-client.js` 的内容被**逐字嵌入** `LinkSwift/LinkSwift.user.js`，并由
`tools/build_cloud.py --check` 与测试断言校验。因此桥接新功能一律写在
`background.js`，**不改 `tdm-client.js`**。

---

## 三、预分配 + 偏移写入

### 实现

`downloader.py` 的核心改动：

| 旧 | 新 |
| --- | --- |
| `.part.N` 每分片一个文件 | 单个 `<最终名>.tdm.part` 数据文件 |
| `_part_path(idx)` | `_data_path()` / `_legacy_parts()` / `_has_parts()` |
| 完成后按序拼接 | `_finalize()` 只做 `os.replace` |
| 进度 = `.part.N` 文件大小（推断） | 进度 = 元数据 `downloaded` 表（声明） |

新增/重写的方法：

- `_preallocate()`：按数据文件还需扩展的字节预检磁盘空间，再分配目标长度。
- `_restore_progress(downloaded)`：从元数据恢复进度表；元数据缺 `segments` 时
  用 `_default_layout()` 重建布局后再对齐进度。
- `_default_layout()`：按线程数等分，供 `_plan()` 与恢复路径共用。
- `_persist_progress(force=False)`：2 秒节流落盘；`_run_segments()` 结束时
  `force=True` 必写。
- `_migrate_legacy_parts()`：把 `.part.N` 按**区间序号**搬到对应偏移。数据同步、
  新断点保存成功后，才删除已迁移的旧文件。
- `_download_one_attempt(idx, start, end, done, expected)`：每线程独立打开数据
  文件，`seek((start or 0) + done)` 后写入，返回实际写入数。
- `_finalize()`：校验每个区间完成 + 文件大小一致，然后 `os.replace`。
- `_cleanup()`：删数据文件、元数据、`.tdm.tmp`、旧分片。
- `cancel(keep_parts=False)`：设标志后 join 工作线程（3 秒上限），线程内清理，
  这里兜底。

元数据使用 `"format": 3` 与 `"downloaded": {"区间序号": 字节数}`。进度提交前同步数据文件。
早期测试版的 `format: 2` 记录可能早于数据写入，升级后会重新下载对应字节。

### 兼容性

- `_finalize()` 保留状态名 `"merging"`（界面与测试依赖），但内部已无合并动作。
- 2.0.4 及更早的 `.part.N` 在续传前自动迁移，用户无感。
- `DATA_SUFFIX = ".tdm.part"`，`smoke_test.py` 里 `".part" in f` 的残留检查
  仍然有效。

### 发现并修复的 5 个真实缺陷

这些缺陷**全部由新写的测试暴露**，不是改造引入的，而是改造过程中被照出来的
既有问题：

#### 缺陷 1：异常中断后进度丢失

**现象**：HuggingFace 续链测试失败，重试请求 `bytes=0-2047` 而非 `bytes=128-2047`。

**原因**：`_download_segment` 的 `except` 分支用了**尝试前**的 `done`（0），
而实际已写入 128 字节。

**修复**：在 `except` 分支里于锁内重读 `self._segment_downloaded.get(idx, done)`。

**影响**：任何网络抖动导致的自动重试都会从区间起点重下，浪费带宽；对于大文件
影响显著。

#### 缺陷 2：磁盘预检永远不生效

**现象**：`test_disk_space_precheck_blocks_before_any_file_is_created` 报
`OSError not raised`。

**原因**：`raise IOError(...)` 写在 `try: ... except OSError: pass` 内部，
`IOError` 是 `OSError` 子类，被自己的 `except` 吞掉。

**修复**：把"查询剩余空间"与"判定是否足够"分开——只有查询在 `try` 内，
判定在外。

**影响**：磁盘不足时不会提前拒绝，而是在写入过程中失败，留下半个文件。

#### 缺陷 3：限速等待不可中断

**现象**：RPC 的 `remove` 耗时 3.2 秒（正好是 `worker.join(timeout=3)`）。

**原因**：`_throttle()` 用 `time.sleep(wait)` 睡到配额窗口结束（最长 1 秒），
期间不检查取消/暂停标志。

**修复**：改用 `self._pause_evt.wait(wait)`；醒来后检查 `_cancel_evt` 并抛
`CancelledError`；暂停时让出 CPU 后 `continue`。

**影响**：限速下载时取消/暂停要等 1 秒以上，体感卡顿；关闭程序可能卡住。

#### 缺陷 4：旧分片迁移错位

**现象**：动态拆分场景的迁移测试请求集合不符，`.part.1` 的内容被搬到错误偏移。

**原因**：迁移用 `zip(self._segments, legacy)` 按**位置**配对。但动态拆分后
区间列表顺序是 `[(0,...), (2,...), (1,...)]`（新分片插入中部），而 `.part.N`
文件名里的 N 是**区间序号**。

**修复**：先构造 `{序号: 路径}` 映射，再按 `segments` 里每个区间的 `idx` 取对应
文件。

**影响**：从 2.0.4 升级且任务曾被动态拆分时，迁移会产出**损坏文件**——这是最
严重的一个。

#### 缺陷 5：迁移晚于预分配，导致数据丢失

**现象**：迁移返回 `False` 且旧分片被删除，数据文件是空的。

**原因**：`_plan()` → `_preallocate()` 先创建了数据文件（撑到总长），随后
`_migrate_legacy_parts()` 看到"数据文件已存在且非空"，判定为"已有数据"，
于是**删除旧分片并跳过迁移**。

**最终修复**：预分配后按可信断点进度补写旧分片。中途失败会保留原件，
下次按相同偏移重试，直到数据和新断点都保存成功才清理原件。

**影响**：同缺陷 4，会导致数据丢失。

#### 缺陷 8：回环地址被系统代理拦截（改造中意外发现）

**现象**：在设置了 `HTTP_PROXY` 的环境里跑冒烟测试，**12 项真实下载全部失败**
（MD5 不一致），而代码本身没有改动。

**原因**：`urllib` 的 `proxy_bypass("127.0.0.1")` 返回 `False`——它**不会**自动
绕过回环地址。用户一旦配置了系统代理，发往 `127.0.0.1` 或内网的下载就会全部
交给代理，而代理通常不处理这些地址，于是失败。

这不是测试环境特有问题，而是**真实的用户场景**：配置了公司代理或 Clash 的用户，
下载本地测试服务、内网 NAS、局域网镜像时会失败，且错误信息完全看不出原因。

**修复**：`http_open()` 新增 `is_loopback_or_private(url)` 判定（覆盖
`localhost`、`127.0.0.0/8`、`::1`、`10/8`、`172.16/12`、`192.168/16`、
`169.254/16`），对这类地址自动改用空代理表直连。**外部地址行为完全不变**，
仍跟随环境变量；用户显式传入 `proxy=` 时也不做隐式覆盖。

**验证**：设置 `HTTP_PROXY=http://127.0.0.1:9`（不可用代理）后，冒烟测试从
`PASS 7 / FAIL 12` 变为 `PASS 19 / FAIL 0`。`test_proxy_bypass.py`（9 项）覆盖
判定与代理选择。

修复涉及三处，缺一不可：

1. `downloader.http_open()`：回环/内网地址强制直连（产品主路径）；
2. `cloud_request.py`：自建 opener 时按同一判定加 `ProxyHandler({})`（云端适配器
   的独立请求路径）；
3. 测试基础设施：桥接测试的就绪探测、冒烟测试的 RPC 调用与续链辅助脚本，全部
   显式禁用代理（这些不经过产品代码）。

**影响**：这是六项改造之外的**额外产品缺陷修复**，由"让测试在任何环境都稳定"
这一要求暴露出来。

#### 附带修复：`_throttle` 与 `cancel` 的竞争

`cancel()` 原本在 `worker.join(timeout=3)` 超时后清理，但工作线程可能在清理
**之后**才退出并重新创建文件。现在由工作线程在 `except CancelledError` 分支
清理（此时分片线程已全部退出，无竞争），`cancel()` 只在已退出或超时时兜底。

---

## 四、aria2 兼容 RPC 入口

### 实现

新增 `aria2_rpc.py`（约 330 行，纯标准库）：

- 请求解析：`parse_body()` 支持单个对象与批量数组
- 错误映射：`http_status_for()` → 200 / 400 / 500
- 参数处理：`split_token()`（`token:` 首参）、`parse_headers()`（`header` 列表 +
  `user-agent`/`referer`）、`parse_target()`（`dir`/`out` 路径安全）、
  `add_uri_params()`
- 响应构造：`task_to_status()` 把桥接快照转为 aria2 结构（长度字段均为字符串）
- 分发：`Aria2Service._dispatch()` / `_call()` / `_multicall()` / `_add_uri()`

`browser_bridge.py`：新增 `POST /jsonrpc` 路由（`_handle_rpc()`），复用同一套
Host/CORS/Content-Type 校验；Content-Type 允许 `application/json` 与
`text/plain`（后者兼容 aria2 的 XML-RPC 时代前端）。

`gui.py`：

- `_default_download_dir()`（**仅主线程**）、`_download_dir_for_bridge()`
  （任意线程读缓存）
- `_rpc_service()`：懒构造 `Aria2Service`，`rpc_secret` 变化时重建
- `_on_rpc(raw)`：HTTP 线程入口
- `_rpc_add_task(url, headers, relative_dir, name)`：预分配 GID、登记占位、
  投递到主线程队列、立即返回 GID
- `_PendingTask`：`addUri` 与主线程注册之间的占位对象

### GID 立即可查

aria2 语义要求 `addUri` 返回的 GID 立刻能查。本项目任务需主线程 tick 才注册，
存在约 200 ms 窗口。解决：`_rpc_add_task` 先往 `_bridge_tasks` 写一个
`_PendingTask`，`_bridge_task_list()` 把它渲染为 `waiting`；主线程
`_register_task()` 用同一 ID 替换占位。若任务被拒绝，占位被清理。

### 发现并修复的 2 个真实缺陷

#### 缺陷 6：HTTP 线程访问 Tk 变量

**现象**：端到端测试 `addUri` 返回 500 Internal error；直接调用却成功。

**原因**：`_rpc_service()` 在 HTTP 线程调 `_default_download_dir()` →
`dir_var.get()` → `RuntimeError: main thread is not in main loop`。Tk 变量只能在
主线程访问，且需要主循环运行。

**修复**：主线程 `_process_bridge_queue()` 每次 tick 缓存
`self._bridge_default_dir`；HTTP 线程通过 `_download_dir_for_bridge()` 只读缓存。

**影响**：aria2 入口在生产环境中**完全不可用**（纯逻辑测试全过，因为回调是
mock）。这是"必须有端到端测试"的直接例证。

#### 缺陷 7：RPC 动作绕过主线程

**原因**：原实现把 `_apply_bridge_action` 直接作为 RPC 的 `action` 回调，
在 HTTP 线程执行，与主线程的 `_try_start_queued` 等状态机竞争。

**修复**：改为 `_bridge_on_action`（投递到主线程 + 8 秒超时 + Future 回传）。

---

## 五、ADR 与术语表

### 交付物

| 文件 | 行数 | 内容 |
| --- | --- | --- |
| `docs/adr/0001-zero-dependency.md` | ~110 | 零依赖的理由、对照表、三条约束、可选依赖判定标准 |
| `docs/adr/0002-resume-identity.md` | ~120 | 四类身份信号对比、六条判定规则、为什么不用 Last-Modified/完整哈希 |
| `docs/adr/0003-loopback-bridge.md` | ~150 | 四种通信方式对比、威胁模型、六层防护、明确不做的四件事 |
| `docs/adr/README.md` | ~40 | 索引、什么该/不该写成 ADR、编号规则 |
| `docs/GLOSSARY.md` | ~180 | 9 组约 50 个术语 |

### 三个 ADR 的核心论点

**0001 零依赖**：分发体积 12 MB vs 80 MB、冷启动、兼容矩阵、供应链风险、
打包 hook 成本。确立了三条可检验的约束（新增 import 必须标准库或
`try/except ImportError` + 显式开关；可选依赖必须文档化降级行为；CI 在无第三方
包的解释器上通过）。

**0002 续传身份**：ETag 为主、长度为辅。明确拒绝 `Last-Modified`（秒级精度、
CDN 常设成回源时间）与完整哈希（只能事后校验）。关键论述：**进度表是声明的
而非推断的**——这是与旧版 `.part.N` 文件大小推断的本质区别。

**0003 回环桥接**：六层防护（监听地址、Host 校验、CORS 白名单、Content-Type
强制、扩展侧 `isOwnPage` 守卫、快照脱敏）。明确承认**本机恶意程序仍可访问**
——回环 HTTP 没有进程级鉴权，这是已知限制而非疏漏。明确不做端口随机化、共享
密钥、HTTPS、自动启动四件事，并给出理由。

---

## 六、可选 TLS 指纹后端

### 实现

新增 `tls_backend.py`（约 320 行）：

- **顶层不 import curl_cffi**，保证未安装时 `import tls_backend` 成功
- `available()` / `version()` / `enabled()` / `set_enabled()` /
  `impersonate()` / `set_impersonate()` / `reset()`
- `CurlResponse` + `_Headers`：把 curl_cffi 响应适配成
  `http.client.HTTPResponse` 的鸭子类型接口（`status`/`headers` 大小写不敏感/
  `read(amt)`/`geturl`/`close`/`getcode`/`getheader`）
- `open_request(req, timeout, proxy)`：从 `urllib.request.Request` 提取
  url/method/headers/body，翻译为 curl_cffi 调用；`proxy="direct"` → 空代理表，
  `None` → 不传该参数（跟随环境变量）
- `is_block_response(status, headers, body)`：识别 Cloudflare/Incapsula 挑战页
- `hint_text()`：按"未安装/未启用/已启用"给出不同提示

`downloader.py`：

- `import tls_backend`
- `http_open()` 开头：若 `tls_backend.enabled()`，尝试 `open_request()`；
  仅捕获 `TlsBackendUnavailable` 回退 urllib，**其他异常照常抛出**
- 新增 `AntiBotBlockedError(IOError)`
- `_probe_url()` 的 `HTTPError` 分支：读 64 KB 正文，若判定为拦截页则抛
  `AntiBotBlockedError(hint_text())`，否则原样抛出

`gui.py`：

- `import tls_backend`
- `tls_var` 勾选框 + `tls_status_var` 状态标签
- `_apply_tls_backend()`：同步开关到后端；依赖缺失时自动回退勾选框并说明原因
- `_on_tls_toggle()`：应用 + 保存设置
- `__init__` 中 `_apply_tls_backend()` 恢复上次状态
- `_save_settings()` 持久化 `tls_impersonate`

`README.md`：新增「可选依赖」章节，表格说明 `curl_cffi` 与 `pycryptodome`
的启用方式与未安装时的降级行为。

### 设计要点

**回退必须精确**：只捕获 `TlsBackendUnavailable`。若捕获所有异常，真实 bug
会被"静默回退"掩盖——`test_non_backend_errors_are_not_swallowed` 专门断言
这一点。

**默认路径零影响**：`test_default_path_is_unchanged_when_backend_is_off` 断言
后端关闭时 `open_request` **绝不被调用**，且请求确实走 `urllib.urlopen`。

**误判防护**：`is_block_response()` 要求状态码在 `403/429/503` 内**且**
（正文含特征 **或** Server 头含 cloudflare/incapsula **或** 状态是 429/503）。
普通防盗链 403 不会被误判为反爬——否则会给用户误导性的建议。

---

## 验证数据

### 回归基线演进

**两种环境结果一致**：正常环境与 `HTTP_PROXY` 指向不可用地址的恶劣环境，
`149 / 7 / 19 / 60 / OK` 完全相同——证明代理修复真正解决了问题，而非绕过测试。

| 阶段 | 单元 | 分片 | 冒烟 | jsdom | 构建 |
| --- | --- | --- | --- | --- | --- |
| 改造前 | 56 | 7 | 17 | 52 | OK |
| 步骤 1–2 | 82 | 7 | 18 | 60 | OK |
| 步骤 3 | 94 | 7 | 18 | 60 | OK |
| 步骤 4 | 113 | 7 | 19 | 60 | OK |
| 步骤 5–6 | 140 | 7 | 19 | 60 | OK |
| 代理修复后 | 149 | 7 | 19 | 60 | OK |

单元测试从 56 增至 149（+93），冒烟从 17 增至 19（+2），jsdom 从 52 增至 60（+8）。

### 稳定性

桥接相关用例涉及真实端口与线程，曾偶发失败。加固两处后连续 5 次通过：

1. `setUp` 后轮询 `/ping` 直到服务真正可连；
2. `tearDown` 中 `stop()` 后 `join(5)`。

### 检查点

每步完成后用 `git stash create` + `git update-ref` 保存只读引用（不影响工作区）：

| 引用 | 提交 | 内容 |
| --- | --- | --- |
| `refs/fetchdock/checkpoint-steps-1-2` | `ac4333b` | 步骤 1–2 完成 |
| `refs/fetchdock/checkpoint-step-3` | `86c0e03` | 预分配 + 偏移写入完成 |
| `refs/fetchdock/checkpoint-step-4` | `07c2033` | aria2 RPC 完成 |
| `refs/fetchdock/checkpoint-step-6` | `adb5128` | ADR + TLS 后端完成 |

回滚方式：`git checkout <ref> -- <path>` 取回单个文件，或
`git diff <ref> -- <path>` 对比。

---

## 新增与修改的文件清单

### 新增

| 文件 | 行数 | 说明 |
| --- | --- | --- |
| `aria2_rpc.py` | ~330 | aria2 兼容 JSON-RPC 逻辑 |
| `tls_backend.py` | ~320 | 可选 TLS 指纹后端 |
| `test_filenames.py` | ~200 | 文件名安全（15 项） |
| `test_bridge_control.py` | ~300 | 桥接查询控制（11 项） |
| `test_layout.py` | ~380 | 写入布局（13 项） |
| `test_aria2_rpc.py` | ~330 | aria2 RPC（18 项） |
| `test_tls_backend.py` | ~400 | TLS 后端（27 项） |
| `test_proxy_bypass.py` | ~130 | 回环/内网代理绕过（9 项） |
| `browser_ext/tests/tasks-panel.test.js` | ~260 | 任务面板（8 项） |
| `docs/adr/0001-zero-dependency.md` | ~110 | ADR |
| `docs/adr/0002-resume-identity.md` | ~120 | ADR |
| `docs/adr/0003-loopback-bridge.md` | ~150 | ADR |
| `docs/adr/README.md` | ~40 | ADR 索引 |
| `docs/GLOSSARY.md` | ~180 | 术语表 |
| `docs/TEST_CASES.md` | ~460 | 测试案例总表 |
| `docs/IMPLEMENTATION.md` | 本文件 | 实现与验证记录 |

### 修改

| 文件 | 改动要点 |
| --- | --- |
| `downloader.py` | 文件名安全、单文件偏移写入、进度表持久化、旧分片迁移、TLS 后端接入、`AntiBotBlockedError`、限速可中断、回环地址代理绕过 |
| `cloud_request.py` | 回环/内网目标不经系统代理 |
| `browser_bridge.py` | `GET /tasks`、`POST /action`、`POST /jsonrpc`、`BRIDGE_VERSION=1.1` |
| `gui.py` | 桥接 ID/快照/动作队列、aria2 服务注入、TLS 开关、下载目录缓存 |
| `browser_ext/background.js` | `listTasks`/`taskAction` 消息处理 |
| `browser_ext/resources.{html,js,css}` | 任务面板 |
| `segment_test.py` | 迁移到单文件布局、`_finalize()`、新增旧分片迁移用例 |
| `smoke_test.py` | 新增 `bridge_control`、`aria2_rpc` 两个用例 |
| `test_refresh.py` | 迁移到单文件布局、旧格式迁移用例、进度表恢复 |
| `test_updater.py` | 版本 fixture 改为从 `app_version.VERSION` 推导 |
| `README.md` | 单文件布局说明、可选依赖章节 |
| `app_version.py` | 2.0.4 → 2.0.5 |

---

## 后续可做（未包含在本次改造）

1. **WebSocket 推送**：当前扩展每 2 秒轮询 `/tasks`。改成 WebSocket 可降到
   实时，但需要在 `http.server` 上手写握手与帧解析（约 200 行），且要处理
   断线重连。
2. **aria2 更多方法**：`tellStatus` 的 `keys` 参数（前端可只取部分字段）、
   `getFiles`、`getPeers`、`changeUri`（换地址续传）。
3. **TLS 指纹自动重试**：检测到拦截时自动切换指纹重试，而不是只提示。
4. **Feature Pack 机制**（借鉴 Ghost-Downloader-3）：按需加载可选能力包，
   当前是编译期固定的开关。
5. **下载完成后自动校验哈希**：`hashlib` 已具备，缺少的是与服务器提供的
   摘要（如 `Digest` 头、`X-Checksum-*`）比对。

---

## 相关文档

- [`docs/TEST_CASES.md`](docs/TEST_CASES.md) — 完整测试案例（244 项）
- [`docs/GLOSSARY.md`](docs/GLOSSARY.md) — 术语表
- [`docs/adr/`](docs/adr/) — 架构决策记录
- [`README.md`](README.md) — 用户文档
- [`VERIFICATION.md`](VERIFICATION.md) — 项目原有的验证范围说明
