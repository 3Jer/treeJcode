# treeJcode Architecture & 14-Module Roadmap

`treeJcode` is built as a single evolving codebase organized by **architectural responsibility** (5 layers), delivered incrementally across **14 milestone versions (`v2.0` → `v15.0`)**.

---

## 1. Five-Layer Architecture & Milestone Map

| Layer | Version | Module | Core Capabilities | Source Chapter |
| :--- | :--- | :--- | :--- | :--- |
| **L1: Core Engine & UI** | `v2.0` | LLM Client, Session & TUI | Unified Anthropic/OpenAI `httpx` SSE client, Extended Thinking, `ConversationManager`, Textual TUI | `ch2.md` (+ `笔记/ch1.md`) |
| | `v3.0` | Function Calling & Tools | Unified `Tool` protocol, `ToolRegistry`, built-in file/search/shell tools, tool schema & result blocks | `ch3.md` |
| | `v4.0` | ReAct Agent Loop | Autonomous `while` loop, `AgentEvent` stream, 3-layer termination guards, batched tool execution | `ch4.md` |
| | `v5.0` | System Prompt Builder | Modular prompt assembly (role, guidelines, workflow paradigm, tool guides, runtime env context) | `ch5.md` |
| **L2: Safety & Ecosystem** | `v6.0` | 5-Layer Permission Defense | Dangerous command blacklist, path sandbox, permission rules, interactive approval flow, defense middleware | `ch6.md` |
| | `v7.0` | MCP Integration | JSON-RPC 2.0 MCP client (`stdio` & Streamable HTTP transports), dynamic registration into `ToolRegistry` | `ch7.md` |
| **L3: Context & Memory** | `v8.0` | Context Compaction | Token budget tracking, tool-output truncation/pruning, Auto-Compact summarization of old turns | `ch8.md` |
| | `v9.0` | Persistence & Memory | Session persistence/resume, layered memory, project instruction file (`TREEJCODE.md`) loader | `ch9.md` |
| **L4: Programmable UX** | `v10.0` | Slash Command Framework | Command registry, parser, uniform handler signature, aliases, sync/async dispatch | `ch10.md` |
| | `v11.0` | Skill Packages | Markdown + YAML Frontmatter SOP skills, 2-stage progressive disclosure, `inline` & `fork` modes | `ch11.md` |
| | `v12.0` | Lifecycle Hooks | Event hooks (`pre_tool_use` veto, `post_tool_use`, `session_start`, etc.), `command`/`prompt`/`http` (+ pluggable `agent`) executors | `ch12.md` |
| **L5: Multi-Agent & Scale** | `v13.0` | SubAgent Dispatch | Agent-as-a-Tool, isolated child context, predefined expert specs & dynamic subagents, wiring `v12` `agent` hook executor | `ch13.md` |
| | `v14.0` | Git Worktree Isolation | `WorktreeManager`, slug validation, worktree lifecycle (create/list/cleanup) with isolated `cwd` | `ch14.md` |
| | `v15.0` | Multi-Agent Team | Team topology, shared task/message coordination, execution backends (In-process, Tmux, iTerm2) | `ch15.md` |

---

## 2. Target Package Layout

Directories are created on demand as milestones arrive — never pre-create empty speculative files.

```text
src/treejcode/
├── cli.py              # v2.0: CLI entrypoint (`treejcode`)
├── config.py           # v2.0: Env/.env configuration models
├── llm/                # v2.0: Unified LLM protocol, Anthropic & OpenAI httpx SSE clients, FakeLLMClient
├── session/            # v2.0 & v9.0: Message/ContentBlock models, ConversationManager, persistence, memory
├── tools/              # v3.0: Tool protocol, ToolRegistry, execution middleware pipeline, built-in tools
├── core/               # v4.0, v5.0, v8.0: AgentLoop, AgentEvent, RuntimeContext, PromptBuilder, Compactor
├── security/           # v6.0: 5-layer defense policies & approval hooks
├── mcp/                # v7.0: MCP JSON-RPC client, stdio/HTTP transports, tool bridge
├── commands/           # v10.0: Slash command framework & built-in commands
├── skills/             # v11.0: Skill discovery, parser, progressive loader
├── hooks/              # v12.0: Lifecycle hook engine & executors
├── multiagent/         # v13.0–v15.0: SubAgent runner, WorktreeManager, Agent Team & backends
└── ui/                 # v2.0+: Textual TUI app, widgets, keybindings (pure consumer of core events)
```

---

## 3. Four Anti-Rework Anchors

1. **Unified Block-Based `Message` Model from `v2.0`**:
   - Every message stores `content: list[ContentBlock]` (never raw strings as the canonical internal representation).
   - `v2.0` defines `TextBlock` and `ThinkingBlock` (including `signature` for Anthropic round-trips); `v3.0` cleanly extends the union with `ToolUseBlock` and `ToolResultBlock` without breaking `ConversationManager`.
2. **Event-Driven Core ↔ UI Decoupling from `v2.0`**:
   - LLM streaming emits `StreamEvent` objects (`AsyncIterator[StreamEvent]`); `v4.0` wraps these into higher-level `AgentEvent` streams.
   - `ui/` only subscribes to streams and sends user actions/cancellations back down.
3. **Explicit `RuntimeContext` (No Global `cwd`)**:
   - All runtime settings, working directory, and dependencies are passed explicitly, allowing concurrent SubAgents (`v13.0`), Git Worktrees (`v14.0`), and Teams (`v15.0`) to coexist safely in the same process.
4. **Composable Tool & Lifecycle Middleware Pipeline (from `v3.0`)**:
   - Built-in tools (`v3.0`), MCP tools (`v7.0`), and SubAgents (`v13.0`) share the same `Tool` abstraction.
   - Permission checks (`v6.0`), output truncation (`v8.0`), and lifecycle hooks (`v12.0`) plug into pre/post execution interceptors rather than hardcoding conditionals in the loop.

---

## 4. Development Workflow (Antigravity + Codex Superpowers)

1. **Design Distillation**: For each version `vX.0`, distill `原文/chX.md` into `docs/specs/vX.0-<slug>.md` with explicit `In Scope`, `Non-Goals`, contracts, and acceptance criteria.
2. **Superpowers Execution**: Hand `AGENTS.md` + `docs/specs/vX.0-<slug>.md` to Codex (with Superpowers) to run `writing-plans` → worktree/branch → TDD implementation → spec & code review → verification.
3. **Checkpoint**: Merge back to `main`, run `uv run pytest`, tag `vX.0`, and proceed to `v(X+1).0`.
