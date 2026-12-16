# AGENTS.md — treeJcode Engineering Constitution

This file governs all AI coding agents (including Codex + Superpowers) working in `treeJcode`.

## 1. Project Overview
`treeJcode` is a modular Python Coding Agent built incrementally across 14 milestone versions (`v2.0` → `v15.0`), with a `v15.1` headless evaluation extension.
See `ARCHITECTURE.md` at the repository root for the full 5-layer roadmap, module boundaries, current milestone status, and implemented interface contracts.

## 2. Tech Stack & Commands
- **Language**: Python >= 3.12 (currently running Python 3.14 in WSL)
- **Package / Env Manager**: `uv` with `pyproject.toml` and `uv.lock`
- **HTTP / Streaming**: `httpx` (`httpx.AsyncClient`) — hand-written SSE parsing; do NOT add `anthropic` or `openai` official SDKs
- **TUI**: `textual` (with `app.run_test()` / `Pilot` for headless UI tests)
- **Data Models & Config**: `pydantic` v2 (or `dataclasses` for lightweight internal value objects), `python-dotenv` (`.env` loading without mutating `os.environ`), `pyyaml` (YAML config & Markdown frontmatter)
- **Testing & Linting**: `pytest`, `pytest-asyncio`, `ruff`

### Standard Commands (Worktree-Safe)
Always use `uv run` so commands work identically in both the main repo and git worktrees:
```bash
uv sync                              # sync dependencies
uv run pytest                        # run full test suite
uv run pytest tests/path_test.py     # run targeted tests
uv run ruff check src tests          # lint check
uv run ruff format --check src tests # format check
uv run treejcode                     # launch TUI (also --sessions, --resume [ID], --no-session, --no-hooks)
```

For a single headless run, use `uv run treejcode run --prompt-file task.txt --output-jsonl traces/events.jsonl --cwd ./repo`. Keep `headless.py` free of UI and Textual imports. Only load `TreeJCodeApp` in the interactive CLI branch. Headless runs default to non-interactive `dontAsk`, no session persistence and no memory extraction.

## 3. Working with Notes, Specs & Superpowers
- **Design / Spec phase (per chapter)**: The user writes study content in `coding agent/笔记/ch<N>.md` (not a first-draft design). The architecture agent reads `ARCHITECTURE.md`, `AGENTS.md`, `coding agent/文档/ch<N>.md`, and `coding agent/笔记/ch<N>.md`, drafts the first-version design framework (`# 设计框架` / `## 第一版`) along with edge cases/trade-offs for brainstorming, and once approved appends it to the end of `coding agent/笔记/ch<N>.md`, archives pitfalls in `coding agent/问题/ch<N>.md`, and writes `docs/specs/v<N>.0-<slug>.md`.
- **Implementation phase (Codex + Superpowers)**: Every milestone has an approved design spec in `docs/specs/vX.0-<slug>.md`. Treat it as the finalized design: skip `brainstorming` unless the user explicitly asks to revise the spec, and start from `writing-plans` → TDD implementation → verification.
- **Strictly honor `Non-Goals`**: Never implement features scheduled for future milestones ahead of schedule (e.g., do not implement `v15.0` Agent Team messaging inside `v14.0` Git Worktree). Clean extension points are good; speculative future implementations are forbidden.
- **Never read or copy code from unrelated chapters**; stay focused on the active spec and existing codebase.

## 4. Architectural Invariants (Non-Negotiable)
1. **Async-first everywhere**:
   - All I/O (HTTP streaming, TUI, subprocesses such as `Bash`/hooks/git, MCP, subagents, teams) must use `asyncio`.
   - Offload blocking disk/YAML operations via `asyncio.to_thread` (or `treejcode._disk.finish_io` for cancellation-safe persistence). Never use blocking network I/O (`requests`, sync `httpx.Client`) or blocking subprocess calls on the event loop.
2. **Strict Engine / UI separation & layer boundaries** (enforced via AST tests in `tests/core/test_boundaries.py`):
   - None of the non-UI packages — `treejcode.llm`, `treejcode.session`, `treejcode.tools`, `treejcode.core`, `treejcode.security`, `treejcode.mcp`, `treejcode.memory`, `treejcode.commands`, `treejcode.skills`, `treejcode.hooks`, `treejcode.multiagent`, `treejcode.worktree` (or any future core package) — may import `treejcode.ui` or `textual`.
   - Conversely, `treejcode.ui` MUST NEVER import `treejcode.llm` (or `LLMClient`/`StreamEvent`/`StreamTurnAccumulator`); UI consumes `AgentLoop` (`AsyncIterator[AgentEvent]`) and `commands` (`UIController` protocol) exclusively.
   - Respect directional internal boundaries: `tools` ↛ `security`/`core`; `security` ↛ `llm`/`core`; `session` ↛ `core`/`memory`; `commands`/`skills`/`hooks`/`multiagent` ↛ `llm`; `multiagent` ↛ `core.agent_loop` (use dependency-inversion protocols such as `ChildAgentRunner` and `PersistentAgentRunner`, including in `multiagent/team`). `worktree` ↛ `core`/`multiagent`/`commands`/`hooks`/`skills`/`mcp`/`memory`/`llm`. Add any new package to `tests/core/test_boundaries.py`.
3. **No mutable global runtime state & never call `os.chdir()`**:
   - Never rely on process-wide globals, `os.chdir()`, or implicit `os.getcwd()` / `Path.cwd()` inside engine, tool, security, or worktree logic (only `cli.py` reads `Path.cwd()` once at process startup).
   - Pass explicit configuration/context objects (`cwd`, `ToolContext`, `config`, `client`, `session`) so `v13.0` SubAgents, `v14.0` Git Worktrees, and `v15.0` Agent Teams run safely in parallel.
4. **Protocol translation stays inside `treejcode.llm`**:
   - Upper layers only interact with treeJcode's unified `Message`, `ContentBlock`, `StreamEvent`, and `TokenUsage` models. Provider-specific wire payloads, prompt-caching formats (`cache_control` vs `cached_tokens`), and error classification (`prompt_too_long`) must never leak outside `llm/`.
5. **Offline, deterministic TDD**:
   - All unit and integration tests MUST run offline with zero real API calls, using `httpx.MockTransport` for HTTP/SSE tests, `FakeLLMClient` for engine/session/UI tests, `tmp_path` for isolated filesystem/git/session/memory tests (never touching real `~/.treejcode`), and Textual `Pilot` (`app.run_test()`) for TUI tests.

## 5. Code & Configuration Conventions
- Source layout: `src/treejcode/<layer>/...`; tests mirror package paths under `tests/<layer>/...`.
- Type-annotate all public functions, classes, and methods (`from __future__ import annotations` where helpful).
- Handle cancellation (`asyncio.CancelledError`) cleanly: close HTTP streams, terminate child process groups, cancel background tasks, release resources, and never leave conversation or WAL state corrupted.
- Keep modules small, focused, and cohesive; prefer clear protocols (`typing.Protocol`) over deep inheritance hierarchies.
- **Canonical project naming** (always map tutorial `MewCode` / `.mewcode/` / `MEWCODE.md` references to `treeJcode` conventions):
  - Config directories: project-local `.treejcode/` and global `~/.treejcode/` (overridable via `TREEJCODE_GLOBAL_CONFIG_DIR`).
  - Config formats: permissions in JSON (`permissions.json`, `permissions.local.json`); MCP & Hooks in YAML (`config.yaml`, `config.local.yaml`); Markdown + YAML frontmatter for memory entries, skills, and subagent definitions.
  - Project instruction stack (load order): `~/.treejcode/TREEJCODE.md` → `AGENTS.md` → `TREEJCODE.md` → `TREEJCODE.local.md`.
  - Worktrees live under the primary repository's `.treejcode/worktrees/`. Keep session and memory storage at the primary root. Reserve workspace switching for the human-controlled `/worktree` command.
  - Teams are session-local. Keep audit files under the primary root in `.treejcode/teams/<name>/`. Only the Lead manages membership. Bind the four collaboration tools to each caller and exclude all team tools from ordinary subagents and forks.
  - Built-in tool names: PascalCase (`ReadFile`, `WriteFile`, `EditFile`, `Bash`, `Glob`, `Grep`, `ToolSearch`, `LoadSkill`, `Agent`, `TaskOutput`, `TeamCreate`, `TeamDelete`, `TeamSpawn`, `TeamStop`, `TeamWait`, `TaskCreate`, `TaskUpdate`, `TaskList`, `SendMessage`); MCP tools use `mcp__<server>__<tool>`.

## 6. Definition of Done (Per Milestone)
Before claiming a milestone complete:
1. All acceptance criteria in `docs/specs/vX.0-<slug>.md` are met.
2. `uv run pytest` passes with 0 failures and 0 skipped tests introduced.
3. `uv run ruff check src tests` and `uv run ruff format --check src tests` pass cleanly.
4. No secrets (`.env`, API keys) are committed.
5. Update `ARCHITECTURE.md` milestone status, directory blueprint, and implemented interface contracts (and `AGENTS.md` if dependencies, boundaries, or conventions changed).
