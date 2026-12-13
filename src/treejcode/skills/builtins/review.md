---
name: review
description: 审查当前 git diff 中的代码改动并输出结构化审查报告
mode: fork
allowedTools: [Bash, ReadFile, Glob, Grep]
---
请审查当前 git diff（包括暂存区与工作区变更）。运行 `git diff` 与 `git diff --staged`，阅读相关调用点和测试，全程只读，禁止修改文件。

1. 逻辑正确性与边界条件
2. 安全隐患与权限边界
3. 性能风险与资源释放
4. 代码风格、可读性与测试覆盖

优先检查用户指定的关注点。按严重程度列出问题，注明文件和行号、触发条件、影响、修复建议与验证办法。区分已确认的问题和待验证的风险。未发现问题时说明检查范围和测试缺口。
