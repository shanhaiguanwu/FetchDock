# FetchDock 2.0.1 Windows x64

运行安装程序后，从开始菜单启动 FetchDock。已包含 Python、tkinter、加密 HLS 依赖、ffmpeg、ffprobe 和 yt-dlp，无需另装 Python 或 Node.js。

## 浏览器扩展

1. 在 Edge 打开 `edge://extensions/`，开启开发人员模式，加载安装目录下的 `browser_ext` 文件夹。默认位置为 `%LOCALAPPDATA%\Programs\FetchDock\browser_ext`。停用旧的 FetchDock 扩展或独立 LinkSwift 用户脚本，避免重复运行。
2. 打开扩展选项，复制“安装包版启动器命令”，在 PowerShell 执行。如果自定义了安装目录，请替换命令中的程序路径。此步骤为当前用户注册本机通信宿主，无需管理员权限。
3. 重新加载扩展并刷新原网页，点击“启动 / 连接下载器”，确认“下载器已就绪”。
4. 对文件链接右键选择“多线程下载器 → 下载此链接”，或抓取本页资源后勾选发送。Hugging Face 文件预览链接会转换为真实下载地址。

浏览器扩展需要用户手动加载，安装程序不会修改浏览器安全设置。安装路径变化后需重新注册启动器。

## 数据与卸载

设置和未完成任务仍位于 `%APPDATA%\tdm_downloader`，卸载不会删除任务和下载文件。恢复文件可能包含带令牌链接或请求头，请勿公开分享。卸载只移除指向本安装目录的原生宿主注册，不删除其他安装的注册。

## 许可证与源码

应用采用 AGPL-3.0-or-later，详见 LICENSE 和 ATTRIBUTION.md。浏览器扩展中的第三方许可见 browser_ext/THIRD_PARTY.md。视频工具许可和来源见 bin/ 与 THIRD_PARTY.md。

对应源码及构建脚本随 GitHub 的 FetchDock-v2.0.1 发布提供：
https://github.com/shanhaiguanwu/Codex_workspace/releases/tag/FetchDock-v2.0.1

此安装包没有代码签名证书；请通过发布页的 SHA-256 清单核对文件来源。
