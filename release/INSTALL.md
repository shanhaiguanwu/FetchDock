# FetchDock 2.0.16 Windows x64

## 安装与升级

从 [Windows x64 2.0.16 发布页](https://github.com/shanhaiguanwu/FetchDock/releases/tag/FetchDock-v2.0.16) 下载 `FetchDock-2.0.16-windows-x64-setup.exe`。安装程序默认使用 `D:\Program Files\FetchDock`，也可以在向导中选择目录。安装完成后，从开始菜单启动 FetchDock。Windows 发行包内置 Python、tkinter、AES-128 HLS 解密依赖、FFmpeg、ffprobe 和 yt-dlp。

覆盖升级时，先退出 FetchDock，再选择原安装目录。便携版使用 `windows-x64-portable.zip`，完整解压后直接运行 `FetchDock.exe`。手动升级便携版时，退出旧程序后将新版便携 ZIP 解压到单独目录，再运行其中的 `FetchDock.exe`。

### 核对安装包

从同一发布页下载 `SHA256SUMS.txt`。在两个文件所在的目录中执行以下 PowerShell 命令。输出 `SHA-256 一致` 表示校验通过。

```powershell
$file = 'FetchDock-2.0.16-windows-x64-setup.exe'
$line = @(Get-Content -LiteralPath 'SHA256SUMS.txt' | Where-Object { ($_ -split '\s+', 2)[1] -eq $file })
if ($line.Count -ne 1) { throw '校验清单中找不到唯一的安装包条目' }
$expected = ($line[0] -split '\s+', 2)[0]
$actual = (Get-FileHash -LiteralPath $file -Algorithm SHA256).Hash
if ($actual -ne $expected) { throw 'SHA-256 不一致' }
'SHA-256 一致'
```

## 浏览器扩展

1. 安装器会自动检测本机已安装的 Google Chrome 和 Microsoft Edge 并**默认勾选**（也可按需取消或只选其一）。
2. 在完成页点击“复制文件夹路径”，然后点“完成”。浏览器打开扩展管理页后：
   - **Google Chrome**（`chrome://extensions/`）：开启“开发者模式”，点击“加载已解压的扩展程序”；
   - **Microsoft Edge**（`edge://extensions/`）：开启“开发人员模式”，点击“加载解压缩的扩展”。
   把复制的路径粘贴到文件夹选择窗口的地址栏，按回车，再点“选择文件夹”。应选择**整个 `browser_ext` 文件夹**，`manifest.json` 只是用来确认选对了目录。已加载同一目录时点“重新加载”。停用重复的旧扩展或独立 LinkSwift 用户脚本。
3. 打开扩展选项，开启“自动接管浏览器下载”并授予下载权限。之后从网页正常点击下载即可。也可继续使用右键下载、页面资源抓取和网盘推送。

自动接管限于扩展确认是 HTTP(S) GET、且 FetchDock 验证文件响应后已接收的普通文件下载。登录后才能下载的地址、安装程序、浏览器标记的风险下载、不支持的类型和提交失败的任务由浏览器继续处理。

安装程序为当前用户注册本机通信宿主，首次加载扩展由用户在浏览器中完成。扩展内置固定公钥，未打包加载时在任意安装路径下扩展 ID 均保持稳定；后续可在 FetchDock 桌面端「浏览器增强」页自检 Chrome / Edge 注册状态，或一键修复启动器、复制/打开扩展目录。静默更新沿用安装时的浏览器选择。便携版、源码版以及手动加载配套扩展 ZIP 的注册步骤见[桌面配套扩展说明](https://github.com/shanhaiguanwu/FetchDock/blob/main/browser_ext/安装说明.md)。

## 自动更新

桌面程序启动 15 秒后检查更新，运行中每 6 小时检查一次。也可打开「帮助 → 检查更新」，在版本页手动检查。更新器优先匿名访问公开 Release。

从 2.0.7 起，桌面版从 `shanhaiguanwu/FetchDock` 检查更新。2.0.6 及更早的安装包继续访问 `shanhaiguanwu/Codex_workspace`。手动下载最新安装包覆盖安装即可切换更新来源。

需要凭据时，更新器可复用本机已有的 GitHub Git 登录凭据。也可以在「更新凭据」中输入仅限更新源仓库、Contents 只读权限的细粒度令牌，Windows DPAPI 会在本机加密保存。

更新包缓存在当前程序目录的 `.updates`。通过大小与 SHA-256 校验后，桌面程序等待下载队列空闲，再保存任务并退出。随后安装 EXE 在同一目录执行静默安装并重启程序。自动安装失败时，该版本的自动重试会停止。可查看 `.updates/install.log`，然后点击「检查更新」手动重试。

桌面配套扩展的自动重载适用于始终加载同一安装目录中 `browser_ext` 的用户。扩展每分钟检查目录中的版本和桌面程序状态，两者版本匹配后自动重载。从旧版扩展升级时，在扩展管理页手动重新加载一次，再刷新需要使用扩展的网页。

## 数据与卸载

设置和未完成任务位于 `%APPDATA%\tdm_downloader`。卸载后，设置、任务和已下载文件仍可在原路径找到。恢复文件可包含带令牌的链接或请求头，请在分享前移除凭据。卸载会清理指向该安装目录的原生宿主注册。

## 许可证与源码

应用采用 AGPL-3.0-or-later，详见 LICENSE 和 ATTRIBUTION.md。浏览器扩展中的第三方许可见 browser_ext/THIRD_PARTY.md。视频工具许可和来源见 bin/ 与 THIRD_PARTY.md。

此仓库包含对应源码和构建脚本。已发布版本见 [GitHub Releases](https://github.com/shanhaiguanwu/FetchDock/releases)。

发行包的许可证明细见[第三方组件清单](THIRD_PARTY.md)。使用发布页的 SHA-256 清单核对安装包。
