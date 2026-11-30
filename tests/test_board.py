import io
import sqlite3
import tarfile

import pytest

from usr.plugins.welcome_kanban.helpers import board, transfer


@pytest.fixture(autouse=True)
def isolate_board(tmp_path, monkeypatch):
    monkeypatch.setattr(board.files, "get_abs_path", lambda *args: str(tmp_path / "board.db"))


def test_move_preserves_metadata_and_rejects_stale_edits():
    original = board.save_task({"title": "Ship", "body": "First\n\nSecond\n", "assignee": "pilot", "priority": 2})
    moved = board.save_task({
        "id": original["id"], "revision": original["revision"], "status": "done",
    }, move=True)
    assert moved["completed_at"] is not None
    assert (moved["body"], moved["assignee"], moved["priority"]) == ("First\n\nSecond\n", "pilot", 2)
    with pytest.raises(board.Conflict):
        board.save_task({**original, "title": "Stale title"})
    assert board.list_tasks() == [moved]


def test_attachment_paths_survive_moves_and_partial_edits():
    path = "/a0/usr/workdir/Reference notes.md"
    original = board.save_task({"title": "Read the notes", "attachments": [path, path]})
    moved = board.save_task({
        "id": original["id"], "revision": original["revision"], "status": "done",
    }, move=True)
    assert moved["attachments"] == [path]
    edited = board.save_task({key: value for key, value in moved.items() if key != "attachments"})
    assert edited["attachments"] == [path]
    with pytest.raises(ValueError, match="absolute Agent Zero"):
        board.save_task({**edited, "attachments": ["relative/path"]})
    assert board.list_tasks() == [edited]
    cleared = board.save_task({**edited, "attachments": []})
    assert cleared["attachments"] == []


def test_archive_round_trip_and_duplicate_import(tmp_path, monkeypatch):
    original = board.save_task({"title": "Carry over", "status": "running"})
    archive = transfer.export_tasks().getvalue()
    monkeypatch.setattr(board.files, "get_abs_path", lambda *args: str(tmp_path / "target.db"))
    assert transfer.import_tasks(io.BytesIO(archive)) == {"imported": 1, "skipped": 0}
    assert board.list_tasks() == [{**original, "status": "ready"}]
    saved = board.save_task({**board.list_tasks()[0], "title": "Edited"})
    assert transfer.import_tasks(io.BytesIO(archive)) == {"imported": 0, "skipped": 1}
    assert board.list_tasks() == [saved]


def test_import_rejects_non_tables_and_archive_links(tmp_path):
    source = tmp_path / "source.db"
    with sqlite3.connect(source) as conn:
        conn.execute("CREATE VIEW tasks AS SELECT 'task' AS id")
    with source.open("rb") as upload, pytest.raises(ValueError, match="tasks table"):
        transfer.import_tasks(upload)
    upload = io.BytesIO()
    with tarfile.open(fileobj=upload, mode="w:gz") as archive:
        member = tarfile.TarInfo("board/kanban.db")
        member.type = tarfile.SYMTYPE
        member.linkname = "../../private.db"
        archive.addfile(member)
    upload.seek(0)
    with pytest.raises(ValueError, match="invalid entry"):
        transfer.import_tasks(upload)
    assert board.list_tasks() == []


def test_lists_start_simple_and_can_be_added_renamed_reordered_and_removed():
    assert [lane["id"] for lane in board.read_board()["lists"]] == ["todo", "done"]
    added = board.change_list({"label": "Ideas"})
    identifier = added["list_id"]
    assert added["lists"][-1]["label"] == "Ideas"

    renamed = board.change_list({"id": identifier, "label": "Next up", "position": 0})
    assert [lane["label"] for lane in renamed["lists"]] == ["Next up", "To do", "Done"]
    task = board.save_task({"title": "Plan the release", "status": identifier})
    moved = board.change_list({"id": identifier, "position": 2})
    assert [lane["label"] for lane in moved["lists"]] == ["To do", "Done", "Next up"]
    assert board.read_board()["tasks"] == [task]
    with pytest.raises(ValueError, match="move its tasks"):
        board.change_list({"id": identifier}, remove=True)

    board.save_task({"id": task["id"], "revision": task["revision"], "status": "done"}, move=True)
    removed = board.change_list({"id": identifier}, remove=True)
    assert [lane["id"] for lane in removed["lists"]] == ["todo", "done"]
    assert board.read_board()["tasks"][0]["status"] == "done"


def test_legacy_database_adds_back_only_lists_with_existing_cards(tmp_path):
    with sqlite3.connect(tmp_path / "board.db") as conn:
        conn.execute(f"CREATE TABLE tasks ({board.TASK_SCHEMA}, revision INTEGER NOT NULL DEFAULT 1)")
        conn.executemany(
            "INSERT INTO tasks (id, title, status, created_at) VALUES (?, ?, ?, 1)",
            [("t_1", "Working", "review"), ("t_2", "Waiting", "blocked"), ("t_3", "Hidden", "archived")],
        )
    result = board.read_board()
    assert [lane["id"] for lane in result["lists"]] == ["todo", "running", "blocked", "done"]
    assert [task["status"] for task in result["tasks"]] == ["review", "blocked", "archived"]


def test_hermes_transfer_restores_lists_and_profiles_and_respects_status_edits(tmp_path, monkeypatch):
    identifier = board.change_list({"label": "Idées"})["list_id"]
    board.change_list({"id": identifier, "position": 0})
    board.change_list({"id": "todo", "label": "Next up"})
    board.change_list({"label": "Empty list"})
    custom = board.save_task({"title": "Idea", "status": identifier, "profile": "editor"})
    moved = board.save_task({"title": "Will move in Hermes", "status": identifier, "profile": "writer"})
    source = board.read_board()

    with tarfile.open(fileobj=transfer.export_tasks(), mode="r:gz") as archive:
        database = tmp_path / "hermes.db"
        with archive.extractfile("welcome-kanban/kanban.db") as snapshot:
            database.write_bytes(snapshot.read())
    with sqlite3.connect(database) as conn:
        assert conn.execute("SELECT DISTINCT status FROM tasks").fetchall() == [("todo",)]
        conn.execute("UPDATE tasks SET status = 'ready' WHERE id = ?", (custom["id"],))
        conn.execute("UPDATE tasks SET status = 'blocked' WHERE id = ?", (moved["id"],))
    monkeypatch.setattr(board.files, "get_abs_path", lambda *args: str(tmp_path / "receiver.db"))
    with database.open("rb") as upload:
        assert transfer.import_tasks(upload) == {"imported": 2, "skipped": 0}
    received = board.read_board()
    assert {task["id"]: task for task in received["tasks"]} == {
        custom["id"]: custom, moved["id"]: {**moved, "status": "blocked"},
    }
    assert received["lists"][:-1] == source["lists"]
    assert received["lists"][-1]["id"] == "blocked"


def test_hermes_import_merges_lists_without_overwriting_local_cards():
    identifier = board.change_list({"label": "Incoming list"})["list_id"]
    original = board.save_task({"title": "Original", "profile": "editor"})
    archive = transfer.export_tasks().getvalue()
    local = board.save_task({**original, "title": "Local edit", "profile": "writer"})
    board.change_list({"id": identifier}, remove=True)
    board.change_list({"id": "done", "position": 0, "label": "Shipped"})

    assert transfer.import_tasks(io.BytesIO(archive)) == {"imported": 0, "skipped": 1}
    assert board.list_tasks() == [local]
    assert [lane["label"] for lane in board.read_board()["lists"]] == ["Shipped", "To do", "Incoming list"]


def test_plain_hermes_snapshot_and_invalid_agent_zero_metadata(tmp_path):
    database = tmp_path / "hermes.db"
    with sqlite3.connect(database) as conn:
        conn.execute("CREATE TABLE tasks (id TEXT, title TEXT, status TEXT, created_at INTEGER)")
        conn.execute("INSERT INTO tasks VALUES ('t_1', 'Native card', 'blocked', 1)")
    with database.open("rb") as upload:
        assert transfer.import_tasks(upload) == {"imported": 1, "skipped": 0}
    assert board.list_tasks()[0]["profile"] is None
    assert [lane["id"] for lane in board.read_board()["lists"]] == ["todo", "done", "blocked"]
    with sqlite3.connect(database) as conn:
        conn.execute("CREATE VIEW a0_kanban_lists AS SELECT 'todo' AS id")
    with database.open("rb") as upload, pytest.raises(ValueError, match="a0_kanban_lists table"):
        transfer.import_tasks(upload)
