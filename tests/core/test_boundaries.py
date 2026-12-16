import ast
from pathlib import Path

import pytest

_PACKAGE = Path(__file__).resolve().parents[2] / "src" / "treejcode"


@pytest.mark.parametrize(
    ("layer", "forbidden"),
    [
        (
            "security",
            {"treejcode.ui", "textual", "treejcode.llm", "treejcode.core", "ui", "llm", "core"},
        ),
        (
            "tools",
            {
                "treejcode.security",
                "treejcode.core",
                "treejcode.ui",
                "textual",
                "security",
                "core",
                "ui",
            },
        ),
        ("core", {"treejcode.ui", "textual", "ui"}),
        ("headless.py", {"treejcode.ui", "textual", "ui"}),
        (
            "worktree",
            {"textual"}
            | {
                prefix + package
                for prefix in ("", "treejcode.")
                for package in (
                    "ui",
                    "llm",
                    "core",
                    "multiagent",
                    "commands",
                    "hooks",
                    "skills",
                    "mcp",
                    "memory",
                )
            },
        ),
        ("commands", {"treejcode.ui", "textual", "treejcode.llm", "ui", "llm"}),
        ("skills", {"treejcode.ui", "textual", "treejcode.llm", "ui", "llm"}),
        ("hooks", {"treejcode.ui", "textual", "treejcode.llm", "ui", "llm"}),
        (
            "multiagent",
            {"treejcode.ui", "textual", "treejcode.llm", "ui", "llm", "treejcode.core.agent_loop"},
        ),
        (
            "multiagent/team",
            {
                "treejcode.ui",
                "textual",
                "treejcode.llm",
                "treejcode.core.agent_loop",
                "core.agent_loop",
                "ui",
                "llm",
            },
        ),
        ("memory", {"treejcode.ui", "textual", "ui"}),
        (
            "session",
            {
                "treejcode.ui",
                "textual",
                "ui",
                "treejcode.core",
                "core",
                "treejcode.memory",
                "memory",
            },
        ),
        ("mcp", {"treejcode.ui", "textual", "ui"}),
        ("ui", {"treejcode.llm", "llm", "LLMClient", "StreamEvent", "StreamTurnAccumulator"}),
    ],
)
def test_layers_only_import_their_side_of_the_engine_boundary(layer, forbidden):
    root = _PACKAGE / layer
    paths = (root,) if root.is_file() else tuple(root.rglob("*.py"))
    assert paths
    for path in paths:
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Import | ast.ImportFrom):
                names = [alias.name for alias in node.names]
                if isinstance(node, ast.ImportFrom) and node.module:
                    names.append(node.module)
                for name in names:
                    assert not any(
                        name == root or name.startswith(f"{root}.") for root in forbidden
                    ), f"{path.name}:{node.lineno} imports {name}"
