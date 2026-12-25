"""代理选择下拉框：与主题一致的 Combobox、后台异步识别本机代理与自定义输入。"""
import queue
import threading
import urllib.request

import tkinter as tk
from tkinter import ttk

from .. import proxy_detect

SYSTEM_KEY = "system"
DIRECT_KEY = "direct"
LOCAL_KEY = "local"
CUSTOM_KEY = "custom"
DIRECT_LABEL = "不使用代理（直连）"
CUSTOM_LABEL = "自定义代理…"


def system_label(summary):
    """跟随系统选项的文案；识别到系统代理时展示具体地址。"""
    summary = summary or {}
    urls = list(summary.get("system") or []) or list(summary.get("environment") or [])
    return "跟随系统（%s）" % urls[0] if urls else "跟随系统"


def build_proxy_options(summary):
    """按顺序生成选项：跟随系统、不使用代理（直连）、本机可用代理（去重）、自定义代理。"""
    summary = summary or {}
    options = [
        {"key": SYSTEM_KEY, "label": system_label(summary), "value": proxy_detect.FOLLOW_SYSTEM},
        {"key": DIRECT_KEY, "label": DIRECT_LABEL, "value": proxy_detect.DIRECT},
    ]
    for url in proxy_detect.dedupe_proxies(summary.get("local") or []):
        options.append({"key": LOCAL_KEY, "label": "本机代理：" + url, "value": url})
    options.append({"key": CUSTOM_KEY, "label": CUSTOM_LABEL, "value": None})
    return options


def _find_option(app, key, value=None):
    for item in app._proxy_options:
        if item["key"] == key and (value is None or item["value"] == value):
            return item
    return None


def _find_label(app, label):
    for item in app._proxy_options:
        if item["label"] == label:
            return item
    return None


def _set_custom_row(app, visible):
    row = getattr(app, "_proxy_custom_row", None)
    if row is None or bool(row.winfo_manager()) == bool(visible):
        return
    if visible:
        row.pack(fill="x", pady=(0, 4), after=app._proxy_combo_row)
    else:
        row.pack_forget()


def _set_proxy_value(app, value):
    """写入原始配置值（""/"direct"/URL）；跳过重复写入并避免触发界面回环同步。"""
    if app.proxy_var.get() == value:
        return
    previous, app._proxy_syncing = app._proxy_syncing, True
    try:
        app.proxy_var.set(value)
    finally:
        app._proxy_syncing = previous


def _set_custom_text(app, text):
    previous, app._proxy_syncing = app._proxy_syncing, True
    try:
        app.proxy_custom_var.set(text)
    finally:
        app._proxy_syncing = previous


def sync_proxy_widgets(app):
    """根据 proxy_var 原始值回填下拉选中项、自定义输入框与显隐。"""
    if getattr(app, "_proxy_syncing", False):
        return
    app._proxy_syncing = True
    try:
        setting = proxy_detect.parse_proxy_config(app.proxy_var.get())
        if setting == proxy_detect.FOLLOW_SYSTEM:
            option = _find_option(app, SYSTEM_KEY)
            app._proxy_ui_custom = False
        elif setting == proxy_detect.DIRECT:
            option = _find_option(app, DIRECT_KEY)
            app._proxy_ui_custom = False
        else:
            option = _find_option(app, LOCAL_KEY, value=setting)
            app._proxy_ui_custom = option is None
        if app._proxy_ui_custom:
            app.proxy_choice_var.set(CUSTOM_LABEL)
            if app.proxy_custom_var.get().strip() != setting:
                app.proxy_custom_var.set(setting)
            _set_custom_row(app, True)
        else:
            app.proxy_choice_var.set(option["label"] if option else system_label(app._proxy_detection))
            _set_custom_row(app, False)
    finally:
        app._proxy_syncing = False


def _on_proxy_var_write(app):
    if not getattr(app, "_proxy_syncing", False):
        sync_proxy_widgets(app)


def on_proxy_choice(app):
    """下拉选择变化：把选项映射回 ""/"direct"/URL 原始配置值。"""
    option = _find_label(app, app.proxy_choice_var.get())
    if option is None:
        return
    if option["key"] == CUSTOM_KEY:
        app._proxy_ui_custom = True
        _set_custom_row(app, True)
        current = proxy_detect.parse_proxy_config(app.proxy_var.get())
        text = app.proxy_custom_var.get().strip()
        if not text and current not in (proxy_detect.FOLLOW_SYSTEM, proxy_detect.DIRECT):
            text = current
            _set_custom_text(app, text)
        if proxy_detect.valid_proxy_url(text):
            _set_proxy_value(app, proxy_detect.parse_proxy_config(text))
        try:
            app.proxy_custom_entry.focus_set()
            app.proxy_custom_entry.icursor("end")
        except Exception:
            pass
    else:
        app._proxy_ui_custom = False
        _set_custom_row(app, False)
        _set_proxy_value(app, option["value"])
    app._refresh_proxy_hint()


def on_custom_change(app):
    """自定义输入框变化：合法地址写入配置，清空/无效时回退跟随系统。"""
    if getattr(app, "_proxy_syncing", False) or not getattr(app, "_proxy_ui_custom", False):
        return
    text = app.proxy_custom_var.get().strip()
    if proxy_detect.valid_proxy_url(text):
        _set_proxy_value(app, proxy_detect.parse_proxy_config(text))
    else:
        current = proxy_detect.parse_proxy_config(app.proxy_var.get())
        if current not in (proxy_detect.FOLLOW_SYSTEM, proxy_detect.DIRECT):
            _set_proxy_value(app, proxy_detect.FOLLOW_SYSTEM)
    app._refresh_proxy_hint()


def _apply_detection(app, result):
    app._proxy_detection = result
    app._proxy_options = build_proxy_options(result)
    app.proxy_combo.configure(values=[item["label"] for item in app._proxy_options])
    if app._proxy_ui_custom and not proxy_detect.valid_proxy_url(app.proxy_custom_var.get()):
        return
    sync_proxy_widgets(app)


def finish_proxy_detection(app, result=None, error=""):
    """主线程回调：恢复按钮状态并把重新识别结果回填下拉候选。"""
    app._proxy_detecting = False
    button = getattr(app, "proxy_refresh_button", None)
    if button is not None:
        button.configure(state="normal", text="重新识别")
    if error or not isinstance(result, dict):
        return False
    _apply_detection(app, result)
    return True


def _poll_proxy_detection(app):
    """主线程轮询后台识别结果（只从主线程调用 Tk，避免跨线程访问界面）。"""
    if not getattr(app, "_proxy_detecting", False):
        return
    queue_obj = getattr(app, "_proxy_result_queue", None)
    if queue_obj is not None:
        try:
            result, error = queue_obj.get_nowait()
        except queue.Empty:
            pass
        else:
            finish_proxy_detection(app, result, error)
            return
    try:
        app.after(40, lambda: _poll_proxy_detection(app))
    except Exception:
        pass


def start_proxy_detection(app, detector=None, thread_factory=None):
    """在后台线程识别代理，主线程通过 after 轮询结果并回填界面，避免阻塞界面。"""
    if getattr(app, "_proxy_detecting", False):
        return False
    app._proxy_detecting = True
    queue_obj = getattr(app, "_proxy_result_queue", None)
    if queue_obj is None:
        queue_obj = queue.Queue()
        app._proxy_result_queue = queue_obj
    while True:
        try:
            queue_obj.get_nowait()
        except queue.Empty:
            break
    button = getattr(app, "proxy_refresh_button", None)
    if button is not None:
        button.configure(state="disabled", text="识别中…")
    detect = detector or proxy_detect.detect_proxy_candidates

    def work():
        result, error = None, ""
        try:
            result = detect()
        except Exception as exc:
            error = str(exc)
        queue_obj.put((result, error))

    if thread_factory is not None:
        thread_factory(work)
    else:
        threading.Thread(target=work, daemon=True, name="proxy-detect").start()
    try:
        app.after(40, lambda: _poll_proxy_detection(app))
    except Exception:
        pass
    return True


def build_proxy_selector(app, parent):
    """在设置页「代理（可选）」标签下构建下拉框、重新识别按钮、自定义输入与提示。"""
    summary = proxy_detect.detect_configured_proxies()
    app._proxy_detection = summary
    app._proxy_options = build_proxy_options(summary)
    app._proxy_detecting = False
    app._proxy_ui_custom = False
    app._proxy_syncing = False
    app._proxy_result_queue = queue.Queue()
    app.proxy_var = tk.StringVar(value=proxy_detect.parse_proxy_config(app._cfg.get("proxy", "")))
    app.proxy_choice_var = tk.StringVar(value="")
    app.proxy_custom_var = tk.StringVar(value="")
    app._proxy_combo_row = row = ttk.Frame(parent)
    row.pack(fill="x", pady=(6, 4))
    app.proxy_combo = ttk.Combobox(row, textvariable=app.proxy_choice_var, state="readonly",
                                   values=[item["label"] for item in app._proxy_options],
                                   width=36, style="Proxy.TCombobox")
    app.proxy_combo.pack(side="left", fill="x", expand=True)
    app.proxy_combo.bind("<<ComboboxSelected>>", lambda _event: on_proxy_choice(app))
    app.proxy_refresh_button = ttk.Button(row, text="重新识别", style="Outline.TButton",
                                          command=lambda: start_proxy_detection(app))
    app.proxy_refresh_button.pack(side="left", padx=(8, 0))
    app._proxy_custom_row = ttk.Frame(parent)
    app.proxy_custom_entry = ttk.Entry(app._proxy_custom_row, textvariable=app.proxy_custom_var,
                                       width=42)
    app.proxy_custom_entry.pack(fill="x")
    app.proxy_custom_var.trace_add("write", lambda *_: on_custom_change(app))
    app.proxy_hint_var = tk.StringVar(value="")
    ttk.Label(parent, textvariable=app.proxy_hint_var, wraplength=480,
              style="Muted.Small.TLabel").pack(anchor="w")
    sync_proxy_widgets(app)
    app.proxy_var.trace_add("write", app._on_proxy_change)
    app.proxy_var.trace_add("write", lambda *_: _on_proxy_var_write(app))
    app._refresh_proxy_hint()
    start_proxy_detection(app)


def refresh_proxy_hint(app):
    """显示当前代理设置的实际生效方式：跟随系统、直连或显式代理。"""
    try:
        if getattr(app, "_proxy_ui_custom", False):
            custom = app.__dict__.get("proxy_custom_var")
            if custom is None or not proxy_detect.valid_proxy_url(custom.get()):
                app.proxy_hint_var.set("请输入自定义代理地址（以 http://、https:// 或 socks5:// 开头）")
                return
        setting = proxy_detect.parse_proxy_config(app.proxy_var.get())
        if setting == proxy_detect.DIRECT:
            app.proxy_hint_var.set("(直连：不使用任何代理)")
            return
        if setting:
            app.proxy_hint_var.set("(使用代理 %s)" % setting)
            return
        proxies = urllib.request.getproxies()
        p = proxies.get("https") or proxies.get("http") or ""
        app.proxy_hint_var.set(
            "(跟随系统 %s)" % p if p else "(跟随系统：未检测到系统代理，将直接连接)")
    except Exception:
        app.proxy_hint_var.set("")


def log_proxy_status(app):
    """启动时把「实际走不走代理」写进日志，避免代理设置被误解。"""
    try:
        setting = proxy_detect.parse_proxy_config(app.proxy_var.get())
        if setting == proxy_detect.DIRECT:
            app._log("网络代理：不使用代理（直连）")
        elif setting:
            app._log("网络代理：已手动设置 %s" % setting)
        else:
            proxies = urllib.request.getproxies()
            p = proxies.get("https") or proxies.get("http") or ""
            if p:
                app._log("网络代理：未填写，正在跟随系统环境变量代理 %s"
                         "（想强制直连，请在代理设置中选择“不使用代理（直连）”）" % p)
            else:
                app._log("网络代理：直连（未使用代理）")
    except Exception:
        pass
