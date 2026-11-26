# Windows x64 release build

1. 使用带 tkinter 的 Python 3.13 x64，安装 `requirements.txt` 和 `release/requirements-build.txt`，开发测试另运行 `npm ci`。
2. 将官方 ffmpeg、ffprobe、yt-dlp 放入项目 `bin/`，并附入 `FFmpeg-LICENSE.txt`、`yt-dlp-LICENSE.txt`、`yt-dlp-THIRD_PARTY_LICENSES.txt`。本次使用 FFmpeg 9.0.2 Gyan Essentials 与 yt-dlp 2026.10.26，来源见 THIRD_PARTY.md。
3. 安装官方 Inno Setup 7.1.1 x64。默认构建脚本在 `.publish/tools/InnoSetup/ISCC.exe` 查找编译器，也可通过 `-Iscc` 指定。
4. 执行 `release/build.ps1 -Python 完整的python.exe路径 -Iscc 完整的ISCC.exe路径`。

安装包和便携 ZIP 生成到 `.publish/artifacts/`。PyInstaller 生成单一目录中的 GUI 和控制台原生宿主，二者共享依赖；安装程序按当前用户安装，不需要管理员权限。

编译包测试：执行 `python release/test_package.py .publish/dist/FetchDock 有效媒体样本目录`。媒体样本可先运行 `node format_test.cjs` 生成，位于 `.hallmark/formats-*/media/`。测试使用隔离用户设置，临时注册原生宿主后恢复原注册，不读取真实账号。实际安装/卸载测试请使用独立 Windows 账户或虚拟机，避免覆盖正式安装的同 AppId 卸载注册。

验证安装后的应用界面时，可使用 `/VERYSILENT /VERIFYINSTALL=1 /DIR="独立测试目录"` 安装同一套程序文件。此模式跳过开始菜单快捷方式、浏览器宿主和 Windows 卸载项的注册。

版本统一维护于 `app_version.py`、`package.json`、`package-lock.json` 与 `browser_ext/manifest.json`，构建脚本会验证一致性。自动更新的认证、校验、空闲交接、失败重试保护见 `python -m unittest test_updater`；扩展重载策略见 `node --test browser_ext/tests/auto-update.test.js`。私有更新凭据只在桌面端使用，不随发布包分发。

发布时额外提供独立扩展 ZIP、`git archive` 生成的对应应用源码 ZIP 和 SHA256SUMS.txt。只上传白名单发布文件，不打包 `.native-host`、下载文件、用户设置、Cookie、构建工具或 node_modules。

`release/publish.py` 使用环境令牌或 Git 凭据助手中已有的 GitHub 凭据，在内存中完成认证；先建立草稿、上传并验证每个附件大小和 SHA-256，再发布。不会覆盖已有正式发布，也不会将 FetchDock 设置为这个多项目仓库的全局 latest。
