from __future__ import annotations

import os
import re
import subprocess
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parents[2]
_MAKEFILE = _REPO_ROOT / "Makefile"


def _run_make(
    *args: str,
    env: dict[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    run_env = os.environ.copy() if env is None else env.copy()
    return subprocess.run(
        ["make", "-C", str(_REPO_ROOT), *args],
        capture_output=True,
        text=True,
        env=run_env,
        check=False,
    )


def test_makefile_strict_shell_and_tab_indentation() -> None:
    content = _MAKEFILE.read_text(encoding="utf-8")
    assert "SHELL := /bin/bash" in content
    assert ".SHELLFLAGS := -eu -o pipefail -c" in content
    assert ".DEFAULT_GOAL := help" in content

    # Verify target recipes use tab indentation and Makefile parses cleanly.
    result = _run_make("-n", "help")
    assert result.returncode == 0, result.stderr


def test_help_lists_all_standard_phony_targets() -> None:
    content = _MAKEFILE.read_text(encoding="utf-8")
    phony_lines = [
        line.split(":", 1)[1] for line in content.splitlines() if line.startswith(".PHONY:")
    ]
    phony_targets = set(" ".join(phony_lines).split())
    expected_targets = {"help", "sync", "lint", "fmt", "test", "check", "tui", "smoke"}
    assert expected_targets.issubset(phony_targets)

    result = _run_make("help")
    assert result.returncode == 0, result.stderr
    for target in expected_targets:
        assert re.search(rf"\bmake\s+{re.escape(target)}\b", result.stdout), (
            f"target {target!r} missing from make help:\n{result.stdout}"
        )


def test_sync_lint_fmt_and_check_fast_fail_order() -> None:
    sync_res = _run_make("-n", "sync")
    assert sync_res.returncode == 0, sync_res.stderr
    assert "uv sync --frozen" in sync_res.stdout

    lint_res = _run_make("-n", "lint")
    assert lint_res.returncode == 0, lint_res.stderr
    assert "uv run ruff check src tests" in lint_res.stdout
    assert "uv run ruff format --check src tests" in lint_res.stdout

    fmt_res = _run_make("-n", "fmt")
    assert fmt_res.returncode == 0, fmt_res.stderr
    assert "uv run ruff check --select I --fix src tests" in fmt_res.stdout
    assert "uv run ruff format src tests" in fmt_res.stdout
    assert fmt_res.stdout.index("ruff check --select I --fix") < fmt_res.stdout.index(
        "ruff format src tests"
    )

    check_res = _run_make("-n", "check")
    assert check_res.returncode == 0, check_res.stderr
    assert "uv run ruff check src tests" in check_res.stdout
    assert "uv run ruff format --check src tests" in check_res.stdout
    assert "uv run pytest" in check_res.stdout
    assert check_res.stdout.index("uv run ruff check src tests") < check_res.stdout.index(
        "uv run pytest"
    )


def test_test_and_tui_forward_optional_args() -> None:
    test_res = _run_make("-n", "test", "PYTEST_ARGS=-k boundary -q")
    assert test_res.returncode == 0, test_res.stderr
    assert "uv run pytest -k boundary -q" in test_res.stdout

    tui_res = _run_make("-n", "tui", "TUI_ARGS=--no-session")
    assert tui_res.returncode == 0, tui_res.stderr
    assert "uv run treejcode --no-session" in tui_res.stdout


def test_smoke_uses_mktemp_trap_max_iterations_and_optional_model() -> None:
    smoke_res = _run_make("-n", "smoke")
    assert smoke_res.returncode == 0, smoke_res.stderr
    out = smoke_res.stdout
    assert "/tmp/tj-smoke/" not in out
    assert "mktemp -d" in out
    assert "trap" in out and "EXIT" in out
    assert "--max-iterations 1" in out
    assert "--no-hooks" in out
    assert "--no-mcp" in out
    assert "--no-memory" in out
    assert "--model" not in out

    smoke_model_res = _run_make("-n", "smoke", "MODEL=deepseek-chat")
    assert smoke_model_res.returncode == 0, smoke_model_res.stderr
    assert "--model" in smoke_model_res.stdout
    assert "deepseek-chat" in smoke_model_res.stdout
