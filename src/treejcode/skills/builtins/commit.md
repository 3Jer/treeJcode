---
name: commit
description: 分析 git diff 并生成规范的 commit
mode: inline
allowedTools: [Bash, ReadFile, Glob, Grep]
---
1. 运行 `git status`、`git diff` 和 `git diff --staged`，区分已有暂存内容和本次目标。范围不明确时先询问用户。
2. 根据修改目的与用户补充说明选择 Conventional Commits 类型与作用域，拟定简短的提交说明。
3. 逐个暂存目标文件，排除 .env、密钥和无关改动。复核暂存差异，若含无关内容或凭据则停止并告知用户。
4. 运行 `git commit -m "type(scope): summary"`，用实际说明替换示例，报告提交哈希和剩余改动。
