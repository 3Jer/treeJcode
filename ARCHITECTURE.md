# ARCHITECTURE.md — treeJcode 全局架构与跨对话交接文档

> **定位**：本文档是 `treeJcode`（14 模块 Python Coding Agent，`v2.0` → `v15.0`，含 `v15.1`–`v15.3` 评测扩展）的**全局唯一架构蓝图与跨对话上下文交接入口**。
> 每开启一个新章节对话时，先读本文档与 [`AGENTS.md`](./AGENTS.md)，即可立即对齐全局分层、架构红线、当前进度与已有代码接口。

---

## 1. 工作区与双 AI 协作工作流

### 1.1 双工作区约定
- **代码仓库**：`/home/yefei/projects/treeJcode`
- **Obsidian 知识库**：`/mnt/c/Users/zhouy/Documents/data/obsidian/coding agent/`
  - `文档/ch2.md` – `ch15.md`：14 章理论原文（原文使用 `MewCode` / `.mewcode/` / `MEWCODE.md` 等示例命名，落地到本仓库时统一映射为 `treeJcode` / `.treejcode/` / `TREEJCODE.md` 与实际工具名）
  - `笔记/chX.md`：用户记录本章学习内容（自 `ch4` 起标准化为 `# 内容`）；由 AI 基于 `文档/chX.md` + 笔记内容起草设计框架，并在讨论定稿后追加到文件末尾（`# 设计框架` / `## 第一版`，后续若有大改再追加 `## 第二版`；早期 `ch2`/`ch3`/`ch7` 标题层级略有历史差异）
  - `问题/chX.md`：每章设计评审挖出的避坑点、盲区与状态追踪（✅ 已合入 / 🟡 部分处理 / ⏳ 待演进；自 `ch6` 起统一为状态表格）

### 1.2 单章标准闭环（每章单独开新对话）
1. **读图与对齐**：新对话先读 `ARCHITECTURE.md`、`AGENTS.md`、本章 `文档/chX.md`、`笔记/chX.md`（用户记录的学习内容）及上游已落地接口。
2. **AI 起草第一版框架 & 头脑风暴**：由 AI 结合原文、用户笔记与跨章架构红线，主动提出本章的**第一版设计框架**，并同步列出关键盲区、协议坑与边界取舍，与用户讨论敲定。
3. **三件套落盘**（用户拍板取舍后）：
   - 在 `笔记/chX.md` 末尾追加定稿的设计框架（`# 设计框架` / `## 第一版`，若多轮迭代则顺延追加）；
   - 新建 `问题/chX.md`（归档本轮评审挖出的避坑点与处理状态）；
   - 生成 `docs/specs/vX.0-<slug>.md`（作为 Codex 的 Approved Design Spec）。
4. **Codex + Superpowers 落地**：在 VS Code（WSL）里**新开一个 Codex 聊天**，明确跳过 `brainstorming`，直接执行 `writing-plans → TDD → 两阶段 Review → verification`（`uv run pytest` + `uv run ruff check src tests` + `uv run ruff format --check src tests`）。
5. **归档交接**：合并回 `main` 后，同步更新本文档第 2 节里程碑状态、第 3 节目录蓝图与第 6 节已落地接口速查（若新增依赖或边界规则，同步更新 `AGENTS.md`），再进入下一章。

---

## 2. 五层架构与 14 模块演进总览

| 架构层 | 版本 | 状态 | 模块名称 | 核心职责（以实际落地 / 原文规划为准） | 对应文档 | Spec |
| :--- | :--- | :---: | :--- | :--- | :--- | :--- |
| **L1 核心引擎与交互** | `v2.0` | ✅ | LLM Client、对话管理与 TUI | Anthropic/OpenAI `httpx` 手写 SSE、Extended Thinking、`ConversationManager`、Textual TUI（后续扩展 Prompt Caching、`model`/`max_tokens` 覆盖、`prompt_too_long` 错误分类） | `文档/ch2.md` | [`v2.0-llm-tui.md`](./docs/specs/v2.0-llm-tui.md) |
| | `v3.0` | ✅ | Function Calling 与工具系统 | `Tool`/`BaseTool`/`ToolContext`/`ToolResult`、`ToolRegistry`（含 `scoped()`）+ 中间件、6 大核心工具（`ReadFile`/`WriteFile`/`EditFile`/`Bash`/`Glob`/`Grep`）、双协议流式 `tool_use`/`tool_result` | `文档/ch3.md` | [`v3.0-tools.md`](./docs/specs/v3.0-tools.md) |
| | `v4.0` | ✅ | ReAct 范式与 Agent Loop | 自主 `while` 循环、`AgentEvent` 流、三层终止防护（含 `Esc` 取消与孤儿 `tool_use` 自愈）、读写分批并发/串行调度、Plan Mode（后由 `v6` 统一接管）、正式接入 TUI | `文档/ch4.md` | [`v4.0-agent-loop.md`](./docs/specs/v4.0-agent-loop.md) |
| | `v5.0` | ✅ | System Prompt 工程 | 7 段式 `SystemPromptBuilder`、7→3 `PromptPipeline`、会话不可变 `EnvironmentContext`、`<system-reminder>` 动态注入（`ReminderProvider` `prefix`/`suffix` 槽）、工具描述双保险 | `文档/ch5.md` | [`v5.0-system-prompt.md`](./docs/specs/v5.0-system-prompt.md) |
| **L2 安全与外部生态** | `v6.0` | ✅ | 五层纵深权限防御与 OS 沙箱 | L0 敏感路径保护、L1 危险命令黑名单（含子命令切分）、L2 路径沙箱、L3 规则引擎（`deny > ask > allow`）、L4 模式 + L5 HITL 学习环；Linux `bwrap` + cBPF `seccomp` OS 沙箱与 `auto_allow` 联动 | `文档/ch6.md` | [`v6.0-permissions.md`](./docs/specs/v6.0-permissions.md) |
| | `v7.0` | ✅ | MCP 开放工具生态 | JSON-RPC 2.0 MCP Client（**当前仅实现 `StdioTransport`**，Streamable HTTP 预留 `MCPTransport` 协议暂未实现）、YAML 配置（剥离 API Key）、`mcp__<server>__<tool>` 包装、10% 阈值客户端延迟加载（`ToolSearch`） | `文档/ch7.md` | [`v7.0-mcp.md`](./docs/specs/v7.0-mcp.md) |
| **L3 长程上下文与记忆** | `v8.0` | ✅ | 上下文压缩与 Token 管理 | L0 工具输出 `<tmpdir>` 落盘溢出（`<persisted-output>`，50K/200K）、混合 Token 水位追踪、Anthropic `cache_control` 断点 + 缓存计量、9 段式 Auto/Force/Emergency Compact（3 次失败熔断 + 确定性裁剪）、`PostCompactAttachmentProvider` | `文档/ch8.md` | [`v8.0-compaction.md`](./docs/specs/v8.0-compaction.md) |
| | `v9.0` | ✅ | 跨会话持久化与分层记忆 | 追加式 JSONL 会话 WAL + 崩溃链路修复（`--sessions`/`--resume`/`--no-session`）、4 层指令栈（`~/.treejcode/TREEJCODE.md` → `AGENTS.md` → `TREEJCODE.md` → `TREEJCODE.local.md` + `@include`）、项目级 `.treejcode/memory/` 4 类自动记忆与 `MEMORY.md`、后台受限 `autoDream` 整合 | `文档/ch9.md` | [`v9.0-memory.md`](./docs/specs/v9.0-memory.md) |
| **L4 命令与可编程编排** | `v10.0` | ✅ | Slash Command 框架 | 线程安全 `CommandRegistry`、解析器、`CommandDispatcher`、`UIController` 解耦、3 类命令（`local`/`local-ui`/`prompt`）+ 别名 + Tab 补全、首批内置命令（吸收 `/sandbox`、新增 `/resume`、舍弃 `/do`；截至 `v15` 共 15 个内置命令） | `文档/ch10.md` | [`v10.0-commands.md`](./docs/specs/v10.0-commands.md) |
| | `v11.0` | ✅ | Skill 可复用技能包 | Markdown + YAML Frontmatter SOP、3 级发现（`project > user > builtin`，单文件与目录 Skill）、`LoadSkill` 两阶段披露、`inline`/`fork`（`ForkSkillRunner`）执行、压缩重注入、动态投射 Slash Command + `/skills`、3 内置 Skill（`commit`/`review`/`skill-creator`） | `文档/ch11.md` | [`v11.0-skills.md`](./docs/specs/v11.0-skills.md) |
| | `v12.0` | ✅ | Hook 生命周期钩子 | 11 个生命周期事件（含 `pre_tool_use` 否决）、扁平条件表达式、`command`/`prompt`/`http` + 可插拔 `agent` 执行器、3 层 YAML 合并与 `id` 覆盖、上下文敏感变量转义、`--no-hooks` 与 `/hooks`（跨工具/安全/引擎协同） | `文档/ch12.md` | [`v12.0-hooks.md`](./docs/specs/v12.0-hooks.md) |
| **L5 多 Agent 与并行隔离** | `v13.0` | ✅ | SubAgent 子任务分发 | `Agent` + `TaskOutput` 工具、定义式专家（3 级发现 + 6 层漏斗 + 4 内置专家 + 模型别名）与 Fork 式（4 重字节一致 Prompt Cache 保活 + `depth <= 2` 防递归）、Fail-Closed `dontAsk` 模式、`HookEngine.fork_for_subagent()` + `SubAgentHookRunner` 接通 `v12` `agent` Hook、`/agents` | `文档/ch13.md` | [`v13.0-subagents.md`](./docs/specs/v13.0-subagents.md) |
| | `v14.0` | ✅ | Git Worktree 并行隔离 | 补齐安全层文件系统维度隔离：`WorktreeManager`、Slug 安全校验（`/` → `+`）、无交互 `git worktree` + 快速恢复、创建后设置（本地配置复制/`core.hooksPath`/大目录软链）、无 `chdir` 显式 `cwd` 切换与 `worktree_session.json`（对接 `--resume`）、3 层 Fail-Closed 清理、接通 SubAgent `isolation: "worktree"` 与 `/worktree` | `文档/ch14.md` | [`v14.0-worktree.md`](./docs/specs/v14.0-worktree.md) |
| | `v15.0` | ✅ | 多 Agent 团队协作 | 进程内常驻队友、按消息唤醒、共享任务 DAG、九个独立工具、可选 Worktree 隔离、`TeamWait`、`/team` 与 TUI 后台通知 | `文档/ch15.md` | [`v15.0-teams.md`](./docs/specs/v15.0-teams.md) |
| **入口扩展** | `v15.1` | ✅ | 无界面评测 CLI | `treejcode run` 单提示执行，按行导出兼容 PrismEval 的本地 JSONL 轨迹 | 本文 §6.1 | [`v15.1-headless-eval-cli.md`](./docs/specs/v15.1-headless-eval-cli.md) |
| | `v15.2` | ✅ | 离线基准评测 | 记录基准脚本、原始数据与评测结果 | [评测报告](./docs/benchmarks/resume-metrics-report.md) | — |
| | `v15.3` | ✅ | 评测信号对齐与安全加固 | 允许模型修正工具参数，区分参数错误和安全拦截，扩展 L1 黑名单 | 本文 §6.1–§6.3 | [`v15.3-eval-signal-alignment.md`](./docs/specs/v15.3-eval-signal-alignment.md) |

> **说明**：
> - `v2.0`–`v15.0` 已合入本地 `main`（v15 实现提交 `d541767`），离线回归 827 项通过。
> - `v15.1` 已合入本地 `main` 并通过 864 项离线测试，其中新增 36 项无界面测试和 1 项依赖边界检查。
> - `v15.3` 已基于 `v15.2`（`5e6b76c`）合入本地 `main`（实现截至 `eddcb19`），969 项离线测试全部通过。
> - 跨章刻意延后的非阻塞增强项（如 `v6` macOS/Windows OS 沙箱与 `.env` 读取脱敏、`v7` Streamable HTTP / MCP Resources & Prompts / `/mcp` 命令、`v8` L1 microcompact、`v12` 扩展 Hook 事件等）统一在各章 `问题/chX.md` 以 `🟡`/`⏳` 追踪，不阻塞主线版本推进。

---

## 3. 代码目录分层蓝图

按**职责分层**演进（绝不按章节号建目录），按需创建模块，不提前建空文件：

```text
src/treejcode/
├── __init__.py         # ✅ v2.0: 包版本号
├── _disk.py            # ✅ v9.0+: 安全路径检查、普通文件/链接校验、抗取消 finish_io()
├── cli.py              # ✅ v2.0–v15.1: 分派 run、延迟加载 TUI、装配交互会话
├── headless.py         # ✅ v15.1–v15.3  单提示执行、非交互权限与 JSONL 导出，按需标注参数错误和安全拦截
├── config.py           # ✅ v2.0–v15.0: AppConfig 及 12 个子配置模型 (.env + 环境变量)
├── llm/                # ✅ v2.0–v15.3  LLMClient、httpx 手写 SSE、双协议适配与工具参数恢复、Prompt Cache、FakeLLMClient
├── session/            # ✅ v2.0–v13.0: ContentBlock/Message/TokenUsage、ConversationManager、JSONL WAL 持久化与崩溃修复
├── tools/              # ✅ v3.0–v15.3  Tool/BaseTool/ToolContext/CommandWrapper/ToolMiddleware、ToolRegistry 作用域与参数校验、6 大内置工具
├── core/               # ✅ v4.0–v15.3  AgentLoop、17 种 AgentEvent、调度器传递工具结果元数据、取消管理、ForkSkillRunner
│   ├── prompt/         # ✅ v5.0: 7 段系统提示词、EnvironmentContext、ReminderProvider、PromptPipeline
│   └── compaction/     # ✅ v8.0: L0 落盘溢出、混合 Token 追踪、9 段式 ContextCompactor、PostCompactAttachmentProvider
├── security/           # ✅ v6.0–v15.3  L0–L4 PermissionEngine、PermissionMiddleware 拒绝信息、RuleStore、L1 黑名单、Linux bwrap+seccomp OsSandbox
├── mcp/                # ✅ v7.0: MCP JSON-RPC Client、StdioTransport、YAML 加载、MCPToolWrapper、ToolSearch 延迟加载
├── memory/             # ✅ v9.0: 4 层指令文件+@include、MemoryStore/MEMORY.md、MemoryExtractor、受限工具牢笼与 autoDream 整合
├── commands/           # ✅ v10.0–v15.0: CommandRegistry、解析器、CommandDispatcher、UIController 协议与 15 个内置命令 (builtins/)
├── skills/             # ✅ v11.0: 3 级 Skill 发现与解析、LoadSkillTool、SkillManager、SkillAttachmentProvider、3 内置 Skill (builtins/)
├── hooks/              # ✅ v12.0: 11 事件 HookEngine、条件/变量引擎、4 类执行器、HookReminderProvider、fork_for_subagent()
├── multiagent/         # ✅ v13.0–v15.0  专家目录、工具过滤、Fork、后台任务与子循环协议
│   └── team/           # ✅ v15.0  团队管理、常驻会话、任务板、消息、存储、提醒与九个工具
├── worktree/           # ✅ v14.0–v15.0  仓库定位、Slug、异步 Git、手动与临时工作区管理
└── ui/                 # ✅ v2.0–v15.0: Textual TUI（纯事件与命令消费者，含审批弹窗、命令补全、状态栏）
```

---

## 4. 五条架构红线（防返工锚点）

1. **全链路 `asyncio`**：所有 HTTP 流、TUI、子进程（`Bash`/Hook/Git）、MCP、SubAgent、Team 全部异步化；阻塞型磁盘/YAML 操作统一经 `asyncio.to_thread` 或 `_disk.finish_io` 卸载，严禁在事件循环中调用同步网络 I/O（`requests`、同步 `httpx.Client`）或阻塞子进程。
2. **Engine / UI 严格解耦与单向分层**（由 [`tests/core/test_boundaries.py`](./tests/core/test_boundaries.py) AST 单测自动守护）：
   - 全部 12 个非 UI 包（`llm/`、`session/`、`tools/`、`core/`、`security/`、`mcp/`、`memory/`、`commands/`、`skills/`、`hooks/`、`multiagent/`、`worktree/`）及入口模块 `headless.py` **绝不允许** `import` `ui/` 或 `textual`；
   - 反向亦然：`ui/` **绝不允许**直接 `import` `llm/`（`LLMClient`/`StreamEvent`/`StreamTurnAccumulator`），仅消费 `AgentLoop` 产出的类型化异步事件流（`AsyncIterator[AgentEvent]`）与 `commands/`（`UIController` 协议）；
   - 核心层内部遵守单向依赖：`tools/` ↛ `security/`/`core/`，`security/` ↛ `llm/`/`core/`，`session/` ↛ `core/`/`memory/`，`commands/`/`skills/`/`hooks/`/`multiagent/` ↛ `llm/`，`multiagent/` ↛ `core.agent_loop`（经 `ChildAgentRunner` 与 `PersistentAgentRunner` 依赖反转，含 `multiagent/team/`）。`worktree/` 只使用标准库、配置和 `_disk`，不得依赖引擎、编排、提示或 UI 层。
3. **无全局运行时状态 & 严禁 `os.chdir()`**：核心、工具、安全与 Worktree 逻辑严禁使用模块级全局可变单例、`os.chdir()` 或隐式 `os.getcwd()`/`Path.cwd()`；仅 `cli.py` 在启动时读取一次 `Path.cwd()`，其余全链路显式传入 `cwd` / `ToolContext` / 配置与管理器实例，确保 `v13.0` SubAgent、`v14.0` Git Worktree 与 `v15.0` Agent Team 并发安全。
4. **协议翻译锁死在 `llm/` 内**：上层只认统一的 `Message`、`ContentBlock`、`StreamEvent`、`TokenUsage` 和中性工具 Schema（`{"name", "description", "input_schema"}`）；Anthropic 与 OpenAI 的线缆差异（`function` 包装、`role="tool"` 展开、`delta.tool_calls` 拼装、`cache_control` vs `cached_tokens`、`prompt_too_long` 错误归一化）不得外泄。
5. **协议扩展点 + 离线确定性 TDD**：
   - 权限（`ToolMiddleware` / `CommandWrapper`）、动态提示（`ReminderProvider`）、压缩恢复（`PostCompactAttachmentProvider`）、Hook 代理（`AgentHookRunner`）、子循环执行（`ChildAgentRunner`）与 UI 解耦（`UIController`）一律通过显式 `Protocol` 无侵入接入；
   - 全部单测与集成测试离线零费用运行：`httpx.MockTransport` + `FakeLLMClient` + pytest `tmp_path`（绝不触碰真实 `~/.treejcode`）+ Textual `Pilot`；统一使用 `uv run pytest`、`uv run ruff check src tests`、`uv run ruff format --check src tests`（兼容 Git Worktree）。

---

## 5. 技术栈、配置约定与常用命令

- **环境**：Python >= 3.12（WSL 当前运行 Python 3.14）、`uv` + `pyproject.toml` + `uv.lock`
- **运行时依赖**：`httpx`（手写 SSE，禁止引入 `anthropic`/`openai` 官方 SDK）、`pydantic` v2、`python-dotenv`、`pyyaml`、`textual`
- **质量工具**：`pytest`、`pytest-asyncio`、`ruff`
- **规范配置约定**：
  - 配置目录：项目级 `.treejcode/`，用户全局 `~/.treejcode/`（可由 `TREEJCODE_GLOBAL_CONFIG_DIR` 覆盖）
  - 配置文件：权限 JSON（`permissions.json`、`permissions.local.json`）；MCP & Hook YAML（`config.yaml`、`config.local.yaml`）；指令栈（`~/.treejcode/TREEJCODE.md` → `AGENTS.md` → `TREEJCODE.md` → `TREEJCODE.local.md`）
  - 数据子目录：`.treejcode/sessions/`、`.treejcode/memory/`、`.treejcode/skills/`、`.treejcode/agents/`、`.treejcode/worktrees/`、`.treejcode/teams/`
  - 敏感路径分级：`HARD_SENSITIVE_NAMES`（`config[.local].{json,yaml,yml}`、`permissions[.local].{json,yaml}`）硬拒绝写入；`PROTECTED_DIR_NAMES`（`skills/`、`agents/`）写入强制人工确认且 `bwrap` 只读钉死
- **常用命令**：
  ```bash
  uv sync
  uv run pytest
  uv run ruff check src tests
  uv run ruff format --check src tests
  uv run treejcode                         # 支持 --sessions / --resume [ID] / --no-session / --no-hooks
  uv run treejcode run --prompt-file task.txt --output-jsonl traces/events.jsonl --cwd ./repo
  ```

---

## 6. 当前已落地核心接口速查（截至 `v15.3`）

> 团队功能的接口和生命周期见第 6.8 节。

### 6.1 配置与入口（`config.py`、`cli.py`、`headless.py`、`_disk.py`）
- `AppConfig`：聚合 12 个子配置 —— `llm: LLMConfig`、`agent: AgentConfig`、`security: SecurityConfig`、`mcp: MCPSettings`、`compaction: CompactionConfig`、`session: SessionConfig`、`memory: MemoryConfig`、`skills: SkillConfig`、`hooks: HookConfig`、`subagents: SubAgentConfig`、`worktree: WorktreeConfig`、`team: TeamConfig`；`AppConfig.from_env()` 读取 `.env` + 环境变量（不污染 `os.environ`），并自动对齐 `mcp.context_window_tokens` 与 `llm.context_window_tokens`。
- **入口分派**　`cli.main(argv=None)` 在首个参数为 `run` 时进入无界面模式，全程不导入 `treejcode.ui` 和 Textual。原有 `--sessions`、`--resume [SESSION_ID]`、`--no-session`、`--no-hooks` 保持原语义。交互分支读取一次 `Path.cwd()` 并在启动 TUI 时导入 `TreeJCodeApp`。
- **单次执行**　`headless.run_headless(options: HeadlessRunOptions, app_config: AppConfig, *, client: LLMClient | None = None) -> int` 为异步入口。`--prompt-file` 指定非空 UTF-8 文本，`--output-jsonl` 指定覆盖写入的文件（自动创建父目录），`--cwd` 指定现有工作目录。输入输出路径相对于启动目录解析，工具和 MCP 使用显式工作目录。CLI 在一个 `asyncio.run()` 内完成初始化、事件消费和关闭，收到 SIGINT 或 SIGTERM 时取消任务并等待清理。
- **评测默认值**　关闭交互审批、会话持久化和自动记忆提取。`--enable-session` 将会话写入主仓库（非 Git 时为工作目录）。`--no-memory` 显式保留默认行为。`--no-mcp` 和 `--no-hooks` 分别禁用 MCP 和 Hook。`--model`、`--max-iterations`（正整数）、`--permission-mode` 优先于配置，未显式传入权限模式且进程环境中没有 `TREEJCODE_PERMISSION_MODE` 时采用 `dontAsk`，仅在 `.env` 中设置不会放开权限。
- **轨迹契约**　`HeadlessEventRecorder` 为每行附加 UTC 时间戳并立即刷新。按轮写入 `turn_start`、`llm_response` 和每次调用的 `tool_result`。引擎在工具分批启动前提交助手消息，因此记录器在 `TurnCompleteEvent` 时读取该消息的完整调用列表。模型延迟使用单调时钟，工具延迟来自 `duration_ms`，用量包含 `cache_read_tokens` 和 `cache_write_tokens`。压缩结果和子代理状态分别写为 `compact_event` 和 `subagent`。末行 `final` 包含终止原因、轮数、最终文本与累计用量。完成返回 0，运行失败、达到限制或取消返回 1，参数、配置或输入无效及缺少密钥返回 2。
- **工具结果分类**　`tool_result` 的原有字段保持不变。参数错误增加 `error_kind="tool_arg_error"`。仅在 `blocked_by_security is True` 时写入该布尔字段和非空字符串 `security_layer`。记录器保留这三个协议字段的原值，普通结果不增加字段，也不单独导出 `security_reason` 或整份元数据。
- **诊断与脱敏**　无界面运行期间抑制当前任务及其子任务的 Hook 和 MCP 原始日志，避免子进程输出泄露凭据。轨迹对配置的 API 密钥和与进程环境匹配的 `名称=值` 文本做替换。轨迹仍包含模型推理和工具内容，应按工作区数据管理。
- `_disk.py`：`check_directory(cwd, directory)`、`is_private_file(path)`、`check_open_file(fd)`、`async finish_io(operation)`（抗取消保护原子写盘）。

### 6.2 LLM 与会话层（`llm/`、`session/`）
- `LLMClient` 协议：`stream_chat(*, system_prompt, messages, tools=None, max_tokens=None, model=None) -> AsyncIterator[StreamEvent]` + `aclose()`；`create_llm_client(config, *, http_client=None)`；测试替身 `FakeLLMClient`（`FakeRequest` 记录全部调用参数）。
- `StreamEvent`：`ThinkingDeltaEvent` | `ThinkingSignatureEvent` | `TextDeltaEvent` | `ToolUseEvent(id, name, input, block_index)` | `UsageEvent(usage)` | `MessageDoneEvent(stop_reason)` | `ErrorEvent(message, status_code, error_code)`（`error_code: Literal["prompt_too_long"] | None`）。
- **工具参数恢复**　Anthropic 与 OpenAI 在工具调用结束时用 `_decode_tool_arguments(raw)` 解码。空白参数回退到初始输入或空字典。损坏的 JSON、非对象及无法回传的非有限数值以 `_raw` 和 `_parse_error` 保存，下一轮历史仍可序列化。SSE 控制帧继续由 `_decode_object()` 严格校验。
- `ContentBlock` & `Message`：`TextBlock` | `ThinkingBlock(thinking, signature, is_partial)` | `ToolUseBlock` | `ToolResultBlock`；`TokenUsage` 含 `input_tokens`、`output_tokens`、`cache_read_input_tokens`、`cache_creation_input_tokens` 及 `context_tokens` 属性。
- `ConversationManager`：`messages`、`last_usage`、`total_usage`、`has_pending_user_turn`、`begin_user_turn()`、`add_tool_results()`（强校验 1:1 `tool_use_id`）、`commit_assistant_turn()`、`abort_pending_turn()`、`record_usage()`、`replace_messages()`、`restore_messages()`、`clear()`。
- 会话持久化：`SessionManager(cwd, security_config, session_config)` 读写 `<cwd>/.treejcode/sessions/<YYYYMMDD-HHMMSS-xxxx>.jsonl`（`create_session`/`resume_session`/`list_sessions`/`delete_session`/`cleanup_expired`）；`repair_message_chain()` 负责崩溃链路修复（不改写原 JSONL）。

### 6.3 工具与安全层（`tools/`、`security/`）
- `ToolContext(cwd: Path, command_wrapper=None, search_root=None, single_link_only=False)`、`CommandWrapper(Protocol).prepare(command, cwd) -> PreparedCommand`、`ToolResult(content, is_error=False, metadata={})`、`ToolMiddleware`。
- `ToolRegistry`：`register()`、`get()`、`enable()`/`disable()`、`list_tools()`、`get_schemas()`、`add_middleware()`、`scoped(allowed)`（共享底层无状态工具与中间件，隔离可见集——供 Skill/SubAgent 复用）、`async execute(name, params, ctx)`。
- **参数校验**　`ToolRegistry.validate_call(name, params)` 先检查工具是否存在并启用，再拒绝含保留键 `_raw` 的参数或不满足 Schema 的输入。两类参数错误均返回 `is_error=True`、`error_kind="tool_arg_error"` 和原有 `Invalid parameters for` 前缀。未知、禁用工具不带该分类。引擎在执行前返回匹配调用 ID 的结果，模型可在下一轮修正。
- 内置工具：`setup_default_tools(registry, ..., bash_command_wrapper=sandbox)` 注册 `ReadFile`、`WriteFile`、`EditFile`、`Bash`、`Glob`、`Grep`；按功能动态注册 `ToolSearch`（`v7`）、`LoadSkill`（`v11`）、`Agent` / `TaskOutput`（`v13`）及第 6.8 节的团队工具（`v15`）。
- `security/`：
  - `PermissionMode = Literal["default", "acceptEdits", "plan", "dontAsk", "bypassPermissions"]`；`SandboxMode = Literal["auto_allow", "enabled", "off"]`。
  - `RuleStore(cwd, config)`（加载全局/项目/本地 `permissions*.json`，`deny > ask > allow`，文件锁原子写入 `add_local_allow()`）。
  - `PermissionEngine` 按 L0（`sensitive_path`）→ L1（`blacklist`）→ L2（`path_sandbox`，含 `allowed_roots` 与 `read_only_roots`）→ L3（`rule`）→ L4（`mode` + `os_sandbox_auto_allow`，`dontAsk` 下 `ask → deny`）裁决；`PermissionMiddleware` 负责串行审批与 TOCTOU 重检。
  - **L1 黑名单**　`dangerous_command()` 识别网络设备重定向与 netcat 启动 Shell（`reverse shell`），以及指定命令访问系统口令文件和 root 或用户 SSH 私钥路径（`sensitive system file access`）。扫描器区分重定向操作符、命令边界和引号。即使在 `bypassPermissions` 下，L0、L1 仍先行裁决。
  - **拒绝结果**　`PermissionMiddleware` 在策略拒绝、缺少审批处理器、用户拒绝及审批目标变化时，向 `ToolResult.metadata` 写入 `blocked_by_security=True`、`security_layer`、`security_reason`。审批目标变化使用 `toctou` 层。规则保存失败属于存储错误。
  - `OsSandbox(config)` 实现 `CommandWrapper`，基于 Linux `bwrap` + cBPF `seccomp` 隔离 `Bash`（**每次 `prepare(command, cwd)` 按传入 `cwd` 动态计算绑定挂载**，不可用时安全降级）。

### 6.4 核心引擎、提示词与压缩（`core/`、`core/prompt/`、`core/compaction/`）
- **工具事件**　调度器浅拷贝 `ToolResult.metadata` 到 `ToolResultEvent.metadata`，省略时每个事件独立创建空字典。会话中的 `ToolResultBlock` 仍只按调用 ID 保存内容和错误状态。
- `AgentLoop`：核心编排器，同时实现 `ChildAgentRunner`（`run_spec()`）与 `PersistentAgentRunner`（`create_teammate_session()`）：
  - 执行入口：`run(user_message, *, cancel_event=None, initial_inline_skill=None, use_pending_turn=False) -> AsyncGenerator[AgentEvent, None]`、`run_skill()`、`compact()`、`emit_startup()`、`initialize_session()`、`init_sandbox()`、`init_mcp()`、`init_skills()`、`reload_hooks()`、`aclose()`；
  - 17 种 `AgentEvent`（涵盖流式文本/思考、工具起止、权限审批、用量、压缩起止/失败、记忆更新、会话通知、Hook 告警、SubAgent 状态、TeamEvent、循环结束）；`get_status_snapshot() -> AgentStatusSnapshot`；
  - 子循环构造参数支持 `query_source`、`subagent_depth`、`verbatim_system_prompt`、`fixed_tool_schemas`、`model_override`、`static_allowed_tools`、`read_only_roots`、`on_background_event`、`enable_skills/hooks/subagents/worktree/teams`。
- `core/prompt/`：`SystemPromptBuilder`（7 段静态提示）、`collect_environment(cwd)`（`EnvironmentContext`）、`PromptPipeline`（`with_provider()`、`assemble()`，自动调用 `repair_message_chain(..., for_request=True)` 并向首/末 `user` 消息无侵入注入 `<system-reminder>`）。
- `core/compaction/`：`spill_single_result()` / `enforce_turn_result_budget()`（`<tmpdir>/treejcode/tool-results/`）、`ContextTokenTracker`、`ContextCompactor`（自动/强制/紧急/手动压缩 + `pre_compact` 钩子 + 3 次熔断）、`PostCompactAttachmentProvider`（内置 `RecentFilesAttachmentProvider` 与 `v11` `SkillAttachmentProvider`）。

### 6.5 生态、记忆、命令、技能与钩子（`mcp/`、`memory/`、`commands/`、`skills/`、`hooks/`）
- **`mcp/`**：`MCPManager(cwd, security_config, settings)` 管理 `StdioTransport` + `MCPClient`（协议 `2025-03-26`）+ `MCPToolWrapper` + `DeferredToolController`（超 10% 上下文窗口自动切 `client_deferred` 并注册 `ToolSearch`）。
- **`memory/`**：`load_instructions()`（4 层指令文件 + `@include` 深度≤5）；`MemoryStore(cwd, security_config, config)` 管理 `<cwd>/.treejcode/memory/` 与 `MEMORY.md` 索引；`MemoryCoordinator` 驱动回合后提取（`MemoryExtractor`）与后台文件锁整合（`MemoryConsolidator` + `create_jailed_registry()`）。
- **`commands/`**：`CommandRegistry`（`RLock` 线程安全）、`parse_command()`、`CommandDispatcher`、`UIController` 协议；`create_default_registry()` 注册 15 个内置命令（`/help`、`/status`、`/compact`、`/clear`、`/plan`、`/permission`、`/sandbox`、`/session`、`/resume`、`/memory`、`/skills`、`/hooks`、`/agents`、`/team`、`/worktree`，后者可简写为 `/wt`）。
- **`skills/`**：`SkillManager`（`project > user > builtin` 发现）、`LoadSkillTool`、`SkillReminderProvider`、`SkillAttachmentProvider`、`sync_skill_commands()`；3 个内置 Skill（`commit`、`review`、`skill-creator`）。
- **`hooks/`**：`HookEngine(cwd, security_config, hook_config, agent_runner=...)` 支持 11 事件、4 执行器（`command`/`prompt`/`http`/`agent`）、`fork_for_subagent()`（共享不可变定义与 `http_client`，隔离 `_once_state` 与 `HookReminderProvider`，仅跑工具级事件）。

### 6.6 多 Agent 底座（`multiagent/`，`v13.0`–`v15.0`）
- 数据模型：`QuerySource`（`"main" | "subagent" | "fork" | "hook_agent" | "teammate"`）、`AgentDefinition`、`SubAgentSpawnSpec`、`SubAgentOutcome`、`SubAgentRunRecord`、`TaskNotification`、`ForkParentSnapshot`。
- `SubAgentManager(cwd, security_config, config, runner, *, worktree_manager=None, on_event=None, on_usage=None)`：3 级发现（`project > user > builtin`）、6 层工具过滤漏斗、前台/后台任务托管（上限 `max_background_tasks=8`）、`get_task_output()`（含通知去重）、`cancel_all()` / `aclose()`。
- 执行与工具：`ChildAgentRunner` 协议、`run_child_loop_to_completion()`、`SubAgentHookRunner`（实现 `v12` `AgentHookRunner`）；`AgentTool`（`category="read"`, `is_concurrency_safe=True`）与 `TaskOutputTool`；`SubAgentReminderProvider`；4 内置专家（`Explore`、`Plan`、`general-purpose`、可选 `Verification`）。

### 6.7 Git Worktree 并行隔离（`worktree/`，`v14.0`）

- **配置与锚点**　`WorktreeConfig` 从 `TREEJCODE_WORKTREE_` 前缀的 `ENABLED`、`STALE_DAYS`、`SYMLINK_DIRS`、`COPY_FILES` 和 `GIT_TIMEOUT` 读取设置。CLI 用 `resolve_repo_anchor(cwd, timeout=...)` 定位主仓库，SessionManager 与 MemoryStore 保持在主仓库。非 Git 目录可正常启动，创建工作区要求仓库已有提交。
- **管理器**　`WorktreeManager(startup_cwd, security_config, config=None)` 通过实例锁串行化变更。名称最长 64 个 ASCII 字符，`team/alice` 对应主仓库下的 `.treejcode/worktrees/team+alice` 与分支 `worktree-team+alice`。创建用 `git worktree add -b`，快速恢复读取 Git 指针、HEAD、松散引用或 packed-refs。
- **创建后设置**　复制允许的项目本地配置，默认不复制 `.env`。如需继承 Hooks，在仓库开启 `extensions.worktreeConfig`，只给新工作区写入 `core.hooksPath`。依赖软链目标加入只读根。`.worktreeinclude` 和 `copy_ignored_files` 只匹配 Git 忽略文件，默认最多 50 个、单文件 1 MiB。工作区目录与会话文件加入共用 Git 排除规则。
- **主会话**　`AgentLoop` 提供互斥的 `create_worktree`、`list_worktrees`、`enter_worktree`、`exit_worktree`、`remove_worktree`、`cleanup_stale_worktrees`。用户通过 `/worktree` 或 `/wt` 调用，`/status` 和状态栏显示当前工作区。切换使用显式 ToolContext，重新加载权限与环境，清空压缩文件记录并注入工作区提醒。
- **恢复**　进入时原子保存 `.treejcode/worktree_session.json`，退出或新建会话时写入 `null`。`--resume` 与 `/resume` 只恢复 ID 匹配且仓库、路径与分支有效的工作区。ID 不匹配时保留原记录，匹配但失效时清空并发出警告。
- **隔离任务**　定义文件和 Agent 工具接受 `isolation: worktree`，父循环处于 plan 模式或 Hook 代理调用时拒绝。定义式子循环刷新环境，Fork 仅在末尾用户消息加入路径映射通知。保留工作区时，结果、元数据与后台通知携带路径和分支。
- **清理**　子任务仅在检查成功、工作区干净且 HEAD 等于创建基线时删除。手动移除拒绝未提交、未跟踪和独有提交，显式 `--discard` 可放弃修改。启动时后台清理默认超过 7 天的临时工作区，0 关闭启动清理。过期清理只处理名称匹配且 Git 管理目录有 `treejcode-ephemeral` 创建记录的工作区，跳过活动或占用项。检查独有提交时 `--branches` 用短分支名排除自身，无远端也适用。
- **Linux 沙箱**　按工作区 Git 指针与反向链接定位共用 Git 目录，将其挂载为可写，再只读覆盖 hooks 与 config。排除会让主仓库可写的重叠路径。

### 6.8 进程内团队协作（`multiagent/team/`，`v15.0`）

- **配置和归属**　每个主 `AgentLoop` 同时管理一个团队。`AppConfig.team` 默认启用，`TREEJCODE_TEAM_ENABLED`、`TREEJCODE_TEAM_MAX_TEAMMATES`、`TREEJCODE_TEAM_MAX_WAKES`、`TREEJCODE_TEAM_DEFAULT_MAX_TURNS` 分别控制开关、成员数（4）、每名成员的额外唤醒次数（12）和默认每轮迭代次数（15）。团队名和成员名限定为最多 24 位小写 ASCII 标识符。
- **工具与权限**　Lead 初始仅开放团队工具 `TeamCreate`。建队后增加 `TeamSpawn`、`TeamStop`、`TeamWait`、`TeamDelete` 和四个协作工具。成员仅获独立绑定身份的 `TaskCreate`、`TaskUpdate`、`TaskList`、`SendMessage` 以及专家过滤后的基础工具。普通子代理和 Fork 均排除团队工具。成员按 `dontAsk` 或 `plan` 非交互执行，Lead 切入计划模式也会限制已有成员。禁止嵌套派发。
- **任务板**　`SharedTaskBoard` 串行校验依赖、拒绝环、原子认领并在停止或异常时释放进行中的任务。默认上限 50 个。主仓库（非 Git 时为启动目录）下的 `.treejcode/teams/<name>/tasks.json` 通过临时文件原子替换，`events.jsonl` 追加消息审计。审计失败不影响内存投递。两个文件仅用于留档。
- **通信**　`TeamMessageBus` 支持发给 Lead、指定成员或由 Lead 广播给 `*`。`TeammateSession` 以事件休眠，唤醒复用 `PersistentAgentSession` 的历史，仅累加四项用量差值。达到上限后拒绝继续投递并通知 Lead。提醒在请求提交后按 ID 确认，`TeamWait` 直接确认返回的消息，支持指定成员、超时和 Esc。Lead 空闲时仅显示通知，下一次用户回合再注入未读消息。
- **隔离与退出**　显式指定 `TeamSpawn(isolation="worktree")` 才调用 `WorktreeManager.create_team_worktree()`，名称为 `team/<team>/<member>-<4hex>`。停止和解散时释放占用，仅在检查成功、工作区干净且 HEAD 未变时自动删除，其他情况报告保留位置或分支。`/clear`、`/session new`、`/resume` 和退出会关闭队友并清空旧通知。
- **人工控制**　`/team [status|tasks|stop <name>|disband [--force]]` 调用 `get_team_status()`、`list_team_tasks()`、`stop_teammate()` 和 `disband_team()`。有成员工作时须显式强制解散。TUI 消费 `TeamEvent` 和 `AgentStatusSnapshot`，`live_status_snapshot()` 从内存刷新成员与任务计数，`/status` 显示相同摘要。

---

## 7. 新开章节对话的通用模板

### 7.1 架构设计与 Spec 蒸馏（新开 Antigravity 对话）
把 `<N>` 替换为当前章节号（如 `14`、`15`）直接发送：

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
完成前必须运行 `uv run pytest`、`uv run ruff check src tests` 和 `uv run ruff format --check src tests`，确保历史回归测试与本版本验收标准全部通过，并在合入后按 `AGENTS.md` 更新 `ARCHITECTURE.md`。
请全程用中文与我沟通进度和总结。
```
