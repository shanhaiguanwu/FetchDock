# FetchDock 模块架构

本文记录桌面端下载核心与界面模块的拆分边界、兼容入口和自动化护栏。

## 分层与目录

### 下载核心 `fetchdock/download/`

| 模块 | 职责 |
| --- | --- |
| `errors.py` | 下载异常、过期分类与描述 |
| `filenames.py` | 文件名清洗、推断与重名处理 |
| `net.py` | URL 校验、HTTP 请求入口、本地/内网代理绕过 |
| `refresh.py` | 续链命令与续链回调执行 |
| `checkpoint.py` | 断点元数据、进度恢复、旧分片记录与清理 |
| `probe.py` | 资源探测、响应身份校验、浏览器回接校验 |
| `segments.py` | 区间规划、预分配、旧分片迁移、动态拆分 |
| `worker.py` | 分片调度、重试下载、进度持久化、限速 |
| `lifecycle.py` | 任务启动、暂停、继续、取消与状态切换 |
| `flow.py` | 主下载流程、镜像切换、续链处理与最终收尾 |

`fetchdock/downloader.py` 保留 `DownloadTask` 编排与统计接口，同时作为兼容门面：

- 继续导出 `http_open`、文件名函数、错误类型、续链函数与检查点常量；
- 对外提供 `attempt_token`、`has_parts`、`prepare_for_restart`、`persistence_snapshot`、`restore_transfer_mode` 等受控公开接口，供界面层安全读取或调整任务状态；
- 保留 `_plan`、`_preallocate`、`_run_segments`、`_download_segment`、`_run`、`_handle_expiry`、`_finalize` 等同名转发方法；
- 转发时显式传入 `http_open`、`CHUNK_SIZE`、`MIN_SPLIT_SIZE`、`MAX_RETRY`、`EXPIRY_MAX_ATTEMPTS`、`open` 等依赖，保证原有导入和 monkeypatch 目标继续生效。

### 桌面界面 `fetchdock/ui/`

| 模块 | 职责 |
| --- | --- |
| `sidebar.py` | 侧边栏构建、导航行、收起动画 |
| `queue_page.py` | 队列页、统计卡片、新建/详情卡片、日志区与紧凑高度适配 |
| `queue_interactions.py` | 队列筛选、拖拽排序、行操作、选中同步 |
| `detail_panel.py` | 详情进度、诊断面板、提示气泡、文件位置操作 |
| `task_queue.py` | 任务创建/恢复/持久化、并行限制、暂停继续、换址、取消删除、目录设置 |
| `bridge_coordinator.py` | 浏览器桥接、扩展任务流、aria2 RPC、TLS 开关 |
| `mirror_panel.py` | 镜像测速提示、手动测速、过期换址 |
| `proxy_settings.py` | 代理下拉选择器、后台本机代理识别、自定义代理输入与生效提示 |
| `update_controller.py` | 更新检查、后台下载、自动安装协调与令牌保存 |
| `presenter.py` | `_tick` 主循环、统计/详情/分段/日志刷新 |
| `common.py` | 取消状态、徽章样式、下载限制与占位任务 |
| `theme_tokens.py`、`shapes.py`、`widgets.py`、`dialogs.py` | 主题令牌、形状与进度绘制、ttk 样式应用、对话框与标题栏 |

`fetchdock/gui.py` 保留 `DownloaderApp` 组合根、窗口生命周期、更新与设置入口，并对已拆出的方法保留同名转发；`fetchdock/ui_theme.py` 作为主题兼容门面重新导出原有公开名称。`fetchdock/ui/` 内部只从 `theme_tokens`、`shapes`、`widgets`、`dialogs` 取主题实现，不再反向导入 `ui_theme` 门面。

`fetchdock/paths.py` 的 `detect_ffmpeg()` 优先查找 `APP_ROOT/bin`，再回退到系统 PATH。HLS、DASH 与视频下载共用它。`fetchdock/task_factory.py` 提供 `detect_kind()` 与 `build_task()`，命令行和桌面队列都通过它创建任务；`fetchdock.gui.detect_kind` 继续指向同一实现，界面仍把该函数作为参数传入。`fetchdock/proxy_detect.py`（本机代理与系统/环境代理识别）和 `fetchdock/checkpoint_scanner.py`（断点任务优先级扫描）均仅依赖标准库且不导入界面模块，供下载域与界面层安全复用。

## 兼容约定

- 外部代码与测试继续从 `fetchdock.downloader`、`fetchdock.gui`、`fetchdock.ui_theme` 导入既有名称。
- 对 `fetchdock.downloader` 的常量与函数 patch、对 `DownloadTask` 方法的 patch 继续有效。
- 对 `fetchdock.gui` 的 `load_config`、`save_config`、`load_tasks`、`save_tasks`、`show_message`、`ask_yes_no`、`detect_kind`、`APP_DATA_DIR` 等 patch 继续有效：界面模块通过转发参数调用这些全局入口。
- 下载核心不得反向依赖界面模块；界面模块只通过 `DownloadTask` 与下载门面交互。

## 自动化护栏

`tests/test_architecture.py` 检查这些边界：

1. 大文件行数预算，按当前基线向上取整到 50 行，避免模块继续膨胀：
   - `gui.py` ≤ 1200、`downloader.py` ≤ 500、`ui_theme.py` ≤ 80、`task_factory.py` ≤ 100；
   - `hls_downloader.py` ≤ 500、`dash_downloader.py` ≤ 550、`video_downloader.py` ≤ 350；
   - `ui/__init__.py` ≤ 50、`ui/bridge_coordinator.py` ≤ 600、`ui/common.py` ≤ 50、`ui/detail_panel.py` ≤ 300、`ui/dialogs.py` ≤ 150、`ui/mirror_panel.py` ≤ 300、`ui/presenter.py` ≤ 250、`ui/proxy_settings.py` ≤ 350、`ui/queue_interactions.py` ≤ 350、`ui/queue_page.py` ≤ 500、`ui/shapes.py` ≤ 150、`ui/sidebar.py` ≤ 250、`ui/task_queue.py` ≤ 650、`ui/theme_tokens.py` ≤ 150、`ui/update_controller.py` ≤ 250、`ui/widgets.py` ≤ 500。
2. 下载域不导入 `gui`、`ui`、`ui_theme` 等界面模块。范围包括 `fetchdock/download/`、`downloader.py`、`hls_downloader.py`、`dash_downloader.py`、`video_downloader.py` 和 `task_factory.py`。检查看完整模块路径，因此 `import fetchdock.gui` 与 `from fetchdock.ui import ...` 也会被拒绝。
3. `fetchdock/ui/*.py` 不反向导入顶层门面 `ui_theme`（含 `from ..ui_theme`、`import fetchdock.ui_theme` 与 `from fetchdock import ui_theme`）。
4. `downloader`、`gui`、`ui_theme` 三个兼容门面保留既有公开导出名称，`DownloadTask` 保留受控公开接口（并由 `tests/test_ui_task_access.py` 约束界面层不得直接触碰其私有字段）。

这些检查随 `python -m unittest discover` 一起运行。
