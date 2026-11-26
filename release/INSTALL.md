# FetchDock 2.0.4 Windows x64

## 选择下载包

- **普通安装版**：运行安装 EXE，或先解压安装 ZIP 再运行其中的 EXE。安装后从开始菜单启动。默认安装路径为 `D:\Program Files\FetchDock`，升级时沿用既有安装目录。
- **便携版**：把整个 ZIP 解压到一个文件夹，双击其中的 `FetchDock.exe`。保留同目录的依赖和 `browser_ext`。
- **独立浏览器扩展 ZIP**：解压后可以直接加载该扩展目录，使用下方步骤连接已安装或已解压的桌面程序。

两种桌面包均含 Python、tkinter、加密 HLS 依赖、ffmpeg、ffprobe 和 yt-dlp，无需另装 Python 或 Node.js。[已发布版本](https://github.com/shanhaiguanwu/Codex_workspace/releases) · [2.0.2 公开下载与校验](https://github.com/shanhaiguanwu/shanhaiguanwu.github.io/releases/tag/FetchDock-v2.0.2)

## 浏览器扩展

1. 安装时勾选想使用的浏览器。安装器会列出检测到的 Microsoft Edge 和 Google Chrome，可同时勾选或跳过。
2. 在完成页点击“复制文件夹路径”，然后点“完成”。浏览器打开扩展管理页后，开启开发人员模式，点击“加载解压缩的扩展”。把复制的路径粘贴到文件夹选择窗口的地址栏，按回车，再点“选择文件夹”。应选择**整个 `browser_ext` 文件夹**，`manifest.json` 只是用来确认选对了目录。已加载同一目录时点“重新加载”。停用重复的旧扩展或独立 LinkSwift 用户脚本。
3. 打开扩展选项，开启“自动接管浏览器下载”并授予下载权限。之后从网页正常点击下载即可。也可继续使用右键下载、页面资源抓取和网盘推送。

在支持的网盘页面勾选文件后，可在空白处右键，选择“多线程下载器 → 推送选中的网盘文件”。

自动接管限于扩展确认是 HTTP(S) GET、且 FetchDock 验证文件响应后已接收的普通文件下载。登录后才能下载的地址、安装程序、浏览器标记的风险下载、不支持的类型和提交失败的任务由浏览器继续处理。

安装程序为当前用户注册本机通信宿主，浏览器扩展由用户首次加载。静默更新期间，安装程序会保留浏览器选择，无需重新打开扩展管理页。便携版可在其目录执行 `FetchDockNative.exe --install` 注册两个浏览器，也可以追加 `--browser edge` 或 `--browser chrome` 注册其中一个。

## 自动更新

桌面程序启动 15 秒后检查更新，运行中每 6 小时检查一次；也可以点击底部“检查更新”。使用私有仓库时，可复用本机已有的 GitHub Git 登录凭据；没有 Git 凭据时，在“更新凭据”中输入仅限 `shanhaiguanwu/Codex_workspace`、Contents 只读权限的细粒度令牌。不要把令牌放进扩展或聊天。令牌由 Windows DPAPI 按当前用户加密保存在用户配置目录。

更新包缓存在当前安装目录的 `.updates`，通过大小与 SHA-256 校验后等待下载队列空闲，再保存任务、退出、原目录静默安装并重启。安装失败会停止该版本的自动重试，可查看 `.updates/install.log` 后点击“检查更新”重试。

从不支持自动重载的旧版升级时，需手动重新加载扩展一次。之后扩展每分钟检查安装目录中的版本，确认新桌面程序已就绪且版本一致后自动重载。请始终加载同一个安装目录。已打开的网页可能需要刷新才能使用新的页面脚本。桌面程序运行期间检查更新。

## 数据与卸载

设置和未完成任务仍位于 `%APPDATA%\tdm_downloader`，同一 Windows 用户的两个版本共用此目录，复制便携程序文件夹时不会带走这些数据。普通版卸载会保留任务和下载文件。恢复文件可能包含带令牌链接或请求头，请勿公开分享。卸载只移除指向本安装目录的原生宿主注册，不删除其他安装的注册。

## 许可证与源码

应用采用 AGPL-3.0-or-later，详见 LICENSE 和 ATTRIBUTION.md。浏览器扩展中的第三方许可见 browser_ext/THIRD_PARTY.md。视频工具许可和来源见 bin/ 与 THIRD_PARTY.md。

对应源码和构建脚本位于项目的 FetchDock 目录。已发布版本见 [GitHub Releases](https://github.com/shanhaiguanwu/Codex_workspace/releases)。

此安装包没有代码签名证书；请通过发布页的 SHA-256 清单核对文件来源。
