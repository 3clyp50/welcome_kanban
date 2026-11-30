from usr.plugins.welcome_kanban.helpers.board import board_connection


def install():
    """Initialize the local database and its starter lists."""
    with board_connection():
        pass


def run_scheduled_task(task, cancel_event):
    from usr.plugins.welcome_kanban.helpers.workflow import run_worker

    return run_worker(task, cancel_event)
