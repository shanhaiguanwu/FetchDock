# FetchDock 2.0.2 Windows x64

## 选择下载包

- **普通安装版**：运行安装 EXE，或先解压安装 ZIP 再运行其中的 EXE。安装后从开始菜单启动。默认安装路径为 `%LOCALAPPDATA%\Programs\FetchDock`。
- **便携版**：把整个 ZIP 解压到一个文件夹，双击其中的 `FetchDock.exe`。保留同目录的依赖和 `browser_ext`。
- **独立浏览器扩展 ZIP**：解压后可以直接加载该扩展目录，使用下方步骤连接已安装或已解压的桌面程序。

两种桌面包均含 Python、tkinter、加密 HLS 依赖、ffmpeg、ffprobe 和 yt-dlp，无需另装 Python 或 Node.js。[公开下载与校验](https://github.com/shanhaiguanwu/shanhaiguanwu.github.io/releases/tag/FetchDock-v2.0.2)

## 浏览器扩展

1. 在 Edge 打开 `edge://extensions/`，或在 Chrome 打开 `chrome://extensions/`。开启开发人员模式，选择「加载解压缩的扩展」，指向程序目录里的 `browser_ext`，或独立扩展 ZIP 解压后含 `manifest.json` 的目录。停用旧的 FetchDock 扩展或独立 LinkSwift 用户脚本，避免重复运行。
2. 打开扩展选项，复制“安装包版启动器命令”，在 PowerShell 执行。如果使用便携版或自定义安装目录，将命令里的路径替换为实际的 `FetchDockNative.exe` 完整路径。此步骤为当前用户注册本机通信宿主，无需管理员权限。
3. 重新加载扩展并刷新原网页，点击“启动 / 连接下载器”，确认“下载器已就绪”。
4. 对文件链接右键选择“多线程下载器 → 下载此链接”，或抓取本页资源后勾选发送。Hugging Face 文件预览链接会转换为真实下载地址。

浏览器扩展需要用户手动加载，安装程序不会修改浏览器安全设置。安装路径变化后需重新注册启动器。

## 数据与卸载

设置和未完成任务仍位于 `%APPDATA%\tdm_downloader`，同一 Windows 用户的两个版本共用此目录，复制便携程序文件夹时不会带走这些数据。普通版卸载会保留任务和下载文件。恢复文件可能包含带令牌链接或请求头，请勿公开分享。卸载只移除指向本安装目录的原生宿主注册，不删除其他安装的注册。

## 许可证与源码

应用采用 AGPL-3.0-or-later，详见 LICENSE 和 ATTRIBUTION.md。浏览器扩展中的第三方许可见 browser_ext/THIRD_PARTY.md。视频工具许可和来源见 bin/ 与 THIRD_PARTY.md。

对应源码及构建脚本见[公开 Release 的源码 ZIP](https://github.com/shanhaiguanwu/shanhaiguanwu.github.io/releases/tag/FetchDock-v2.0.2)。

此安装包没有代码签名证书；请通过发布页的 SHA-256 清单核对文件来源。
