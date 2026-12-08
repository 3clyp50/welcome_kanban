from datetime import datetime, timedelta, timezone
import re
from threading import Lock
from uuid import uuid4

from agent import AgentContext, UserMessage
from helpers import files, message_queue, persist_chat, plugins, projects, settings, subagents
from helpers.state_monitor_integration import mark_dirty_all
from helpers.task_scheduler import PlannedTask, TaskPlan, TaskScheduler, TaskState
from initialize import initialize_agent
from plugins._model_config.api.model_override import _notify_embedding_if_changed, _notify_model_override_changed
from plugins._model_config.helpers import model_config

from usr.plugins.welcome_kanban.helpers import board

PLUGIN = "welcome_kanban"
ORCHESTRATOR = "welcome_kanban_orchestrator"
ORCHESTRATOR_PRESET = "welcome_kanban_orchestrator_preset"
WORKER = "welcome_kanban_worker"
_chat_lock = Lock()
_dispatch_lock = Lock()


def project_scope(value):
    if value is None or value == "":
        return None
    if not isinstance(value, str):
        raise ValueError("Invalid project.")
    name = projects.validate_project_name(value)
    try:
        projects.load_basic_project_data(name)
    except FileNotFoundError as error:
        raise ValueError("This Agent Zero project no longer exists.") from error
    return name


def config(project):
    return plugins.get_plugin_config(PLUGIN, project_name=project) or {}


def profile_options(project):
    return [
        {"id": key, "label": profile.title or key}
        for key, profile in subagents.get_available_agents_dict(project).items()
    ]


def preset_options():
    return [preset["name"] for preset in model_config.get_presets()]


def resolve_preset(value):
    if value is None or value == "":
        return None
    preset = model_config.get_preset_by_name(value) if isinstance(value, str) else None
    if not preset:
        raise ValueError("Choose an available model preset in Kanban settings.")
    return {"preset_name": preset["name"]}


def resolve_profile(project, value):
    name = value or settings.get_settings()["agent_profile"]
    if not isinstance(name, str) or name not in subagents.get_available_agents_dict(project):
        raise ValueError("Choose an agent profile enabled for this project.")
    return name


def board_options(project):
    options = config(project)
    settings_values = settings.get_settings()
    workdir = projects.get_project_folder(project) if project else settings_values["workdir_path"]
    return {
        "profiles": profile_options(project),
        "workdir": files.fix_dev_path(workdir) if workdir else "",
        "orchestrator_profile": options.get("orchestrator_profile") or settings_values["agent_profile"],
        "worker_profile": options.get("worker_profile") or settings_values["agent_profile"],
        "enable_worker_runs": options.get("enable_worker_runs", True) is True,
    }


def validate_card_profile(project, card):
    if not isinstance(card, dict):
        raise ValueError("Invalid card.")
    if "profile" in card:
        if card["profile"]:
            try:
                resolve_profile(project, card["profile"])
            except ValueError:
                if card.get("id") is None or board.get_card(project, card["id"])["profile"] != card["profile"]:
                    raise
        elif card["profile"] not in (None, ""):
            raise ValueError("Invalid worker profile.")


def _new_chat(name, project, profile, identifier=None, data=None):
    context = AgentContext(
        initialize_agent(override_settings={"agent_profile": profile}),
        name=name,
        id=identifier,
        data=data,
    )
    if project:
        projects.activate_project(context.id, project, mark_dirty=False)
    persist_chat.save_tmp_chat(context)
    mark_dirty_all(reason="welcome_kanban.chat")
    return context


def orchestrator_chat(project):
    options = config(project)
    profile = resolve_profile(project, options.get("orchestrator_profile"))
    preset = resolve_preset(options.get("orchestrator_preset"))
    with _chat_lock:
        context = next(
            (chat for chat in AgentContext.all()
             if chat.get_data(ORCHESTRATOR) == (project or "") and projects.get_context_project_name(chat) == project),
            None,
        )
        if context is None:
            name = projects.load_basic_project_data(project)["title"] if project else "No project"
            data = {ORCHESTRATOR: project or ""}
            if preset:
                data.update({ORCHESTRATOR_PRESET: preset, "chat_model_override": preset})
            return _new_chat(f"{name} · Kanban", project, profile, data=data).id
        current_override = context.get_data("chat_model_override")
        managed_override = context.get_data(ORCHESTRATOR_PRESET)
        change_override = current_override != preset and (
            preset is not None or (managed_override is not None and current_override == managed_override)
        )
        change_profile = context.config.profile != profile
        if change_profile or change_override or managed_override != preset:
            if context.is_running():
                raise board.Conflict("Wait for the orchestrator to finish before changing its profile or preset.")
            previous_embedding = model_config.get_embedding_model_config(context.agent0) if change_override else None
            if change_profile:
                context.config = initialize_agent(override_settings={"agent_profile": profile})
                context.agent0.config = context.config
            if change_override:
                context.set_data("chat_model_override", preset)
            context.set_data(ORCHESTRATOR_PRESET, preset)
            persist_chat.save_tmp_chat(context)
            if change_override:
                _notify_model_override_changed(context)
                _notify_embedding_if_changed(previous_embedding, model_config.get_embedding_model_config(context.agent0))
            else:
                mark_dirty_all(reason="welcome_kanban.orchestrator_settings")
        return context.id


def brief(card, project):
    title = " ".join(card["title"].splitlines())
    lines = [f"## {title}", "", f"- Card: `{card['id']}`", f"- Board: {project or 'No project'}",
             f"- List: {card['status']}"]
    if card["assignee"]:
        lines.append(f"- Assignee: {card['assignee']}")
    if card["profile"]:
        lines.append(f"- Worker profile: {card['profile']}")
    for path in card.get("attachments", []):
        fence = "`" * (max((len(run) for run in re.findall(r"`+", path)), default=0) + 1)
        lines.append(f"- Attachment: {fence} {path} {fence}")
    return "\n".join([*lines, "", card["body"] or ""]) + "\n"


def chat_prompt(card, project):
    return (
        f"Work on Kanban card {card['id']} in this chat. Load the welcome-kanban skill and "
        "read the current card before starting. Update the board when work starts, finishes, or needs input.\n\n"
        + brief(card, project)
    )


def markdown_board(data, project):
    lines = [f"# Kanban · {project or 'No project'}", ""]
    for lane in data["lists"]:
        lines.append(f"## {' '.join(lane['label'].splitlines())}\n")
        for card in data["tasks"]:
            if card["status"] in lane["statuses"]:
                lines.append("#" + brief(card, project))
    archived = [card for card in data["tasks"] if card["status"] == "archived"]
    if archived:
        lines.append("## Archived\n")
        lines.extend("#" + brief(card, project) for card in archived)
    return "\n".join(lines)


def board_jobs(project):
    scheduler = TaskScheduler.get()
    jobs = {}
    for card_id, job_id in board.job_links(project).items():
        job = scheduler.get_task_by_uuid(job_id)
        if not job:
            continue
        next_run = job.get_next_run()
        state = job.state.value
        if job.state == TaskState.IDLE:
            state = "scheduled" if next_run else "finished" if job.last_run else "idle"
        jobs[card_id] = {
            "state": state,
            "next_run": next_run.isoformat() if next_run else None,
            "context_id": job.context_id if job.context_id and AgentContext.get(job.context_id) else None,
        }
    return jobs


def _launch_time(value):
    if value is None:
        return datetime.now(timezone.utc) - timedelta(milliseconds=1)
    try:
        stamp = datetime.fromisoformat(value)
        if stamp.utcoffset() is not None and stamp > datetime.now(timezone.utc):
            return stamp
    except (TypeError, ValueError, OverflowError):
        pass
    raise ValueError("Choose a future date and time with a timezone.")


def _worker_profile(project, card):
    options = config(project)
    if options.get("enable_worker_runs", True) is not True:
        raise ValueError("Separate workers are disabled in this board’s settings.")
    return resolve_profile(project, card["profile"] or options.get("worker_profile"))


async def dispatch(project, data, *, when=None, cancel=False):
    if not isinstance(data, dict) or type(data.get("revision")) is not int:
        raise ValueError("Supply the card ID and current revision.")
    card = board.get_card(project, data.get("id"))
    if card["revision"] != data["revision"]:
        raise board.Conflict("This card changed elsewhere. Reopen it and try again.")
    if not cancel:
        if card["status"] in ("archived", "done"):
            raise ValueError("Move this card to an open list before running it.")
        _worker_profile(project, card)
        resolve_preset(config(project).get("worker_preset"))
        launch = _launch_time(when)

    if not _dispatch_lock.acquire(blocking=False):
        raise board.Conflict("Another worker request is being saved. Try again.")
    try:
        scheduler = TaskScheduler.get()
        await scheduler.reload()
        job_id = board.job_links(project).get(card["id"])
        job = scheduler.get_task_by_uuid(job_id) if job_id else None
        if job and (not isinstance(job, PlannedTask) or job.plugin_name != PLUGIN
                    or job.prompt != card["id"] or job.project_name != project):
            raise board.Conflict("The linked worker has changed in Scheduled Tasks.")
        if job and (job.state == TaskState.RUNNING or job.plan.in_progress):
            raise board.Conflict("A worker is already running for this card.")
        if cancel:
            if not job or not job.get_next_run():
                raise ValueError("There is no upcoming run for this card.")
            plan = TaskPlan.create(todo=[], done=job.plan.done)
            if not await scheduler.update_task_checked(
                job.uuid, lambda current: current.state != TaskState.RUNNING and not current.plan.in_progress,
                plan=plan,
            ):
                raise board.Conflict("The worker has already started.")
        else:
            if job and (job.get_next_run() or job.state == TaskState.DISABLED):
                raise board.Conflict("This card already has a schedule or its task is disabled.")
            job_id = job_id or uuid4().hex
            plan = TaskPlan.create(todo=[launch], done=job.plan.done if job else [])
            context_id = uuid4().hex
            board.link_job(project, card["id"], card["revision"], job_id)
            if job:
                if not await scheduler.update_task_checked(
                    job_id, lambda current: current.state in (TaskState.IDLE, TaskState.ERROR)
                    and not current.get_next_run() and not current.plan.in_progress,
                    name=card["title"], state=TaskState.IDLE, context_id=context_id, plan=plan,
                ):
                    raise board.Conflict("The linked worker changed. Refresh the board.")
            else:
                await scheduler.add_task(PlannedTask(
                    uuid=job_id, context_id=context_id, name=card["title"], prompt=card["id"],
                    system_prompt="", plan=plan, project_name=project,
                    project_color=projects.load_basic_project_data(project)["color"] if project else None,
                    plugin_name=PLUGIN,
                ))
            if when is None:
                await scheduler.run_task_by_uuid(job_id)
        return {"task": board.get_card(project, card["id"]), "jobs": board_jobs(project)}
    finally:
        _dispatch_lock.release()


def run_worker(task, cancel_event):
    project = project_scope(task.project_name)
    card = board.get_card(project, task.prompt)
    if board.job_links(project).get(card["id"]) != task.uuid or not task.plan.in_progress:
        raise ValueError("Arm this card from its Kanban board before running a worker.")
    if card["status"] in ("archived", "done"):
        raise ValueError("The card is closed. Reopen it before running a worker.")
    profile = _worker_profile(project, card)
    preset = resolve_preset(config(project).get("worker_preset"))
    if cancel_event.is_set():
        raise RuntimeError("Worker cancelled.")
    if AgentContext.get(task.context_id):
        raise RuntimeError("This worker chat already exists. Start a fresh run from the board.")
    data = {WORKER: {"project": project, "card": card["id"]}}
    if preset:
        data["chat_model_override"] = preset
    context = _new_chat(f"Kanban · {card['title'][:100]}", project, profile, task.context_id, data)
    if PLUGIN not in plugins.get_enabled_plugins(context.agent0):
        raise ValueError("Welcome Kanban is disabled for this project or profile.")
    prompt = (
        f"Work only on Kanban card {card['id']}. Load the welcome-kanban skill to read the card and "
        "record completion or a blocker. Use the project context and return a concise handoff.\n\n"
        + brief(card, project)
    )
    message_id = str(uuid4())
    message_queue.log_user_message(context, prompt, [], message_id)
    running = context.communicate(UserMessage(message=prompt, id=message_id))
    try:
        while not running.is_ready():
            if cancel_event.wait(0.2):
                running.kill()
                raise RuntimeError("Worker cancelled.")
        result = running.result_sync()
        if not isinstance(result, str):
            raise RuntimeError("The worker ended without a result. See the worker chat.")
        return result
    finally:
        persist_chat.save_tmp_chat(context)
