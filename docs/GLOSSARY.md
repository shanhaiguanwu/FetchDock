# 术语表

本表统一 FetchDock 代码、文档、界面与测试里的术语，避免同一个概念在不同位置
用不同说法。按主题分组，组内按中文拼音/英文字母排序。

## 下载与分片

**分片（segment / 分片区间）**
一段连续的字节范围，用 `(序号, 起始偏移, 结束偏移)` 三元组表示。所有分片互不
重叠、并集等于整个文件。代码里是 `task._segments`，元素为 `(idx, start, end)`；
未知大小时为 `(0, None, None)`。

**区间序号（segment index / idx）**
分片的稳定编号。**不是**分片在列表中的位置：动态拆分时新分片会插入列表中部，
但序号是新增的，旧序号不变。进度表、旧分片迁移都按序号对应，不按位置。

**动态拆分（dynamic split）**
空闲线程发现某个分片下载过慢时，从该分片未完成的尾部切出一段接手下载
（`_split_active_segment()`）。只在支持 Range 且分片剩余长度大于
`MIN_SPLIT_SIZE` 时发生。

**预分配（preallocate）**
下载开始前把数据文件撑到目标大小（`_preallocate()`）。NTFS 上按需分配簇，
不会真的写零，因此耗时接近常数。目的是让所有分片可以按绝对偏移直接写入。

**偏移写入（offset write）**
每个分片线程打开同一个数据文件，`seek(起始偏移 + 已下载字节)` 后写入。取代了
旧版的「每个分片一个 `.part.N` 文件 + 完成后按序拼接」。

**数据文件（data file）**
下载中的临时文件，名为 `<最终文件名>.tdm.part`。所有分片共享它。下载完成后
经一次 `os.replace` 变成最终文件。

**收尾（finalize）**
`_finalize()`：校验每个区间都已完成、文件大小与总长度一致，然后
`os.replace(数据文件, 最终文件)` 并清理元数据。**没有合并/拷贝阶段**——这是与
旧版最大的区别。界面状态仍显示 `merging`（合并中）以保持兼容。

**降级（degrade）**
服务器忽略 Range 返回整包 200 时，清空数据文件、改为单线程整包下载
（`_run_segments()` 返回 `"degrade"`）。

**遗留分片（legacy parts）**
2.0.4 及更早版本的 `.part.N` 文件。续传前由 `_migrate_legacy_parts()` 按区间
序号搬进数据文件，然后删除。

## 断点与元数据

**元数据（metadata / 断点元数据）**
`<最终文件名>.tdm.json`。保存 `url`、`filename`、`total`、`threads`、
`use_range`、`etag`、`source_url`、`segments`、`downloaded`、`format`。
未加密，可能含签名 URL，README 提示不要分享。

**进度表（progress table）**
元数据里的 `downloaded: {"区间序号": 已下载字节数}`。是续传的**唯一**依据，
不再从文件大小推断。写入时按 2 秒节流持久化（`_persist_progress()`），工作线程
退出时强制落盘。

**续传身份（resume identity）**
判断「续传时的资源与中断时是否同一个」的依据。以 ETag 为主、总长度为辅，
见 [ADR-0002](adr/0002-resume-identity.md)。

**续链（renew / 续链原始地址）**
下载链接过期时，用保存的**原始入口 URL**（`source_url`）重新访问，拿到新的
临时地址后继续下载（`_handle_expiry()`）。新地址必须实际响应正确的 Range
区间才算续链成功。

**过期（expired）**
任务状态之一：链接已失效但分片与元数据保留，等待用户提供新地址或自动续链。

## 任务状态

| 状态 | 含义 |
| --- | --- |
| `idle` | 已创建、未启动 |
| `probing` | 正在探测大小与 Range 支持 |
| `running` | 下载中 |
| `paused` | 已暂停，进度冻结 |
| `queued` | 排队等待（并发上限已满） |
| `merging` | 收尾中（校验 + 重命名） |
| `done` | 完成 |
| `error` | 失败，现场保留供续传 |
| `expired` | 链接失效，现场保留 |
| `cancelled` | 已取消 |

## 桥接与接口

**桥接（bridge）**
`browser_bridge.py` 提供的本地 HTTP 服务，默认 `127.0.0.1:16788`（被占用时依次
尝试后续端口）。供浏览器扩展与 aria2 兼容前端使用。

**GID**
aria2 术语，任务的全局 ID。在本项目里与桥接 ID 相同：`secrets.token_hex(6)`
生成的 12 位十六进制字符串。`aria2.addUri` 返回的 GID 在任务真正注册前先登记
占位，保证「返回即可查」。

**桥接 ID（bridge_id）**
任务在桥接层的标识，与 GID 是同一个值。与 Python 的 `id(task)` 不同：后者是
内存地址，重启后变化，不能跨请求使用。

**任务快照（task snapshot）**
`GET /tasks` 返回的脱敏任务列表。字段白名单：`id`、`name`、`state`、`kind`、
`dir`、`downloaded`、`total`、`progress`、`speed`、`eta`、`error`。
**不含** `url`、`headers`、`Cookie`。

**动作（action）**
对任务的操作：`pause`、`resume`、`cancel`、`open`。由 `POST /action` 或
`aria2.pause/unpause/remove` 触发，统一在主线程执行
（`_apply_bridge_action()`）。

**JSON-RPC / aria2 兼容入口**
`POST /jsonrpc`，实现 aria2 的方法子集（`addUri`、`tellActive`、
`tellWaiting`、`tellStopped`、`tellStatus`、`pause`、`unpause`、`remove`、
`getVersion`、`getGlobalOption`、`getGlobalStat`、`system.multicall`），
让 AriaNg 等前端可以直接接入。逻辑在 `aria2_rpc.py`。

**token 鉴权**
aria2 的 `token:xxx` 首参约定。仅当设置里配置了 `rpc_secret` 时生效，默认空
（不鉴权），与 aria2 默认一致。**不是**安全边界，见
[ADR-0003](adr/0003-loopback-bridge.md)。

## 文件名安全

**保留名（reserved name）**
Windows 不允许作为文件名的设备名：`CON`、`PRN`、`AUX`、`NUL`、`COM1`–`COM9`、
`LPT1`–`LPT9`（含带扩展名形式，如 `CON.txt`）。`sanitize_filename()` 会给它们
加 `_` 前缀。

**尾点与尾空格**
Windows 会静默去掉文件名末尾的 `.` 和空格，导致「显示的文件名」与「实际文件名」
不一致。`sanitize_filename()` 在替换非法字符后 `rstrip(". ")`。

**双扩展名（double extension）**
形如 `report.pdf.exe` 的文件名，常用于伪装可执行文件。`DOUBLE_EXT_RE` 识别后
保留原名但界面提示风险。

**长度上限（MAX_FILENAME_LENGTH）**
200 字符。超长时截断主干但**保留扩展名**，避免变成不可打开的文件
（`split_stem_ext()` 负责拆分）。

## 网络与代理

**系统代理（system proxy）**
从环境变量 `HTTP_PROXY`/`HTTPS_PROXY`/`ALL_PROXY` 读取的代理。`urllib` 默认会
使用它。

**回环地址（loopback address）**
指向本机的地址：`127.0.0.0/8`、`::1`、`localhost`。标准库的
`proxy_bypass("127.0.0.1")` 返回 `False`，即**不会**自动绕过系统代理——这是
`http_open()` 必须显式处理的原因。

**内网地址（private address）**
`10/8`、`172.16/12`、`192.168/16`、`169.254/16`（链路本地）。与回环地址一样，
这类请求不应经过代理（见 `is_loopback_or_private()`）。

**代理绕过（proxy bypass）**
`http_open()` 对回环与内网地址强制使用空代理表直连；外部地址仍跟随环境变量；
用户显式传入 `proxy=` 时不做隐式覆盖。

**强制直连（direct）**
`proxy="direct"` 参数值：不使用任何代理，忽略环境变量。

## 媒体与格式

**HLS / DASH**
流式媒体协议。HLS 用 `.m3u8` 播放列表 + TS/fMP4 分片，DASH 用 `.mpd`。
本项目的媒体嗅探识别这两类清单并按分片顺序下载。

**AES-128 解密**
部分 HLS 流的分片用 AES-128-CBC 加密，密钥在播放列表里给出。需要
`pycryptodome`（可选依赖）；未安装时提示用户，不静默产出损坏文件。

**TLS 指纹（TLS fingerprint）**
客户端在 TLS 握手中暴露的密码套件、扩展顺序等特征。`urllib` 的指纹固定且
易识别，部分站点（Cloudflare 等）据此拦截。可选后端 `curl_cffi` 可模拟浏览器
指纹，见第 6 步。

## 测试

**单元测试（unit test）**
`test_*.py`，用 `unittest`，纯逻辑与本地文件，不依赖网络与 Tk。

**分片测试（segment test）**
`segment_test.py`，专门测分片划分、动态拆分、偏移写入、旧分片迁移。

**冒烟测试（smoke test）**
`smoke_test.py`，端到端跑真实 HTTP 服务器 + 真实下载 + 真实 GUI（子进程），
每项独立记录 PASS/FAIL。

**jsdom 测试**
`browser_ext/tests/*.test.js`，用 Node + jsdom 测扩展的 DOM 逻辑。

**检查点（checkpoint）**
每完成一个改造步骤后用 `git stash create` + `git update-ref` 保存的只读引用
（`refs/fetchdock/checkpoint-step-N`），不影响工作区，供回滚与对比。
