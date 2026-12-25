"""Settings sub-pages hosted in the main area of the desktop window."""
import sys

import tkinter as tk
from tkinter import filedialog, ttk

from .app_config import (
    build_refresh_command,
    refresh_cmd_from_config,
    refresh_cmd_status,
)


def build_pages(app):
    """Create every settings page inside app._page_host and register it in app._pages."""
    specs = [
        ("resume", "恢复断点任务",
         "把以前保存的 .tdm.json 断点任务放回队列，选中后点“继续”即从断点接着下。", page_resume),
        ("proxy", "代理与自动续链", "设置下载代理，以及下载源过期时自动换取新地址的命令。", page_proxy),
        ("mirror", "镜像测速",
         "下载源探测失败时，自动对直连和可用镜像测速，并在有更快来源时询问是否换源。", page_mirror),
        ("theme", "主题", "窗口有深色和浅色两套主题，切换后立即生效。", page_theme),
        ("bridge", "浏览器增强", "开启后，FetchDock 扩展可发送右键下载、网盘和自动接管的任务。",
         page_bridge),
        ("bridge_help", "安装说明", "在 Edge / Chrome 中加载扩展，并连接到本机下载器。", page_bridge_help),
        ("tls", "TLS 指纹伪装", "启用后使用 curl_cffi 模拟浏览器 TLS 指纹；组件不可用时会自动关闭。",
         page_tls),
    ]
    if getattr(sys, "frozen", False):
        specs.append(("version", "版本", "检查更新，并管理更新凭据。", page_version))
    for key, title, description, build in specs:
        page = ttk.Frame(app._page_host, style="Page.TFrame")
        page.grid(row=0, column=0, sticky="nsew")
        page.columnconfigure(0, minsize=608)      # one content measure for every page
        head = ttk.Frame(page, style="Page.TFrame")
        head.grid(row=0, column=0, sticky="w", pady=(0, 16))
        ttk.Label(head, text=title, style="Page.Heading.TLabel").pack(anchor="w")
        app._note(head, description, width=560, style="Page.Muted.TLabel", pady=(6, 0))
        card = ttk.Frame(page, style="Card.TFrame", padding=24)
        card.grid(row=1, column=0, sticky="ew")
        build(app, card)
        app._pages[key] = page


def page_resume(app, page):
    ttk.Button(page, text="选择断点文件", style="Outline.TButton",
               command=app._import_resume_meta).pack(anchor="w")


def page_proxy(app, page):
    app.advanced_panel = ttk.Frame(page)
    app.advanced_panel.pack(fill="both", expand=True)
    ttk.Label(app.advanced_panel, text="代理（可选）").pack(anchor="w")
    app.proxy_var = tk.StringVar(value=str(app._cfg.get("proxy", "")))
    ttk.Entry(app.advanced_panel, textvariable=app.proxy_var, width=42).pack(fill="x", pady=(6, 4))
    app.proxy_hint_var = tk.StringVar(value="")
    ttk.Label(app.advanced_panel, textvariable=app.proxy_hint_var, wraplength=480,
              style="Muted.Small.TLabel").pack(anchor="w")
    app.proxy_var.trace_add("write", app._on_proxy_change)
    ttk.Label(app.advanced_panel, text="续链命令（可选）").pack(anchor="w", pady=(16, 0))
    app.refresh_cmd_var = tk.StringVar(value=refresh_cmd_from_config(app._cfg))
    app._refresh_command = app.refresh_cmd_var.get()
    app.refresh_cmd_hint_var = tk.StringVar(value=refresh_cmd_status(app._refresh_command))
    app.refresh_cmd_var.trace_add("write", lambda *_: _sync_refresh_cmd(app))
    ttk.Entry(app.advanced_panel, textvariable=app.refresh_cmd_var, width=42).pack(fill="x", pady=(6, 4))
    ttk.Label(app.advanced_panel, textvariable=app.refresh_cmd_hint_var, wraplength=480,
              style="Muted.Small.TLabel").pack(anchor="w")
    refresh_actions = ttk.Frame(app.advanced_panel)
    refresh_actions.pack(anchor="w", pady=(4, 0))
    ttk.Button(refresh_actions, text="选择脚本…", style="Outline.TButton",
               command=lambda: pick_refresh_script(app)).pack(side="left")
    ttk.Button(refresh_actions, text="清空", style="Ghost.TButton",
               command=lambda: clear_refresh_cmd_field(app)).pack(side="left", padx=(8, 0))
    app._note(app.advanced_panel, app._refresh_help_text(), font="small",
              style="Muted.Small.TLabel", pady=(8, 0))


def _sync_refresh_cmd(app, *_args):
    command = refresh_cmd_from_config({"refresh_cmd": app.refresh_cmd_var.get()})
    app._refresh_command = command
    hint_var = getattr(app, "refresh_cmd_hint_var", None)
    if hint_var is not None:
        hint_var.set(refresh_cmd_status(command))


def pick_refresh_script(app):
    """打开文件选择器，把选中的脚本拼成续链命令。取消时保留原命令。"""
    selected = filedialog.askopenfilename(
        parent=app,
        title="选择续链脚本",
        filetypes=[
            ("续链脚本", "*.py *.ps1 *.bat *.cmd *.exe"),
            ("Python", "*.py"),
            ("PowerShell", "*.ps1"),
            ("批处理", "*.bat *.cmd"),
            ("可执行文件", "*.exe"),
            ("所有文件", "*.*"),
        ],
    )
    if not selected:
        return ""
    command = build_refresh_command(selected)
    app.refresh_cmd_var.set(command)
    _sync_refresh_cmd(app)
    return command


def clear_refresh_cmd_field(app):
    """清空续链命令输入框。"""
    app.refresh_cmd_var.set("")
    _sync_refresh_cmd(app)
    return ""


def page_mirror(app, page):
    """镜像测速设置页：开关、手动测速、最近一次结果。"""
    app.mirror_auto_var = tk.BooleanVar(value=bool(app._cfg.get("mirror_autotest", True)))
    switch_row(page, "探测失败时自动测速", app.mirror_auto_var, app._save_settings, pady=(0, 0))
    app._note(page, "换源会丢弃已下载内容。", font="small", style="Muted.Small.TLabel", pady=(6, 0))
    actions = ttk.Frame(page)
    actions.pack(anchor="w", pady=(16, 0))
    app.mirror_test_button = ttk.Button(actions, text="立即测速", style="Outline.TButton",
                                        command=app._start_manual_speed_test)
    app.mirror_test_button.pack(side="left")
    ttk.Button(actions, text="清空结果", style="Ghost.TButton",
               command=app._clear_mirror_result).pack(side="left", padx=(8, 0))
    app.mirror_result_var = tk.StringVar(value="")
    ttk.Label(page, textvariable=app.mirror_result_var, wraplength=480, justify="left",
              style="Muted.TLabel").pack(anchor="w", pady=(16, 0))
    app._render_mirror_result()


def page_theme(app, page):
    ttk.Button(page, textvariable=app.theme_label, style="Outline.TButton",
               command=app._toggle_theme).pack(anchor="w")


def page_bridge(app, page):
    switch_row(page, "开启浏览器增强", app.bridge_var, app._on_bridge_toggle, pady=(0, 0))
    ttk.Label(page, textvariable=app.bridge_status_var, wraplength=520,
              style="Muted.Small.TLabel").pack(anchor="w", pady=(6, 0))

    ttk.Separator(page, orient="horizontal").pack(fill="x", pady=(14, 14))
    ttk.Label(page, text="本机启动器（Native Host）自检", style="Section.TLabel").pack(anchor="w")

    app._native_host_rows = {}
    status_box = ttk.Frame(page)
    status_box.pack(fill="x", pady=(8, 0))
    for key, label in (("chrome", "Google Chrome"), ("edge", "Microsoft Edge")):
        row = ttk.Frame(status_box)
        row.pack(fill="x", pady=(0, 6))
        head = ttk.Frame(row)
        head.pack(fill="x")
        ttk.Label(head, text=label).pack(side="left")
        badge_var = tk.StringVar(value="待检测")
        badge = ttk.Label(head, textvariable=badge_var, style="BadgeOutline.TLabel")
        badge.pack(side="right")
        detail_var = tk.StringVar(value="")
        ttk.Label(row, textvariable=detail_var, wraplength=520, justify="left",
                  style="Muted.Small.TLabel").pack(anchor="w", pady=(2, 0))
        app._native_host_rows[key] = {"badge": badge, "badge_var": badge_var, "detail_var": detail_var}

    ttk.Label(page, text="当前扩展目录", style="Muted.Small.TLabel").pack(anchor="w", pady=(8, 2))
    app.ext_dir_var = tk.StringVar(value="")
    ttk.Entry(page, textvariable=app.ext_dir_var, state="readonly", width=56).pack(fill="x")
    app.ext_id_var = tk.StringVar(value="")
    ttk.Label(page, textvariable=app.ext_id_var, wraplength=520,
              style="Muted.Small.TLabel").pack(anchor="w", pady=(6, 0))

    actions = ttk.Frame(page)
    actions.pack(anchor="w", pady=(12, 0))
    ttk.Button(actions, text="一键注册 / 修复启动器", style="Primary.TButton",
               command=app._register_native_host).pack(side="left")
    ttk.Button(actions, text="重新检测", style="Ghost.TButton",
               command=app._refresh_native_host_status).pack(side="left", padx=(8, 0))
    ttk.Button(actions, text="复制扩展目录", style="Outline.TButton",
               command=app._copy_extension_dir).pack(side="left", padx=(8, 0))
    ttk.Button(actions, text="打开扩展目录", style="Outline.TButton",
               command=app._open_extension_dir).pack(side="left", padx=(8, 0))

    app.native_host_feedback_var = tk.StringVar(value="")
    ttk.Label(page, textvariable=app.native_host_feedback_var, wraplength=520, justify="left",
              style="Muted.Small.TLabel").pack(anchor="w", pady=(8, 0))

    ttk.Separator(page, orient="horizontal").pack(fill="x", pady=(12, 12))
    app._note(
        page,
        "Chrome / Edge 快速加载步骤：\n"
        "1. 点上方「复制扩展目录」，再打开 chrome://extensions/ 或 edge://extensions/\n"
        "2. 开启「开发者模式 / 开发人员模式」，点「加载已解压的扩展程序 / 加载解压缩的扩展」\n"
        "3. 粘贴路径并选择整个 browser_ext 文件夹；扩展 ID 已固定，安装目录变更只需点上方一键修复。",
        font="small", width=520, style="Muted.Small.TLabel", pady=(0, 0),
    )
    app._refresh_native_host_status()


def render_native_host_status(app, report):
    """Apply native_host.inspect_registration() report to the bridge settings widgets."""
    if not isinstance(report, dict):
        return
    if hasattr(app, "ext_dir_var"):
        app.ext_dir_var.set(str(report.get("extension_dir") or ""))
    if hasattr(app, "ext_id_var"):
        ext_id = report.get("extension_id") or ""
        tag = "固定扩展 ID" if report.get("extension_id_fixed") else "扩展 ID"
        app.ext_id_var.set("%s：%s" % (tag, ext_id) if ext_id else "")
    rows = getattr(app, "_native_host_rows", None) or {}
    browsers = report.get("browsers") or {}
    style_map = {
        "ok": "BadgeSuccess.TLabel",
        "stale": "BadgeDestructive.TLabel",
        "unregistered": "BadgeOutline.TLabel",
        "unsupported": "Badge.TLabel",
    }
    for key, widgets in rows.items():
        info = browsers.get(key) or {}
        status = info.get("status") or "unregistered"
        widgets["badge_var"].set(info.get("status_text") or "未知")
        widgets["badge"].configure(style=style_map.get(status, "BadgeOutline.TLabel"))
        widgets["detail_var"].set(info.get("detail") or "")


def page_bridge_help(app, page):
    app._note(page, app._bridge_help_text(), width=520, pady=(0, 0))
    actions = ttk.Frame(page)
    actions.pack(anchor="w", pady=(16, 0))
    ttk.Button(actions, text="复制扩展目录", style="Outline.TButton",
               command=app._copy_extension_dir).pack(side="left")
    ttk.Button(actions, text="打开扩展目录", style="Outline.TButton",
               command=app._open_extension_dir).pack(side="left", padx=(8, 0))
    ttk.Button(actions, text="启动器自检与修复", style="Primary.TButton",
               command=lambda: app._open_settings("bridge")).pack(side="left", padx=(8, 0))


def page_tls(app, page):
    switch_row(page, "启用 TLS 指纹伪装", app.tls_var, app._on_tls_toggle, pady=(0, 0))
    ttk.Label(page, textvariable=app.tls_status_var, wraplength=480,
              style="Muted.Small.TLabel").pack(anchor="w", pady=(8, 0))


def page_version(app, page):
    ttk.Label(page, textvariable=app.update_status, wraplength=480,
              style="Muted.TLabel").pack(anchor="w", pady=(0, 16))
    ttk.Button(page, text="检查更新", style="Outline.TButton",
               command=app._check_updates).pack(anchor="w", pady=(0, 20))
    ttk.Label(page, text="更新凭据", style="Section.TLabel").pack(anchor="w")
    app._note(page, "更新优先使用匿名访问。需要认证时，可输入仅限此仓库、Contents 只读权限的 GitHub 令牌。"
              "令牌由 Windows 在本机加密保存。", pady=(8, 12))
    app._token_var = tk.StringVar()
    app._token_error = tk.StringVar()
    ttk.Entry(page, textvariable=app._token_var, show="*", width=42).pack(fill="x")
    ttk.Button(page, text="保存凭据", style="Outline.TButton",
               command=app._save_update_token).pack(anchor="w", pady=(12, 6))
    ttk.Label(page, textvariable=app._token_error, wraplength=480,
              style="Muted.Small.TLabel").pack(anchor="w")


def switch_row(page, text, variable, command, pady=(16, 0)):
    """A settings row: label on the left, switch on the right."""
    row = ttk.Frame(page)
    row.pack(fill="x", pady=pady)
    ttk.Label(row, text=text).pack(side="left")
    ttk.Checkbutton(row, style="Switch.TCheckbutton", variable=variable,
                    command=command).pack(side="right")

