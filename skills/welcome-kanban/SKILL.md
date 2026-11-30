---
name: welcome-kanban
description: "Work Agent Zero project Kanban cards in chat, manage the board, or hand off explicitly approved work to an independent worker."
triggers:
  - "Kanban card"
  - "project Kanban"
  - "work the board"
metadata:
  tool:
    name: welcome_kanban
    parameters:
      type: object
      required: [action]
      properties:
        action: {type: string, enum: [list, show, create, edit, move, run, schedule, cancel_schedule]}
        id: {type: string}
        revision: {type: integer}
        status: {type: string}
        when: {type: string, description: "Future ISO 8601 date and time with an offset"}
        task:
          type: object
          properties:
            title: {type: string}
            body: {type: string}
            status: {type: string}
            assignee: {type: string}
            priority: {type: integer}
            profile: {type: string}
            attachments:
              type: array
              items: {type: string, description: "An absolute path to a file in Agent Zero"}
---

# Work a Kanban card

The board belongs to the current chat's Agent Zero project. A chat without a project uses the **No project** board. The configured orchestrator profile manages cards. A separate worker is assigned only one card.

1. Read the card with `{"action":"show","id":"t_example"}`. If no ID was given, list the board first. Use the card's current revision when writing.
2. Keep work in this chat when the request is to work a card in chat. Set progress with `{"action":"move","id":"t_example","revision":1,"status":"running"}` and continue the work from this conversation. Use the new revision returned by the tool when updating again.
3. Use `done` after meeting the card's acceptance criteria. Use `review` when a person still needs to review the result, or `blocked` when input is needed. Give the user a concise handoff in chat.
4. Use `run` or `schedule` only when the user asks for separate execution. A scheduled run needs a future timestamp with an offset such as `2027-01-08T09:00:00+01:00`. Use `cancel_schedule` to clear an upcoming run. A worker may read and update its assigned card and returns its handoff in its own chat.

Use `create` with a `task` containing the title and description. Use `edit` with the current ID, revision, and the fields to change. `list` returns available lists and the first 50 active cards; `show` retrieves the full brief. Moving a card only updates its board status.

## Portable briefs

The board can export its cards as ordinary Markdown. Each card carries a title, ID, board, list, optional assignee or worker profile, description, and any attachment paths. Use your usual file tools to read attachments. An assistant with access to the referenced files can work from the brief and return a handoff under the card ID for the orchestrator to record.
