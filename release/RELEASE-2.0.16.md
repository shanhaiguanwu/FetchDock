# FetchDock 2.0.16 · Windows x64

- 完成模块化重构第一阶段，将下载核心拆分为 `fetchdock/download/` 子模块（错误处理、文件名、网络/续链、探测校验、断点恢复、分片规划、工作线程与生命周期），并将桌面界面拆分为 `fetchdock/ui/` 子模块与独立配置/格式/设置页模块。[PR #23](https://github.com/shanhaiguanwu/FetchDock/pull/23)
- 消除 `ui -> ui_theme` 循环依赖、去重 FFmpeg 与多协议任务工厂逻辑，清理门面导入并加固模块架构护栏检查。
- 抽离 `UpdateController` 独立管理自动更新流程，收敛 `DownloadTask` 公开接口，降低桌面主窗口与下载内核之间的耦合。
- 修复浏览器桥接预检的 patch 语义及多协议下载器（HLS/DASH）去重与启动门控复位一致性问题。
- 新增百余项子模块单元测试，覆盖下载子模块、UI 组件、更新控制器与架构约束。

已有安装可通过侧边栏「版本」→「检查更新」升级，也可运行 Windows x64 安装包并选择原安装目录。便携版请完整解压后运行 `FetchDock.exe`。使用浏览器取链时，可加载安装目录中的配套扩展或下载本页的扩展 ZIP。

安装包、便携包、配套扩展和源码的 SHA-256 校验值见本页的 `SHA256SUMS.txt`。
