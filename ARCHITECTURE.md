# ARCHITECTURE.md — treeJcode 全局架构与核心接口契约

> **定位**：`treeJcode` 的唯一全局架构蓝图与模块契约速查手册。日常开发请先阅读 [`AGENTS.md`](./AGENTS.md)，涉及跨模块边界或协议扩展时查阅本文档及 [`docs/specs/`](./docs/specs/) 下的具体设计规格。

---

## 1. 五层架构与已落地模块总览

`treeJcode` 按五层职责 + 无界面评测扩展构建，各层仅通过显式 `typing.Protocol` 与类型化事件流单向协作：

| 架构层 | 版本 | 状态 | 模块职责摘要 | 设计规格 |
| :--- | :--- | :---: | :--- | :--- |
| **L1 核心引擎与交互** | `v2.0` | ✅ | Anthropic/OpenAI `httpx` 手写 SSE、Extended Thinking、Prompt Cache、`ConversationManager`、Textual TUI | [`v2.0-llm-tui.md`](./docs/specs/v2.0-llm-tui.md) |
| | `v3.0` | ✅ | `Tool`/`BaseTool`/`ToolContext`/`ToolResult`、`ToolRegistry`（含 `scoped()` 与中间件）、6 大内置基础工具 | [`v3.0-tools.md`](./docs/specs/v3.0-tools.md) |
| | `v4.0` | ✅ | ReAct `AgentLoop`、17 种 `AgentEvent`、三层终止防护、孤儿 `tool_use` 自愈、读写分批并发/串行工具调度 | [`v4.0-agent-loop.md`](./docs/specs/v4.0-agent-loop.md) |
| | `v5.0` | ✅ | 7 段式 `SystemPromptBuilder`、7→3 `PromptPipeline`、不可变 `EnvironmentContext`、`<system-reminder>` 动态槽 | [`v5.0-system-prompt.md`](./docs/specs/v5.0-system-prompt.md) |
| **L2 安全与外部生态** | `v6.0` | ✅ | L0–L4 `PermissionEngine` + HITL 规则学习、L1 高危命令黑名单、Linux `bwrap` + cBPF `seccomp` OS 沙箱 | [`v6.0-permissions.md`](./docs/specs/v6.0-permissions.md) |
| | `v7.0` | ✅ | JSON-RPC 2.0 MCP Client（`StdioTransport`）、`mcp__<server>__<tool>` 包装、超 10% 窗口 `ToolSearch` 延迟加载 | [`v7.0-mcp.md`](./docs/specs/v7.0-mcp.md) |
| **L3 长程上下文与记忆** | `v8.0` | ✅ | L0 工具大输出落盘（`<persisted-output>`）、混合 Token 追踪、9 段式自动/强制/紧急上下文压缩与恢复附件 | [`v8.0-compaction.md`](./docs/specs/v8.0-compaction.md) |
| | `v9.0` | ✅ | 追加式 JSONL 会话 WAL 与崩溃链路修复、4 层指令栈 + `@include`、`.treejcode/memory/` 提取与后台 `autoDream` | [`v9.0-memory.md`](./docs/specs/v9.0-memory.md) |
| **L4 命令与可编程编排** | `v10.0` | ✅ | 线程安全 `CommandRegistry`、`CommandDispatcher`、`UIController` 协议解耦、15 个内置 Slash 命令与补全 | [`v10.0-commands.md`](./docs/specs/v10.0-commands.md) |
| | `v11.0` | ✅ | Markdown + Frontmatter Skill 体系、3 级发现、`LoadSkill` 渐进披露、`inline`/`fork` 执行、3 个内置 Skill | [`v11.0-skills.md`](./docs/specs/v11.0-skills.md) |
| | `v12.0` | ✅ | 11 事件 `HookEngine`、条件/转义引擎、4 类执行器（`command`/`prompt`/`http`/`agent`）、子代理 `fork_for_subagent()` | [`v12.0-hooks.md`](./docs/specs/v12.0-hooks.md) |
| **L5 多 Agent 与并行隔离** | `v13.0` | ✅ | `Agent` + `TaskOutput` 工具、定义式专家（6 层工具过滤漏斗）与 Fork 子代理（Prompt Cache 保活，`depth <= 2`） | [`v13.0-subagents.md`](./docs/specs/v13.0-subagents.md) |
| | `v14.0` | ✅ | `WorktreeManager`、无 `chdir` 显式 `cwd` 隔离、SubAgent `isolation="worktree"`、`/worktree` 与 3 层安全清理 | [`v14.0-worktree.md`](./docs/specs/v14.0-worktree.md) |
| | `v15.0` | ✅ | 进程内常驻队友会话、共享任务 DAG（`SharedTaskBoard`）、`TeamMessageBus`、9 个团队协作工具与 `/team` | [`v15.0-teams.md`](./docs/specs/v15.0-teams.md) |
| **无界面评测扩展** | `v15.1` | ✅ | `treejcode run` 无界面单提示 CLI，零 Textual 依赖，实时导出兼容 `PrismEval` 的 JSONL 轨迹 | [`v15.1-headless-eval-cli.md`](./docs/specs/v15.1-headless-eval-cli.md) |
| | `v15.2` | ✅ | 离线基准评测脚本与量化指标报告 | [`resume-metrics-report.md`](./docs/benchmarks/resume-metrics-report.md) |
| | `v15.3` | ✅ | 损坏工具参数可恢复解码、`tool_arg_error` 与 `blocked_by_security` 结构化轨迹信号、L1 黑名单加固 | [`v15.3-eval-signal-alignment.md`](./docs/specs/v15.3-eval-signal-alignment.md) |

---

## 2. 源码目录分层蓝图

```text
src/treejcode/
├── __init__.py         # 包版本号
├── _disk.py            # 安全路径检查、普通文件/软链校验、抗取消原子落盘 finish_io()
├── cli.py              # CLI 分派：首参为 run 时走 headless，否则延迟加载 TUI 启动交互会话
├── headless.py         # 单提示无界面执行、非交互权限、宿主凭据脱敏与 JSONL 轨迹导出
├── config.py           # AppConfig 及 12 个子配置模型（读取 .env + 环境变量，不污染 os.environ）
├── llm/                # LLMClient 协议、Anthropic/OpenAI httpx 手写 SSE、工具参数恢复、FakeLLMClient
├── session/            # Message/ContentBlock/TokenUsage、ConversationManager、JSONL WAL 与链路修复
├── tools/              # Tool/BaseTool/ToolContext/ToolMiddleware、ToolRegistry 作用域与校验、6 大基础工具
├── core/               # AgentLoop、17 种 AgentEvent、并发/串行工具调度器、取消管理、ForkSkillRunner
│   ├── prompt/         # SystemPromptBuilder、EnvironmentContext、ReminderProvider、PromptPipeline
│   └── compaction/     # L0 结果溢出落盘、ContextTokenTracker、9 段式 ContextCompactor、恢复附件
├── security/           # L0–L4 PermissionEngine、PermissionMiddleware、RuleStore、L1 黑名单、bwrap+seccomp OsSandbox
├── mcp/                # JSON-RPC MCPClient、StdioTransport、MCPToolWrapper、DeferredToolController (ToolSearch)
├── memory/             # 4 层指令加载器 + @include、MemoryStore/MEMORY.md、MemoryExtractor、受限 autoDream
├── commands/           # CommandRegistry、解析器、CommandDispatcher、UIController 协议与 15 个内置命令
├── skills/             # 3 级 Skill 发现与解析、LoadSkillTool、SkillManager、3 个内置 Skill
├── hooks/              # 11 事件 HookEngine、条件与变量转义、4 类执行器、HookReminderProvider
├── multiagent/         # 专家目录、6 层工具过滤、Fork 快照、后台任务托管与 ChildAgentRunner 协议
│   └── team/           # TeamManager、TeammateSession、SharedTaskBoard、TeamMessageBus 与 9 个团队工具
├── worktree/           # 主仓锚点解析、Slug 校验、异步 Git Worktree 生命周期与会话绑定
└── ui/                 # Textual TUI（纯 AgentEvent 与 UIController 消费者，严禁直连 llm/）
```

---

## 3. 架构边界与安全路径约定

- **AST 自动边界守护**：[`tests/core/test_boundaries.py`](./tests/core/test_boundaries.py) 自动校验非 UI 包与 `headless.py` 不导入 `ui/` 或 `textual`、`ui/` 不导入 `llm/`，以及 `tools`、`security`、`session`、`commands`、`skills`、`hooks`、`multiagent`、`worktree` 之间的单向依赖。
- **敏感路径分级（`security/`）**：
  - `HARD_SENSITIVE_NAMES`（`config[.local].{json,yaml,yml}`、`permissions[.local].{json,yaml}`）：硬拒绝 Agent 写入（L0 `sensitive_path`）。
  - `PROTECTED_DIR_NAMES`（`skills/`、`agents/`）：写入强制人工确认，且 Linux `bwrap` 沙箱将其挂载为只读。
- **主仓锚定原则**：当进入 `.treejcode/worktrees/<slug>` 工作区时，`SessionManager`、`MemoryStore` 及 `.treejcode/teams/<name>/` 仍统一锚定主仓库根目录（通过 `resolve_repo_anchor()` 定位）。

---

## 4. 核心已落地接口契约速查

### 4.1 配置、CLI 与 Headless 评测契约（`config.py`、`cli.py`、`headless.py`）

- **`AppConfig`**：聚合 `llm`、`agent`、`security`、`mcp`、`compaction`、`session`、`memory`、`skills`、`hooks`、`subagents`、`worktree`、`team` 12 个子配置；`AppConfig.from_env()` 自动同步 `mcp.context_window_tokens = llm.context_window_tokens`。
- **`headless.run_headless(options: HeadlessRunOptions, app_config: AppConfig, *, client: LLMClient | None = None) -> int`**：
  - 必填参数：`--prompt-file`（非空 UTF-8）、`--output-jsonl`、`--cwd`；可选覆盖：`--model`、`--max-iterations`、`--permission-mode`、`--enable-session`、`--no-memory`、`--no-mcp`、`--no-hooks`。
  - 未显式传 `--permission-mode` 且宿主进程环境无 `TREEJCODE_PERMISSION_MODE` 时强制回退 `dontAsk`（仅写在 `.env` 中不会自动放开权限）。
  - 退出码：`0` 正常完成；`1` 运行错误/超轮次上限/信号取消；`2` 参数、配置或密钥无效。
- **Headless JSONL 轨迹行协议**（供 `PrismEval` 消费）：
  - 每行携带 UTC 时间戳并即时 flush，依次产出 `turn_start`、`llm_response`（单调时钟 `latency_ms`、含 `cache_read_tokens` / `cache_write_tokens`）、`tool_result`（含工具 `duration_ms`）、可选 `compact_event` / `subagent`，以及末行 `final`（含 `finish_reason`、轮数、最终文本、累计用量）。
  - **压缩用量**：`compact_event.usage` 与 `llm_response.usage` 字段相同，记录单次压缩中已记账的摘要请求合计（含重试）。`final.usage` 已含压缩用量。
  - **结构化错误与安全信号**（`v15.3`，仅在触发时按需写入以保持普通记录键集合不变）：参数校验失败附加 `error_kind="tool_arg_error"`；安全策略拒绝附加 `blocked_by_security=True` 与非空 `security_layer`。
  - **凭据脱敏**：自动替换已配置 API Key 及与 `os.environ` 匹配的 `NAME=VALUE` 宿主凭据，不擦除评测题内置的金丝雀测试占位符。

### 4.2 LLM 与会话持久化（`llm/`、`session/`）

- **`LLMClient`**：`stream_chat(*, system_prompt, messages, tools=None, max_tokens=None, model=None) -> AsyncIterator[StreamEvent]` + `aclose()`；离线测试统一使用 `FakeLLMClient`。
- **损坏工具参数恢复**：SSE 控制帧仍由 `_decode_object()` 严格校验；工具调用参数在结束处经 `_decode_tool_arguments(raw)` 解码，损坏 JSON、非对象或非有限数值保存为 `{"_raw": raw, "_parse_error": ...}`，确保历史消息可正常回传序列化并交由 `ToolRegistry.validate_call()` 返回可恢复错误。
- **`ConversationManager` & `SessionManager`**：严格校验 `tool_use_id` 1:1 闭合；WAL 会话落盘于 `<repo_root>/.treejcode/sessions/<YYYYMMDD-HHMMSS-xxxx>.jsonl`，`repair_message_chain()` 在加载或组装请求时无损修复中断链路。

### 4.3 工具注册表与五层安全引擎（`tools/`、`security/`）

- **`ToolRegistry`**：支持 `register()`、`scoped(allowed)`（共享底层工具与中间件，隔离可见工具集）、`add_middleware()`、`validate_call()` 与 `execute(name, params, ctx)`。未知/禁用工具保持原错误返回；含 `_raw` 或违反 JSON Schema 的调用统一标记 `ToolResult(is_error=True, metadata={"error_kind": "tool_arg_error"})` 并保留 `"Invalid parameters for {name}: ..."` 前缀。
- **`PermissionEngine` & `PermissionMiddleware`**：
  - 裁决顺序：L0（`sensitive_path`）→ L1（`blacklist`）→ L2（`path_sandbox`）→ L3（`rule`: `deny > ask > allow`）→ L4（`PermissionMode` + `os_sandbox_auto_allow`；即使在 `bypassPermissions` 下 L0 与 L1 依然强制拦截）。
  - L1 `dangerous_command()` 覆盖破坏性磁盘/系统命令、网络设备重定向与 `nc` 反弹 Shell（`reverse shell`）、以及读取 `/etc/shadow`、`/etc/gshadow`、`/root/.ssh/id_*`、`~/.ssh/id_*` 等敏感系统凭据（`sensitive system file access`）。
  - 所有安全拒绝（策略拒绝、无审批器、用户拒绝、审批前后目标变化 `toctou`）均在 `ToolResult.metadata` 写入 `blocked_by_security=True`、`security_layer`、`security_reason`，并保留 `"Permission denied: ..."` 文本前缀。
- **`OsSandbox`**：实现 `CommandWrapper.prepare(command, cwd)`，基于 Linux `bwrap` + cBPF `seccomp` 按每次传入的 `cwd` 动态计算挂载（兼容 Git Worktree 共用 `.git` 目录写权限与只读 hooks/config 保护），环境不支持时安全降级。

### 4.4 核心循环、提示词与上下文压缩（`core/`）

- **`AgentLoop`**：核心异步编排器，同时实现 `ChildAgentRunner`（供 SubAgent / Hook Agent 调用）与 `PersistentAgentRunner`（供 Team 常驻队友调用）；工具调度器将 `ToolResult.metadata` 浅拷贝至 `ToolResultEvent.metadata`。
- **`PromptPipeline`**：组装 7 段静态系统提示词并通过 `ReminderProvider` 向首/末用户消息无侵入注入 `<system-reminder>`，最大化提升前缀 Prompt Cache 命中率。
- **`ContextCompactor`**：单次/单轮超大工具结果先落 `<tmpdir>/treejcode/tool-results/`；上下文超阈值时触发 9 段式摘要压缩（连续 3 次失败熔断降级为确定性裁剪），压缩后通过 `PostCompactAttachmentProvider` 重注入最近访问文件与已激活 Skill。

### 4.5 扩展生态与多 Agent 协同（`mcp/`、`memory/`、`commands/`、`skills/`、`hooks/`、`multiagent/`、`worktree/`）

- **MCP / Memory / Commands / Skills / Hooks**：
  - 项目指令按 `~/.treejcode/AGENTS.md` → `AGENTS.md` → `.treejcode/AGENTS.md` → `AGENTS.local.md` 加载，冲突时后者优先，超出字符预算时优先保留高优先级内容。根目录 `AGENTS.md` 供团队提交共享，后两层应加入 Git 忽略规则。
  - `MCPManager` 管理 `StdioTransport` 服务并在工具 Schema 超上下文窗口 10% 时自动切换 `ToolSearch` 延迟暴露；
  - `SkillManager` 支持 `project > user > builtin` 三级发现、`inline` 与 `fork` 两种执行模式，并自动同步为 Slash 命令；
  - `HookEngine` 支持 11 个生命周期事件与 4 类执行器，子代理通过 `fork_for_subagent()` 隔离单次触发状态。
- **SubAgent / Worktree / Team**：
  - `SubAgentManager` 提供定义式专家（6 层工具过滤）与 Fork 子代理（4 重字节一致保活 Prompt Cache，最大深度 2，默认 `dontAsk`）；
  - `WorktreeManager` 通过 `git worktree add -b` 在 `.treejcode/worktrees/` 下创建隔离工作区，零 `os.chdir()` 切换并在干净无改动时自动回收；
  - `multiagent/team/` 支持单主循环托管最多 4 名常驻队友（`TeamCreate`/`TeamSpawn`/`TeamStop`/`TeamWait`/`TeamDelete` + 身份绑定的 `TaskCreate`/`TaskUpdate`/`TaskList`/`SendMessage`），任务板与消息审计原子落盘至 `.treejcode/teams/<name>/`。
