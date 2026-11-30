import asyncio
import io
import json

from flask import send_file
from helpers import projects
from helpers.api import ApiHandler, Request, Response
from usr.plugins.welcome_kanban.helpers import board, workflow
from usr.plugins.welcome_kanban.helpers.transfer import export_tasks, import_tasks


class Board(ApiHandler):
    async def process(self, input: dict, request: Request):
        try:
            if request.mimetype == "multipart/form-data":
                project = workflow.project_scope(request.form.get("project"))
                upload = request.files.get("board")
                if not upload or not upload.filename:
                    raise ValueError("Choose a Hermes board archive or SQLite snapshot.")
                return await asyncio.to_thread(import_tasks, upload.stream, project)

            if not isinstance(input, dict):
                raise ValueError("Invalid board request.")
            project = workflow.project_scope(input.get("project"))
            action = input.get("action")
            if action == "profiles":
                return {"profiles": workflow.profile_options(project), "presets": workflow.preset_options()}
            if action == "list":
                return {
                    **await asyncio.to_thread(board.read_board, project),
                    "projects": [{"id": item["name"], "label": item["title"] or item["name"]}
                                 for item in projects.get_active_projects_list()],
                    "options": workflow.board_options(project),
                    "jobs": workflow.board_jobs(project),
                }
            if action in ("save_list", "remove_list"):
                return await asyncio.to_thread(
                    board.change_list, input.get("list"), remove=action == "remove_list", project=project,
                )
            if action in ("save", "move"):
                card = input.get("task")
                if action == "save":
                    workflow.validate_card_profile(project, card)
                task = await asyncio.to_thread(board.save_task, card, move=action == "move", project=project)
                return {"task": task}
            if action in ("run", "schedule", "cancel_schedule"):
                if action == "schedule" and not input.get("when"):
                    raise ValueError("Choose a future date and time.")
                return await workflow.dispatch(
                    project, input.get("task"),
                    when=input.get("when") if action == "schedule" else None,
                    cancel=action == "cancel_schedule",
                )
            if action in ("orchestrator", "brief"):
                card_id = input.get("id")
                if action == "brief":
                    return {"markdown": workflow.brief(board.get_card(project, card_id), project)}
                prompt = workflow.chat_prompt(board.get_card(project, card_id), project) if card_id else ""
                return {"context_id": workflow.orchestrator_chat(project), "prompt": prompt}
            if action == "markdown":
                data = await asyncio.to_thread(board.read_board, project)
                markdown = workflow.markdown_board(data, project)
                return send_file(io.BytesIO(markdown.encode()), download_name="kanban.md",
                                 mimetype="text/markdown", as_attachment=True, max_age=0)
            if action == "export":
                archive = await asyncio.to_thread(export_tasks, project)
                return send_file(archive, download_name="welcome-kanban.tar.gz",
                                 mimetype="application/gzip", as_attachment=True, max_age=0)
            raise ValueError("Unknown board action.")
        except (ValueError, board.Conflict) as error:
            return Response(
                json.dumps({"error": str(error)}),
                status=409 if isinstance(error, board.Conflict) else 400,
                mimetype="application/json",
            )
