"""Tk main-loop updates for stats, details, segments and logs in DownloaderApp."""
import os
import queue
import time

from ..formatting import STATE_CN, human_eta, human_size, in_progress, state_label
from ..raster import clear_shapes, scaled
from ..transfer import redact_log
from .shapes import draw_progress
from .theme_tokens import FONTS
from .common import LIVE_STYLES


def _tick(app):
    app._drain_logs()
    app._process_bridge_queue()
    if app._process_updates():
        return
    if not app._bridge_folder_items:
        app._handle_mirror_prompts()
        app._handle_expired_tasks()
    app._try_start_queued()
    now = time.time()
    action_item = app._row_action_item()
    changed = False
    states = []
    running = done = attention = 0
    speed = 0.0
    for task in app.tasks:
        item = app.task_rows.get(id(task))
        if not item:
            continue
        st = task.get_stats()
        state = st["state"]
        states.append(state)
        if state == "done":
            app._remember_completed_task(task)
            done += 1
        elif state in ("error", "expired"):
            attention += 1
        if in_progress(state):
            running += 1
            speed += st["speed"] or 0
        name = st["filename"] or os.path.basename(st["url"] or task.url)
        state_cn = state_label(state)
        size = human_size(st["total"]) if st["total"] else human_size(st["downloaded"])
        speed_text = human_size(st["speed"]) + "/s" if st["speed"] else "-"
        pct = "%.1f%%" % (st["progress"] * 100) if st["total"] else "-"
        values = (name, state_cn, size, speed_text, pct)
        fraction = st["progress"] if st["total"] else 0.0
        if app._row_values.get(item) != (values, state, fraction):
            app.tree.item(item, values=values)
            app._row_meta[item] = (state, fraction)
            app._row_values[item] = (values, state, fraction)
            changed = True
        if item == action_item and state != app._row_action_state:
            app._sync_row_actions()
    states = tuple(states)
    if app._queue_filter != "all" and states != app._filter_states:
        app._apply_queue_filter()
    app._filter_states = states
    if changed:
        app._queue_overlay.redraw()
    app._update_stats(len(app.tasks), running, done, attention, speed)
    if not app._history_save_failed:
        app._save_completed_history()
    summary = "%d 个任务 / %d 项进行中" % (len(app.tasks), app._in_progress_count())
    if app.queue_var.get() != summary:
        app.queue_var.set(summary)
    app._update_progress(now)
    if app._row_actions.winfo_manager():
        app._place_row_actions()
    # 任务开始探测后才会得到真实文件名；定期更新恢复记录即可，
    # 无需每 200ms 写磁盘一次。
    if now - app._last_task_save >= 2:
        app._save_pending_tasks()
        app._last_task_save = now
    app.after(200, app._tick)


def _update_stats(app, total, running, done, attention, speed):
    values = {
        "total": (str(total), "并行上限 %d" % app.max_concurrent),
        "running": (str(running), (human_size(speed) + "/s") if speed else "空闲"),
        "done": (str(done), "本次会话"),
        "attention": (str(attention), "失败 / 过期"),
    }
    for key, (number, badge) in values.items():
        number_var, badge_var = app._stat_vars[key]
        if number_var.get() != number:
            number_var.set(number)
        if badge_var.get() != badge:
            badge_var.set(badge)


def _update_progress(app, now):
    t = app._selected_task()
    app._update_segments(t)
    state = t.state if t else None
    if t is None:
        detail = (0, "选择一个任务", "—", "任务进度与传输状态将在这里显示。")
    else:
        st = t.get_stats()
        detail = (
            st["progress"],
            st["filename"] or os.path.basename(st["url"] or t.url),
            "%.1f%%" % (st["progress"] * 100) if st["total"] else "—",
            "%s   /   %s / %s\n%s/s   /   剩余 %s"
            % (STATE_CN.get(st["state"], st["state"]), human_size(st["downloaded"]),
               human_size(st["total"]) if st["total"] else "未知",
               human_size(st["speed"]), human_eta(st["eta"])),
        )
    if t is None:
        live, live_style = "未选", "BadgeOutline.TLabel"
    else:
        live = STATE_CN.get(state, state)
        live_style = LIVE_STYLES.get(state, "BadgeOutline.TLabel")
    err = getattr(t, "error", None)
    diagnosis = app._diagnose_task(t, state, err)
    snapshot = (app.selected, state, detail, live, live_style, err, diagnosis)
    if snapshot == app._detail_snapshot:
        return
    app._detail_snapshot = snapshot
    app.progress_var.set(detail[0])
    app._full_name = detail[1]
    app._fit_filename()
    app.percent_var.set(detail[2])
    app.info_var.set(detail[3])
    app.live_var.set(live)
    app.live_badge.configure(style=live_style)
    app._progress_state = state
    app._draw_progress(state)
    app._show_task_diagnostic(t, diagnosis)
    app._apply_detail_actions(t)
    app._apply_action_states(app._task_for_row(app._hover_item) if app._hover_item else t)


def _update_segments(app, task):
    getter = getattr(task, "get_segments", None)
    entries = tuple(getter()) if getter else ()
    if task is None:
        message = "选择任务后显示每段进度。"
    elif getter:
        message = "开始或继续下载后显示分段数据。"
    else:
        message = "此下载方式由外部工具管理，未提供分段数据。"
    width = max(1, app.segment_canvas.winfo_width())
    snapshot = (app.selected, entries, message, width, app.theme_mode)
    if snapshot == app._segment_snapshot:
        return
    changed_task = app._segment_snapshot is None or app._segment_snapshot[0] != app.selected
    app._segment_snapshot = snapshot
    canvas, t = app.segment_canvas, app._theme
    clear_shapes(canvas)
    canvas.configure(bg=t.card)
    if not entries:
        app.segment_heading_var.set("分段进度")
        canvas.create_text(2, 8, text=message, anchor="w", fill=t.muted_foreground,
                           font=FONTS["small"])
        canvas.configure(scrollregion=(0, 0, width, 40))
    else:
        complete = sum(1 for _, done, total, _ in entries if total and done >= total)
        app.segment_heading_var.set("分段 / 分片进度    %d / %d 项已完成" % (complete, len(entries)))
        columns = max(2, min(8, width // 96, len(entries)))
        cell_width = (width - 8) / columns
        for index, (name, done, total, unit) in enumerate(entries):
            x = 2 + index % columns * cell_width
            y = 2 + index // columns * 26
            progress = min(1.0, max(0.0, done / total)) if total else 0
            percent = "%.0f%%" % (progress * 100) if total else "—"
            label = "%s  %s" % (name, percent)
            if unit == "片":
                label = "%s  %d / %d 片  %s" % (name, done, total, percent)
            canvas.create_text(x, y, text=label, anchor="nw", fill=t.muted_foreground,
                               font=FONTS["small"])
            draw_progress(canvas, x, y + 19, cell_width - 12, scaled(app, 4), progress, t.muted, t.primary)
        rows = (len(entries) + columns - 1) // columns
        canvas.configure(scrollregion=(0, 0, width, max(40, rows * 26 + 4)))
    if changed_task:
        canvas.yview_moveto(0)


def _drain_logs(app):
    messages = []
    # 每轮有界处理，日志持续涌入时仍给缩放、拖动和按钮事件留出时间。
    for _ in range(200):
        try:
            kind, payload = app.log_queue.get_nowait()
        except queue.Empty:
            break
        if kind == "log":
            messages.append(payload)
    if messages:
        app._append_log("\n".join(messages))


def _append_log(app, msg):
    msg = redact_log(msg)
    app.log_text.configure(state="normal")
    app.log_text.insert("end", msg + "\n")
    app.log_text.see("end")
    app.log_text.configure(state="disabled")
    app._remember_error(msg)


def _clear_log(app):
    app.log_text.configure(state="normal")
    app.log_text.delete("1.0", "end")
    app.log_text.configure(state="disabled")
    app._last_error_line = None
    app._refresh_copy_button()


def _enqueue_log(app, msg):
    app.log_queue.put(("log", redact_log(msg)))


def _enqueue_state(app, state):
    app.log_queue.put(("state", state))


def _log(app, msg):
    app.log_queue.put(("log", redact_log(msg)))
