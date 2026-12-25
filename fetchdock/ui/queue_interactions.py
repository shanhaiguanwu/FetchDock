"""Queue filtering, drag reordering, row actions and selection sync for DownloaderApp."""
import time

from ..downloader import DownloadTask
from ..formatting import in_progress
from ..video_downloader import VideoDownloader
from .common import CANCELLABLE_STATES


def _set_queue_filter(app, key):
    app._queue_filter = key
    for name, button in app._tab_buttons.items():
        button.configure(style="TabActive.TButton" if name == key else "Tab.TButton")
    app._apply_queue_filter()


def _filter_matches(app, task):
    state = task.state
    if app._queue_filter == "running":
        return in_progress(state)
    if app._queue_filter == "done":
        return state == "done"
    if app._queue_filter == "attention":
        return state in ("error", "expired")
    return True


def _apply_queue_filter(app):
    previous = app.selected
    index = 0
    for task in app.tasks:
        item = app.task_rows.get(id(task))
        if not item or not app.tree.exists(item):
            continue
        if app._filter_matches(task):
            app.tree.reattach(item, "", index)
            index += 1
        else:
            app.tree.detach(item)
    visible = app.tree.get_children()
    # detach() clears the selection without an event, so compare with what was selected.
    if previous and previous not in visible:
        if visible:
            app.tree.selection_set(visible[0])
            app.tree.focus(visible[0])
        else:
            app.tree.selection_remove(*app.tree.selection())
        app._on_select(None)
        return
    if previous and previous in visible and app.tree.selection() != (previous,):
        app.tree.selection_set(previous)
        app.tree.focus(previous)
    app._sync_row_actions()


def _on_queue_drag_start(app, event):
    app._cancel_queue_drag()
    if len(app.tasks) > 1 and app.tree.identify_region(event.x, event.y) == "cell":
        column = app.tree.identify_column(event.x)
        if app.tree.column(column, "id") != "actions":
            app._queue_drag_origin = (app.tree.identify_row(event.y), event.y)


def _on_queue_drag_motion(app, event):
    if app._queue_drag_origin is None:
        return
    starting = app._queue_drag_point is None
    if starting and abs(event.y - app._queue_drag_origin[1]) < 5:
        return
    app._queue_drag_point = (event.x, event.y)
    if starting:
        app.tree.configure(cursor="fleur")
        app._hover_item = None
        app._sync_row_actions()
    app._place_queue_drop_line()
    if app._queue_drag_timer is None and app._queue_drag_scroll_direction():
        app._queue_drag_timer = app.after(75, app._scroll_queue_during_drag)
    return "break"


def _queue_drop_slot(app, x, y):
    if not (0 <= x < app.tree.winfo_width() and 0 <= y < app.tree.winfo_height()):
        return None
    row = app.tree.identify_row(y)
    if row and (box := app.tree.bbox(row)):
        _left, top, _width, height = box
        after = y >= top + height / 2
        return app.tree.index(row) + int(after), top + (height if after else 0)
    rows = app.tree.get_children()
    if rows and (box := app.tree.bbox(rows[-1])) and y >= box[1] + box[3]:
        return len(rows), box[1] + box[3]
    return None


def _place_queue_drop_line(app):
    slot = app._queue_drop_slot(*app._queue_drag_point)
    if slot is None:
        app._queue_drop_line.place_forget()
        return
    y = min(slot[1] - 1, app.tree.winfo_height() - 2)
    app._queue_drop_line.place(x=1, y=y, relwidth=1, width=-2, height=2)
    app._queue_drop_line.lift()


def _queue_drag_scroll_direction(app):
    x, y = app._queue_drag_point
    if not 0 <= x < app.tree.winfo_width():
        return 0
    start, end = app.tree.yview()
    if end < 1 and y >= app.tree.winfo_height() - 24:
        return 1
    if start > 0:
        rows = app.tree.get_children()
        first_visible = app.tree.bbox(rows[round(start * len(rows))])
        if first_visible and y < first_visible[1] + first_visible[3] / 2:
            return -1
    return 0


def _scroll_queue_during_drag(app):
    app._queue_drag_timer = None
    if app._queue_drag_point is not None and (direction := app._queue_drag_scroll_direction()):
        app.tree.yview_scroll(direction, "units")
        app._place_queue_drop_line()
        app._queue_drag_timer = app.after(75, app._scroll_queue_during_drag)


def _cancel_queue_drag(app, _event=None):
    app._queue_drag_origin = None
    if app._queue_drag_point is not None:
        app._queue_drag_point = None
        if app._queue_drag_timer is not None:
            app.after_cancel(app._queue_drag_timer)
            app._queue_drag_timer = None
        app._queue_drop_line.place_forget()
        app.tree.configure(cursor="")
        app._sync_row_actions()
        return "break"


def _on_queue_drag_release(app, event):
    origin = app._queue_drag_origin
    if app._queue_drag_point is None:
        app._queue_drag_origin = None
        return
    slot = app._queue_drop_slot(event.x, event.y)
    app._cancel_queue_drag()
    if slot is not None and app.tree.exists(origin[0]):
        row = origin[0]
        app._move_queue_row(row, slot[0] - int(app.tree.index(row) < slot[0]))


def _nudge_queue_row(app, offset):
    if app._queue_drag_point is None and app.selected:
        rows = app.tree.get_children()
        if app.selected in rows:
            new_index = max(0, min(len(rows) - 1, rows.index(app.selected) + offset))
            app._move_queue_row(app.selected, new_index)
    return "break"


def _move_queue_row(app, row, new_index):
    """Move a row to a visible slot. Works with a filter hiding other rows."""
    visible = app.tree.get_children()
    positions = {app.task_rows[id(task)]: index for index, task in enumerate(app.tasks)}
    old_index = positions.get(row)
    if row not in visible or old_index is None:
        return
    if new_index < len(visible):
        target = positions[visible[new_index]]
    else:
        target = positions[visible[-1]] + 1
    if target == old_index:
        return
    reordered = app.tasks.copy()
    reordered.insert(target, reordered.pop(old_index))
    app.tree.move(row, "", min(new_index, len(visible) - 1))
    app.tasks[:] = reordered
    app.tree.selection_set(row)
    app.tree.focus(row)
    app.tree.see(row)
    app._on_select(None)
    app._save_pending_tasks()


def _on_tree_motion(app, event):
    row = app.tree.identify_row(event.y)
    if row != app._hover_item:
        app._hover_item = row or None
        app._sync_row_actions()


def _on_tree_leave(app, _event):
    x, y = app.winfo_pointerxy()
    widget = app.winfo_containing(x, y)
    while widget is not None:
        if widget == app._row_actions:
            return
        widget = getattr(widget, "master", None)
    app._hover_item = None
    app._sync_row_actions()


def _row_action_item(app):
    if app._queue_drag_point is not None:
        return None
    if app._hover_item:
        return app._hover_item
    if app.selected:
        return app.selected
    if app.focus_get() == app.tree:
        return app.tree.focus()
    return None


def _sync_row_actions(app, _event=None):
    item = app._row_action_item()
    app._queue_overlay.redraw()
    if not item:
        app._row_actions.place_forget()
        app._hide_tip()
        app._apply_action_states(app._selected_task())
        return
    app._apply_action_states(app._task_for_row(item))
    app._place_row_actions(item)
    if app._row_actions_job is None:
        # The tree's layout can still be settling (first map, resize).
        app._row_actions_job = app.after(150, app._recheck_row_actions)


def _recheck_row_actions(app):
    app._row_actions_job = None
    item = app._row_action_item()
    if item:
        app._place_row_actions(item)


def _place_row_actions(app, item=None):
    item = item or app._row_action_item()
    if not item:
        return
    box = app.tree.bbox(item, "actions")
    if not box:
        app._row_actions.place_forget()
        return
    t = app._theme
    app._row_actions.configure(bg=t.muted if item == app.selected else t.row_hover)
    style = "RowIconMuted.TButton" if item == app.selected else "RowIconHover.TButton"
    for button in (app.transfer_button, app.cancel_button, app.replace_button,
                   app.remove_button, app.folder_button):
        button.configure(style=style)
    app._row_actions.update_idletasks()
    height = app._row_actions.winfo_reqheight()
    app._row_actions.place(x=max(0, box[0] + 4),
                            y=box[1] + max(0, (box[3] - height) // 2))
    app._row_actions.lift()


def _task_for_row(app, item):
    for task in app.tasks:
        if app.task_rows.get(id(task)) == item:
            return task
    return None


def _invoke_row(app, method, *args):
    item = app._row_action_item() or app.selected
    if item and item != app.selected:
        app.tree.selection_set(item)
        app._on_select(None)
    method(*args)


def _download_action(task, state):
    if state in ("queued", "running", "probing"):
        return "pause"
    if state in ("paused", "error", "expired") or (state == "cancelled" and isinstance(task, VideoDownloader)):
        return "play"
    return None


def _apply_action_states(app, task):
    state = task.state if task else None
    app._row_action_state = state
    action = app._download_action(task, state)
    tip = "暂停此任务" if action == "pause" else "继续此任务"
    app.transfer_button._action = action
    rules = (
        (app.transfer_button, action is not None, action or "play"),
        (app.cancel_button, state in CANCELLABLE_STATES, "close"),
        (app.replace_button, isinstance(task, DownloadTask) and state not in ("running", "probing", "merging"), "pencil"),
        (app.remove_button, task is not None and state != "merging", "trash"),
    )
    for button, enabled, kind in rules:
        button.state(["!disabled"] if enabled else ["disabled"])
        images = app._glyphs.get(kind)
        if images:
            button.configure(image=images[0 if enabled else 1])
    if app.transfer_button._tip != tip:
        app.transfer_button._tip = tip
        if getattr(app, "_tip_widget", None) is app.transfer_button and app._tip.winfo_viewable():
            app._show_tip(app.transfer_button, tip)
    done = task is not None and state == "done"
    if done:
        app.folder_button.pack(side="left", padx=2)
        app.folder_button.state(["!disabled"])
        image = app._glyphs.get("folder")
        if image:
            app.folder_button.configure(image=image[0])
    else:
        app.folder_button.pack_forget()


def _apply_detail_actions(app, task):
    """The detail card always acts on the selected task, never on the hovered row."""
    state = task.state if task else None
    action = app._download_action(task, state)
    app.detail_transfer_button.configure(text="暂停" if action == "pause" else "继续")
    app.detail_transfer_button.state(["!disabled"] if action is not None else ["disabled"])
    app.detail_cancel_button.state(["!disabled"] if state in CANCELLABLE_STATES else ["disabled"])
    can_replace = isinstance(task, DownloadTask) and state not in ("running", "probing", "merging")
    app.detail_replace_button.state(["!disabled"] if can_replace else ["disabled"])
    if task is not None and state == "done":
        app.detail_folder_button.pack(side="left", padx=(8, 0))
        app.detail_folder_button.state(["!disabled"])
    else:
        app.detail_folder_button.pack_forget()


def _on_select(app, _evt):
    sel = app.tree.selection()
    app.selected = sel[0] if sel else None
    if task := app._selected_task():
        app.url_var.set(task.url)
        app._updating_task_directory = True
        try:
            app.dir_var.set(task.output_dir)
        finally:
            app._updating_task_directory = False
    else:
        app.dir_var.set(app._download_dir)
    app._update_progress(time.time())
    app._sync_row_actions()
