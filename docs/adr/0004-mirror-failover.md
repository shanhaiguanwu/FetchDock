# ADR-0004：探测失败后自动测速并推荐换源

- **状态**：已采纳
- **日期**：2026-12-07
- **决策者**：FetchDock 维护者
- **相关**：[ADR-0001](0001-zero-dependency.md)、[ADR-0002](0002-resume-identity.md)、[ADR-0003](0003-loopback-bridge.md)

## 背景

FetchDock 原有两条网络路径：直连，或用户在设置里手工填写的 HTTP 代理。下载源探测
失败时只能进入 `expired` / `error` 状态，由界面弹窗要求用户手工粘贴新地址
（`gui.py::_prompt_new_url`）。

国内网络环境下，不少下载源直连不可达或极慢，而同一资源往往存在可用的国内镜像。
2026-12-07 在本机实测：

| 上游 | 镜像 | 实测 |
| --- | --- | --- |
| `huggingface.co` | `hf-mirror.com` | 下载真实文件成功 |
| `github.com` release 归档 | `gh-proxy.com` | 完整拉取 10.9 MB / 3.49 s |

同时实测确认一批候选**不可用**，不得写入配置：清华 TUNA、中科大、北外（均返回
403 限流页）、`hub.fastgit.org` 与 `mirror.ghproxy.com`（域名已不存在）、
`gitclone.com`（502）、`kkgithub.com`（404）、`dockerpull.org`（404）、
`docker.1panel.live`（403）。完整清单见 [`../MIRROR_SOURCES.md`](../MIRROR_SOURCES.md)。

## 决策

### 1. 只在探测阶段失败时触发

仅 `DownloadTask._run()` 中 `_probe()` 抛出**连接类**失败时触发测速：DNS 失败、
连接超时、连接被重置、TLS 握手失败、5xx。

**分段下载中途失败不触发**：`_run_segments()` 返回 `error` 时任务可能已下载数 GB，
中断去测速会打断下载并造成弹窗风暴；分段失败已有 `MAX_RETRY=5` 的指数退避重试。

**过期类（401/403/404/410）不触发**：这类状态码表示链接失效或权限问题，换镜像
解决不了，且现有 `_handle_expiry()` 续链机制更对症。判定集中在
`mirror_source.is_connection_failure()`。

### 2. 换源即重下，不续传

镜像源的 `ETag` 由镜像站自行生成，与原站必然不同。按
[ADR-0002](0002-resume-identity.md) 的身份规则，`_check_identity()` 会因 ETag
不一致拒绝续传——这是**正确**的行为，**不为换源放宽**。

因此 `switch_source()` 先登记用户选择，等任务按队列顺序启动后再校验镜像。只有
镜像探测返回文件响应，才清理原分片并从头下载。校验失败会保留原地址和断点。
弹窗使用已恢复的断点进度；存在断点文件但字节数未知时会明确提示。
`replace_url()` 仍用于保留原分片的续传。

### 3. 只用内置域名映射表

只为已知存在镜像的域名提供映射，不做通用前缀猜测。**找不到映射就不测速、不弹窗**，
避免为不可能成功的猜测浪费测速时间。

自动测速只映射已知 HTTPS 文件路径。带签名或其他查询参数的地址，以及带认证或未知
附加请求头的任务会跳过；Hugging Face 的公开 `download=true` 参数可以保留。
已重定向的任务优先用保存的原始入口。换源探测和下载都使用自己的请求头。

包管理器镜像（PyPI/npm/Maven 等）不纳入映射：它们只服务各自客户端协议，对
「用户给的具体文件 URL」无效。真正能直接替换的只有域名映射与前缀反代。

### 4. 轻量测速，不复用 8 秒诊断模式

`tools/speed_test.py` 的 `DUR = 8.0` 面向人工诊断，逐项测速会阻塞数十秒。
`mirror_source.probe_quality()` 改为：连通性探测 5 s 超时 + 1.5 s 吞吐窗口，
候选并发执行，**总耗时约 2 秒**；候选集上限 4 个。

**探活与测速必须是两次请求**：探活用 `Range: bytes=0-0`（1 字节，只为确认连通并
测首字节延迟），测速另发 `Range: bytes=0-8388607`（8 MB 区间）。若用探活那次响应
测吞吐，1 字节 ÷ 0.001 秒下限会得到恒定的 1000 B/s，速度毫无区分度——这个缺陷由
实网验证发现，已补测试锁定（`test_speed_uses_separate_large_range_request`、
`test_speed_is_not_the_constant_one_byte_artifact`）。

沿用 `tools/speed_test.py` 的两条既有经验：直连必须用 `ProxyHandler({})` 绕过
环境变量代理；镜像站可能拒绝浏览器 UA，需备用 UA 重试（4xx 不重试，5xx 重试）。

### 5. 只在确有更优解时弹窗

满足以下任一条件才弹窗，否则静默保持原流程：

- 存在连通镜像且速度 ≥ 直连 × 1.3；
- 直连不可达而至少一个镜像可达。

### 6. 界面与持久化

- 失败弹窗展示各候选的「连通性 / 延迟 / 速度」，三个按钮：使用镜像（重下）、
  保持直连、取消。
- 弹窗使用异步回调，打开时队列和浏览器桥接继续处理。已恢复或取消的任务会丢弃旧的测速结果。
- 设置面板新增「镜像测速」页：自动测速开关、立即测速、清空结果、最近一次结果。
- 持久化到 `settings.json` 的 `mirror_autotest` 与 `mirror_last_result`，
  **仅保存最近一次**，且结果中不含任何用户链接、Cookie 或签名参数。

## 后果

### 正面

- 探测失败时用户不必手工找镜像；
- 网络质量可视化，用户能判断该用镜像还是直连；
- 不改动任何现有续传/身份校验逻辑，风险面小；
- 全部使用标准库，符合 [ADR-0001](0001-zero-dependency.md)。

### 负面

- 换源丢弃已下载进度，大文件代价明显；
- 映射表覆盖有限，多数网盘直链仍无镜像可用；
- 测速消耗额外流量（每源 1.5 s）；
- 镜像同步滞后，换源可能拿到旧版本文件。

### 缓解

- 弹窗显示已知的丢失字节数；只有未发现断点时才提示「换源无损失」；
- 无映射即不弹窗，不打扰；
- 同一任务只测速一次；自动测速可关闭；
- 弹窗文案提示「镜像文件可能比原站旧」。

## 明确不做

- 不在分段下载中途触发测速；
- 不为换源放宽 `_check_identity()` 的 ETag 校验；
- 不做通用镜像前缀猜测；
- 不为没有镜像的站点弹窗；
- 不引入第三方依赖。

## 实现

| 文件 | 内容 |
| --- | --- |
| `fetchdock/mirror_source.py` | 映射表、候选生成、轻量测速、排序与推荐决策 |
| `fetchdock/downloader.py` | `on_probe_failed` 钩子、`_notify_probe_failed()`、`switch_source()` |
| `fetchdock/gui.py` | 钩子接线、测速弹窗、设置页、结果渲染与持久化 |
| `tests/test_mirror_source.py` | 映射表与测速单元测试（38 项） |
| `tests/test_mirror_failover.py` | 触发时机与换源行为集成测试（19 项） |
| `tests/test_mirror_ui.py` | 界面层测试，含真实 GUI 启动（37 项） |

## 验证

2.0.10 基线与改动后全量对比，全部无退化：

| 检查 | 基线 | 改动后 |
| --- | --- | --- |
| `python -m unittest discover -s tests -p 'test_*.py'` | 184 | **278** |
| `npm test` | 78 | 78 |
| `python tests/segment_test.py` | 9 | 9 |
| `python tests/smoke_test.py` | 19 | 19 |

新增 94 项测试。实现过程中发现并修复三个真实缺陷：

1. **GUI 启动崩溃**：镜像状态在 `self._cfg` 赋值前就读取它，`DownloaderApp()`
   直接抛 `AttributeError`。由 `test_native_launches_gui_and_submits_download`
   捕获；已补充真实构造应用的测试，避免 `object.__new__` 绕过 `__init__` 造成盲区。
2. **`tk.Tk.__getattr__` 无限递归**：下载线程可能在界面建好之前调用
   `_auto_mirror_enabled()` / `_current_proxy()`，未初始化的 tk 实例会递归到栈溢出。
   改用 `self.__dict__.get()` 绕过。
3. **测速恒为 1000 B/s**：用探活的 1 字节响应测吞吐，速度毫无区分度，导致推荐
   决策失效。由实网验证发现，改为探活与测速两次请求，并补测试锁定。

实网验证（2026-12-07，HuggingFace 大文件）：

| 来源 | 连通 | 首字节延迟 | 吞吐 |
| --- | --- | --- | --- |
| `hf-mirror.com` | 是 | 1872 ms | 12.10 MB/s |
| 直连 | 是 | 896 ms | 9.25 MB/s |

镜像为直连的 1.31 倍，刚过 1.3 阈值，正确推荐镜像。小文件场景（`config.json`）
两源速度相同，不推荐、不弹窗，符合「无更优解不打扰用户」的设计。
