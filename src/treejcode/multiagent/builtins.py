from .models import AgentDefinition


def get_builtin_agents(*, enable_verification: bool = False) -> tuple[AgentDefinition, ...]:
    agents = [
        AgentDefinition(
            name="Explore",
            description=(
                "Fast read-only codebase explorer for locating files, symbols, call paths, and"
                " answering architecture questions without modifying files."
            ),
            system_prompt=(
                "Run parallel read-only searches. Never modify state. Cite exact "
                "file_path:line_number locations and report concise structured findings."
            ),
            source="builtin",
            tools=("ReadFile", "Grep", "Glob"),
            disallowed_tools=("Agent", "WriteFile", "EditFile", "Bash"),
            read_only=True,
            permission_mode="dontAsk",
            max_turns=15,
            model="fast",
            background=False,
        ),
        AgentDefinition(
            name="Plan",
            description=(
                "Read-only software architect and planner that analyzes requirements, inspects"
                " relevant code, and produces a concrete step-by-step implementation plan."
            ),
            system_prompt=(
                "Break down requirements, inspect architecture and risks, and give ordered "
                "implementation steps, verification strategy and 3–5 key reference files. "
                "Never modify files."
            ),
            source="builtin",
            tools=("ReadFile", "Grep", "Glob"),
            disallowed_tools=("Agent", "WriteFile", "EditFile", "Bash"),
            read_only=True,
            permission_mode="dontAsk",
            max_turns=15,
            model=None,
            background=False,
        ),
        AgentDefinition(
            name="general-purpose",
            description=(
                "General-purpose autonomous subagent with full workspace tools for self-"
                "contained multi-step coding, investigation, or refactoring subtasks."
            ),
            system_prompt=(
                "Stay strictly within the delegated task. Read before editing, avoid unrelated"
                " changes, and summarize changes and checks."
            ),
            source="builtin",
            tools=("*",),
            disallowed_tools=("Agent",),
            read_only=False,
            permission_mode=None,
            max_turns=30,
            model=None,
            background=False,
        ),
    ]
    if enable_verification:
        agents.append(
            AgentDefinition(
                name="Verification",
                description=(
                    "Adversarial verification engineer that inspects changes, runs tests/linters "
                    "via Bash, hunts for edge-case bugs, and reports a strict VERDICT without "
                    "editing source code."
                ),
                system_prompt=(
                    "Verify requirements adversarially. Inspect edge cases, errors and "
                    "concurrency. Run tests and linters. Never edit files. Report exact commands, "
                    "observed output and PASS/FAIL for each item. End with VERDICT: PASS, VERDICT:"
                    " FAIL or VERDICT: PARTIAL."
                ),
                source="builtin",
                tools=("ReadFile", "Grep", "Glob", "Bash"),
                disallowed_tools=("Agent", "WriteFile", "EditFile"),
                read_only=False,
                permission_mode="dontAsk",
                max_turns=15,
                model=None,
                background=True,
            ),
        )
    return tuple(agents)
