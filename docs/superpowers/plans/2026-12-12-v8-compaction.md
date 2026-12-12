# v8.0 上下文压缩 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 长会话按预算保留最近交互，过载后可恢复。
**Architecture:** AgentLoop 持有会话级估算器、文件跟踪和压缩器。LLM 层统一用量与错误，界面仅消费事件。
**Tech Stack:** Python >=3.12、asyncio、Pydantic、httpx、Textual、pytest、ruff。
**Spec:** docs/specs/v8.0-compaction.md

## Global Constraints
遵守规格 §2 所有排除项。无新增依赖，无全局状态，文件操作用 asyncio.to_thread，所有测试离线。下文源文件相对 src/treejcode，测试相对 tests。每项先写测试并运行指定命令确认缺失行为导致失败，再实现并重跑同一命令至全绿，逐项审查差异。

## Review Focus
显式 MCP 窗口不覆盖。缓存增量不重复计数。落盘 ID 无路径穿越。被替换的文件不能越界回注。取消时不提交中间用量。

### Task 1: 配置、计量与原子会话
- [x] test_config.py、session/test_manager.py、core/compaction/test_tokens.py 验证显式窗口、非法配对不修改历史、32K/200K/1M 阈值与基线重置。运行 uv run pytest tests/test_config.py tests/session tests/core/compaction/test_tokens.py。
- [x] config.py 实现 §4 字段，session/models.py 和 manager.py 实现 TokenUsage 加法、record_usage 和 replace_messages。core/compaction/tokens.py 按 §7 实现 compute_thresholds(window, config) 和 ContextTokenTracker，复测。

### Task 2: 协议
- [x] llm/test_providers.py 和 llm/test_anthropic_tools.py 用 MockTransport 验证三断点、禁用、缓存增量、两类错误和 thinking 下限。运行 uv run pytest tests/llm。
- [x] llm/base.py、_http.py、anthropic.py、openai.py、fake.py 实现 §5 的 stream_chat(max_tokens=None)、classify_error_code 和用量合并，复测。

### Task 3: 输出与附件
- [x] core/compaction/test_spill.py、test_attachments.py、tools/test_bash.py 覆盖危险 ID、磁盘失败、10×40K、ReadFile 排除、文件替换与预算。运行 uv run pytest tests/core/compaction tests/tools/test_bash.py。
- [x] tools/builtins/bash.py 提升至 500000。core/compaction/{spill,tracker,attachments}.py 实现 §6 两阶段落盘及 §8.4 LRU 和异步 collect(ctx)，复测。

### Task 4: 摘要与降级
- [x] core/compaction/test_prompt.py、test_compactor.py 验证标签、工具对、前缀复用、逐级裁剪、取消回滚、三次失败与强制恢复。运行 uv run pytest tests/core/compaction。
- [x] core/compaction/{prompt,compactor,__init__}.py 和 core/events.py 按 §8–9 实现 ContextCompactor.compact、CompactionResult 和三种事件。暂存各次用量至取消检查后再提交，复测。

### Task 5: 主循环与界面
- [x] core/test_agent_loop.py、test_cli.py、ui/test_app.py 验证循环中压缩、落盘、手动互斥、紧急重试一次与 Pilot 通知。运行 uv run pytest tests/core tests/test_cli.py tests/ui。
- [x] core/{agent_loop,__init__}.py、cli.py、ui/{app,widgets}.py 按 §9–10 接线，复测。
- [x] 核对 §11 与架构边界，执行 uv run pytest、uv run ruff check src tests、uv run ruff format --check src tests 和 git diff --check。

## 验证记录

- 2026-12-12，离线全量测试通过 458 项，无失败或跳过。Ruff 检查和格式检查通过，git diff --check 通过。
- 独立审查后的回归测试覆盖获批文件路径改向、超大工具参数与紧急重试时的界面残片。额外覆盖最小窗口、重复降级、低落盘预算和无旧历史时跳过压缩。
- 若仅有一条较短的待答消息且固定提示与工具定义占满窗口，保留原请求。若最后一整组的工具参数无法容纳，整体省略该组并标明原因，保持工具配对。
