# FetchDock 2.0.1 installer verification

Windows x64，2026-10-30。本版使用 PyInstaller 6.22.3 和 Inno Setup 7.1.1，程序与原生宿主分别构建为 GUI 与控制台可执行文件。

## 已完成

- 安装程序真实静默安装到项目 `.publish/installed-test`，退出码 0。
- 不依赖系统 Python 启动已安装的 FetchDock.exe，真实 tkinter 主窗口初始化，隔离设置下的本机桥接就绪。
- FetchDockNative.exe 接收带长度前缀的二进制消息，拒绝非法 action，正确响应 launch。
- 安装包版宿主使用原生 EXE 注册 Chrome/Edge，清单路径与可执行文件匹配；测试结束恢复原有源代码版注册。
- 实际提交四个下载任务：普通 HTTP 文件 SHA-256 一致；HLS、AES-128 HLS、DASH 三种有效媒体下载并转封装，ffprobe 均识别到音频与视频轨。
- 捆绑 ffmpeg、ffprobe、yt-dlp 版本命令正常运行，扩展清单版本为 2.0.1。
- 隔离卸载退出码 0，应用 EXE 删除；测试 APPDATA 中的设置、下载和用户数据标记均保留。
- 本版源码扩展测试 42/42；Python 回归 24/24（包含 GUI 冷启动与打包路径测试），无跳过。

安装测试还发现并修复了多个 HLS 下载共用合并临时文件的竞争问题。现在每个任务使用独立临时文件，并有回归用例验证互不覆盖。

## 范围

真实的应用、原生通信、下载和安装/卸载均已执行。没有代用户在 Edge 安装扩展，真实网盘账号、验证码、风控与 DRM 不在本次验证中。安装包未签名。

测试数据和日志位于忽略的 `.publish`、`.hallmark` 目录，不包含在发布包或源码附件中。复现方法见 BUILD.md；格式范围详见[格式验证记录](../docs/FORMAT_VERIFICATION.md)。
