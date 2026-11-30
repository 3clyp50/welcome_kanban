from helpers.extension import Extension
from helpers.skill_tools import SkillTool


def _kanban(**kwargs):
    from usr.plugins.welcome_kanban.helpers.kanban_tool import KanbanTool

    return KanbanTool(**kwargs)


class RegisterWelcomeKanban(Extension):
    def execute(self, bindings, **kwargs):
        bindings["welcome_kanban"] = SkillTool("welcome_kanban", "welcome-kanban", _kanban)
