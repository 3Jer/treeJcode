from treejcode.config import SkillConfig
from treejcode.core.prompt.reminders import PromptContext, ReminderItem

from .manager import SkillManager


class SkillReminderProvider:
    def __init__(self, manager: SkillManager, config: SkillConfig) -> None:
        self._manager = manager
        self._limit = config.catalog_max_chars
        self._generation = -1
        self._items: tuple[ReminderItem, ...] = ()

    def get_reminders(self, context: PromptContext) -> tuple[ReminderItem, ...]:
        generation = self._manager.generation
        if generation != self._generation:
            self._items = self._render()
            self._generation = generation
        return self._items

    def _render(self) -> tuple[ReminderItem, ...]:
        skills = self._manager.list_skills()
        if not self._manager.enabled or not skills:
            return ()
        text = (
            "Available skills (call LoadSkill with the skill name when the user's request matches):"
        )
        for index, meta in enumerate(skills):
            line = f"\n- {meta.name}: {meta.description}"
            remaining = len(skills) - index
            if len(text + line) > self._limit:
                while True:
                    notice = f"\n- ... (+{remaining} more skills; user can run /skills list)"
                    if len(text + notice) <= self._limit:
                        text += notice
                        break
                    text = text.rsplit("\n", 1)[0]
                    remaining += 1
                break
            text += line
        return (ReminderItem(text, placement="prefix", source="skills"),)
