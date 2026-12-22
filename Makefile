SHELL := /bin/bash
.SHELLFLAGS := -eu -o pipefail -c
.DEFAULT_GOAL := help

# ===== 可覆盖参数 =====
PYTEST_ARGS ?=
TUI_ARGS    ?=
MODEL       ?=

sq = '$(subst ','\'',$(1))'

.PHONY: help sync lint fmt test check tui smoke

help: ## 显示 TreeJCode 常用命令
	@awk 'BEGIN {FS = ":.*## "} /^[a-zA-Z0-9_-]+:.*## / {printf "  make %-12s %s\n", $$1, $$2}' $(MAKEFILE_LIST)

sync: ## 按锁文件同步 Python 依赖 (uv sync --frozen)
	uv sync --frozen

lint: ## 运行 ruff 静态检查与格式校验
	uv run ruff check src tests
	uv run ruff format --check src tests

fmt: ## 自动修复 import 排序并格式化代码
	uv run ruff check --select I --fix src tests
	uv run ruff format src tests

test: ## 运行全量离线 pytest 测试套件（支持 PYTEST_ARGS=...）
	uv run pytest $(PYTEST_ARGS)

check: ## 快速失败顺序运行 lint + 全量单测
	$(MAKE) lint
	$(MAKE) test

tui: ## 启动交互式 TreeJCode TUI（支持 TUI_ARGS=...）
	uv run treejcode $(TUI_ARGS)

smoke: ## 运行 5 秒 headless 冒烟测试验证模型连通性（可选 MODEL=...）
	@tmpdir=$$(mktemp -d "$${TMPDIR:-/tmp}/tj-smoke.XXXXXX"); \
	trap 'rm -rf "$$tmpdir"' EXIT; \
	printf '%s\n' '只回复OK，不要调用任何工具。' > "$$tmpdir/prompt.txt"; \
	uv run treejcode run \
		--prompt-file "$$tmpdir/prompt.txt" \
		--output-jsonl "$$tmpdir/events.jsonl" \
		--cwd "$$tmpdir" \
		--max-iterations 1 \
		--no-hooks --no-mcp --no-memory$(if $(MODEL), --model $(call sq,$(MODEL))); \
	cat "$$tmpdir/events.jsonl"
