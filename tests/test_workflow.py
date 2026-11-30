import asyncio
import io
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from helpers import task_scheduler
from usr.plugins.welcome_kanban.helpers import board, transfer, workflow


@pytest.fixture
def boards(tmp_path, monkeypatch):
    monkeypatch.setattr(board, "files", SimpleNamespace(get_abs_path=lambda *parts: tmp_path.joinpath(*parts)))


def test_project_scopes_and_portable_briefs(boards):
    personal = board.save_task({"title": "Personal card"})
    path = "/a0/usr/projects/one/Reference notes.md"
    card = board.save_task({
        "title": "Project card", "body": "Describe the output.", "profile": "editor", "attachments": [path],
    }, project="one")
    board.change_list({"label": "Ideas"}, project="one")
    assert board.list_tasks() == [personal]
    assert board.list_tasks("two") == []
    assert [lane["label"] for lane in board.read_board("one")["lists"]] == ["To do", "Done", "Ideas"]
    result = workflow.markdown_board(board.read_board("one"), "one")
    assert card["id"] in result and "Describe the output." in result and "Personal card" not in result
    assert path in result and path in workflow.chat_prompt(card, "one")
    assert transfer.import_tasks(io.BytesIO(transfer.export_tasks("one").getvalue()), "two")["imported"] == 1
    assert board.list_tasks("two")[0]["profile"] == "editor"


def test_edit_keeps_imported_profile_when_unavailable(boards, monkeypatch):
    project = "one"
    monkeypatch.setattr(workflow.subagents, "get_available_agents_dict", lambda project: {})
    original = board.save_task({"title": "Imported card", "profile": "editor"}, project=project)
    workflow.validate_card_profile(project, {**original, "title": "Local edit"})
    with pytest.raises(ValueError, match="enabled for this project"):
        workflow.validate_card_profile(project, {**original, "profile": "writer"})
    with pytest.raises(ValueError, match="enabled for this project"):
        workflow.resolve_profile(project, original["profile"])


def test_schedule_cancel_and_rearm_through_native_scheduler(boards, tmp_path, monkeypatch):
    async def exercise():
        project = "one"
        card = board.save_task({"title": "Prepare the brief"}, project=project)
        when = (datetime.now(timezone.utc) + timedelta(days=1)).isoformat()
        queued = await workflow.dispatch(project, card, when=when)
        job_id = board.job_links(project)[card["id"]]
        initial_context = scheduler.get_task_by_uuid(job_id).context_id

        assert queued["jobs"][card["id"]]["state"] == "scheduled"
        assert queued["jobs"][card["id"]]["next_run"] == when
        with pytest.raises(board.Conflict):
            await workflow.dispatch(project, card, when=when)
        with pytest.raises(board.Conflict):
            await workflow.dispatch(project, queued["task"], when=when)

        cleared = await workflow.dispatch(project, queued["task"], cancel=True)
        assert cleared["jobs"][card["id"]]["next_run"] is None
        started = await workflow.dispatch(project, cleared["task"])
        assert launched == [job_id]
        assert board.job_links(project) == {card["id"]: job_id}
        assert started["task"]["revision"] == queued["task"]["revision"] + 1
        for _ in range(100):
            if scheduler.get_task_by_uuid(job_id).plan.done:
                break
            await asyncio.sleep(0.02)
        await scheduler.reload()
        job = scheduler.get_task_by_uuid(job_id)
        assert job.context_id != initial_context
        assert job.last_result == "Test handoff" and job.plan.done

    monkeypatch.setattr(workflow, "_worker_profile", lambda project, card: "agent0")
    monkeypatch.setattr(workflow, "config", lambda project: {})
    monkeypatch.setattr(workflow.projects, "load_basic_project_data", lambda project: {"color": ""})
    monkeypatch.setattr(task_scheduler, "_task_file_path", lambda: str(tmp_path / "scheduler.json"))
    monkeypatch.setattr(task_scheduler.SchedulerTaskList, "get", classmethod(lambda cls: cls()))
    monkeypatch.setattr(task_scheduler.TaskScheduler, "_instance", None)
    scheduler = task_scheduler.TaskScheduler.get()
    launched = []

    def launch(plugin, hook, *, task, cancel_event):
        assert plugin == workflow.PLUGIN and hook == "run_scheduled_task"
        assert task.plan.in_progress is not None
        launched.append(task.uuid)
        return "Test handoff"

    monkeypatch.setattr(workflow.plugins, "get_toggle_state", lambda name: "enabled")
    monkeypatch.setattr(workflow.plugins, "call_plugin_hook", launch)
    asyncio.run(exercise())


def test_orchestrator_reuses_the_chat_for_its_own_project(monkeypatch):
    class Chat:
        def __init__(self, project, profile, data):
            self.project, self.data = project, data
            self.id = "context-" + project
            self.config = SimpleNamespace(profile=profile)
            self.agent0 = SimpleNamespace(config=self.config)

        def get_data(self, key):
            return self.data.get(key)

        def set_data(self, key, value):
            self.data[key] = value

        def is_running(self):
            return False

    chats = [Chat("two", "planner", {workflow.ORCHESTRATOR: "one"})]
    monkeypatch.setattr(workflow.AgentContext, "all", lambda: chats)
    monkeypatch.setattr(workflow.projects, "get_context_project_name", lambda chat: chat.project)
    monkeypatch.setattr(workflow.projects, "load_basic_project_data", lambda project: {"title": project})
    options = {"orchestrator_profile": "planner", "orchestrator_preset": "Small"}
    monkeypatch.setattr(workflow, "config", lambda project: options)
    monkeypatch.setattr(workflow, "resolve_profile", lambda project, profile: profile)
    monkeypatch.setattr(workflow.model_config, "get_preset_by_name", lambda name: {"name": name})
    monkeypatch.setattr(workflow.model_config, "get_embedding_model_config", lambda agent: {})
    monkeypatch.setattr(workflow.persist_chat, "save_tmp_chat", lambda context: None)
    monkeypatch.setattr(workflow, "_notify_model_override_changed", lambda context: None)

    def create(name, project, profile, data):
        chat = Chat(project, profile, data)
        chats.append(chat)
        return chat

    monkeypatch.setattr(workflow, "_new_chat", create)
    assert workflow.orchestrator_chat("one") == "context-one"
    assert chats[-1].get_data("chat_model_override") == {"preset_name": "Small"}
    options["orchestrator_preset"] = "Large"
    assert workflow.orchestrator_chat("one") == "context-one"
    assert chats[-1].get_data("chat_model_override") == {"preset_name": "Large"}
    options["orchestrator_preset"] = ""
    assert workflow.orchestrator_chat("one") == "context-one"
    assert chats[-1].get_data("chat_model_override") is None
    chats[-1].set_data("chat_model_override", {"preset_name": "Manually selected"})
    assert workflow.orchestrator_chat("one") == "context-one"
    assert chats[-1].get_data("chat_model_override") == {"preset_name": "Manually selected"}
    assert len(chats) == 2


def test_worker_reads_the_linked_card_and_creates_a_fresh_chat(boards, monkeypatch):
    from threading import Event

    project = "one"
    path = "/a0/usr/projects/one/evidence.md"
    card = board.save_task({
        "title": "Separate task", "body": "Include evidence.", "attachments": [path],
    }, project=project)
    board.link_job(project, card["id"], card["revision"], "job-for-card")
    task = SimpleNamespace(
        uuid="job-for-card", prompt=card["id"], context_id="worker-chat",
        project_name=project, plan=SimpleNamespace(in_progress=True),
    )
    calls = []

    class Chat:
        agent0 = object()

        def communicate(self, message):
            calls.append(message.message)
            return SimpleNamespace(is_ready=lambda: True, result_sync=lambda: "Handoff")

    monkeypatch.setattr(workflow, "project_scope", lambda value: value)
    monkeypatch.setattr(workflow, "_worker_profile", lambda project, card: "worker-profile")
    monkeypatch.setattr(workflow, "config", lambda project: {"worker_preset": "Small"})
    monkeypatch.setattr(workflow.model_config, "get_preset_by_name", lambda name: {"name": name})
    monkeypatch.setattr(workflow.AgentContext, "get", lambda identifier: None)
    monkeypatch.setattr(workflow.plugins, "get_enabled_plugins", lambda agent: [workflow.PLUGIN])
    monkeypatch.setattr(workflow.message_queue, "log_user_message", lambda *args: None)
    monkeypatch.setattr(workflow.persist_chat, "save_tmp_chat", lambda context: None)

    def create(name, project, profile, identifier, data):
        calls.append((project, profile, identifier, data))
        return Chat()

    monkeypatch.setattr(workflow, "_new_chat", create)
    assert workflow.run_worker(task, Event()) == "Handoff"
    assert calls[0] == (project, "worker-profile", "worker-chat", {
        workflow.WORKER: {"project": project, "card": card["id"]},
        "chat_model_override": {"preset_name": "Small"},
    })
    assert "Include evidence." in calls[1] and card["id"] in calls[1]
    assert path in calls[1]
    task.plan.in_progress = False
    with pytest.raises(ValueError, match="Arm this card"):
        workflow.run_worker(task, Event())
