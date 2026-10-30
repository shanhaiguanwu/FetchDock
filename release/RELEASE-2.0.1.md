Windows x64 安装包版，包含 Python/tkinter、加密 HLS 依赖、ffmpeg、ffprobe、yt-dlp 和浏览器扩展，无需另装 Python 或 Node.js。

下载 `FetchDock-2.0.1-windows-x64-setup.exe` 安装；便携使用选择 `portable.zip`。单独更新扩展使用 `browser-extension.zip`。各附件 SHA-256 见 `SHA256SUMS.txt`，对应应用源码和构建脚本见 `source.zip` 与本标签。

本版修复资源页空节点报错、Hugging Face 文件预览地址转换和配置文件漏识别、网络资源缓存漏项、DASH 分片模板/编号/时间线、视频站域名误判、yt-dlp 最终路径、并发 HLS 合并临时文件冲突，以及打包后原生消息宿主启动。

验证：83 种格式、88 项实际下载矩阵通过；扩展测试 42 项；Python 回归 24 项；原有下载冒烟 17 项。安装包另验证安装/卸载、实际打包 GUI、原生消息协议与注册，以及 HTTP/HLS/AES-HLS/DASH 下载和捆绑工具运行。普通文件矩阵验证原样下载，不代表文件内容解析；未逐站验收真实账号或 DRM。

扩展需手动加载安装目录下的 `browser_ext`，再在扩展选项复制“安装包版启动器命令”注册。更新后重新加载扩展、刷新原网页。安装说明和第三方许可随包提供。

安装包未进行代码签名。卸载保留下载文件及 `%APPDATA%/tdm_downloader` 用户任务数据。
