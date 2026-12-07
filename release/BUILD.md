# 构建与发布 Windows x64 版

## 准备环境

1. 使用带 tkinter 的 Python 3.13 x64。安装打包与媒体解密依赖 `python -m pip install -r requirements.txt -r release/requirements-build.txt`，运行扩展测试时再执行 `npm ci`。构建时按 `release/requirements-tls-win-x64.txt` 校验并打包 Windows x64 TLS 组件。首次启用时，安装版会离线安装该组件。
2. 将 `ffmpeg.exe`、`ffprobe.exe`、`yt-dlp.exe`、`FFmpeg-LICENSE.txt`、`yt-dlp-LICENSE.txt` 和 `yt-dlp-THIRD_PARTY_LICENSES.txt` 放入 `bin/`。2.0.7 使用 FFmpeg 9.0.2 Gyan Essentials 与 yt-dlp 2026.10.26，来源见[第三方组件清单](THIRD_PARTY.md)。
3. 安装 Inno Setup 7.1.1 x64。构建脚本默认从 `.publish/tools/InnoSetup/ISCC.exe` 读取编译器，也可以通过 `-Iscc` 指定实际路径。
4. 在仓库根目录运行 `./release/build.ps1 -Python (Get-Command python).Source -Iscc '<ISCC.exe 的完整路径>'`。

安装包和便携 ZIP 生成到 `.publish/artifacts/`。PyInstaller 生成单一目录中的 GUI 和控制台原生宿主，二者共享依赖；安装程序按当前用户安装，不需要管理员权限。

将当前用户的 `FETCHDOCK_SIGNING_THUMBPRINT` 环境变量设为 `Cert:\CurrentUser\My` 中受信任的代码签名证书指纹后，每次构建都会在生成安装包和便携 ZIP 之前签名并验证 `FetchDock.exe`。未配置该变量时，构建生成未签名的程序。

## 测试打包结果

执行 `node tests/format_test.cjs` 生成媒体样本，终端输出对应的 `.hallmark/formats-*/` 目录。执行 `python release/test_package.py .publish/dist/FetchDock <媒体样本目录>`，将第二个路径换成该次运行的 `media/` 路径。测试使用隔离用户设置和本机 HTTP 服务，临时注册原生宿主后恢复原注册。需要验证正式安装或卸载注册时，使用独立 Windows 账户或虚拟机。

验证安装后的应用界面时，可使用 `/VERYSILENT /VERIFYINSTALL=1 /DIR="独立测试目录"` 安装同一套程序文件。此模式跳过开始菜单快捷方式、浏览器宿主和 Windows 卸载项的注册。

版本写在 `fetchdock/app_version.py`、`package.json`、`package-lock.json` 与 `browser_ext/manifest.json` 中，构建脚本会验证一致性。安装器构建参数采用同一版本，`release/FetchDock.iss` 也保留对应的默认版本。运行 `python -m unittest tests.test_updater` 验证桌面更新，运行 `node --test browser_ext/tests/auto-update.test.js` 验证扩展重载。

## 生成发行附件

在已用于构建和测试的发布提交上，从仓库根目录运行以下 PowerShell 命令。源码与配套扩展 ZIP 只包含该提交的跟踪文件。

```powershell
$version = (Get-Content -LiteralPath package.json -Raw | ConvertFrom-Json).version
$artifacts = (Resolve-Path -LiteralPath .publish/artifacts).Path
$head = (git rev-parse HEAD).Trim()
$prefix = "FetchDock-$version"
$extension = Join-Path $artifacts "$prefix-browser-extension.zip"
$source = Join-Path $artifacts "$prefix-source.zip"

git archive --format=zip "--output=$extension" ($head + ':browser_ext')
if ($LASTEXITCODE) { throw '打包配套扩展失败' }
git archive --format=zip --prefix=FetchDock/ "--output=$source" $head
if ($LASTEXITCODE) { throw '打包源码失败' }
if ('manifest.json' -notin (tar.exe -tf $extension)) { throw '配套扩展 ZIP 缺少 manifest.json' }
if ('FetchDock/release/build.ps1' -notin (tar.exe -tf $source)) { throw '源码 ZIP 缺少构建脚本' }

$files = @("$prefix-windows-x64-setup.exe", "$prefix-windows-x64-portable.zip",
           "$prefix-browser-extension.zip", "$prefix-source.zip")
$lines = foreach ($file in $files) {
    $hash = (Get-FileHash -LiteralPath (Join-Path $artifacts $file) -Algorithm SHA256).Hash.ToLowerInvariant()
    "$hash  $file"
}
[IO.File]::WriteAllLines((Join-Path $artifacts 'SHA256SUMS.txt'), [string[]]$lines, [Text.Encoding]::ASCII)
```

检查发行说明 `release/RELEASE-<版本>.md`，再运行 `python release/publish.py`。发布后使用公开下载链接检查安装包，并按[安装说明](INSTALL.md#核对安装包)核对 SHA-256。

纯浏览器版单独构建。在项目根目录运行 `powershell -File release/build-browser-only.ps1`，ZIP 输出到 `.publish/artifacts/`。用 `python release/publish.py --browser-only` 发布到独立的浏览器版标签，SHA-256 会写入发行说明。

`release/publish.py` 使用环境令牌或 Git 凭据助手中的 GitHub 凭据，在内存中完成认证。脚本先创建草稿，上传并核对每个附件的大小和 SHA-256，再将桌面正式版本设为独立仓库的 Latest。已有正式版本受脚本保护。
