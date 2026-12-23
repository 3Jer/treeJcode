# AGENTS.md — treeJcode 工程开发规范

> 本文档是 `treeJcode` 仓库的顶层开发宪章。修改跨模块逻辑或新增特性前，请结合根目录 `ARCHITECTURE.md` 确认分层边界与已落地接口契约。

## 1. 项目概览

`treeJcode` 是一个五层模块化全异步 Python Coding Agent，同时提供交互式 Textual TUI（`treejcode`）与面向自动化评测的无界面 CLI（`treejcode run`），与离线评测平台 `PrismEval` 形成「开发 → 评测 → 归因 → 回归」闭环。

## 2. 技术栈与标准命令

- **语言与环境**：Python >= 3.12，`uv` 管理依赖与虚拟环境（`pyproject.toml` + `uv.lock`），禁止裸 `pip install`。
- **HTTP 与流式解析**：`httpx`（`httpx.AsyncClient`）手写 SSE 流解析；**严禁引入** `anthropic` 或 `openai` 官方 SDK。
- **终端 UI**：`textual`（使用 `app.run_test()` / `Pilot` 进行无头 UI 单测）。
- **配置与数据模型**：`pydantic` v2（轻量内部值对象可用 `dataclasses`）、`python-dotenv`（不污染 `os.environ`）、`pyyaml`。
- **测试与质量门禁**：`pytest`、`pytest-asyncio`、`ruff`。

### 标准命令（兼容主仓与 Git Worktree）

始终通过 `uv run`（或 `Makefile`）执行命令：

```bash
uv sync                              # 同步依赖
make check                           # 一键运行 ruff lint + format 检查 + 全量离线单测
uv run pytest                        # 运行全量离线测试套件
uv run pytest tests/path_test.py     # 运行指定测试模块
uv run ruff check src tests          # 代码静态检查
uv run ruff format --check src tests # 格式校验
uv run treejcode                     # 启动交互式 TUI（支持 --sessions / --resume [ID] / --no-session / --no-hooks）
uv run treejcode run --prompt-file task.txt --output-jsonl traces/events.jsonl --cwd ./repo
```

> **无界面入口约束**：`headless.py` 严禁导入 `treejcode.ui` 或 `textual`；仅交互式 CLI 分支延迟加载 `TreeJCodeApp`。`treejcode run` 默认使用非交互 `dontAsk` 权限模式、关闭会话持久化与自动记忆提取。

## 3. 分级开发与 Spec 驱动流程

- **S 级（Bug 修复 / 局部小改，≤ 2 文件且不改外部契约）**：免写 Spec，直接编写离线复现单测 → 最小改动修复 → 运行 `make check`。
- **M/L 级（模块新特性 / 重构 / 跨仓评测协议变更）**：
  1. 在 `docs/specs/<version-or-feat>-<slug>.md` 维护**唯一一份设计契约**（目标、明确 `Non-Goals`、文件与接口契约、边界条件、自动化验收命令），不再生成第二套实施计划文档。
  2. 严格遵守 `Non-Goals`，不提前实现未规划能力；若实现中发现历史测试或架构边界与 Spec 冲突，暂停并汇报取舍方案，不私自放宽红线。
  3. 涉及 `headless.py` JSONL 事件字段变更时，必须保持普通 `tool_result` 默认键集合向后兼容，并同步核对下游 `PrismEval` 轨迹解析契约。

## 4. 硬性架构红线（不可违背）

1. **全链路 `asyncio`**：
   - HTTP 流、TUI、子进程（`Bash`/Hook/Git）、MCP、SubAgent、Team 全部使用 `asyncio`。
   - 阻塞型磁盘/YAML I/O 统一通过 `asyncio.to_thread`（或 `treejcode._disk.finish_io` 抗取消写盘）卸载；严禁在事件循环调用同步网络库或阻塞式子进程。
2. **Engine / UI 严格解耦与单向分层**（由 `tests/core/test_boundaries.py` AST 单测强制守护）：
   - 所有非 UI 包（`llm`, `session`, `tools`, `core`, `security`, `mcp`, `memory`, `commands`, `skills`, `hooks`, `multiagent`, `worktree`）及 `headless.py` **严禁导入** `treejcode.ui` 或 `textual`。
   - `treejcode.ui` **严禁导入** `treejcode.llm`（仅消费 `AgentLoop` 的 `AsyncIterator[AgentEvent]` 与 `commands` 的 `UIController` 协议）。
   - 内部单向依赖：`tools` ↛ `security`/`core`；`security` ↛ `llm`/`core`；`session` ↛ `core`/`memory`；`commands`/`skills`/`hooks`/`multiagent` ↛ `llm`；`multiagent` ↛ `core.agent_loop`（经 `ChildAgentRunner` / `PersistentAgentRunner` 协议解耦）；`worktree` 仅依赖标准库、`config` 与 `_disk`。新增顶层子包必须同步纳入 `tests/core/test_boundaries.py`。
   - 跨仓隔离：`treeJcode` 严禁导入 `prismeval` 或 `harbor`。
3. **零全局可变运行时状态 & 严禁 `os.chdir()`**：
   - 引擎、工具、安全与 Worktree 逻辑严禁使用模块级可变单例、`os.chdir()` 或隐式 `os.getcwd()` / `Path.cwd()`（仅 `cli.py` 启动时读取一次 `Path.cwd()`）。
   - 全链路显式传递 `cwd`、`ToolContext`、`config`、`client`、`session`，确保 SubAgent、Git Worktree 与 Agent Team 并发安全。
4. **模型协议翻译锁死在 `treejcode.llm` 内**：
   - 上层仅使用统一的 `Message`、`ContentBlock`、`StreamEvent`、`TokenUsage` 与中性工具 Schema；Anthropic/OpenAI 线缆格式、Prompt Cache 字段差异与 `prompt_too_long` 错误归一化不得外泄。
5. **100% 离线确定性 TDD**：
   - 全部单测与集成测试必须零外网、零真实 API 调用运行：使用 `httpx.MockTransport`、`FakeLLMClient`、pytest `tmp_path`（绝不读写宿主机真实 `~/.treejcode`）以及 Textual `Pilot`。

## 5. 代码与配置约定

- **目录映射**：源码位于 `src/treejcode/<layer>/...`，测试镜像对位于 `tests/<layer>/...`。
- **取消安全**：妥善处理 `asyncio.CancelledError`（关闭流、终止子进程组、取消后台任务、保护会话与 WAL 状态完整）。
- **配置与存储约定**：
  - 配置根目录：项目级 `.treejcode/` 与全局 `~/.treejcode/`（可由 `TREEJCODE_GLOBAL_CONFIG_DIR` 覆盖）。
  - 格式：权限使用 JSON（`permissions[.local].json`）；MCP 与 Hook 使用 YAML（`config[.local].yaml`）；记忆、Skill 与 SubAgent 定义使用 Markdown + YAML frontmatter。
  - 指令加载顺序（优先级从低到高）：`~/.treejcode/AGENTS.md` → `AGENTS.md` → `.treejcode/AGENTS.md` → `AGENTS.local.md`（支持 `@include`）。
  - Worktree 位于主仓库 `.treejcode/worktrees/`，Team 审计文件位于主仓库 `.treejcode/teams/<name>/`，会话与记忆始终锚定主仓库根目录。
  - 内置工具统一 PascalCase（`ReadFile`, `WriteFile`, `EditFile`, `Bash`, `Glob`, `Grep`, `ToolSearch`, `LoadSkill`, `Agent`, `TaskOutput`, `TeamCreate`, `TeamDelete`, `TeamSpawn`, `TeamStop`, `TeamWait`, `TaskCreate`, `TaskUpdate`, `TaskList`, `SendMessage`）；MCP 工具命名为 `mcp__<server>__<tool>`。

## 6. 交付完成标准（Definition of Done）

1. 满足任务或对应 `docs/specs/*.md` 中的全部验收标准。
2. `uv run pytest` 全量通过（0 失败，不引入无故 skip）。
3. `uv run ruff check src tests` 与 `uv run ruff format --check src tests` 全绿。
4. 未提交 `.env`、密钥或临时调试产物；若公共接口、目录或契约变更，已同步更新 `ARCHITECTURE.md`。
