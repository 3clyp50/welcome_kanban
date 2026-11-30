import json

from helpers import projects
from helpers.tool import Response, Tool
from usr.plugins.welcome_kanban.helpers import board, workflow


class KanbanTool(Tool):
    async def execute(self, action="", id="", revision=None, status="", task=None, when=None, **kwargs):
        try:
            context = self.agent.context
            project = workflow.project_scope(projects.get_context_project_name(context))
            assigned = context.get_data(workflow.WORKER)
            if assigned:
                if assigned != {"project": project, "card": id} or action not in ("show", "move"):
                    raise ValueError("This worker can only read or update its own card.")
                if action == "move" and status not in ("running", "blocked", "review", "done"):
                    raise ValueError("Workers can record progress, a blocker, review, or completion.")
            elif action not in ("list", "show"):
                profile = workflow.resolve_profile(project, workflow.config(project).get("orchestrator_profile"))
                if self.agent.config.profile != profile:
                    raise ValueError("Use this board’s configured orchestrator profile to change cards.")

            if action == "list":
                data = board.read_board(project)
                result = {
                    "project": project,
                    "lists": data["lists"],
                    "total": len(data["tasks"]),
                    "cards": [{key: card[key] for key in ("id", "title", "status", "revision", "profile")}
                              for card in data["tasks"] if card["status"] != "archived"][:50],
                }
            elif action == "show":
                result = board.get_card(project, id)
            elif action in ("create", "edit"):
                workflow.validate_card_profile(project, task)
                if action == "create":
                    task = {key: value for key, value in task.items() if key not in ("id", "revision")}
                else:
                    if not id or type(revision) is not int:
                        raise ValueError("Supply the card ID and current revision to edit it.")
                    task = {**board.get_card(project, id), **task, "id": id, "revision": revision}
                result = board.save_task(task, project=project)
            elif action == "move":
                result = board.save_task({"id": id, "revision": revision, "status": status}, move=True, project=project)
            elif action in ("run", "schedule", "cancel_schedule"):
                if action == "schedule" and not when:
                    raise ValueError("Supply a future ISO datetime including its timezone.")
                result = await workflow.dispatch(
                    project, {"id": id, "revision": revision},
                    when=when if action == "schedule" else None, cancel=action == "cancel_schedule",
                )
            else:
                raise ValueError("Unknown action. Load the welcome-kanban skill for the tool contract.")
            return Response(message=json.dumps(result, ensure_ascii=False), break_loop=False)
        except (ValueError, board.Conflict) as error:
            return Response(message=str(error), break_loop=False)
