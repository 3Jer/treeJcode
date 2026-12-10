# ARCHITECTURE.md — treeJcode 全局架构与跨对话交接文档

> **定位**：本文档是 `treeJcode`（14 模块 Python Coding Agent，`v2.0` → `v15.0`）的**全局唯一架构蓝图与跨对话上下文交接入口**。
> 每开启一个新章节对话时，先读本文档与 [`AGENTS.md`](./AGENTS.md)，即可立即对齐全局分层、架构红线、当前进度与已有代码接口。

---

## 1. 工作区与双 AI 协作工作流

### 1.1 双工作区约定
- **代码仓库**：`/home/yefei/projects/treeJcode`
- **Obsidian 知识库**：`/mnt/c/Users/zhouy/Documents/data/obsidian/coding agent/`
  - `文档/ch2.md` – `ch15.md`：14 章理论原文
  - `笔记/chX.md`：用户仅记录本章学习内容（`# 内容`）；由 AI 基于 `文档/chX.md` + 笔记内容起草设计框架，并在讨论定稿后追加到文件末尾（`# 设计框架` / `## 第一版`，后续若有大改再追加 `## 第二版`）
  - `问题/chX.md`：每章设计评审挖出的避坑点、盲区与状态追踪（✅ 已合入 / 🟡 部分处理 / ⏳ 待演进）

### 1.2 单章标准闭环（每章单独开新对话）
1. **读图与对齐**：新对话先读 `ARCHITECTURE.md`、`AGENTS.md`、本章 `文档/chX.md`、`笔记/chX.md`（用户记录的学习内容）及上游已落地接口。
2. **AI 起草第一版框架 & 头脑风暴**：由 AI 结合原文、用户笔记与跨章架构红线，主动提出本章的**第一版设计框架**，并同步列出关键盲区、协议坑与边界取舍，与用户讨论敲定。
3. **三件套落盘**（用户拍板取舍后）：
   - 在 `笔记/chX.md` 末尾追加定稿的设计框架（`# 设计框架` / `## 第一版`，若多轮迭代则顺延追加）；
   - 新建 `问题/chX.md`（归档本轮评审挖出的避坑点与处理状态）；
   - 生成 `docs/specs/vX.0-<slug>.md`（作为 Codex 的 Approved Design Spec）。
4. **Codex + Superpowers 落地**：在 VS Code（WSL）里**新开一个 Codex 聊天**，明确跳过 `brainstorming`，直接执行 `writing-plans → TDD → 两阶段 Review → verification`（`uv run pytest` + `uv run ruff check src tests`）。
5. **归档交接**：合并回 `main` 后，更新本文档第 2 节的里程碑状态与第 6 节的已落地接口速查，进入下一章。

---

## 2. 五层架构与 14 模块演进总览

| 架构层 | 版本 | 状态 | 模块名称 | 核心职责 | 对应文档 | Spec |
| :--- | :--- | :---: | :--- | :--- | :--- | :--- |
| **L1 核心引擎与交互** | `v2.0` | ✅ | LLM Client、对话管理与 TUI | Anthropic/OpenAI `httpx` 手写 SSE、Extended Thinking、`ConversationManager`、Textual TUI | `文档/ch2.md` | [`v2.0-llm-tui.md`](./docs/specs/v2.0-llm-tui.md) |
| | `v3.0` | ✅ | Function Calling 与工具系统 | `Tool`/`BaseTool`/`ToolContext`/`ToolResult`、`ToolRegistry`+中间件、6 大核心工具、双协议流式 `tool_use`/`tool_result` | `文档/ch3.md` | [`v3.0-tools.md`](./docs/specs/v3.0-tools.md) |
| | `v4.0` | ⏳ | ReAct 范式与 Agent Loop | 自主 `while` 循环、`AgentEvent` 流、三层终止防护、并发/串行工具分批调度、正式接入 TUI | `文档/ch4.md` | `docs/specs/v4.0-agent-loop.md` |
| | `v5.0` | ⏳ | System Prompt 工程 | 分段式 `SystemPromptBuilder`（角色、准则、任务范式、工具指南、运行时环境上下文） | `文档/ch5.md` | `docs/specs/v5.0-system-prompt.md` |
| **L2 安全与外部生态** | `v6.0` | ⏳ | 五层纵深权限防御 | 危险命令黑名单、路径沙箱、权限规则引擎、交互审批回调（以 `ToolMiddleware` 接入） | `文档/ch6.md` | `docs/specs/v6.0-permissions.md` |
| | `v7.0` | ⏳ | MCP 开放工具生态 | JSON-RPC 2.0 MCP 客户端（`stdio` & Streamable HTTP），无缝适配注册进 `ToolRegistry` | `文档/ch7.md` | `docs/specs/v7.0-mcp.md` |
| **L3 长程上下文与记忆** | `v8.0` | ⏳ | 上下文压缩与 Token 管理 | Token 预算监控、工具输出截断/清理（预防）+ Auto-Compact 摘要旧轮次（兜底） | `文档/ch8.md` | `docs/specs/v8.0-compaction.md` |
| | `v9.0` | ⏳ | 跨会话持久化与分层记忆 | 会话保存/恢复、分层记忆、项目指令文件（`TREEJCODE.md`）加载 | `文档/ch9.md` | `docs/specs/v9.0-memory.md` |
| **L4 命令与可编程编排** | `v10.0` | ⏳ | Slash Command 框架 | 命令注册、解析、统一 Handler 签名、别名与分发 | `文档/ch10.md` | `docs/specs/v10.0-commands.md` |
| | `v11.0` | ⏳ | Skill 可复用技能包 | Markdown + YAML Frontmatter SOP、两阶段渐进式披露、`inline` / `fork` 执行模式 | `文档/ch11.md` | `docs/specs/v11.0-skills.md` |
| | `v12.0` | ⏳ | Hook 生命周期钩子 | 生命周期事件（含 `pre_tool_use` 否决）、条件匹配、`command`/`prompt`/`http` + 可插拔 `agent` 执行器 | `文档/ch12.md` | `docs/specs/v12.0-hooks.md` |
| **L5 多 Agent 与并行隔离** | `v13.0` | ⏳ | SubAgent 子任务分发 | Agent-as-a-Tool、隔离独立上下文、定义式专家与动态助手、接通 `v12` `agent` Hook 执行器 | `文档/ch13.md` | `docs/specs/v13.0-subagents.md` |
| | `v14.0` | ⏳ | Git Worktree 并行隔离 | `WorktreeManager`、Slug 安全校验、Worktree 生命周期管理（结合独立 `cwd` 上下文） | `文档/ch14.md` | `docs/specs/v14.0-worktree.md` |
| | `v15.0` | ⏳ | 多 Agent 团队协作 | Team 拓扑、任务/消息协同、多执行后端（In-process / Tmux / iTerm2） | `文档/ch15.md` | `docs/specs/v15.0-teams.md` |

---

## 3. 代码目录分层蓝图

按**职责分层**演进（绝不按章节号建目录），按需创建模块，不提前建空文件：

```text
src/treejcode/
├── __init__.py         # ✅ v2.0
├── cli.py              # ✅ v2.0: CLI 入口 (`uv run treejcode`)
├── config.py           # ✅ v2.0: AppConfig / LLMConfig (.env + 环境变量)
├── llm/                # ✅ v2.0–v3.0: LLMClient 协议、httpx 手写 SSE、Anthropic/OpenAI 适配、FakeLLMClient
├── session/            # ✅ v2.0–v3.0 (⏳ v9.0 扩展): ContentBlock/Message/TokenUsage、ConversationManager、StreamTurnAccumulator
├── tools/              # ✅ v3.0: Tool/BaseTool/ToolContext/ToolResult/ToolMiddleware、ToolRegistry、6 大内置工具
├── core/               # ⏳ v4.0, v5.0, v8.0: AgentLoop、AgentEvent、RuntimeContext、PromptBuilder、Compactor
├── security/           # ⏳ v6.0: 五层防御策略、审批回调与权限中间件
├── mcp/                # ⏳ v7.0: MCP JSON-RPC Client、stdio/HTTP 传输层、Tool 桥接器
├── commands/           # ⏳ v10.0: Slash Command 注册、解析与内置命令
├── skills/             # ⏳ v11.0: Skill 发现、Frontmatter 解析、两阶段加载
├── hooks/              # ⏳ v12.0: 生命周期 Hook 引擎与执行器
├── multiagent/         # ⏳ v13.0–v15.0: SubAgent、WorktreeManager、Agent Team & Backends
└── ui/                 # ✅ v2.0+ (⏳ v4.0 接入 AgentLoop): Textual TUI（纯事件消费者）
```

---

## 4. 五条架构红线（防返工锚点）

1. **全链路 `asyncio`**：所有 HTTP 流、TUI、子进程（`Bash`）、MCP、SubAgent、Team 全部异步化，禁止同步阻塞 I/O。
2. **Engine / UI 严格解耦**：`llm/`、`session/`、`tools/`、`core/`、`security/`、`mcp/`、`skills/`、`hooks/`、`multiagent/` **绝不允许** import `ui/` 或 `textual`；核心层仅向上产出类型化异步事件流（`AsyncIterator[StreamEvent | AgentEvent]`）或接收显式回调协议。
3. **无全局运行时状态**：核心与工具严禁隐式使用 `os.getcwd()` 或全局可变单例，一律显式传入 `ToolContext(cwd=...)` / `RuntimeContext` / `config` / `client` / `session`，保障 `v13.0` SubAgent 与 `v14.0` Git Worktree 并发安全。
4. **协议翻译锁死在 `llm/` 内**：上层只认统一的 `Message`、`ContentBlock`、`StreamEvent`、`TokenUsage` 和中性工具 Schema（`{"name", "description", "input_schema"}`）；Anthropic 与 OpenAI 的线缆差异（如 OpenAI `function` 包装、`role="tool"` 展开、`delta.tool_calls` 拼装）不得外泄。
5. **中间件扩展点 + 离线确定性 TDD**：
   - 权限（`v6.0`）、输出截断（`v8.0`）、Hook（`v12.0`）通过 `ToolMiddleware` 与引擎生命周期钩子无侵入接入；
   - 全部单测与集成测试离线零费用运行：`httpx.MockTransport` + `FakeLLMClient` + pytest `tmp_path` + Textual `Pilot`；统一使用 `uv run pytest` 和 `uv run ruff check src tests`（兼容 Git Worktree）。

---

## 5. 技术栈与常用命令

- **环境**：Python >= 3.12（WSL Python 3.14）、`uv` + `pyproject.toml` + `uv.lock`
- **核心库**：`httpx`（手写 SSE，禁止引入 `anthropic`/`openai` 官方 SDK）、`pydantic` v2、`python-dotenv`、`textual`
- **质量工具**：`pytest`、`pytest-asyncio`、`ruff`
- **常用命令**：
  ```bash
  uv sync
  uv run pytest
  uv run ruff check src tests
  uv run treejcode
  ```

---

## 6. 当前已落地核心接口速查（截至 `v3.0`，commit `c9e39a4`）

> 供下一章（`v4.0` ReAct Agent Loop）直接对接使用，避免重复翻找代码。

### 6.1 配置（`src/treejcode/config.py`）
- `LLMConfig`：`provider` (`anthropic`/`openai`)、`model`、`base_url`、`api_key`、`max_tokens`、`thinking_enabled`、`thinking_budget`、`system_prompt`、`connect_timeout_seconds` (10s)、`read_timeout_seconds` (120s)、`write_timeout_seconds` (30s)、`pool_timeout_seconds` (10s)
- `AppConfig.from_env()`：从 `.env` 与环境变量加载（不污染进程环境）

### 6.2 会话模型与管理器（`src/treejcode/session/`）
- `ContentBlock`：`TextBlock` | `ThinkingBlock(thinking, signature)` | `ToolUseBlock(id, name, input)` | `ToolResultBlock(tool_use_id, content, is_error)`
- `Message(role, content)`：工厂 `user_text()` / `assistant_text()` / `tool_results()`；辅助 `tool_uses()` / `text_content()` / `thinking_content()`
- `ConversationManager`：`messages`、`last_usage`、`total_usage`、`begin_user_turn()`、`commit_assistant_turn()`、`add_tool_results()`（强校验 1 对 1 `tool_use_id` 配对）、`abort_pending_turn()`、`clear()`
- `StreamTurnAccumulator`：`consume(event)`、`blocks`、`usage`、`stop_reason`

### 6.3 LLM 流式协议（`src/treejcode/llm/`）
- `StreamEvent`：`ThinkingDeltaEvent` | `ThinkingSignatureEvent` | `TextDeltaEvent` | `ToolUseEvent(id, name, input, block_index)` | `UsageEvent` | `MessageDoneEvent(stop_reason)` | `ErrorEvent(message, status_code)`
- `LLMClient.stream_chat(*, system_prompt, messages, tools=None) -> AsyncIterator[StreamEvent]` + `aclose()`
- 工厂：`create_llm_client(config, *, http_client=None)`；测试替身：`FakeLLMClient`（`FakeRequest` 记录 `system_prompt`/`messages`/`tools`）

### 6.4 工具层（`src/treejcode/tools/`）
- `ToolContext(cwd: Path)`、`ToolResult(content, is_error=False, metadata={})`、`ToolCategory = Literal["read", "write", "command"]`
- `Tool` 协议 & `BaseTool`：`name`、`description`、`input_schema`、`category`、`is_concurrency_safe`（默认 `category == "read"`）、`to_schema()`、`async execute(params, ctx)`
- `ToolMiddleware`：`async (tool, params, ctx, call_next) -> ToolResult`
- `ToolRegistry`：`register()`、`get()`、`enable()`/`disable()`、`is_enabled()`、`list_tools()`、`get_schemas()`、`add_middleware()`、`async execute(name, params, ctx)`（统一做未知/禁用拦截 + Schema 校验 + 异常转 `is_error=True`）
- 内置 6 工具工厂：`setup_default_tools(registry, *, allow_write=True, allow_bash=True, bash_timeout_ms=120_000)` → `ReadFile`、`WriteFile`、`EditFile`、`Bash`、`Glob`、`Grep`

### 6.5 当前与下一章（`v4.0`）的明确衔接点
- **`v3.0` 故意未在 `cli.py` 和 `ui/app.py` 暴露工具给模型**（纯工具层，避免写临时单步胶水代码）。
- **`v4.0`（ReAct Agent Loop）** 需要新建 `src/treejcode/core/`（`AgentLoop`、`AgentEvent`、三层终止防护、按 `is_concurrency_safe` 分批并行/串行执行工具），并将 `TreeJCodeApp` 从直接消费 `LLMClient.stream_chat` 升级为消费 `AgentLoop` 的 `AgentEvent` 流，同时在 `cli.py` 注入 `ToolRegistry` + `ToolContext(cwd=Path.cwd())`。

---

## 7. 新开章节对话的通用模板

### 7.1 架构设计与 Spec 蒸馏（新开 Antigravity 对话）
把 `<N>` 替换为当前章节号（如 `4`、`5` … `15`）直接发送：

```text
请先阅读项目根目录的 `ARCHITECTURE.md` 和 `AGENTS.md`，再看 `coding agent/文档/ch<N>.md` 和 `coding agent/笔记/ch<N>.md`。
我已经在 `笔记/ch<N>.md` 里写好了本章内容。请按我们的标准流程，先帮我起草本章的第一版设计框架并列出关键盲区与取舍点进行头脑风暴；等我拍板后，再把定稿的第一版设计框架追加到 `笔记/ch<N>.md` 末尾，并同步生成 `问题/ch<N>.md` 和 `docs/specs/v<N>.0-<slug>.md`。
```

### 7.2 编码实现与 TDD 验证（新开 Codex + Superpowers 对话）
Spec 定稿并提交后，把 `<N>` 和 `<slug>` 替换为对应文件发送：

```text
请先阅读 `ARCHITECTURE.md`、`AGENTS.md` 和 `docs/specs/v<N>.0-<slug>.md`。
将 `docs/specs/v<N>.0-<slug>.md` 视为已经批准的最终设计文档（approved design spec）。
请跳过 `brainstorming`，直接从 `writing-plans` 开始，严格按照 TDD 方式实现 v<N>.0（所有测试必须离线可重复）。
严格遵守 `Non-Goals` 与 `AGENTS.md` 中的架构红线。
完成前必须运行 `uv run pytest` 和 `uv run ruff check src tests`，确保历史回归测试与本版本验收标准全部通过。
请全程用中文与我沟通进度和总结。
```
