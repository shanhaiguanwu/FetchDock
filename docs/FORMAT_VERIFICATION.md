# 2026-10-30 全格式下载验证记录

环境为 Windows、Python 3.13.3、Node.js、jsdom 26.1.0、FFmpeg/ffprobe 9.0.2、yt-dlp 2026.10.26 和 pycryptodome 4.2.0。当前发行版的验收范围见[项目验证说明](https://github.com/shanhaiguanwu/FetchDock/blob/main/docs/VERIFICATION.md)。

## 结论

项目 `browser_ext/shared.js` 声明的 **83 种格式全部完成页面识别和实际下载验证**。扩展后台实际传输代码向隔离的真实 tkinter 下载器提交 87 项任务，拆包为 **50 + 37**；再加独立 yt-dlp 下载，**88/88 检查通过**。

这不是仅检查文件扩展名或模拟后台返回成功：普通文件逐项校验下载前后的 SHA-256；流媒体使用 FFmpeg 生成的有效音视频，下载完成后由 ffprobe 验证同时存在音频轨和视频轨。

## 全部格式清单

| 类别 | 数量 | 逐项测试的扩展名 | 识别／实际下载 |
| --- | ---: | --- | --- |
| 视频文件 | 15 | mp4、webm、mkv、mov、avi、flv、m4v、3gp、ts、m2ts、wmv、mpg、mpeg、rmvb、f4v | 全部通过 |
| 音频文件 | 10 | mp3、m4a、aac、flac、wav、ogg、opus、wma、ape、mka | 全部通过 |
| 流媒体清单 | 2 | m3u8、mpd | 全部通过，实际分片下载与转封装 |
| 压缩包／镜像 | 10 | zip、rar、7z、tar、gz、bz2、xz、iso、cab、tgz | 全部通过 |
| 文档／字幕 | 15 | pdf、epub、mobi、azw3、doc、docx、xls、xlsx、ppt、pptx、txt、csv、md、srt、ass | 全部通过 |
| 安装包 | 10 | exe、msi、apk、ipa、dmg、pkg、deb、rpm、appx、appimage | 全部通过 |
| 模型文件 | 11 | safetensors、gguf、onnx、pt、pth、ckpt、bin、h5、pb、tflite、mlmodel | 全部通过 |
| 图片 | 10 | png、jpg、jpeg、gif、webp、svg、avif、bmp、ico、tiff | 全部通过，普通页面使用 img 路径 |

每种格式还测试了大写后缀、查询参数与片段的分类，并在 Hugging Face 文件列表固件中逐项测试 `/blob/` 到 `/resolve/` 的转换；83 种均能识别为文件并去重。

## 下载检查的组成

| 路径 | 数量 | 检查方式 | 结果 |
| --- | ---: | --- | --- |
| 83 种中的普通 HTTP 文件 | 81 | 扩展扫描 → 后台 → 真实 GUI → 本机 Range HTTP 服务，逐项 SHA-256 | 81/81 |
| 普通 HLS | 1 | 有效 MPEG-TS 分片下载、转封装，ffprobe 检查音视频轨 | 通过 |
| DASH | 1 | 有效 MPD、Representation 级模板、带补零编号的分片、音视频合并 | 通过 |
| AES-128 HLS | 1 | 实际密钥请求、分片解密与转封装 | 通过 |
| HLS 主播放列表 | 1 | 选择变体清单后下载转封装 | 通过 |
| JSON 配置 | 1 | 实际 HTTP 保存与 SHA-256 | 通过 |
| 无扩展名 LICENSE | 1 | 实际 HTTP 保存与 SHA-256 | 通过 |
| yt-dlp 视频页面 | 1 | 实际 yt-dlp 下载及最终文件路径、ffprobe 音视频轨检查 | 通过 |
| **合计** | **88** | **83 项 SHA-256 + 5 项有效媒体检查** | **88/88** |

## 本轮发现并修复的问题

1. DASH 忽略 Representation 自带的 SegmentTemplate，导致合法 MPD 被误判为没有分片模板。
2. DASH 丢失 `$Number%05d$` 的补零格式，且忽略 startNumber。
3. DASH 的 `$Time$` 时间线没有按各段实际时长推进；按时长估计分片数时也漏掉最后一个不完整分片。
4. 视频站识别按整个 URL 子串匹配，文件名或查询字符串中出现 `qq.com` 等文字会把普通文件误送到 yt-dlp；现按真实域名匹配。
5. GUI 与 CLI 遇到没有查询参数、只有 `#fragment` 的 HLS/DASH 链接时未识别流类型。
6. yt-dlp 的 Destination 日志出现时文件可能尚未生成，导致下载完成但 final_path 为空；现使用 after_move 阶段的最终路径输出。

这些问题均有针对性回归测试，在修复前复现失败，修复后通过。没有添加第三方依赖。

## 其他回归结果

- 扩展逻辑与 DOM 测试：**42/42**，无跳过。
- Python 协议、分片与媒体回归：**21/21**，启用真实 GUI 冷启动用例，无跳过。
- 原有完整冒烟测试：**17/17**，退出码 0，临时目录已清理。

## 复现与原始结果

在项目目录运行：

```powershell
$env:FETCHDOCK_TEST_PYTHON = (Get-Command python).Source
node tests/format_test.cjs
```

命令会打印本次运行的目录，逐项结果保存在其中的 `results.json`。有效媒体、下载输出和隔离设置也位于该目录。`.hallmark/` 是本地测试输出目录。

脚本动态读取声明的格式表，生成本机 HTTP 测试服务和隔离 GUI，再运行真实扩展传输代码。浏览器专属 API 用测试替身提供，未操作实际 Edge 页面。

## 验证边界与使用

- 81 种普通文件使用带各自扩展名的确定性二进制样本，验证下载器原样保存；不验证 PDF 阅读器、压缩软件、模型运行时或每一种媒体编码能否打开这些样本。HTTP 下载不要求理解文件内部格式。
- HLS/DASH 与 yt-dlp 使用有效媒体，但不代表覆盖所有清单变体、DRM 或全部视频网站。真实账号、风控与网站变化未在本轮验证。
- 本轮不下载实际大模型权重，也不覆盖所有超大文件、磁盘空间不足等场景；续传、Range、代理与过期续链由原有冒烟测试补充。
- 修复后的 Python 模块需要重启 FetchDock 才生效；之前的扩展修复仍需在 Edge 重新加载扩展，并刷新原网页。
