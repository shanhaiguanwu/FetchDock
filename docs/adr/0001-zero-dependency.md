# ADR-0001：默认零第三方依赖

- **状态**：已采纳
- **日期**：2026-11-30
- **决策者**：FetchDock 维护者
- **相关**：[ADR-0002](0002-resume-identity.md)、[ADR-0003](0003-loopback-bridge.md)

## 背景

FetchDock 是一个 Windows 桌面下载器，以「下载即用」为产品前提：用户从
GitHub Releases 拿到一个 Inno Setup 安装包或免安装目录，双击即可运行，不需要
Python 环境、不需要 pip、不需要联网拉依赖。

参照项目 Ghost-Downloader-3 采用 PySide6 + asyncio/uvloop + `wreq`（TLS 指纹库）
的技术栈。这套栈在功能上更强（原生 TLS 指纹、更完善的异步 IO），但代价是：

- 分发体积从约 12 MB 增长到 80 MB 以上（PySide6 运行时）；
- 首启需要 Qt 插件初始化，冷启动明显变慢；
- 每个依赖都可能引入与目标 Windows 版本、Python 版本、CPU 架构的兼容矩阵；
- 供应链风险：任意一个间接依赖被投毒，都会影响所有用户；
- 打包脚本（PyInstaller）需要为每个依赖写 hook，维护成本随依赖数量线性增长。

## 决策

**默认发行版不引入任何第三方运行时依赖**，只使用 CPython 标准库：

| 能力 | 标准库实现 |
| --- | --- |
| HTTP/HTTPS 下载 | `urllib.request`（含 Range、代理、Cookie、重定向） |
| 多线程分片 | `threading` + `queue` |
| 图形界面 | `tkinter`（CPython 自带） |
| 本地桥接服务 | `http.server.ThreadingHTTPServer` |
| 哈希校验 | `hashlib` |
| 版本比较 / 更新 | `urllib` + `json` + `zipfile` |

可选能力（如 AES 解密媒体、TLS 指纹）通过**显式可选依赖**提供，默认关闭且不打包：

- `pycryptodome`：仅在用户下载需要 AES-128 解密的媒体时按需提示安装；
- `curl_cffi`：仅在用户显式启用「TLS 指纹伪装」时导入（见
  [ADR-0001 附注](#附注可选依赖的边界)）。

## 后果

### 正面

- 安装包小、冷启动快、无依赖冲突；
- 任意 Windows 10/11 + 官方 CPython 都能直接跑，测试矩阵小；
- 供应链攻击面仅限 CPython 自身与 PyInstaller（仅打包期）；
- 贡献者 `git clone` 后无需创建虚拟环境即可跑全部测试。

### 负面

- 需要自己实现 HTTP 细节：Range 校验、ETag 比对、重定向续链、代理握手，
  这些在 `requests`/`httpx` 里是现成的；
- 没有原生 TLS 指纹，面对 Cloudflare 等反爬会失败（见第 6 步的可选后端）；
- `urllib` 的 API 较底层，代码量比 `requests` 多约 30%；
- `tkinter` 的控件能力弱于 Qt，复杂界面需要手写 canvas 与主题。

### 约束

以下规则由本 ADR 确立，修改需要新的 ADR：

1. 任何 `import` 不得指向标准库之外的模块，除非位于 `try/except ImportError`
   且被显式开关控制；
2. 新增可选依赖必须在 `README.md` 的「可选依赖」一节列出，并说明未安装时的
   降级行为；
3. CI 的默认测试路径必须在**未安装任何第三方包**的解释器上通过。

## 附注：可选依赖的边界

可选依赖不是「零依赖」的例外，而是**用户显式选择的能力**。判定标准：

- 默认发行包不含它 → 允许；
- 缺失时功能降级但程序仍能启动并完成普通下载 → 允许；
- 缺失时程序无法启动或普通下载失败 → 不允许，属于硬依赖。

`curl_cffi` 属于第一类：未安装时 `http_open()` 退回 `urllib`，界面在检测到
Cloudflare 拦截时给出「安装 curl_cffi 并启用 TLS 指纹」的提示，而不是报错退出。
