# ADR-0003：桥接服务只监听回环地址，且只接受本扩展

- **状态**：已采纳
- **日期**：2026-11-30
- **决策者**：FetchDock 维护者
- **相关**：[ADR-0001](0001-zero-dependency.md)、[ADR-0002](0002-resume-identity.md)

## 背景

浏览器扩展需要把下载任务交给桌面端。可选的通信方式：

| 方式 | 优点 | 缺点 |
| --- | --- | --- |
| Native Messaging | 无端口、由浏览器拉起进程 | 需要写注册表、安装时需管理员权限或写用户级注册表；调试困难；Firefox/Chrome 清单不同 |
| 本地 HTTP 服务 | 简单、可调试、跨浏览器 | 任何本机程序都能访问；端口可能被占用 |
| WebSocket | 可推送 | 仍需先有 HTTP 握手；额外实现成本 |
| 自定义协议 | 无端口 | 需要注册系统协议，用户会看到确认弹窗 |

本项目选择**本地 HTTP 服务**（`browser_bridge.py`），因为它零依赖、易调试，
且同一套代码可服务扩展、命令行脚本和 aria2 兼容前端（见第 4 步）。代价是必须
自行解决「谁可以访问」的问题。

威胁模型：

1. **本机其他程序**（含恶意软件）扫描端口并投递任务或读取任务列表；
2. **网页**通过 `fetch("http://127.0.0.1:16788/add")` 发起跨域请求（DNS 重绑定
   或直接构造）；
3. **局域网其他主机**访问（如果监听 `0.0.0.0`）；
4. 恶意网页通过 `<img>`/`<form>` 等**简单请求**绕过 CORS 预检直接 POST。

## 决策

采用**四层防护**，缺一不可：

### 1. 只监听回环地址

```python
self._server = ThreadingHTTPServer((host, port), Handler)   # host 默认 "127.0.0.1"
```

`host` 参数存在是为了测试，生产路径固定为 `127.0.0.1`。不提供 `0.0.0.0` 选项
——如果将来需要，必须新增 ADR 并加入鉴权。

### 2. 校验 `Host` 头（防 DNS 重绑定）

```python
allowed = {"127.0.0.1:%d" % port, "localhost:%d" % port}
if (self.headers.get("Host") or "") not in allowed:
    self._send_json(403, {...}); return
```

DNS 重绑定攻击依赖「域名解析到 127.0.0.1，但浏览器仍发送原域名作为 Host」。
固定校验 Host 直接阻断这一类。

### 3. 严格 CORS 白名单（防网页直连）

```python
origin = self.headers.get("Origin")
if origin and not (origin.startswith("chrome-extension://") or
                   origin.startswith("moz-extension://") or
                   origin.startswith("safari-web-extension://")):
    self._send_json(403, {...}); return
self.send_header("Access-Control-Allow-Origin", origin or "null")
```

- 无 `Origin` 头的请求（本机脚本、`curl`）**允许**——它们不受同源策略约束，
  拦截它们没有安全收益，反而妨碍调试；
- 有 `Origin` 且不是扩展 → 403；
- 不回显 `*`，避免任意网页读取响应。

### 4. 只接受 `application/json` 的 POST

```python
if ctype != "application/json":
    self._send_json(415, {...}); return
```

网页可以用 `<form enctype="text/plain">` 或 `fetch(..., {mode:"no-cors"})` 发出
**简单请求**（不触发预检）。强制 JSON Content-Type 后，浏览器必须先发预检
（`OPTIONS`），而预检会被第 3 层的 Origin 校验拦下。

### 5. 扩展侧再加一道门

扩展的 `background.js` 在处理 `listTasks`/`taskAction` 前校验：

```js
sender.id === chrome.runtime.id && sender.url.startsWith(chrome.runtime.getURL(""))
```

即：只有**本扩展自己的页面**（resources 页）能调用这两个消息，网页注入的
content script 无法调用。这防止恶意页面通过 `postMessage` 间接驱动扩展。

### 6. 任务快照脱敏

`GET /tasks` 返回的字段经过白名单过滤，**不含** `url`、`headers`、`Cookie`：

```python
{"id", "name", "state", "kind", "dir", "downloaded", "total",
 "progress", "speed", "eta", "error"}
```

原因是任务 URL 常含签名参数（`?signature=...`）与防盗链 token，泄露即等于
泄露下载权限。`test_bridge_control.py` 有断言确保这些字段不出现。

## 后果

### 正面

- 恶意网页无法通过浏览器向本地下载器投递任务；
- 局域网不可达；
- 调试友好：`curl http://127.0.0.1:16788/ping` 即可验证存活；
- 同一入口同时服务扩展、aria2 前端与脚本，减少重复实现。

### 负面

- **本机恶意程序仍可访问**：回环地址上的 HTTP 没有进程级鉴权，任何本地进程都能
  投递任务。缓解：任务快照脱敏、投递只写文件不执行代码、下载目录限制在用户
  指定目录内（路径校验拒绝 `..` 与绝对路径）；
- 端口冲突：默认 16788 被占用时依次尝试后续端口，扩展需通过 `/ping` 探测；
- CORS 白名单需要随新浏览器扩展协议更新（Safari 的
  `safari-web-extension://` 已加入）。

### 明确不做的事

- **不做端口随机化**：扩展需要知道端口，随机化会让配置复杂化且不提升安全性
  （本机扫描成本极低）；
- **不做共享密钥鉴权**：会破坏「安装即用」，且密钥需要存到扩展 storage，
  仍可被本机程序读取；
- **不做 HTTPS**：自签证书需要用户信任，成本高于收益；
- **不自动启动下载器**：扩展检测到离线时只提示用户手动启动，避免网页通过扩展
  间接拉起本地进程。

## 与 aria2 兼容入口的关系

`POST /jsonrpc` 复用回环 Host 校验。未配置网页来源时，允许原生客户端与扩展发起请求。
网页接入需要同时配置 `rpc_origin` 和 `rpc_secret`。CORS 仅向完全匹配的来源开放
`/jsonrpc`，服务端会在处理前拒绝其余网页来源的写请求。

网页客户端使用 aria2 的 `token:` 鉴权。配置令牌后，所有客户端的任务查询和操作都
需要令牌，`system.multicall` 中的各个子请求分别鉴权。

## 测试

`test_bridge_control.py`、`test_aria2_rpc.py` 覆盖：Host 校验、CORS 白名单、
Content-Type 强制、快照脱敏、动作白名单、未知 ID、超时、鉴权、路径穿越拒绝。
`smoke_test.py` 的「GUI 桥接任务控制」与「aria2 兼容 RPC 入口」两项做端到端
验证（真实 HTTP + 真实下载）。
