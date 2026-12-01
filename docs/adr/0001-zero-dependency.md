# ADR-0001：核心依赖与 Windows 发行边界

- **状态**：已采纳
- **决策日期**：2026-11-30
- **相关**：[ADR-0002](0002-resume-identity.md)、[ADR-0003](0003-loopback-bridge.md)

## 决策

普通 HTTP(S) 下载、并发调度、桌面界面和本机桥接以 Python 标准库为运行基础。Windows 发行包提供完整运行环境，以及常用媒体功能需要的附带组件。源码运行时，可按需要配置媒体依赖。

| 范围 | 实现或组件 |
| --- | --- |
| HTTP(S)、代理与重定向 | `urllib.request` |
| 多线程任务和分片 | `threading` 与 `queue` |
| 桌面界面和回环桥接 | `tkinter` 与 `http.server.ThreadingHTTPServer` |
| 更新检查与安装包校验 | `urllib.request`、`json` 与 `hashlib` |
| 2.0.7 Windows 发行包 | 内置 CPython、Tcl/Tk、`pycryptodome`、FFmpeg、ffprobe 与 yt-dlp。 |
| Windows 发行包的可选 TLS 后端 | 构建时锁定组件版本及 SHA-256。用户开启后从安装包离线安装，关闭后新请求使用标准库 TLS。 |
| 源码运行的可选 TLS 后端 | 在同一 Python 环境安装 `curl_cffi`，并通过界面显式开启。 |

## 取舍与验证

- 核心下载逻辑负责校验服务器返回的 Range、内容长度和可比较的 ETag。续传身份规则见 [ADR-0002](0002-resume-identity.md)。
- 新增运行依赖时，应记录启用条件、版本、分发方式及缺失依赖时的行为。Windows 发行组件见[第三方组件清单](../../release/THIRD_PARTY.md)。
- `test_tls_backend.py` 覆盖可选 TLS 后端的可用性判断与标准库回退。打包回归使用有效媒体检查发行包附带的媒体能力，见[项目验证说明](../VERIFICATION.md)。
