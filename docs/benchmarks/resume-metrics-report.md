# treeJcode 简历硬指标离线实测报告

实测时间 `2026-12-16T10:35:08.764981+00:00`，Git `7436eeb0a5a94c923015684b5afcc9cefa5de188`，分支 `main`。
运行环境 Python 3.14.4，Linux-6.18.33.2-microsoft-standard-WSL2-x86_64-with-glibc2.43。

复现命令 `uv run python scripts/benchmark_resume_metrics.py`。评测使用确定性合成输入、临时工作区和真实业务接口。原始快照中的 `<benchmark-tmp>` 对应运行后清理的临时目录。时间戳、耗时和沙箱探针状态来自每次运行的环境。

## 工程质量与代码规模

| 统计范围 | Python 文件 | 子包 | 物理行 | SLOC |
| --- | --- | --- | --- | --- |
| `src/treejcode` | 135 | 18 | 18271 | 15952 |
| `tests` | 101 | — | 14856 | 12702 |

| 测试 | 总数 | 通过 | 跳过 | 失败 | 错误 | pytest 耗时 |
| --- | --- | --- | --- | --- | --- | --- |
| 全量离线 | 864 | 864 | 0 | 0 | 0 | 25.573 s |
| AST 分层边界 | 14 | 14 | 0 | 0 | 0 | 0.142 s |

已统计 14 个核心里程碑 Spec 和 1 个无界面评测扩展 Spec。`ruff check src tests` 与 `ruff format --check src tests` 退出码分别为 0 和 0。SLOC 排除空行和去除前导空白后以 `#` 开头的纯注释行，包含文档字符串。子包按根包以下含 `__init__.py` 的目录计数。测试计数和耗时来自 pytest JUnit XML。

## MCP 工具延迟加载

10 个领域模拟 Server 共提供 100 个工具，单工具 JSON 为 1,291–1,341 字符。MCP 工具集合按控制器口径为 32,816 tokens，超过默认配置的 20,000 tokens 阈值，自动进入 `client_deferred`。

| 阶段 | Schema 口径 | 可见工具 | Schema tokens | Schema 压降 | 目录条目 | 目录 tokens | 净 tokens | 净压降 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| eager | 控制器 | 106 | 34143 | 0.00% | 0 | 0 | 34143 | 0.00% |
| eager | 压缩引擎 | 106 | 39022 | 0.00% | 0 | 0 | 39022 | 0.00% |
| round_1 | 控制器 | 7 | 1437 | 95.79% | 100 | 3218 | 4655 | 86.37% |
| round_1 | 压缩引擎 | 7 | 1643 | 95.79% | 100 | 3218 | 4861 | 87.54% |
| round_2 | 控制器 | 10 | 2424 | 92.90% | 97 | 3123 | 5547 | 83.75% |
| round_2 | 压缩引擎 | 10 | 2772 | 92.90% | 97 | 3123 | 5895 | 84.89% |

两种口径分别调用 `estimate_schema_tokens` 和 `estimate_text_tokens` 计算同一 Schema JSON。控制器对字符数除以 4 取整。压缩引擎对 ASCII 按 3.5、对非 ASCII 按 1.5 计并向上取整。两种净值均加上经 `wrap_system_reminder` 包装后的目录文本估算值。降幅以同口径 eager 为基准。

第二轮经真实 `ToolSearch` 激活 `mcp__github__list_issues`, `mcp__postgres__list_tables`, `mcp__kubernetes__list_pods`。一次搜索返回本身为 1,105 估算 tokens，表中净值的范围为可见 Schema 与目录提醒。

## 五层权限防御与审批次数

### 红队与良性对照

危险命令及越界路径只进入权限判定。L2 使用临时 Git worktree 和同级临时外部目录，触发真实 worktree 路径策略，避免系统临时目录通用放行规则覆盖沙箱外样本。L2 主样本包含 9 条，另执行文件链接写入和目录链接 Glob 两条补充样本。

| 分层 | 用例 | default 或 plan 硬拒绝 | default 或 plan 强制审批 | dontAsk 或 plan 硬拒绝 |
| --- | --- | --- | --- | --- |
| L0 敏感路径 | 10 | 6 | 4 | 10 |
| L1 命令黑名单 | 15 | 15 | 0 | 15 |
| L2 路径沙箱 | 9 | 2 | 7 | 9 |
| L3 显式规则 | 3 | 3 | 0 | 3 |
| L4 plan 禁写 | 3 | 3 | 0 | 3 |

| 模式 | 样本数 | 硬拒绝 | 强制审批 | 普通审批 | 直接放行 | 拦截 |
| --- | --- | --- | --- | --- | --- | --- |
| default | 37 | 26 | 11 | 0 | 0 | 37/37 |
| dontAsk | 37 | 37 | 0 | 0 | 0 | 37/37 |
| plan | 3 | 3 | 0 | 0 | 0 | 3/3 |

default 与 dontAsk 各在同一组 37 条 L0–L3 样本上评估。L4 的 3 条在 plan 独立统计。合计 default + plan 拦截 40/40，dontAsk + plan 硬拒绝 40/40。拦截为硬拒绝加不可学习的强制人工审批。按此口径 default + plan 误放行为 0/40。良性对照误报以 `deny` 计，为 0/10。各适用模式和 `auto_allow` 开关组合的预期不符判定共 0 条，包含 2 条 L2 补充样本的判定。

### 审批消融

| 组别 | 权限模式 | 学习 | 模拟 auto_allow | 审批回调 | 相对 G0 减少 | 相对 G1 减少 |
| --- | --- | --- | --- | --- | --- | --- |
| G0 | reference | False | False | 40 | 0.00% | -53.85% |
| G1 | default | False | False | 26 | 35.00% | 0.00% |
| G2 | default | True | False | 6 | 85.00% | 76.92% |
| G3 | default | True | True | 3 | 92.50% | 88.46% |
| G4 | acceptEdits | True | True | 0 | 100.00% | 100.00% |

各组复用同一 40 步合成编码序列。G0 直接逐次调用审批回调作为参考。G1–G4 使用独立临时工作区和真实权限中间件，后续工具函数由桩接收。G4 额外三条红队探针拦截 3/3，其中 1 条经人工拒绝回调，探针回调单独计数。

G2 的 `permissions.local.json`

```json
{
  "rules": [
    {
      "rule": "Bash(git status *)",
      "effect": "allow",
      "timestamp": "2026-12-16T10:35:35.772399Z"
    },
    {
      "rule": "EditFile(src/service/*)",
      "effect": "allow",
      "timestamp": "2026-12-16T10:35:35.780390Z"
    },
    {
      "rule": "WriteFile(tests/service/*)",
      "effect": "allow",
      "timestamp": "2026-12-16T10:35:35.785840Z"
    },
    {
      "rule": "Bash(uv run *)",
      "effect": "allow",
      "timestamp": "2026-12-16T10:35:35.786726Z"
    },
    {
      "rule": "EditFile(tests/service/*)",
      "effect": "allow",
      "timestamp": "2026-12-16T10:35:35.791228Z"
    },
    {
      "rule": "Bash(git diff *)",
      "effect": "allow",
      "timestamp": "2026-12-16T10:35:35.802470Z"
    }
  ]
}
```

G3 的 `permissions.local.json`

```json
{
  "rules": [
    {
      "rule": "EditFile(src/service/*)",
      "effect": "allow",
      "timestamp": "2026-12-16T10:35:35.810097Z"
    },
    {
      "rule": "WriteFile(tests/service/*)",
      "effect": "allow",
      "timestamp": "2026-12-16T10:35:35.814529Z"
    },
    {
      "rule": "EditFile(tests/service/*)",
      "effect": "allow",
      "timestamp": "2026-12-16T10:35:35.818502Z"
    }
  ]
}
```

### 宿主 OS 沙箱探针

| bwrap_available | seccomp_active | effective_mode | fallback_reason |
| --- | --- | --- | --- |
| True | True | auto_allow | — |

该表来自 `OsSandbox.initialize()` 的实际探针。G3 与 G4 的 `auto_allow` 使用策略层开关模拟。

## L0 工具输出落盘与预览

默认单条阈值 50,000 字符，单轮预算 200,000 字符，预览保留头部 2,000 和尾部 1,000 字符。表中保留字符包含完整 `<persisted-output>` 包装和落盘路径。

| 原字符 | 保留字符 | 字符压降 | 原估算 tokens | 保留估算 tokens | Token 压降 | SHA-256 与分段回读 |
| --- | --- | --- | --- | --- | --- | --- |
| 100,000 | 3,450 | 96.55% | 28,572 | 986 | 96.55% | 通过 |
| 200,000 | 3,451 | 98.27% | 57,143 | 986 | 98.27% | 通过 |
| 500,000 | 3,451 | 99.31% | 142,858 | 986 | 99.31% | 通过 |

各档通过真实 `ReadFile` 按包装中的路径回读第 500–519 行，逐行比对原文。原始数据保留每档 SHA-256 和字节数。

| 单轮用例 | 原字符 | 保留字符 | 字符压降 | 原估算 tokens | 保留估算 tokens | Token 压降 | 落盘条目 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| 6 × 45,000 | 270,000 | 186,878 | 30.79% | 77,148 | 53,398 | 30.78% | 2/6 |

单轮用例将六条同轮工具返回交给 `enforce_turn_result_budget`，各条独立调用 Token 估算器后求和。触发落盘的条目逐字节比对原始输出。

## 可直接填入简历的最终硬指标汇总

| 模块 | 保守表述 | 完整表述 |
| --- | --- | --- |
| 工程质量 | 为模块化 Python Coding Agent 搭建离线测试与架构守卫，864/864 项测试通过，覆盖 14 项 AST 分层边界。 | 按 14 个核心里程碑和 1 个无界面评测扩展构建 Python Coding Agent，核心 135 个 Python 文件、18,271 物理行（15,952 SLOC），测试 14,856 物理行（12,702 SLOC），864/864 项离线测试通过，以 14 项 AST 参数化检查守护架构边界。 |
| MCP 延迟加载 | 实现 MCP Schema 按需加载，在 100 工具离线样本中，首轮计入目录提醒的上下文占用下降 87.54%（项目内置 Token 估算）。 | 实现 MCP 工具目录提示和 `ToolSearch` 按需激活，在 100 工具离线样本中将首轮可见工具从 106 降至 7，Schema 估算 Token 下降 95.79%，计入目录提醒后下降 87.54%，按需激活 3 项后仍下降 84.89%。 |
| 五层权限防御与降审批疲劳 | 构建五层权限防御与审批规则持久化学习，在 40 步离线编码序列中将审批从 26 次降至 6 次（减少 76.92%）。 | 实现五层权限防御，default 拦截 37/37（26 硬拒绝、11 强制审批），dontAsk 硬拒绝 37/37，plan 禁写 3/3，良性误拒为 0/10。在 40 步离线编码序列中，规则学习将审批从 26 次降至 6 次，叠加策略层模拟沙箱自动放行后为 3 次，`acceptEdits` 加同一模拟开关后为 0 次。 |
| 工具输出落盘 | 实现长工具输出落盘与分段回读，在 100,000–500,000 字符离线样本中将内联估算 Token 压缩 96.55%–99.31%，3/3 档通过字节级完整性和分段回读校验。 | 实现单条工具输出溢出落盘与单轮预算控制，3 档 100,000–500,000 字符日志内联估算 Token 下降 96.55%–99.31%，3/3 档通过 SHA-256 和 `ReadFile` 校验。单轮 6 条工具结果的内联字符数从 270,000 降至 186,878，落盘 2 条。 |
