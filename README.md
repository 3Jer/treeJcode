# treeJcode

`treeJcode` 是一个五层模块化全异步 Python Coding Agent，不依赖厂商官方 SDK，手写 Anthropic / OpenAI 双协议 `httpx` 流式引擎与前缀缓存适配，内置五层纵深权限防御与 Linux `bwrap` + `seccomp` 沙箱、两级上下文压缩、跨会话记忆、Skill / Hook 编排，以及 SubAgent、Git Worktree 与进程内多 Agent 团队协作。

除交互式 Textual TUI 外，`treeJcode` 提供零 UI 依赖的 `treejcode run` 无界面评测入口，与离线评测及轨迹归因平台 `PrismEval` 构成「开发 → 评测 → 归因 → 回归门禁」闭环。

## 快速开始

准备 Python >= 3.12 与 `uv`，复制环境变量模板并填入模型配置：

```bash
uv sync --frozen
cp .env.example .env
```

`.env` 支持 `anthropic` 与 `openai` 两类协议端点：

```dotenv
TREEJCODE_PROVIDER=anthropic
TREEJCODE_MODEL=claude-sonnet-4-6
TREEJCODE_BASE_URL=https://api.anthropic.com
TREEJCODE_API_KEY=your_api_key
```

### 交互式 TUI 模式

```bash
uv run treejcode                       # 启动交互式 TUI
uv run treejcode --sessions            # 查看已持久化的本地会话列表
uv run treejcode --resume [SESSION_ID] # 恢复最近或指定会话（自动修复中断消息链）
uv run treejcode --no-session          # 临时无痕会话
```

常用内置 Slash 命令：`/help`、`/status`、`/plan`、`/permission`、`/sandbox`、`/compact`、`/memory`、`/skills`、`/hooks`、`/agents`、`/worktree`（`/wt`）、`/team`。

### 无界面评测模式（Headless CLI）

面向容器沙箱与自动化基准评测（全程不加载 `textual` UI 层，默认启用非交互 `dontAsk` 权限并关闭记忆提取）：

```bash
uv run treejcode run \
  --prompt-file task.txt \
  --output-jsonl traces/events.jsonl \
  --cwd ./target-repo \
  --permission-mode acceptEdits \
  --no-hooks --no-mcp --no-memory
```

按行实时刷新的 JSONL 轨迹包含 `turn_start`、`llm_response`（含单调时钟耗时与 `cache_read_tokens` / `cache_write_tokens`）、`tool_result`（按需标记结构化 `error_kind="tool_arg_error"`、`blocked_by_security` 与 `security_layer`）、`compact_event`、`subagent` 以及末行 `final`（含 `finish_reason` 与累计 Token 用量），并自动对宿主环境凭据执行脱敏。

## 五层架构

```text
L5  多 Agent 与并行隔离   multiagent / team / worktree  专家与 Fork 子代理、Git Worktree 隔离、常驻队友与任务 DAG
L4  命令与可编程编排     commands / skills / hooks     15 个内置命令、三级 Skill 渐进披露、11 事件生命周期 Hook
L3  长程上下文与记忆     compaction / session / memory 大输出溢出落盘、9 段式压缩、JSONL WAL、自动记忆与 autoDream
L2  安全与外部生态       security / mcp                L0–L4 权限引擎、高危命令黑名单、bwrap+seccomp 沙箱、MCP + ToolSearch
L1  核心引擎与终端交互   llm / tools / core / ui       双协议手写 SSE、读写分批并发调度、7 段提示管道、Textual TUI
```

核心工程约束（由 [`tests/core/test_boundaries.py`](tests/core/test_boundaries.py) AST 测试自动守护）：
- **Engine / UI 严格解耦**：12 个核心包与 `headless.py` 严禁导入 `ui/` 或 `textual`；`ui/` 严禁直连 `llm/`，仅消费类型化 `AgentEvent` 流与 `UIController` 协议。
- **并发与工作区安全**：全链路 `asyncio`，零全局可变状态、严禁调用 `os.chdir()`，通过显式 `cwd` 与 `ToolContext` 支撑多 SubAgent / Worktree / Team 并行运行。
- **完整架构与接口契约**：详见 [`ARCHITECTURE.md`](ARCHITECTURE.md)、[`AGENTS.md`](AGENTS.md) 与 [`docs/specs/`](docs/specs/)。

## 验证与测试

全套单测与集成测试 100% 离线确定性运行（基于 `httpx.MockTransport`、`FakeLLMClient`、Textual `Pilot` 与隔离 `tmp_path`，零外网与 API 费用）：

```bash
make check                             # 一键执行 ruff lint + format 检查 + 全量 pytest
uv run ruff check src tests
uv run ruff format --check src tests
uv run pytest
```
