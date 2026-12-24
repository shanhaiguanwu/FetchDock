# Product

<!-- impeccable:product-schema 1 -->

## Platform

web

## Users

Windows 桌面用户：需要把网盘页面、论坛附件、模型与镜像站上的文件交给本机下载器的人。典型场景是浏览器里选中文件、推送到桌面端后切回窗口看进度。桌面端与浏览器扩展是同一个产品的两个界面。

## Product Purpose

FetchDock 是本机多线程下载器与网盘浏览器助手。桌面程序（Python/tkinter）负责 HTTP/HTTPS 分块下载、断点续传、暂停、队列、限速、代理、HLS/DASH 与视频站点下载；浏览器扩展（Manifest V3）负责页面取链并把任务推给桌面端。成功意味着：推送的任务能落到队列里，状态、进度、分段和失败原因一眼可读，过期或失败的链接能换址续传。

## Positioning

网盘适配（百度、阿里、移动、天翼、迅雷、光鸭、夸克、UC、123）内置在扩展里，无需用户脚本管理器；桌面端与扩展通过本机桥接直接联动。

## Operating Context

- 桌面端：Windows 上的 tkinter 窗口，1320×900 起；标题栏是按主题着色的系统标题栏，导航在左侧边栏，设置页在主区域内，不再使用标题栏菜单。
- 扩展页：`browser_ext/options.html`（设置）与 `browser_ext/resources.html`（本页可下载资源），在 Edge/Chrome 的扩展页或独立标签中打开。
- 任务与设置持久化在 `%APPDATA%/tdm_downloader/`。
- 界面语言为简体中文。

## Capabilities and Constraints

- 保留 tkinter 技术栈；shadcn/ui 的设计语言以主题令牌与组件样式移植，不引入 Web 运行时（用户确认）。
- 深浅两套主题，配置项 `theme` 取 `light` / `dark`。
- 状态文案、功能与交互保持不变；外观与控件形态按 shadcn/ui 重做。
- 桌面端与扩展页共用同一套设计令牌。

## Brand Commitments

- 产品名 FetchDock；界面沿用 shadcn/ui（用户指定，zinc 中性灰阶 + 单一蓝色主色）。

## Evidence on Hand

- 现有界面截图：`../FetchDock-UI/`（设计参考，非当前实现）。
- 仓库文档：`README.md`、`docs/`、`../notes/`。

## Product Principles

1. 队列是主舞台：任务状态、进度与失败原因优先于装饰。
2. 控件用用户已认识的标准形态，不为风格牺牲可操作性。
3. 桌面端与扩展页是同一套语言，不各做各的。
4. 保留 tkinter 的行为与可访问性（键盘操作、焦点可见）。

## Accessibility & Inclusion

未设定专门标准；保持键盘可达与焦点可见，不低于现有实现。
