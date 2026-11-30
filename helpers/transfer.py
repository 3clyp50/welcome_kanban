"""Card transfer using Hermes' version 1 board archive (and SQLite snapshots)."""

from contextlib import closing
import gzip
import io
import json
from pathlib import Path, PurePosixPath
import sqlite3
import tarfile
import tempfile
import time
import zlib

from helpers.file_transfers import copy_stream
from usr.plugins.welcome_kanban.helpers.board import (
    BUILTIN_LISTS, MAX_TASKS, STATUSES, TASK_FIELDS, TASK_SCHEMA, clean_text, merge_tasks,
    read_board, task_id, task_values,
)

ARCHIVE_FORMAT = "hermes-kanban-board"
FILE_LIMIT = 80 * 1024 * 1024
SQLITE_HEADER = b"SQLite format 3\0"
PORTABLE_STATUSES = {"running": "ready", "scheduled": "todo"}


def _archive_database(stream, target):
    # Bound the entire inflated stream before tarfile reads any extended headers.
    with tempfile.TemporaryFile() as uncompressed, gzip.GzipFile(fileobj=stream) as inflated:
        copy_stream(inflated, uncompressed, FILE_LIMIT)
        uncompressed.seek(0)
        with tarfile.open(fileobj=uncompressed, mode="r:") as archive:
            members = {}
            roots = set()
            for member in archive:
                path = PurePosixPath(member.name)
                if path.is_absolute() or ".." in path.parts or not (member.isdir() or member.isfile()):
                    raise ValueError("The board archive contains an invalid entry.")
                if path.parts:
                    roots.add(path.parts[0])
                if len(path.parts) == 2 and path.name in {"manifest.json", "kanban.db"}:
                    if not member.isfile() or path.name in members:
                        raise ValueError("The board archive contains duplicate or invalid data.")
                    members[path.name] = member
            if len(roots) != 1 or members.keys() != {"manifest.json", "kanban.db"}:
                raise ValueError("Expected one Hermes board with a manifest and kanban.db.")
            with archive.extractfile(members["manifest.json"]) as manifest_file:
                content = manifest_file.read(65_537)
                if len(content) > 65_536:
                    raise ValueError("The board manifest is too large.")
                manifest = json.loads(content.decode("utf-8-sig"))
            if (
                not isinstance(manifest, dict)
                or manifest.get("format") != ARCHIVE_FORMAT
                or type(manifest.get("format_version")) is not int
                or manifest["format_version"] != 1
            ):
                raise ValueError("Expected a version 1 Hermes board archive.")
            with archive.extractfile(members["kanban.db"]) as database, target.open("wb") as output:
                copy_stream(database, output, FILE_LIMIT)


def _table_fields(conn, name):
    info = conn.execute(f"PRAGMA main.table_list('{name}')").fetchone()
    if info is None:
        return ()
    if info["type"] != "table":
        raise ValueError(f"The file does not contain a valid {name} table.")
    return {row["name"] for row in conn.execute(f"PRAGMA main.table_xinfo('{name}')") if not row["hidden"]}


def _read_metadata(conn):
    lists, cards = {}, {}
    fields = _table_fields(conn, "a0_kanban_lists")
    if fields:
        if not {"id", "label", "position"} <= fields:
            raise ValueError("The board contains invalid Agent Zero list metadata.")
        for key, label, position in conn.execute(
            "SELECT id, label, position FROM a0_kanban_lists ORDER BY position, id"
        ):
            key = task_id(key)
            if (
                key in lists or (key not in BUILTIN_LISTS and not key.startswith("l-"))
                or type(position) is not int or position < 0
            ):
                raise ValueError("The board contains invalid Agent Zero list metadata.")
            lists[key] = clean_text(label, "List name", 60, required=True)

    fields = _table_fields(conn, "a0_kanban_cards")
    if fields:
        if not {"task_id", "list_id", "profile"} <= fields:
            raise ValueError("The board contains invalid Agent Zero card metadata.")
        for key, list_id, profile in conn.execute(
            "SELECT task_id, list_id, profile FROM a0_kanban_cards LIMIT ?", (MAX_TASKS + 1,),
        ):
            key = task_id(key)
            if key in cards or len(cards) == MAX_TASKS:
                raise ValueError("The board contains invalid Agent Zero card metadata.")
            if list_id is not None and (list_id not in lists or list_id in BUILTIN_LISTS):
                raise ValueError("The card refers to an unknown custom list.")
            if profile is not None:
                profile = clean_text(profile, "Worker profile", 255, required=True, trim=False)
            cards[key] = (list_id, profile)
    return lists, cards


def _read_board(database):
    with database.open("rb") as source:
        if source.read(len(SQLITE_HEADER)) != SQLITE_HEADER:
            raise ValueError("The file does not contain a SQLite board.")
    with closing(sqlite3.connect(database.as_uri() + "?mode=ro&immutable=1", uri=True)) as conn:
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA trusted_schema = OFF")
        fields = _table_fields(conn, "tasks")
        if not fields:
            raise ValueError("The file does not contain a Hermes tasks table.")
        if not {"id", "title", "status", "created_at"} <= fields:
            raise ValueError("The tasks table is missing required Hermes columns.")
        lists, cards = _read_metadata(conn)
        columns = ", ".join(name if name in fields else f"NULL AS {name}" for name in TASK_FIELDS.split(", "))
        rows = conn.execute(f"SELECT {columns} FROM tasks LIMIT ?", (MAX_TASKS + 1,))
        tasks = []
        for row in rows:
            if len(tasks) == MAX_TASKS:
                raise ValueError(f"A single import supports up to {MAX_TASKS:,} cards.")
            title, body, assignee, status, priority = task_values({
                **dict(row),
                "priority": 0 if row["priority"] is None else row["priority"],
            })
            created, completed = row["created_at"], row["completed_at"]
            if type(created) is not int or (completed is not None and type(completed) is not int):
                raise ValueError("The board contains an invalid task timestamp.")
            key = task_id(row["id"])
            list_id, _ = cards.get(key, (None, None))
            # Hermes can automatically promote To do cards to Ready.
            if status in ("todo", "ready") and list_id is not None:
                status = list_id
            tasks.append((key, title, body, assignee, status, priority, created, completed))
        profiles = {key: profile for key, (_, profile) in cards.items() if profile is not None}
        return tasks, list(lists.items()), profiles


def import_tasks(upload, project=None):
    with tempfile.TemporaryDirectory(prefix="welcome-kanban-") as directory:
        database = Path(directory) / "kanban.db"
        with tempfile.TemporaryFile() as stream:
            copy_stream(upload, stream, FILE_LIMIT)
            stream.seek(0)
            magic = stream.read(2)
            stream.seek(0)
            try:
                if magic == b"\x1f\x8b":
                    _archive_database(stream, database)
                else:
                    with database.open("wb") as output:
                        copy_stream(stream, output, FILE_LIMIT)
                tasks, lists, profiles = _read_board(database)
            except (sqlite3.DatabaseError, tarfile.TarError, gzip.BadGzipFile, EOFError, zlib.error) as exc:
                raise ValueError("Could not read this Hermes board file.") from exc
    imported = merge_tasks(tasks, project, lists=lists, profiles=profiles)
    return {"imported": imported, "skipped": len(tasks) - imported}


def export_tasks(project=None):
    board = read_board(project)
    tasks = board["tasks"]
    slug = "welcome-kanban"
    now = int(time.time())
    output = io.BytesIO()
    with tempfile.TemporaryDirectory(prefix="welcome-kanban-") as directory:
        database = Path(directory) / "kanban.db"
        # Hermes adds its dispatcher and history tables when opening this portable schema.
        with closing(sqlite3.connect(database)) as conn, conn:
            conn.execute(f"CREATE TABLE tasks ({TASK_SCHEMA})")
            conn.executemany(
                f"INSERT INTO tasks ({TASK_FIELDS}) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    (task["id"], task["title"], task["body"], task["assignee"],
                     PORTABLE_STATUSES.get(task["status"], task["status"] if task["status"] in STATUSES else "todo"),
                     task["priority"],
                     task["created_at"], task["completed_at"])
                    for task in tasks
                ),
            )
            # Hermes snapshots the database through the round trip.
            conn.execute(
                "CREATE TABLE a0_kanban_lists ("
                "id TEXT PRIMARY KEY NOT NULL, label TEXT NOT NULL, position INTEGER NOT NULL)"
            )
            conn.executemany(
                "INSERT INTO a0_kanban_lists VALUES (?, ?, ?)",
                ((lane["id"], lane["label"], index) for index, lane in enumerate(board["lists"])),
            )
            conn.execute("CREATE TABLE a0_kanban_cards (task_id TEXT PRIMARY KEY NOT NULL, list_id TEXT, profile TEXT)")
            conn.executemany(
                "INSERT INTO a0_kanban_cards VALUES (?, ?, ?)",
                (
                    (task["id"], task["status"] if task["status"] not in STATUSES else None, task["profile"] or None)
                    for task in tasks if task["status"] not in STATUSES or task["profile"]
                ),
            )
        metadata = {"slug": slug, "name": "Welcome Kanban", "description": "Task cards from Agent Zero."}
        manifest = {
            "format": ARCHIVE_FORMAT, "format_version": 1, "board": slug,
            "board_name": metadata["name"], "exported_at": now,
            "includes": {"attachments": False, "logs": False},
            "counts": {key: 0 for key in (
                "task_links", "task_comments", "task_events", "task_runs", "task_attachments",
                "attachment_files", "log_files",
            )},
        }
        manifest["counts"]["tasks"] = len(tasks)
        with tarfile.open(fileobj=output, mode="w:gz") as archive:
            for name, value in (("manifest.json", manifest), ("board.json", metadata)):
                data = json.dumps(value).encode("utf-8")
                member = tarfile.TarInfo(f"{slug}/{name}")
                member.size, member.mtime = len(data), now
                archive.addfile(member, io.BytesIO(data))
            archive.add(database, arcname=f"{slug}/kanban.db")
    output.seek(0)
    return output
