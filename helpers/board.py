from contextlib import closing, contextmanager
import json
from pathlib import Path
import re
import secrets
import sqlite3
import time

from helpers import files

STATUSES = {"triage", "todo", "scheduled", "ready", "running", "blocked", "review", "done", "archived"}
BUILTIN_LISTS = {
    "triage": "Inbox",
    "todo": "To do",
    "running": "In progress",
    "blocked": "Blocked",
    "done": "Done",
}
STATUS_GROUP = {"scheduled": "todo", "ready": "todo", "review": "running"}
STARTER_STATUSES = {"todo", "done"}
MAX_TASKS = 1000
MAX_ATTACHMENTS = 20
TASK_FIELDS = "id, title, body, assignee, status, priority, created_at, completed_at"
TASK_SCHEMA = """
    id TEXT PRIMARY KEY NOT NULL,
    title TEXT NOT NULL,
    body TEXT,
    assignee TEXT,
    status TEXT NOT NULL,
    priority INTEGER DEFAULT 0,
    created_at INTEGER NOT NULL,
    completed_at INTEGER
"""
CARD_QUERY = (
    "SELECT tasks.*, card_settings.profile, card_attachments.paths AS attachments FROM tasks "
    "LEFT JOIN card_settings ON card_settings.task_id = tasks.id "
    "LEFT JOIN card_attachments ON card_attachments.task_id = tasks.id"
)


class Conflict(Exception):
    pass


@contextmanager
def board_connection(project=None):
    scope = ("projects", project) if project else ()
    if project and (Path(project).name != project or project in (".", "..")):
        raise ValueError("Invalid project name.")
    path = Path(files.get_abs_path("usr", "plugin_data", "welcome_kanban", *scope, "kanban.db"))
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    with closing(sqlite3.connect(path, timeout=10)) as conn, conn:
        conn.row_factory = sqlite3.Row
        conn.execute(f"CREATE TABLE IF NOT EXISTS tasks ({TASK_SCHEMA}, revision INTEGER NOT NULL DEFAULT 1)")
        conn.execute(
            "CREATE TABLE IF NOT EXISTS lists ("
            "id TEXT PRIMARY KEY NOT NULL, label TEXT NOT NULL, position INTEGER NOT NULL)"
        )
        conn.execute(
            "CREATE TABLE IF NOT EXISTS card_settings (task_id TEXT PRIMARY KEY, profile TEXT, "
            "job_id TEXT)"
        )
        conn.execute("CREATE TABLE IF NOT EXISTS card_attachments (task_id TEXT PRIMARY KEY, paths TEXT NOT NULL)")
        if conn.execute("SELECT 1 FROM lists LIMIT 1").fetchone() is None:
            conn.execute("BEGIN IMMEDIATE")
            if conn.execute("SELECT 1 FROM lists LIMIT 1").fetchone() is None:
                _ensure_builtin_lists(conn, STARTER_STATUSES | _occupied_statuses(conn))
            conn.commit()
        yield conn


def _occupied_statuses(conn):
    return {row["status"] for row in conn.execute("SELECT DISTINCT status FROM tasks")}


def _list_id(status):
    return STATUS_GROUP.get(status, status)


def _ensure_builtin_lists(conn, statuses):
    requested = {_list_id(status) for status in statuses}
    existing = {row["id"] for row in conn.execute("SELECT id FROM lists")}
    for key, label in BUILTIN_LISTS.items():
        if key in requested and key not in existing:
            conn.execute("INSERT INTO lists VALUES (?, ?, ?)", (key, label, len(existing)))
            existing.add(key)


def _lists(conn):
    return [
        {
            "id": row["id"],
            "label": row["label"],
            "statuses": [row["id"], *(status for status, group in STATUS_GROUP.items() if group == row["id"])],
        }
        for row in conn.execute("SELECT id, label FROM lists ORDER BY position")
    ]


def _card(row):
    return {**dict(row), "attachments": json.loads(row["attachments"] or "[]")}


def _tasks(conn):
    return [_card(row) for row in conn.execute(f"{CARD_QUERY} ORDER BY priority DESC, created_at DESC, id")]


def list_tasks(project=None):
    with board_connection(project) as conn:
        return _tasks(conn)


def read_board(project=None):
    with board_connection(project) as conn:
        conn.execute("BEGIN")
        return {"lists": _lists(conn), "tasks": _tasks(conn)}


def job_links(project=None):
    with board_connection(project) as conn:
        return dict(conn.execute("SELECT task_id, job_id FROM card_settings WHERE job_id IS NOT NULL"))


def change_list(data, *, remove=False, project=None):
    if not isinstance(data, dict):
        raise ValueError("Invalid list.")
    identifier = data.get("id")
    if identifier is not None or remove:
        identifier = task_id(identifier)
    with board_connection(project) as conn:
        conn.execute("BEGIN IMMEDIATE")
        ordered = [lane["id"] for lane in _lists(conn)]
        if identifier is not None:
            if identifier not in ordered:
                raise Conflict("This list was removed in another window. Refresh the board.")
            old_position = ordered.index(identifier)
            ordered.remove(identifier)

        if remove:
            if not ordered or identifier in {_list_id(status) for status in _occupied_statuses(conn)}:
                raise ValueError("Keep at least one list and move its tasks before removing it.")
            conn.execute("DELETE FROM lists WHERE id = ?", (identifier,))
        else:
            if identifier is None:
                label = clean_text(data.get("label"), "List name", 60, required=True)
                identifier = "l-" + secrets.token_hex(8)
                position = len(ordered)
                conn.execute("INSERT INTO lists VALUES (?, ?, ?)", (identifier, label, position))
            else:
                position = data.get("position", old_position)
                if type(position) is not int or not 0 <= position <= len(ordered):
                    raise ValueError("Choose a valid list position.")
                if "label" in data:
                    label = clean_text(data["label"], "List name", 60, required=True)
                    conn.execute("UPDATE lists SET label = ? WHERE id = ?", (label, identifier))
            ordered.insert(position, identifier)

        conn.executemany("UPDATE lists SET position = ? WHERE id = ?", enumerate(ordered))
        return {"list_id": None if remove else identifier, "lists": _lists(conn)}


def task_id(value):
    if not isinstance(value, str) or not re.fullmatch(r"[a-zA-Z0-9_-]{1,96}", value):
        raise ValueError("Invalid task ID.")
    return value


def clean_text(value, label, limit, *, required=False, trim=True):
    if not isinstance(value, str):
        raise ValueError(f"{label} must be text.")
    if trim:
        value = value.strip()
    if required and not value:
        raise ValueError(f"{label} is required.")
    if len(value) > limit or "\x00" in value:
        raise ValueError(f"{label} must be at most {limit:,} characters and contain no null characters.")
    try:
        value.encode("utf-8")
    except UnicodeEncodeError as exc:
        raise ValueError(f"{label} contains invalid text.") from exc
    return value


def task_values(data, *, lists=()):
    if not isinstance(data, dict):
        raise ValueError("Invalid task.")
    title = clean_text(data.get("title"), "Title", 500, required=True)
    body, assignee = data.get("body"), data.get("assignee")
    body = clean_text("" if body is None else body, "Description", 16_000, trim=False)
    assignee = clean_text("" if assignee is None else assignee, "Assignee", 200)
    status = data.get("status", "todo")
    if not isinstance(status, str) or (status not in STATUSES and status not in lists):
        raise ValueError("Unknown task status.")
    priority = data.get("priority", 0)
    if type(priority) is not int or not -(2**31) <= priority < 2**31:
        raise ValueError("Priority must be a whole number in the supported range.")
    return title, body or None, assignee or None, status, priority


def _saved_task(conn, identifier):
    row = conn.execute(f"{CARD_QUERY} WHERE id = ?", (identifier,)).fetchone()
    if row is None:
        raise ValueError("Card not found on this board.")
    return _card(row)


def get_card(project, identifier):
    with board_connection(project) as conn:
        return _saved_task(conn, task_id(identifier))


def link_job(project, identifier, revision, job_id):
    with board_connection(project) as conn:
        conn.execute("BEGIN IMMEDIATE")
        changed = conn.execute(
            "UPDATE tasks SET revision = revision + 1 WHERE id = ? AND revision = ?",
            (identifier, revision),
        ).rowcount
        if not changed:
            raise Conflict("This card changed elsewhere. Reopen it before starting a worker.")
        conn.execute(
            "INSERT INTO card_settings (task_id, job_id) VALUES (?, ?) "
            "ON CONFLICT(task_id) DO UPDATE SET job_id = excluded.job_id",
            (identifier, job_id),
        )


def _set_profile(conn, identifier, data):
    if "profile" in data:
        conn.execute(
            "INSERT INTO card_settings (task_id, profile) VALUES (?, ?) "
            "ON CONFLICT(task_id) DO UPDATE SET profile = excluded.profile",
            (identifier, data["profile"]),
        )


def _set_attachments(conn, identifier, paths):
    if not isinstance(paths, list) or len(paths) > MAX_ATTACHMENTS:
        raise ValueError(f"Supply up to {MAX_ATTACHMENTS} attachment paths.")
    for path in paths:
        clean_text(path, "Attachment path", 4096, required=True, trim=False)
        if not path.startswith("/") or re.search(r"[\x00-\x1f\x7f]", path):
            raise ValueError("Use an absolute Agent Zero file path for each attachment.")
    conn.execute(
        "INSERT INTO card_attachments (task_id, paths) VALUES (?, ?) "
        "ON CONFLICT(task_id) DO UPDATE SET paths = excluded.paths",
        (identifier, json.dumps(list(dict.fromkeys(paths)), ensure_ascii=False)),
    )


def save_task(data, *, move=False, project=None):
    if not isinstance(data, dict):
        raise ValueError("Invalid task.")
    now = int(time.time())
    if data.get("id") is None and not move:
        identifier = "t_" + secrets.token_hex(8)
        with board_connection(project) as conn:
            conn.execute("BEGIN IMMEDIATE")
            title, body, assignee, status, priority = task_values(data, lists=[lane["id"] for lane in _lists(conn)])
            if conn.execute("SELECT COUNT(*) FROM tasks").fetchone()[0] >= MAX_TASKS:
                raise ValueError(f"The board supports up to {MAX_TASKS:,} cards.")
            conn.execute(
                f"INSERT INTO tasks ({TASK_FIELDS}) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (identifier, title, body, assignee, status, priority, now, now if status == "done" else None),
            )
            _ensure_builtin_lists(conn, [status])
            _set_profile(conn, identifier, data)
            if "attachments" in data:
                _set_attachments(conn, identifier, data["attachments"])
            return _saved_task(conn, identifier)

    identifier = task_id(data.get("id"))
    revision = data.get("revision")
    if type(revision) is not int or not 1 <= revision < 2**53:
        raise ValueError("Invalid task revision.")
    with board_connection(project) as conn:
        conn.execute("BEGIN IMMEDIATE")
        existing = conn.execute("SELECT * FROM tasks WHERE id = ?", (identifier,)).fetchone()
        if existing is None or existing["revision"] != revision:
            raise Conflict("This card changed elsewhere. Refresh the board and reopen it to edit.")
        values = dict(existing) if move else data
        values = {**values, "status": data.get("status")}
        title, body, assignee, status, priority = task_values(values, lists=[lane["id"] for lane in _lists(conn)])
        completed_at = existing["completed_at"]
        if status == "done":
            completed_at = completed_at or now
        elif status != "archived":
            completed_at = None
        conn.execute(
            "UPDATE tasks SET title = ?, body = ?, assignee = ?, status = ?, priority = ?, "
            "completed_at = ?, revision = revision + 1 WHERE id = ?",
            (title, body, assignee, status, priority, completed_at, identifier),
        )
        _ensure_builtin_lists(conn, [status])
        if not move:
            _set_profile(conn, identifier, data)
            if "attachments" in data:
                _set_attachments(conn, identifier, data["attachments"])
        return _saved_task(conn, identifier)


def merge_tasks(tasks, project=None, *, lists=(), profiles=None):
    with board_connection(project) as conn:
        conn.execute("BEGIN IMMEDIATE")
        existing = {lane["id"]: lane["label"] for lane in _lists(conn)}
        starter = [(key, label) for key, label in BUILTIN_LISTS.items() if key in STARTER_STATUSES]
        if lists and list(existing.items()) == starter and not _occupied_statuses(conn):
            conn.execute("DELETE FROM lists")
            existing.clear()
        added = [(key, label) for key, label in lists if key not in existing]
        conn.executemany(
            "INSERT INTO lists (id, label, position) VALUES (?, ?, ?)",
            ((key, label, index) for index, (key, label) in enumerate(added, start=len(existing))),
        )
        imported = 0
        for task in tasks:
            inserted = conn.execute(
                f"INSERT INTO tasks ({TASK_FIELDS}) VALUES (?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT(id) DO NOTHING",
                task,
            ).rowcount
            imported += inserted
            if inserted and profiles and (profile := profiles.get(task[0])) is not None:
                _set_profile(conn, task[0], {"profile": profile})
        if conn.execute("SELECT COUNT(*) FROM tasks").fetchone()[0] > MAX_TASKS:
            raise ValueError(f"Import would exceed the board limit of {MAX_TASKS:,} cards.")
        _ensure_builtin_lists(conn, _occupied_statuses(conn))
        return imported
