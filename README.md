# Welcome Kanban

Plan work on the Agent Zero welcome screen. Keep a separate board for each project, work cards with an orchestrator in one chat, or run individual cards in separate chats.

![Kanban board on the Agent Zero welcome screen](docs/board.png)

![New task dialog with title, description, list, priority, and assignee fields](docs/new-task.png)

## Use the board

Start with **To do** and **Done**. Use **Add list** to make the board your own. On desktop, drag a list by its grip and drop it onto another list to take that position. The insertion marker shows where it will land. Click a list's name to rename it in place: Enter or clicking away saves, Escape cancels. Open a list's options to set its position with a keyboard or touchscreen, or remove it once it's empty. Keep at least one list on the board.

Use **New task** or add a card directly to a list. Drag cards between lists on desktop, or open a card and change its **List** with a keyboard or touchscreen. Choose **Archived** in the task editor to put a card away. Use **Archive** to see or restore it. The grip in the header moves the entire board within Welcome.

Choose **No project** or an Agent Zero project from the board selector. Each project has separate lists and cards.

Use **Dismiss Kanban** to hide the board from Welcome. **Show all dismissed** brings it back.

In **Attachments**, choose **Add from my computer** to upload files when you save, or **Add from file browser** to attach files already in Agent Zero. You can also paste absolute file paths, one per line, or type `@` on a new line to find files in the board's workspace. The card keeps the paths and includes them in its brief.

Type `@` in **Title**, **Description**, or **Assignee** to insert a workspace, agent, skill, or MCP reference in the same format as the chat composer.

## Work cards with Agent Zero

- Open **Kanban settings** and select a scope. Choose the orchestrator profile and preset, and optionally choose defaults for separate workers. **Inherit** follows Agent Zero’s scoped model settings when the chat has no explicit preset. Project settings can override the global defaults.
- Open **Orchestrator** to return to this board’s chat. Open a card and choose **Start in chat** under **Start work** to draft its brief there. Press **Send** when you're ready. The `welcome-kanban` skill lets the orchestrator read, create, edit, and move cards using that conversation’s project.
- When separate workers are enabled, choose **Run as worker** to start a card immediately, or **Schedule a worker** for a single start using the time zone shown in your browser. A card can override the board’s worker profile. Each separate run gets a fresh conversation with the card and its project. Workers use Agent Zero’s normal project workspace and access settings.
- A scheduled worker reads the current card and effective profile at start time. The card shows the scheduler’s status and links to the worker chat when it exists. Use **Cancel schedule** to clear an upcoming run. Moving a card only changes its list. The agent can explicitly move it to Done, Review, or Blocked as part of its handoff.

## Share Markdown with another agent

Use **Copy brief** for one card or **Export → Download Markdown** for the current board. The brief includes the title, card ID, description, and assignment details. An agent with only the Markdown can use the brief and return its result under the card ID. The Agent Zero orchestrator can record that handoff on the board.

## Take your cards between Agent Zero and Hermes

- In Hermes, use `hermes kanban boards export <board>`. In Agent Zero, choose **Export → Import Hermes cards** and select the archive. A standalone SQLite snapshot of a Hermes board also works. Use a SQLite backup or Hermes' export for a live database so WAL changes are included. Imports merge by task ID and keep any local versions already on the board.
- In Agent Zero, choose **Export → Export for Hermes**. Run `hermes kanban boards import welcome-kanban.tar.gz` in Hermes to create an imported board.

The version 1 archive carries task IDs, titles, descriptions, assignees, priorities, statuses and timestamps. A round trip through Hermes also preserves Agent Zero list names, order, and per-card worker profile overrides. Hermes shows cards from custom lists under **To do** and can automatically promote them to **Ready**. On return, Agent Zero restores the custom list for either status and honors other Hermes statuses, such as **Done** or **Blocked**. **In progress** exports as **Ready** and **Scheduled** exports as **To do**.

A fresh Agent Zero board takes the imported layout. An existing board keeps its list names and order and appends missing lists. Worker profile overrides use the original profile ID. Separate runs require that profile to be enabled in the destination project. Hermes comments, attachments, dependencies, sessions, run history and dispatcher settings stay in the source Hermes board.

The board supports 1,000 cards, descriptions up to 16,000 characters, and imports up to 80 MiB on disk and after decompression. The archive round trip was tested with Agent Zero `pre-v3.3+80` and Hermes Agent `v0.22.5`.

## Runtime and data

Welcome Kanban adds no separate service or dependency. Working a card uses your configured Agent Zero models and their normal usage costs. Agent Zero stores boards locally. To stop an upcoming worker, open its card and choose **Cancel schedule**. Board data is kept outside the plugin directory.
