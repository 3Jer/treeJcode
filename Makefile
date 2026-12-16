SHELL := /bin/bash
.DEFAULT_GOAL := help

.PHONY: help tui smoke test check fmt

help: ## 显示 TreeJCode 常用命令
	@awk 'BEGIN {FS = ":.*## "} /^[a-zA-Z0-9_-]+:.*## / {printf "  make %-12s %s\n", $$1, $$2}' $(MAKEFILE_LIST)

tui: ## 启动交互式 TreeJCode TUI
	uv run treejcode

smoke: ## 运行 5 秒 headless 冒烟测试验证模型连通性
	@mkdir -p /tmp/tj-smoke
	@printf '%s\n' '只回复OK，不要调用任何工具。' > /tmp/tj-smoke/prompt.txt
	uv run treejcode run \
		--prompt-file /tmp/tj-smoke/prompt.txt \
		--output-jsonl /tmp/tj-smoke/events.jsonl \
		--cwd /tmp/tj-smoke \
		--no-hooks --no-mcp --no-memory
	@cat /tmp/tj-smoke/events.jsonl

test: ## 运行全量离线 pytest 测试套件
	uv run pytest

check: ## 运行 ruff lint + format 校验 + 全量单测
	uv run ruff check src tests
	uv run ruff format --check src tests
	uv run pytest

fmt: ## 自动格式化代码
	uv run ruff format src tests
