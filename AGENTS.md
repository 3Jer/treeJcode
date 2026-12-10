# AGENTS.md — treeJcode Engineering Constitution

This file governs all AI coding agents (including Codex + Superpowers) working in `treeJcode`.

## 1. Project Overview
`treeJcode` is a modular Python Coding Agent built incrementally across 14 milestone versions (`v2.0` → `v15.0`).
See `ARCHITECTURE.md` at the repository root for the full 5-layer roadmap, module boundaries, current milestone status, and implemented interface contracts.

## 2. Tech Stack & Commands
- **Language**: Python >= 3.12 (currently running Python 3.14 in WSL)
- **Package / Env Manager**: `uv` with `pyproject.toml` and `uv.lock`
- **HTTP / Streaming**: `httpx` (`httpx.AsyncClient`) — hand-written SSE parsing; do NOT add `anthropic` or `openai` official SDKs
- **TUI**: `textual` (with `app.run_test()` / `Pilot` for headless UI tests)
- **Data Models**: `pydantic` v2 (or `dataclasses` for lightweight internal value objects where appropriate)
- **Testing & Linting**: `pytest`, `pytest-asyncio`, `ruff`

### Standard Commands (Worktree-Safe)
Always use `uv run` so commands work identically in both the main repo and git worktrees:
```bash
uv sync                          # sync dependencies
uv run pytest                    # run full test suite
uv run pytest tests/path_test.py # run targeted tests
uv run ruff check src tests      # lint check
uv run ruff format --check src tests
uv run treejcode                 # launch TUI
```

## 3. Working with Notes, Specs & Superpowers
- **Design / Spec phase (per chapter)**: The user only writes study content in `coding agent/笔记/ch<N>.md` (not a first-draft design). The architecture agent reads `ARCHITECTURE.md`, `AGENTS.md`, `coding agent/文档/ch<N>.md`, and `coding agent/笔记/ch<N>.md`, drafts the first-version design framework (`# 设计框架` / `## 第一版`) along with edge cases/trade-offs for brainstorming, and once approved appends it to the end of `coding agent/笔记/ch<N>.md`, archives pitfalls in `coding agent/问题/ch<N>.md`, and writes `docs/specs/v<N>.0-<slug>.md`.
- **Implementation phase (Codex + Superpowers)**: Every milestone has an approved design spec in `docs/specs/vX.0-<slug>.md`. Treat it as the finalized design: skip `brainstorming` unless the user explicitly asks to revise the spec, and start from `writing-plans` → TDD implementation → verification.
- **Strictly honor `Non-Goals`**: Never implement features scheduled for future versions (e.g., do not add Tool Calling or Agent Loop in `v2.0`). Clean extension points are good; speculative future implementations are forbidden.
- **Never read or copy code from unrelated chapters**; stay focused on the active spec and existing codebase.

## 4. Architectural Invariants (Non-Negotiable)
1. **Async-first everywhere**: All I/O (HTTP streaming, TUI, future subprocesses/MCP/subagents) must use `asyncio`. Never use blocking network I/O (`requests`, sync `httpx.Client`) in runtime code paths.
2. **Strict Engine / UI separation**:
   - `treejcode.llm`, `treejcode.session`, `treejcode.core`, `treejcode.tools`, `treejcode.security`, `treejcode.mcp`, `treejcode.skills`, `treejcode.hooks`, `treejcode.multiagent` MUST NEVER import `treejcode.ui` or `textual`.
   - Core layers communicate upward exclusively via typed async event streams (`AsyncIterator[...]`) or explicit callback protocols.
3. **No mutable global runtime state**:
   - Never rely on process-wide globals or implicit `os.getcwd()` inside core/tool logic; pass explicit configuration/context objects (`cwd`, `config`, `client`, `session`) so future SubAgents (`v13.0`) and Git Worktrees (`v14.0`) run safely in parallel.
4. **Protocol translation stays inside `treejcode.llm`**:
   - Upper layers only interact with treeJcode's unified `Message`, `ContentBlock`, `StreamEvent`, and `TokenUsage` models. Provider-specific JSON payloads (Anthropic vs OpenAI) must never leak outside `llm/`.
5. **Offline, deterministic TDD**:
   - All unit and integration tests MUST run offline with zero real API calls, using `httpx.MockTransport` for HTTP/SSE tests, `FakeLLMClient` for engine/session/UI tests, and Textual `Pilot` (`app.run_test()`) for TUI tests.

## 5. Code Conventions
- Source layout: `src/treejcode/<layer>/...`; tests mirror package paths under `tests/<layer>/...`.
- Type-annotate all public functions, classes, and methods (`from __future__ import annotations` where helpful).
- Handle cancellation (`asyncio.CancelledError`) cleanly: close HTTP streams, release resources, and never leave conversation state corrupted.
- Keep modules small, focused, and cohesive; prefer clear protocols (`typing.Protocol`) over deep inheritance hierarchies.

## 6. Definition of Done (Per Milestone)
Before claiming a milestone complete:
1. All acceptance criteria in `docs/specs/vX.0-<slug>.md` are met.
2. `uv run pytest` passes with 0 failures and 0 skipped tests introduced.
3. `uv run ruff check src tests` passes cleanly.
4. No secrets (`.env`, API keys) are committed.
