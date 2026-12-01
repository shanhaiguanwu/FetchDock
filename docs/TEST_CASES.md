# FetchDock 2.0.5 历史测试案例

本文档是 FetchDock 2.0.5 六项改进的**完整测试案例说明**：每项改进对应哪些测试、
每个测试验证什么行为、为什么必须验证、以及失败意味着什么。

- 用例总数：**244**（单元 149 + 分片 7 + 冒烟 19 + jsdom 60 + 构建检查 1 + 手工 8）
- 自动化命令和手工步骤分节列出。当前发行版的结果见[项目验证说明](VERIFICATION.md)。
- 此记录使用 Windows 11 和 CPython 3.13。TLS 回退用例模拟可选后端缺失的环境。

术语见 [`GLOSSARY.md`](GLOSSARY.md)，设计取舍见 [`adr/`](adr/)。

---

## 0. 如何运行

```powershell
# 全部 Python 单元测试（149 项）
python -m unittest tests.test_transfer tests.test_cloud_request tests.test_media tests.test_updater tests.test_refresh `
                   tests.test_filenames tests.test_bridge_control tests.test_layout tests.test_aria2_rpc `
                   tests.test_tls_backend tests.test_proxy_bypass

# 分片与写入布局专项（7 项）
python -m tests.segment_test

# 端到端冒烟（19 项，真实 HTTP + 真实下载 + 真实 GUI 子进程）
python -m tests.smoke_test

# 浏览器扩展（60 项，Node + jsdom）
npm test

# 云端适配器与本地依赖一致性
python tools/build_cloud.py --check
```

预期输出：

| 命令 | 预期 |
| --- | --- |
| `python -m unittest ...` | `Ran 149 tests` / `OK (skipped=1)` |
| `python -m tests.segment_test` | `Ran 7 tests` / `OK` |
| `python -m tests.smoke_test` | `合计 19 项：PASS 19 / FAIL 0` |
| `npm test` | `pass 60` / `fail 0` |
| `python tools/build_cloud.py --check` | `Bundled cloud adapter matches source and fixed local dependencies.` |

> 那 1 个 skip 是 `test_updater` 里依赖 GitHub 网络的分页用例，离线环境自动跳过，
> 不会误报失败。

---

## 1. 改进项一：文件名安全

**动机**：Windows 会静默丢弃文件名末尾的点和空格，保留设备名（`CON`、`NUL`）
会导致创建文件失败，超长名会被截断成不可打开的文件。这些都会让下载"成功"但
文件不可用。

**实现**：`downloader.py` 的 `sanitize_filename()` / `split_stem_ext()` /
`unique_filename()`；常量 `WINDOWS_RESERVED_NAMES`、`DOUBLE_EXT_RE`、
`MAX_FILENAME_LENGTH=200`。

**测试文件**：`test_filenames.py`（15 项）

| # | 用例 | 验证的行为 | 失败意味着 |
| --- | --- | --- | --- |
| 1 | `test_short_names_are_untouched` | 合法短名原样保留，不做多余改动 | 过度清洗会破坏正常文件名 |
| 2 | `test_illegal_characters_and_separators_become_underscores` | `<>:"/\|?*` 与控制字符替换为 `_` | 直接创建会失败 |
| 3 | `test_trailing_dots_and_spaces_are_stripped` | 末尾 `.` 与空格被剥除 | Windows 会静默改名，导致列表显示与实际不符 |
| 4 | `test_windows_reserved_device_names_get_prefix` | `CON`/`PRN`/`NUL`/`COM1`/`LPT9` 等加 `_` 前缀 | 创建文件抛 `OSError` |
| 5 | `test_dot_and_dotdot_are_rejected` | `.` 与 `..` 不作为文件名 | 会指向目录本身或上级目录 |
| 6 | `test_length_is_capped_keeping_extension` | 超 200 字符时截断主干、保留扩展名 | 截断掉扩展名后系统无法识别类型 |
| 7 | `test_double_extensions_are_kept_together` | `report.pdf.exe` 视为一个整体，不拆散 | 双扩展名是伪装可执行文件的常见手法 |
| 8 | `test_keeps_double_extension_together` | `archive.tar.gz` 不被误判为双扩展名 | 误判会破坏正常压缩包名 |
| 9 | `test_single_extension_and_dotfiles` | `.gitignore` 这类点文件保留原名 | 点文件被当成"无扩展名"而误改 |
| 10 | `test_url_path_is_decoded_and_sanitized` | URL 百分号编码先解码再清洗 | `%2F` 会被当成路径分隔符 |
| 11 | `test_content_disposition_wins_over_url` | `Content-Disposition` 优先于 URL 路径 | 服务器给的规范名被 URL 覆盖 |
| 12 | `test_fallback_when_nothing_usable` | 全部不可用时给默认名 | 空文件名导致创建失败 |
| 13 | `test_appends_counter_before_extension` | 重名时 `name (1).ext` 而非 `name.ext (1)` | 后者不再是可识别的类型 |
| 14 | `test_dotfile_counter_goes_before_extension` | `.gitignore` 重名为 `.gitignore (1)` | 计数位置错乱 |
| 15 | `test_sanitized_names_can_be_created` | 清洗结果能在真实文件系统上创建 | 纯字符串断言可能漏掉系统层拒绝 |

**关键判据**：第 15 项是"落地"测试——不只比较字符串，而是真的 `open()` 创建，
确保清洗结果对 Windows 文件系统合法。

---

## 2. 改进项二：桥接任务查询与控制

**动机**：原桥接只支持"投递任务"，扩展无法知道任务进度，用户必须切回桌面端。
补上 `GET /tasks`（脱敏快照）与 `POST /action`（暂停/继续/取消/打开），扩展
`resources` 页即可显示并控制任务。

**实现**：
- `browser_bridge.py`：新增 `GET /tasks`、`POST /action`、`_read_json()`
- `gui.py`：`_bridge_task_list()`（脱敏）、`_bridge_on_action()`（跨线程 + 超时）、
  `_process_bridge_actions()`、`_apply_bridge_action()`
- `browser_ext/background.js`：`listTasks` / `taskAction` 消息处理
- `browser_ext/resources.{html,js,css}`：任务面板

**测试文件**：`test_bridge_control.py`（11 项）+ `browser_ext/tests/tasks-panel.test.js`（8 项）
+ 冒烟「GUI 桥接任务控制」

| # | 用例 | 验证的行为 | 失败意味着 |
| --- | --- | --- | --- |
| 1 | `test_ping_advertises_bridge_version` | `/ping` 返回版本与能力标志 | 扩展无法判断兼容性 |
| 2 | `test_tasks_returns_snapshot_without_extra_fields` | 快照只含白名单字段 | 泄露 URL/Cookie |
| 3 | `test_tasks_is_read_only_and_rejects_post` | `POST /tasks` 返回 405 | 语义混乱 |
| 4 | `test_tasks_and_action_without_callbacks` | 宿主未注入回调时返回空/拒绝而非崩溃 | 桥接可独立启动 |
| 5 | `test_snapshot_host_exception_yields_empty_list` | 宿主抛异常时返回空列表 | 一个任务坏掉不该让整个面板报错 |
| 6 | `test_action_requires_valid_id_and_known_action` | ID 须匹配 `[0-9a-f]{6,32}`、动作须在白名单 | 注入非法 ID 或动作 |
| 7 | `test_action_rejects_non_json_and_bad_shapes` | 非 JSON、非对象、缺字段一律 400 | 畸形输入导致宿主崩溃 |
| 8 | `test_action_forwards_to_host_and_returns_its_result` | 结果原样透传 | 扩展无法得知成败原因 |
| 9 | `test_host_failure_is_reported_not_leaked` | 宿主异常 → 500 + `internal error` | 异常文本可能含凭据 |
| 10 | `test_host_header_must_be_loopback` | `Host` 非回环 → 403 | DNS 重绑定可绕过 |
| 11 | `test_cors_headers_only_for_extension_origin` | 仅扩展 Origin 回显 | 任意网页可读取响应 |
| 12 | 冒烟「GUI 桥接任务控制」 | ID 稳定、快照脱敏、状态机、`open` 拒绝未完成、重复暂停拒绝、未知 ID、超时降级 | 端到端不成立 |

**脱敏判据**（冒烟用例）：投递一个带 `?signature=S3CRET` 与 `Cookie: sid=SESS`
的任务，断言快照 JSON 中**不出现** `S3CRET`、`SESS`、`127.0.0.1` 三者。

**jsdom 用例**（8 项）：面板折叠状态、轮询间隔、`document.hidden` 时跳过、
状态文案映射、离线隐藏、错误展示、按钮点击发消息、DOM 结构。

---

## 3. 改进项三：预分配 + 偏移写入

**动机**：旧实现每个分片一个 `.part.N` 文件，完成后再按序拼接。拼接需要额外
一份完整文件大小的磁盘空间，且大文件拼接耗时长、中断后要重拼。改为预分配
单文件 + 按偏移直接写入后，**没有合并阶段**，只需一次 `os.replace`。

**实现**：`downloader.py` 的 `_data_path()` / `_preallocate()` /
`_restore_progress()` / `_persist_progress()` / `_migrate_legacy_parts()` /
`_finalize()`；元数据 `format: 3` + `downloaded` 进度表。

**测试文件**：`test_layout.py`（13 项）+ `segment_test.py`（7 项）+ `test_refresh.py`
的续传用例

| # | 用例 | 验证的行为 | 失败意味着 |
| --- | --- | --- | --- |
| 1 | `test_plan_preallocates_a_single_data_file_and_finalize_only_renames` | 预分配后文件大小 = 总长；`_finalize` 只调 `os.replace`，且**断言不发生任何拷贝** | 有拷贝就等于还有合并阶段 |
| 2 | `test_metadata_records_format_and_downloaded_map` | 元数据写 `format:3` 与 `downloaded` 表 | 断点进度丢失 |
| 3 | `test_resume_continues_from_recorded_offsets_not_file_size` | 续传从进度表的偏移开始，不从 0 也不从文件大小推断 | 重复下载已完成部分 |
| 4 | `test_restart_after_interrupted_write_resumes_from_real_progress` | 异常中断后重试从**实际写入数**续，而非区间起点 | 重复下载（曾出现过的真实 bug） |
| 5 | `test_progress_is_persisted_throttled_and_always_after_threads_exit` | 2 秒内节流、`force` 绕过、线程退出时必落盘 | 强杀后进度丢失 |
| 6 | `test_cancel_removes_data_file_after_worker_exits` | 取消后数据文件、元数据、旧分片全部清除 | 磁盘残留 |
| 7 | `test_cancel_keep_parts_preserves_data_for_later_resume` | `keep_parts=True` 时保留现场 | 关闭程序时丢失断点 |
| 8 | `test_cancel_interrupts_a_rate_limited_download_promptly` | 限速等待期间取消 < 1 秒返回 | 取消要等满配额窗口（曾为 3 秒+） |
| 9 | `test_degrade_wipes_data_and_restarts_single_thread` | 服务器忽略 Range 时清空污染数据、单线程重下 | 拼接出损坏文件 |
| 10 | `test_disk_space_precheck_blocks_before_any_file_is_created` | 空间不足时抛 `IOError` 且**不创建文件** | 创建到一半失败留下垃圾 |
| 11 | `test_disk_space_precheck_counts_only_remaining_bytes_on_resume` | 续传只要求剩余空间 | 大文件续传被误判空间不足 |
| 12 | `test_finalize_refuses_when_a_range_is_incomplete` | 区间未完成时拒绝收尾、保留数据 | 产出截断文件 |
| 13 | `test_finalize_rejects_size_mismatch` | 大小不符时拒绝收尾 | 产出损坏文件 |

**分片专项**（`segment_test.py`，7 项）：等分布局、未知大小单区间、动态拆分无
重叠写入、拆分后进度一致、旧分片迁移续传、限速、降级。

**旧版迁移判据**（`test_refresh` 的 `test_restart_renews_expired_url_and_restores_dynamic_tail`）：
构造 2.0.4 的真实现场（`.part.0/1/2` + 无 `downloaded` 字段的元数据），验证
迁移后请求集合恰为 `{bytes=0-0, bytes=128-575, bytes=583-1023}`——即已完成
字节不重下、拆分尾部正确接续。

**发现并修复的真实缺陷**（这些测试的直接产出）：

1. **异常中断进度丢失**：`except` 分支用了尝试前的 `done`（0），导致重试从区间
   起点重下。修复为在锁内重读 `_segment_downloaded`。
2. **磁盘预检被自身吞掉**：`raise IOError` 在 `try/except OSError: pass` 内，
   永远不生效。修复为把查询与判定分离。
3. **限速等待不可中断**：`time.sleep(wait)` 最长 1 秒不检查取消标志，导致
   `cancel()` 等 3 秒以上。修复为 `_pause_evt.wait(wait)`。
4. **旧分片迁移错位**：按 `zip(segments, parts)` 按位置配对，而动态拆分后区间
   顺序是 `[0, 2, 1]`，导致 `.part.1` 被搬到区间 2 的位置。修复为按区间序号对应。
5. **迁移晚于预分配**：预分配先创建了数据文件，迁移误判"已有数据"而删除旧分片，
   造成数据丢失。当前以已提交的进度为准，写入并同步数据、保存新断点后才清理旧分片。

---

## 4. 改进项四：aria2 兼容 RPC 入口

**动机**：aria2 生态有大量成熟前端（AriaNg 等）。提供兼容入口后，用户可以直接
用这些界面管理 FetchDock 的任务，无需为本项目写专门 UI。

**实现**：`aria2_rpc.py`（纯逻辑，可独立测试）+ `browser_bridge.py` 的
`POST /jsonrpc` 路由 + `gui.py` 的回调注入（`_rpc_service` / `_rpc_add_task` /
`_on_rpc`）。

**方法子集**：`aria2.getVersion`、`getGlobalOption`、`getGlobalStat`、
`addUri`、`tellActive`、`tellWaiting`、`tellStopped`、`tellStatus`、
`pause`、`unpause`、`remove`、`changeOption`、`changeGlobalOption`、
`purgeDownloadResult`、`system.multicall`、`system.listMethods`。

**测试文件**：`test_aria2_rpc.py`（18 项）+ 冒烟「aria2 兼容 RPC 入口」

| # | 用例 | 验证的行为 | 失败意味着 |
| --- | --- | --- | --- |
| 1 | `test_parse_target_rejects_traversal_and_absolute_paths` | `..`、`/etc/passwd`、`C:/x`、UNC、`\0` 全部拒绝 | 可写出下载目录外（**曾漏掉 `/etc/passwd`**） |
| 2 | `test_parse_target_accepts_relative_subfolders` | `sub/name.zip` → `(["sub"], "name.zip")` | 子目录功能不可用 |
| 3 | `test_parse_headers_merges_aria2_fields` | `header` 列表 + `user-agent`/`referer` 合并，大小写不重复 | 凭据丢失或重复 |
| 4 | `test_add_uri_params` | URL 须 `http(s)://`；options 非 dict 时按空处理 | 畸形输入崩溃 |
| 5 | `test_auth_is_required_when_secret_is_set` | 配置 secret 后无 token → 错误码 2 | 鉴权形同虚设 |
| 6 | `test_no_secret_means_open` | 未配置 secret 时不鉴权（同 aria2 默认） | 默认行为被破坏 |
| 7 | `test_version_options_and_stat` | 版本/全局选项/统计字段与 aria2 一致 | 前端无法渲染 |
| 8 | `test_tell_filters_by_status_and_shapes_like_aria2` | `active`/`waiting`/`stopped` 正确分组；长度字段为字符串；错误任务 `errorCode=1` | 前端显示错误 |
| 9 | `test_tell_status` | 单查成功/未知 GID/缺参数 | 前端崩溃 |
| 10 | `test_add_uri_returns_gid_and_passes_headers_and_target` | 返回 GID，headers/dir/out 正确传递 | 投递丢参数 |
| 11 | `test_pause_unpause_remove_map_to_bridge_actions` | 映射为 `pause`/`resume`/`cancel`；未知 GID 报错 | 控制失效 |
| 12 | `test_multicall_and_batch` | `system.multicall` 与 JSON-RPC 批量数组都正确处理，单个失败不影响其他 | 批量场景全挂 |
| 13 | `test_unknown_method_and_malformed_requests` | 未知方法 → 码 1；非 JSON → `-32700`；非对象 → `-32600`；params 非数组 → `-32602` | 错误码不符合规范 |
| 14 | `test_change_option_is_accepted_and_ignored` | 返回 `"OK"` | 前端初始化失败 |
| 15 | `test_http_status_mapping` | 成功 200、aria2 错误 400、方法不存在 500 | 前端按状态码判断出错 |
| 16 | `test_jsonrpc_is_routed_with_aria2_error_semantics` | 真实 HTTP 路由 + 错误语义 | 路由未接上 |
| 17 | `test_jsonrpc_rejects_wrong_content_type_and_host` | 非 JSON Content-Type → 415；非回环 Host → 403 | 绕过第 2 项的防护 |
| 18 | `test_jsonrpc_is_optional` | 未注入 `on_rpc` 时 404 | 强制依赖 |
| 19 | 冒烟「aria2 兼容 RPC 入口」 | GID 立即可查、真实落盘、完成态、暂停/继续/移除状态、无残留、鉴权、路径拒绝、批量、multicall、未知方法 | 端到端不成立 |

**GID 立即可查**（aria2 语义要求）：`addUri` 返回后立刻 `tellStatus` 必须能查到。
实现方式是在 `addUri` 时先登记一个占位对象（`_PendingTask`），主线程真正注册
任务时用同一 ID 替换。若任务被拒绝，占位会被清理，不会永久显示为 `waiting`。

**冒烟用例发现的真实缺陷**：

1. **HTTP 线程访问 Tk 变量**：`_rpc_service()` 在 HTTP 线程调
   `dir_var.get()` → `RuntimeError: main thread is not in main loop`。修复为
   主线程 tick 时缓存下载目录（`_bridge_default_dir`），HTTP 线程只读缓存。
2. **RPC 动作绕过主线程**：原直接调 `_apply_bridge_action`，与主线程状态机竞争。
   修复为走 `_bridge_on_action`（投递到主线程 + 超时）。

---

## 5. 改进项五：架构决策记录与术语表

**动机**：六项改进涉及若干"一旦落地就难以逆转"的决定（零依赖、续传身份、
监听地址）。不写下来，后续维护者会重复讨论，或在不知情的情况下破坏前提。

**交付物**：

| 文件 | 内容 |
| --- | --- |
| `docs/adr/0001-zero-dependency.md` | 标准库核心、Windows 发行组件和可选 TLS 后端 |
| `docs/adr/0002-resume-identity.md` | 为什么用 ETag + 长度、为什么不用 Last-Modified 或完整哈希、进度表设计 |
| `docs/adr/0003-loopback-bridge.md` | 六层防护、明确不做的事、与 aria2 入口的关系 |
| `docs/adr/README.md` | ADR 索引、什么该/不该写成 ADR、编号规则 |
| `docs/GLOSSARY.md` | 分 9 组约 50 个术语 |

**验证方式**：文档类交付物无自动化测试，采用**一致性核对**（见第 7 节手工案例）：

- 可选 TLS 后端缺失的判断 ↔ `test_tls_backend.py::test_available_reports_false_without_the_package`
- ADR-0002 的 ETag 判定 ↔ `test_refresh.py::test_manual_replacement_rejects_same_size_different_etag`
- ADR-0003 的六层防护 ↔ `test_bridge_control.py` 与 `test_aria2_rpc.py` 的
  Host/CORS/Content-Type/脱敏用例
- GLOSSARY 的术语 ↔ 代码中的实际命名（`_segments`、`_segment_downloaded`、
  `_bridge_ids`、`_bridge_tasks`、`DATA_SUFFIX`、`META_VERSION` 等）

---

## 6. 改进项六：可选 TLS 指纹后端

**动机**：`urllib` 的 TLS 指纹固定，部分站点（Cloudflare 等）据此直接返回
拦截页。提供可选的 `curl_cffi` 后端，并让拦截页被识别为"可解释的提示"而不是
莫名的 403。

**实现**：`tls_backend.py`（独立模块，顶层不 import curl_cffi）+ `http_open()`
接入 + `AntiBotBlockedError` + GUI 开关。

**测试文件**：`test_tls_backend.py`（27 项）

| 组 | 用例 | 验证的行为 |
| --- | --- | --- |
| 状态 | `test_defaults_are_off` | 默认关闭 |
| 状态 | `test_enable_fails_when_dependency_is_missing` | 依赖缺失时启用被拒且保持关闭 |
| 状态 | `test_enable_succeeds_when_dependency_is_present` | 依赖存在时可启用 |
| 状态 | `test_impersonate_whitelist` | 指纹白名单，非法值不生效 |
| 状态 | `test_available_reports_false_without_the_package` | 本机未安装时返回 `False` 不抛异常 |
| 状态 | `test_open_request_refuses_when_disabled` | 未启用时拒绝调用 |
| 适配 | `test_adapter_exposes_the_urllib_surface` | `status`/`headers`（大小写不敏感）/`read(amt)`/`geturl`/`close` 与 urllib 一致；读尽后返回空字节 |
| 适配 | `test_adapter_supports_context_manager` | 支持 `with` 并关闭 |
| 适配 | `test_adapter_survives_headers_without_items` | headers 为 None 时不崩 |
| 拦截 | `test_cloudflare_challenge_page_is_detected` | 挑战页被识别 |
| 拦截 | `test_plain_403_is_not_mistaken_for_a_challenge` | 普通防盗链 403 不误判 |
| 拦截 | `test_rate_limit_status_counts_as_block` | 429 算拦截 |
| 拦截 | `test_success_status_is_never_a_block` | 2xx 永不误判（即使正文含关键词） |
| 拦截 | `test_hint_text_reflects_installation_state` | 三种状态的提示文案不同 |
| 回退 | `test_default_path_is_unchanged_when_backend_is_off` | 关闭时走 urllib，**断言 curl_cffi 绝不被调用** |
| 回退 | `test_enabled_backend_is_used` | 启用时走后端并传递 timeout/proxy |
| 回退 | `test_backend_failure_falls_back_to_urllib` | 后端失败静默回退 |
| 回退 | `test_non_backend_errors_are_not_swallowed` | 非后端错误必须冒泡（否则真 bug 被吞） |
| 注入 | `test_request_is_translated_with_headers_and_impersonation` | method/url/headers/timeout/impersonate/proxies 正确翻译 |
| 注入 | `test_direct_proxy_sends_empty_proxy_map` | `direct` → 空代理表 |
| 注入 | `test_no_proxy_omits_the_proxies_argument` | 无代理时不传该参数 |
| 注入 | `test_post_body_is_forwarded` | POST body 传递 |
| 注入 | `test_library_exception_becomes_backend_unavailable` | 库异常转为可回退的专用异常 |
| 注入 | `test_end_to_end_through_http_open` | 经 `http_open` 端到端可用 |
| 探测 | `test_block_page_becomes_a_typed_error_with_a_hint` | 拦截页 → `AntiBotBlockedError`，消息含"反爬"与"curl_cffi" |
| 探测 | `test_plain_403_keeps_the_original_error` | 普通 403 保持原异常 |
| 探测 | `test_block_detection_does_not_apply_to_2xx` | 2xx 照常解析 |

**核心判据**（零依赖约束的可验证形式）：

- `test_default_path_is_unchanged_when_backend_is_off` 断言 `open_request` **不会
  被调用**——保证默认路径与改造前完全一致；
- `test_non_backend_errors_are_not_swallowed` 断言只有 `TlsBackendUnavailable`
  才触发回退，其他异常照常抛出——避免"回退"掩盖真实缺陷；
- 整个 149 项单元测试在**未安装 curl_cffi** 的解释器上通过——这是零依赖约束
  最直接的证据。

**手工验证**（GUI 开关，见第 7 节 M3）：未安装依赖时勾选开关，勾选框自动
回退、状态栏显示 `未安装 curl_cffi：pip install curl_cffi 后可启用`、
`settings.json` 里 `tls_impersonate` 保持 `false`。

---

## 6.5 额外修复：回环地址代理绕过

**发现方式**：验证"测试在任何环境都稳定"时，把 `HTTP_PROXY` 设成一个不可用的
地址，冒烟测试 12 项真实下载全部失败。

**根因**：`urllib.request.proxy_bypass("127.0.0.1")` 返回 `False`，即标准库
**不会**自动绕过回环地址。用户配置系统代理后，本地测试服务、内网 NAS、局域网
镜像的下载全部走代理并失败。

**这不是测试问题**，而是真实用户场景的缺陷：配置公司代理或代理软件的用户会遇到，
且错误信息完全无法指向原因。

**修复**：`http_open()` 新增 `is_loopback_or_private(url)`，对回环与内网地址
自动改用空代理表直连；外部地址行为不变；用户显式传 `proxy=` 时不覆盖。

**测试文件**：`test_proxy_bypass.py`（9 项）

| # | 用例 | 验证的行为 |
| --- | --- | --- |
| 1 | `test_loopback_hosts` | `127.0.0.1`/`127.5.6.7`/`localhost`/`*.localhost`/`[::1]` 全部识别 |
| 2 | `test_private_networks` | `10/8`、`172.16/12`、`192.168/16`、`169.254/16` 识别 |
| 3 | `test_public_addresses_are_not_private` | `8.8.8.8`、`172.32.x`、`192.169.x` 不误判 |
| 4 | `test_malformed_urls_are_not_private` | 空串、非 URL、`file://` 不误判 |
| 5 | `test_loopback_uses_a_direct_opener` | 回环走空代理表 opener，**不走**会读环境变量的 `urlopen` |
| 6 | `test_private_address_uses_a_direct_opener` | 内网同上 |
| 7 | `test_public_address_still_follows_environment` | 外部地址仍走 `urlopen`（环境变量代理保留） |
| 8 | `test_explicit_proxy_is_respected_for_loopback` | 用户显式指定代理时不覆盖 |
| 9 | `test_direct_is_unchanged` | `proxy="direct"` 行为不变 |

**环境级验证**（冒烟测试 17）：

```
HTTP_PROXY=http://127.0.0.1:9 python -m tests.smoke_test
# 修复前：合计 19 项：PASS 7 / FAIL 12
# 修复后：合计 19 项：PASS 19 / FAIL 0
```

该用例同时验证三件事：`proxy="direct"` 可下载、回环地址自动直连、外部地址仍
受环境变量代理影响（证明陷阱本身有效，不是测试失效）。

---

## 7. 手工验证案例

自动化无法覆盖的界面与集成行为，按下列步骤人工确认。每项记录"预期"与
"实际"。

| 编号 | 场景 | 步骤 | 预期 |
| --- | --- | --- | --- |
| M1 | 扩展任务面板 | 1. 启动桌面端 2. 加载扩展 3. 打开 `resources.html` 4. 投递一个任务 | 面板显示任务名/状态/进度，每 2 秒刷新；切到后台标签页时暂停轮询 |
| M2 | 面板控制 | 在 M1 基础上点"暂停"→"继续"→"取消" | 桌面端状态同步变化；取消后任务从列表消失 |
| M3 | TLS 开关（未装依赖） | 设置里勾选"TLS 指纹伪装" | 勾选框自动取消，状态栏提示需 `pip install curl_cffi`，`settings.json` 中为 `false` |
| M4 | TLS 开关（已装依赖） | `pip install curl_cffi` 后重启并勾选 | 状态栏显示"已启用（指纹：chrome）"；重启后开关保持勾选 |
| M5 | AriaNg 接入 | 1. 启动桌面端 2. AriaNg 添加 RPC `http://127.0.0.1:16788/jsonrpc` 3. 添加一个下载 | AriaNg 显示任务并随桌面端进度更新；暂停/继续/删除生效 |
| M6 | 旧版断点迁移 | 用 2.0.4 下载一个大文件到中途，强杀；换 2.0.5 恢复 | 日志出现"检测到旧版分片，正在迁移到单文件布局…"；完成后文件哈希正确；`.part.N` 已清理 |
| M7 | 大文件无合并 | 下载一个 2 GB 文件，观察磁盘占用 | 峰值占用约为文件大小 + 少量元数据，**不是**两倍；完成后瞬间变最终名 |
| M8 | 反爬提示 | 下载一个被 Cloudflare 拦截的链接 | 日志给出"疑似启用反爬拦截"与安装/启用建议，而不是裸 403 |

---

## 8. 回归与稳定性

### 8.1 全量回归基线

| 阶段 | 单元 | 分片 | 冒烟 | jsdom | 构建检查 |
| --- | --- | --- | --- | --- | --- |
| 改造前基线 | 56 | 7 | 17 | 52 | OK |
| 步骤 1–2 后 | 82 | 7 | 18 | 60 | OK |
| 步骤 3 后 | 94 | 7 | 18 | 60 | OK |
| 步骤 4 后 | 113 | 7 | 19 | 60 | OK |
| 步骤 5–6 后 | 140 | 7 | 19 | 60 | OK |
| **代理修复后（最终）** | **149** | **7** | **19** | **60** | **OK** |

### 8.2 稳定性验证

桥接相关用例（`test_bridge_control` + `test_aria2_rpc`）涉及真实端口与线程，
曾出现偶发失败。已通过两处加固消除：

1. `setUp` 后轮询 `/ping` 直到服务真正可连（`start()` 返回时 accept 线程可能
   尚未就绪）；
2. `tearDown` 中 `stop()` 后 `join(5)` 等 accept 线程退出，避免与下一个用例交错。

加固后连续运行 5 次，5/5 通过。

### 8.3 已知的非失败输出

- `已为当前用户注册浏览器启动器，无需管理员权限。` —— `native_host` 安装测试的
  正常副作用，会修改当前用户的注册表项。
- `1 skipped` —— `test_updater` 的 GitHub 分页用例在离线环境自动跳过。

---

## 9. 覆盖矩阵：改进项 ↔ 测试

| 改进项 | 单元 | 分片 | 冒烟 | jsdom | 手工 |
| --- | --- | --- | --- | --- | --- |
| 一 文件名安全 | `test_filenames` (15) | — | — | — | — |
| 二 桥接查询控制 | `test_bridge_control` (11) | — | 测试 17 | `tasks-panel` (8) | M1, M2 |
| 三 预分配偏移写入 | `test_layout` (13)、`test_refresh` 部分 | 全部 7 | 测试 1–6 间接 | — | M6, M7 |
| 四 aria2 RPC | `test_aria2_rpc` (18) | — | 测试 19 | — | M5 |
| 五 ADR + 术语表 | 一致性核对（见 5 节） | — | — | — | — |
| 六 TLS 指纹后端 | `test_tls_backend` (27) | — | — | — | M3, M4, M8 |
| 附加 代理绕过 | `test_proxy_bypass` (9) | — | 测试 17 | — | — |

---

## 10. 复现失败时的排查顺序

若某用例失败，按下列顺序定位：

1. **是否装了第三方包**：`pip list` 应无 `curl_cffi`/`requests` 等。装了
   `curl_cffi` 会让 `tls_backend.available()` 变 `True`，但
   `test_available_reports_false_without_the_package` 只断言返回 `bool`，
   不会因此失败；真正会变的是 M3/M4 的手工结果。
2. **是否有残留任务文件**：`test_layout`/`test_refresh` 用临时目录，正常不会
   互相污染；若手工跑过 GUI 后立刻跑测试，检查 `%APPDATA%/tdm_downloader/`。
3. **端口占用**：桥接默认 16788，被占用时会顺延。测试用 `port=0` 由系统分配，
   不受影响。
4. **Tk 环境**：GUI 冒烟在子进程中跑，需要能创建 Tk 窗口。无桌面会话时
   `HAS_TK` 为假，相关用例标 SKIP 而非 FAIL。
5. **Python 版本**：要求 3.10+（用到 `match` 之外的现代语法与 `shutil.disk_usage`）。

---

## 相关文档

- [`GLOSSARY.md`](GLOSSARY.md) — 术语表
- [`adr/`](adr/) — 架构决策记录
- [`../README.md`](../README.md) — 用户文档（含可选依赖说明）
- [`实现与验证结果.md`](实现与验证结果.md) — 本次改造的实现与验证记录
