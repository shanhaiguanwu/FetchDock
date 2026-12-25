"""Discover recoverable .tdm.json checkpoint tasks without importing UI modules.

The scanner only depends on the standard library so it can be unit-tested in
isolation.  Inputs are passed explicitly by the desktop layer: current queue
tasks, persisted task records, extra scan directories, the default download
directory and the path to history.sqlite3.
"""
from contextlib import closing
from dataclasses import dataclass, replace
import json
import os
import sqlite3

META_SUFFIX = ".tdm.json"
DATA_SUFFIX = ".tdm.part"

SOURCE_DOWNLOADER = "下载器中断"
SOURCE_HISTORY = "历史记录"
PRIORITY_DOWNLOADER = 0
PRIORITY_HISTORY = 1
SOURCE_PRIORITY = {SOURCE_DOWNLOADER: PRIORITY_DOWNLOADER,
                   SOURCE_HISTORY: PRIORITY_HISTORY}

# States that are still resumable / unfinished.  Done and cancelled tasks are
# terminal; persisted records without a state are treated as unfinished.
TERMINAL_STATES = frozenset(("done", "cancelled", "canceled", "complete",
                             "completed", "finished"))


@dataclass(frozen=True)
class CheckpointCandidate:
    """One recoverable .tdm.json checkpoint with display metadata."""

    path: str
    directory: str
    filename: str
    url: str
    source: str
    priority: int
    total_bytes: int
    downloaded_bytes: int
    progress_percent: float
    modified_at: float
    in_queue: bool = False
    threads: int = 8
    use_range: bool = True
    degraded: bool = False
    source_url: str = ""

    @property
    def source_label(self):
        return self.source


def normalize_path(path):
    """Return a display-friendly absolute normalized path."""
    return os.path.normpath(os.path.abspath(os.path.expanduser(os.fspath(path))))


def path_key(path):
    """Normalized identity used to de-duplicate paths across sources."""
    return os.path.normcase(os.path.realpath(normalize_path(path)))


def meta_path_for(output_dir, filename):
    return normalize_path(os.path.join(output_dir, str(filename))) + META_SUFFIX


def _is_terminal_state(state):
    if state is None:
        return False
    return str(state).strip().lower() in TERMINAL_STATES


def _safe_mtime(path):
    try:
        return float(os.path.getmtime(path))
    except OSError:
        return 0.0


def _safe_size(path):
    try:
        return max(0, int(os.path.getsize(path)))
    except OSError:
        return 0


def _validate_meta(meta):
    if not isinstance(meta, dict):
        return None
    url = meta.get("url")
    if not isinstance(url, str) or not url.strip().startswith(("http://", "https://")):
        return None
    filename = meta.get("filename")
    if (not isinstance(filename, str) or not filename.strip()
            or filename != os.path.basename(filename)
            or any(sep in filename for sep in ("/", "\\"))):
        return None
    total = meta.get("total")
    if isinstance(total, bool):
        return None
    try:
        total = int(total)
    except (TypeError, ValueError, OverflowError):
        return None
    if total <= 0:
        return None
    return url.strip(), filename.strip(), total


def _safe_int(value, fallback):
    if isinstance(value, bool):
        return fallback
    try:
        return int(value)
    except (TypeError, ValueError, OverflowError):
        return fallback


def _downloaded_from_meta(meta, total):
    raw = meta.get("downloaded")
    if not isinstance(raw, dict):
        return None
    lengths = {}
    segments = meta.get("segments")
    if isinstance(segments, list):
        for segment in segments:
            if (isinstance(segment, (list, tuple)) and len(segment) == 3
                    and all(type(value) is int for value in segment)):
                idx, start, end = segment
                if end >= start:
                    lengths[str(idx)] = end - start + 1
    downloaded = 0
    for key, value in raw.items():
        if isinstance(value, bool):
            continue
        try:
            amount = int(value)
        except (TypeError, ValueError, OverflowError):
            continue
        amount = max(0, amount)
        key_text = str(key)
        if lengths and key_text not in lengths:
            continue
        limit = lengths.get(key_text)
        if limit is not None:
            amount = min(amount, limit)
        downloaded += amount
    return max(0, min(downloaded, total))


def parse_checkpoint(path, *, source=SOURCE_DOWNLOADER, priority=None,
                     in_queue=False, skip_finished=True):
    """Parse one .tdm.json file; return a candidate or None when invalid."""
    if not path:
        return None
    meta_path = normalize_path(path)
    if not meta_path.casefold().endswith(META_SUFFIX):
        return None
    try:
        with open(meta_path, "r", encoding="utf-8") as handle:
            meta = json.load(handle)
    except (OSError, ValueError, TypeError, UnicodeDecodeError):
        return None
    except Exception:
        return None
    validated = _validate_meta(meta)
    if validated is None:
        return None
    url, filename, total = validated
    directory = os.path.dirname(meta_path)
    target = os.path.join(directory, filename)
    data_file = target + DATA_SUFFIX
    if skip_finished and os.path.exists(target) and not os.path.isfile(data_file):
        # Leftover metadata whose target file was already finalized.
        return None
    downloaded = _downloaded_from_meta(meta, total)
    if downloaded is None:
        downloaded = min(_safe_size(data_file), total)
    progress = min(1.0, max(0.0, downloaded / float(total)))
    threads = max(1, min(64, _safe_int(meta.get("threads"), 8)))
    source_url = meta.get("source_url")
    if not isinstance(source_url, str):
        source_url = ""
    if priority is None:
        priority = SOURCE_PRIORITY.get(source, PRIORITY_DOWNLOADER)
    return CheckpointCandidate(
        path=meta_path,
        directory=directory,
        filename=filename,
        url=url,
        source=source,
        priority=priority,
        total_bytes=total,
        downloaded_bytes=downloaded,
        progress_percent=progress * 100.0,
        modified_at=_safe_mtime(meta_path),
        in_queue=bool(in_queue),
        threads=threads,
        use_range=bool(meta.get("use_range", True)),
        degraded=bool(meta.get("degraded", False)),
        source_url=source_url,
    )


def _task_fields(task):
    """Extract the public fields used for scanning/matching from a task."""
    if isinstance(task, dict):
        getter = task.get
        state = getter("state", getter("status"))
        url = getter("url")
        output_dir = getter("output_dir", getter("dir", getter("folder")))
        filename = getter("filename")
        final_path = getter("final_path", getter("path"))
    else:
        state = getattr(task, "state", None)
        url = getattr(task, "url", None)
        output_dir = getattr(task, "output_dir", None)
        filename = getattr(task, "filename", None)
        final_path = getattr(task, "final_path", None)
        snapshot = getattr(task, "persistence_snapshot", None)
        if callable(snapshot) and (state is None or url is None):
            try:
                data = snapshot()
            except Exception:
                data = None
            if isinstance(data, dict):
                state = data.get("state", state)
                url = data.get("url", url)
                output_dir = data.get("output_dir", output_dir)
                filename = data.get("filename", filename)
    if not filename and final_path:
        try:
            filename = os.path.basename(os.fspath(final_path))
        except TypeError:
            filename = None
    return {"state": state, "url": url, "output_dir": output_dir,
            "filename": filename, "final_path": final_path}


def _task_meta_path(fields):
    final_path = fields.get("final_path")
    if final_path:
        text = os.fspath(final_path)
        if not text.casefold().endswith(META_SUFFIX):
            text += META_SUFFIX
        return normalize_path(text)
    output_dir, filename = fields.get("output_dir"), fields.get("filename")
    if output_dir and filename:
        return meta_path_for(output_dir, filename)
    return None


def _fields_match(fields, *, url, output_dir, filename):
    if not url or not filename or not output_dir:
        return False
    return (str(fields.get("url") or "") == str(url)
            and str(fields.get("filename") or "") == str(filename)
            and bool(fields.get("output_dir"))
            and path_key(fields["output_dir"]) == path_key(output_dir))


def find_queue_task(tasks, candidate=None, *, url=None, output_dir=None,
                    filename=None, path=None):
    """Return the queue task matching a candidate checkpoint, if any."""
    target_key = None
    candidate_url = candidate.url if candidate is not None else url
    candidate_dir = candidate.directory if candidate is not None else output_dir
    candidate_name = candidate.filename if candidate is not None else filename
    candidate_path = candidate.path if candidate is not None else path
    if candidate_path:
        target_key = path_key(candidate_path)
    for task in tasks or ():
        try:
            fields = _task_fields(task)
            meta_path = _task_meta_path(fields)
            if target_key and meta_path and path_key(meta_path) == target_key:
                return task
            if _fields_match(fields, url=candidate_url, output_dir=candidate_dir,
                             filename=candidate_name):
                return task
            if (target_key and fields.get("final_path")
                    and path_key(os.fspath(fields["final_path"]) + META_SUFFIX) == target_key):
                return task
        except Exception:
            continue
    return None


def is_in_queue(candidate, tasks):
    return find_queue_task(tasks, candidate) is not None


def mark_queue_status(candidates, tasks):
    """Return new candidates with in_queue recomputed against current tasks."""
    tasks = list(tasks or ())
    return [replace(candidate, in_queue=is_in_queue(candidate, tasks))
            for candidate in candidates]


def _iter_checkpoint_files(directory):
    """Yield .tdm.json files directly inside directory; never raises."""
    if not directory:
        return []
    try:
        directory = normalize_path(directory)
        entries = list(os.scandir(directory))
    except (OSError, TypeError, ValueError):
        return []
    found = []
    for entry in entries:
        try:
            if not entry.name.casefold().endswith(META_SUFFIX):
                continue
            if entry.is_file():
                found.append(normalize_path(entry.path))
        except OSError:
            continue
    found.sort(key=lambda item: path_key(item))
    return found


def _candidate_from_file(path, source, *, seen, exclude_keys, skip_finished=True):
    try:
        key = path_key(path)
    except (OSError, TypeError, ValueError):
        return None
    if key in seen or key in exclude_keys:
        return None
    candidate = parse_checkpoint(path, source=source, skip_finished=skip_finished)
    if candidate is None:
        return None
    seen.add(key)
    return candidate


def _task_records_for_downloader(queue_tasks, task_records):
    for task in queue_tasks or ():
        try:
            fields = _task_fields(task)
        except Exception:
            continue
        if _is_terminal_state(fields.get("state")):
            continue
        yield fields
    for record in task_records or ():
        if not isinstance(record, dict):
            try:
                fields = _task_fields(record)
            except Exception:
                continue
        else:
            fields = _task_fields(record)
        if _is_terminal_state(fields.get("state")):
            continue
        yield fields


def scan_downloader_checkpoints(queue_tasks=(), task_records=(),
                                scan_dirs=(), default_dir=None):
    """Collect checkpoints from interrupted queue/persisted tasks and dirs."""
    seen = set()
    candidates = []
    dirs = []
    for fields in _task_records_for_downloader(queue_tasks, task_records):
        output_dir = fields.get("output_dir")
        if output_dir:
            dirs.append(output_dir)
        meta_path = _task_meta_path(fields)
        if meta_path:
            candidate = _candidate_from_file(
                meta_path, SOURCE_DOWNLOADER, seen=seen, exclude_keys=())
            if candidate is not None:
                candidates.append(candidate)
    for directory in list(scan_dirs or ()) + ([default_dir] if default_dir else []):
        if not directory:
            continue
        dirs.append(directory)
    seen_dirs = set()
    for directory in dirs:
        try:
            directory_key = path_key(directory)
        except (OSError, TypeError, ValueError):
            continue
        if directory_key in seen_dirs:
            continue
        seen_dirs.add(directory_key)
        for path in _iter_checkpoint_files(directory):
            candidate = _candidate_from_file(
                path, SOURCE_DOWNLOADER, seen=seen, exclude_keys=())
            if candidate is not None:
                candidates.append(candidate)
    return candidates


def _coerce_history_row(row):
    if isinstance(row, dict):
        return row
    if isinstance(row, (list, tuple)) and len(row) >= 5:
        return {"id": row[0], "filename": row[1], "folder": row[2],
                "path": row[3], "completed_at": row[4]}
    return None


def load_history_rows(history_path=None):
    """Read rows from history.sqlite3; missing/corrupt databases yield []."""
    if history_path is None:
        return []
    if hasattr(history_path, "path"):
        history_path = history_path.path
    try:
        history_path = os.fspath(history_path)
    except TypeError:
        return []
    if not history_path or not os.path.isfile(history_path):
        return []
    try:
        with closing(sqlite3.connect(history_path, timeout=0.2)) as db:
            db.execute("PRAGMA query_only = ON")
            columns = [row[1] for row in db.execute("PRAGMA table_info(history)")]
            selected = [name for name in
                        ("id", "filename", "folder", "path", "completed_at",
                         "status", "state") if name in columns]
            if not selected:
                return []
            query = "SELECT %s FROM history" % ", ".join(selected)
            if "completed_at" in selected:
                query += " ORDER BY completed_at DESC"
            return [dict(zip(selected, row)) for row in db.execute(query)]
    except (sqlite3.Error, OSError, ValueError):
        return []


def _history_meta_paths(row):
    paths = []
    folder = row.get("folder")
    path = row.get("path")
    filename = row.get("filename")
    if isinstance(path, str) and path.strip():
        stripped = path.strip()
        if stripped.casefold().endswith(META_SUFFIX):
            paths.append(stripped)
        else:
            paths.append(stripped + META_SUFFIX)
    if isinstance(folder, str) and folder.strip() and isinstance(filename, str) and filename.strip():
        paths.append(os.path.join(folder.strip(), filename.strip()) + META_SUFFIX)
    return paths


def _history_dirs(row):
    dirs = []
    if isinstance(row.get("folder"), str) and row["folder"].strip():
        dirs.append(row["folder"].strip())
    path = row.get("path")
    if isinstance(path, str) and path.strip():
        dirs.append(os.path.dirname(path.strip()))
    return dirs


def scan_history_checkpoints(history_path=None, history_records=(), exclude=()):
    """Collect valid checkpoints referenced by history records/directories."""
    seen = set()
    exclude_keys = set()
    for item in exclude or ():
        try:
            exclude_keys.add(item if isinstance(item, str) and not os.path.exists(item)
                             else path_key(item))
        except (OSError, TypeError, ValueError):
            continue
    candidates = []
    rows = []
    for row in history_records or ():
        coerced = _coerce_history_row(row)
        if coerced is not None:
            rows.append(coerced)
    rows.extend(load_history_rows(history_path))
    dirs = []
    for row in rows:
        for candidate_path in _history_meta_paths(row):
            candidate = _candidate_from_file(
                candidate_path, SOURCE_HISTORY, seen=seen,
                exclude_keys=exclude_keys)
            if candidate is not None:
                candidates.append(candidate)
        dirs.extend(_history_dirs(row))
    seen_dirs = set()
    for directory in dirs:
        try:
            directory_key = path_key(directory)
        except (OSError, TypeError, ValueError):
            continue
        if directory_key in seen_dirs:
            continue
        seen_dirs.add(directory_key)
        for path in _iter_checkpoint_files(directory):
            candidate = _candidate_from_file(
                path, SOURCE_HISTORY, seen=seen, exclude_keys=exclude_keys)
            if candidate is not None:
                candidates.append(candidate)
    return candidates


def scan_checkpoints(*, queue_tasks=(), task_records=(), scan_dirs=(),
                     default_dir=None, history_path=None, history_records=(),
                     include_history=True):
    """Scan all recoverable checkpoints ordered by priority then recency.

    Downloader-interrupted tasks (priority 0) always come before history
    checkpoints (priority 1).  A checkpoint reached through several sources is
    kept once, with the higher-priority source winning.
    """
    downloader = scan_downloader_checkpoints(
        queue_tasks=queue_tasks, task_records=task_records,
        scan_dirs=scan_dirs, default_dir=default_dir)
    seen = set()
    merged = []
    for candidate in downloader:
        try:
            key = path_key(candidate.path)
        except (OSError, TypeError, ValueError):
            continue
        if key in seen:
            continue
        seen.add(key)
        merged.append(candidate)
    if include_history:
        history = scan_history_checkpoints(
            history_path=history_path, history_records=history_records,
            exclude=seen)
        for candidate in history:
            try:
                key = path_key(candidate.path)
            except (OSError, TypeError, ValueError):
                continue
            if key in seen:
                continue
            seen.add(key)
            merged.append(candidate)
    merged = mark_queue_status(merged, queue_tasks)
    merged.sort(key=lambda item: (item.priority, -item.modified_at,
                                  path_key(item.path)))
    return merged
