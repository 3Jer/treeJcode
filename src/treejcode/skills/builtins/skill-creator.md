---
name: skill-creator
description: 引导设计并创建符合 treeJcode 规范的新 Skill
mode: inline
---
1. 明确目标、触发场景和预期输出。需要当前会话时选 inline，独立分析时选 fork。按最小权限列出 allowedTools，纯文本任务用空列表。
2. 与用户确定项目目录 `.treejcode/skills/` 或个人目录 `~/.treejcode/skills/`。简单流程用 `<name>.md`，有配套资源时用 `<name>/SKILL.md`。
3. 校验名称符合 `^[a-z0-9][a-z0-9-]{0,63}$`。用两行独立的 `---` 包围 YAML，检查 name、description、mode 和 allowedTools，再编写可执行、可验证的步骤。
4. 说明 treeJcode 每次写入技能目录都会要求单次确认。直接使用 WriteFile 写入，若被拒绝则停止。
5. 写入成功后提醒用户运行 `/skills reload` 立即启用，再用 `/skills show <name>` 检查内容。
