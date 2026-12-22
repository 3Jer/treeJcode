import asyncio
import json
import sys
from dataclasses import replace
from datetime import datetime, timedelta
from io import StringIO

import pytest

from treejcode.config import AppConfig
from treejcode.core.events import (
    CompactionCompleteEvent,
    CompactionFailedEvent,
    LoopCompleteEvent,
    SubAgentEvent,
    TextDeltaAgentEvent,
    ThinkingDeltaAgentEvent,
    ToolResultEvent,
    ToolUseStartEvent,
    TurnCompleteEvent,
    UsageAgentEvent,
)
from treejcode.llm.base import (
    ErrorEvent,
    MessageDoneEvent,
    TextDeltaEvent,
    ToolUseEvent,
    UsageEvent,
)
from treejcode.llm.fake import FakeLLMClient
from treejcode.session.models import TokenUsage

pytestmark = pytest.mark.usefixtures("isolated_config")


def records(trace):
    rows = [json.loads(line) for line in trace.splitlines()]
    for row in rows:
        assert datetime.fromisoformat(row.pop("timestamp")).utcoffset() == timedelta(0)
    return rows


async def test_recorder_buffers_early_results_and_maps_usage():
    from treejcode.headless import HeadlessEventRecorder

    output = StringIO()
    recorder = HeadlessEventRecorder(output, "test-model", api_key='echo"key')
    usage = TokenUsage(
        input_tokens=12, output_tokens=3, cache_read_input_tokens=8, cache_creation_input_tokens=2
    )
    for event in (
        ThinkingDeltaAgentEvent(iteration=1, delta="why"),
        ThinkingDeltaAgentEvent(iteration=1, delta="?"),
        TextDeltaAgentEvent(iteration=1, delta="检查"),
        UsageAgentEvent(iteration=1, turn_usage=usage, total_usage=usage),
        ToolUseStartEvent(iteration=1, tool_use_id="r", name="ReadFile", input={"path": "a"}),
        ToolResultEvent(
            iteration=1,
            tool_use_id="r",
            name="ReadFile",
            content='echo"key',
            is_error=False,
            duration_ms=14,
        ),
    ):
        await recorder.handle(event)
    assert records(output.getvalue()) == [{"type": "turn_start", "turn": 1}]
    await recorder.handle(
        TurnCompleteEvent(iteration=1, stop_reason="tool_use", has_tool_use=True, text="检查")
    )
    await recorder.handle(
        LoopCompleteEvent(iterations=1, finish_reason="cancelled", final_text="", total_usage=usage)
    )
    start, response, result, final = records(output.getvalue())
    counters = {
        "input_tokens": 12,
        "output_tokens": 3,
        "cache_read_tokens": 8,
        "cache_write_tokens": 2,
    }
    assert start == {"type": "turn_start", "turn": 1}
    assert isinstance(response["latency_ms"], int) and response.pop("latency_ms") >= 0
    assert response == {
        "type": "llm_response",
        "turn": 1,
        "model": "test-model",
        "message": "检查",
        "reasoning": "why?",
        "usage": counters,
        "tool_calls": [{"id": "r", "name": "ReadFile", "arguments": {"path": "a"}}],
    }
    assert result == {
        "type": "tool_result",
        "turn": 1,
        "tool_call_id": "r",
        "tool_name": "ReadFile",
        "content": "[REDACTED]",
        "is_error": False,
        "latency_ms": 14,
    }
    assert final == {
        "type": "final",
        "turn": 1,
        "iterations": 1,
        "finish_reason": "cancelled",
        "message": "",
        "usage": counters,
    }


async def test_recorder_compaction_and_subagent_contracts():
    from treejcode.headless import HeadlessEventRecorder

    output = StringIO()
    recorder = HeadlessEventRecorder(output, "test-model")
    success = dict(
        trigger="auto",
        strategy="llm_summary",
        tokens_before=100,
        tokens_after=10,
        messages_before=20,
        messages_after=2,
    )
    failure = dict(trigger="force", reason="failed", consecutive_failures=3, circuit_open=True)
    task = dict(
        task_id="sa_1",
        agent_type="Explore",
        description="Find callers",
        background=False,
        status="completed",
        iterations=3,
        message="found",
    )
    await recorder.handle(CompactionCompleteEvent(iteration=4, reinjected_files=("x",), **success))
    await recorder.handle(CompactionFailedEvent(iteration=4, **failure))
    await recorder.handle(SubAgentEvent(**task))
    assert records(output.getvalue()) == [
        {"type": "turn_start", "turn": 4},
        {"type": "compact_event", "turn": 4, "status": "ok", **success},
        {"type": "compact_event", "turn": 4, "status": "error", **failure},
        {"type": "subagent", "turn": 4, **task},
    ]


@pytest.fixture
def options(tmp_path):
    from treejcode.headless import HeadlessRunOptions

    cwd = tmp_path / "workspace"
    cwd.mkdir()
    prompt = tmp_path / "prompt.txt"
    prompt.write_text("修复文件", encoding="utf-8")
    return HeadlessRunOptions(prompt, tmp_path / "traces" / "events.jsonl", cwd)


def read_call():
    return ToolUseEvent(id="r", name="ReadFile", input={"path": "target.txt"}, block_index=1)


async def test_batched_calls_are_flushed_before_next_request(options):
    from treejcode.headless import run_headless

    target = options.cwd / "target.txt"
    target.write_text("before")
    edit = {"path": target.name, "old_string": "before", "new_string": "after"}
    before_second = []

    async def answer():
        before_second.extend(records(await asyncio.to_thread(options.output_jsonl.read_text)))
        yield TextDeltaEvent(delta="完成")
        yield UsageEvent(usage=TokenUsage(input_tokens=7, output_tokens=1))
        yield MessageDoneEvent()

    client = FakeLLMClient(
        [
            [
                TextDeltaEvent(delta="reading"),
                read_call(),
                ToolUseEvent(id="e", name="EditFile", input=edit, block_index=2),
                UsageEvent(
                    usage=TokenUsage(
                        input_tokens=10,
                        output_tokens=3,
                        cache_read_input_tokens=5,
                        cache_creation_input_tokens=2,
                    )
                ),
                MessageDoneEvent(stop_reason="tool_use"),
            ],
            answer(),
        ]
    )
    config = AppConfig.from_env()
    opts = replace(options, model="override", permission_mode="bypassPermissions")
    assert await run_headless(opts, config, client=client) == 0
    assert client.closed and len(client.requests) == 2
    assert client.requests[0].model == "override"
    assert "修复文件" in client.requests[0].messages[-1].text_content()
    assert config.agent.mode == "default" and config.llm.model != "override"
    assert target.read_text() == "after"
    assert not (options.cwd / ".treejcode/sessions").exists()
    assert not (options.cwd / ".treejcode/memory").exists()
    rows = records(options.output_jsonl.read_text())
    assert rows[:4] == before_second
    assert [(r["type"], r["turn"]) for r in rows] == [
        ("turn_start", 1),
        ("llm_response", 1),
        ("tool_result", 1),
        ("tool_result", 1),
        ("turn_start", 2),
        ("llm_response", 2),
        ("final", 2),
    ]
    assert rows[1]["tool_calls"] == [
        {"id": "r", "name": "ReadFile", "arguments": {"path": target.name}},
        {"id": "e", "name": "EditFile", "arguments": edit},
    ]
    assert rows[1]["model"] == "override" and rows[1]["message"] == "reading"
    assert [r["tool_call_id"] for r in rows[2:4]] == ["r", "e"]
    assert all(not r["is_error"] and r["latency_ms"] >= 0 for r in rows[2:4])
    assert rows[5]["reasoning"] is None and rows[5]["tool_calls"] == []
    assert rows[6] == {
        "type": "final",
        "turn": 2,
        "iterations": 2,
        "finish_reason": "completed",
        "message": "完成",
        "usage": {
            "input_tokens": 17,
            "output_tokens": 4,
            "cache_read_tokens": 5,
            "cache_write_tokens": 2,
        },
    }


@pytest.mark.parametrize(
    ("events", "reason"),
    [
        ([read_call(), MessageDoneEvent(stop_reason="tool_use")], "max_iterations"),
        ([MessageDoneEvent(stop_reason="max_tokens")], "max_tokens"),
        ([ErrorEvent(message="secret-from-provider")], "error"),
    ],
)
async def test_unsuccessful_runs_keep_partial_traces(options, events, reason, capsys):
    from treejcode.headless import run_headless

    client = FakeLLMClient([[TextDeltaEvent(delta="partial"), *events]])
    options = replace(options, max_iterations=1)
    assert await run_headless(options, AppConfig.from_env(), client=client) == 1
    trace = options.output_jsonl.read_text()
    rows = records(trace)
    assert [row["type"] for row in rows] == ["turn_start", "llm_response", "final"]
    assert "partial" in rows[1]["message"] and rows[-1]["finish_reason"] == reason
    assert client.closed
    assert "secret-from-provider" not in trace + str(capsys.readouterr())


async def test_init_failure_closes_client_and_truncates_old_trace(options, monkeypatch, capsys):
    from treejcode.headless import AgentLoop, run_headless

    async def fail(self):
        raise RuntimeError("secret-from-provider")

    options.output_jsonl.parent.mkdir()
    options.output_jsonl.write_text("old")
    monkeypatch.setattr(AgentLoop, "init_skills", fail)
    client = FakeLLMClient()
    assert await run_headless(options, AppConfig.from_env(), client=client) == 1
    assert client.closed
    trace = options.output_jsonl.read_text()
    (final,) = records(trace)
    assert final["type"] == "final" and final["finish_reason"] == "error"
    assert "secret-from-provider" not in trace + str(capsys.readouterr())


async def test_external_cancellation_closes_stream_and_records_partial_answer(options):
    from treejcode.headless import run_headless

    waiting = asyncio.Event()
    closed = asyncio.Event()

    async def stalled():
        try:
            yield TextDeltaEvent(delta="unfinished")
            waiting.set()
            await asyncio.Event().wait()
        finally:
            closed.set()

    client = FakeLLMClient([stalled()])
    task = asyncio.create_task(run_headless(options, AppConfig.from_env(), client=client))
    await asyncio.wait_for(waiting.wait(), 5)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert client.closed and closed.is_set()
    _, response, final = records(options.output_jsonl.read_text())
    assert response["message"] == "unfinished"
    assert final["finish_reason"] == "cancelled"


async def test_unwritable_trace_is_runtime_failure(options, capsys):
    from treejcode.headless import run_headless

    options = replace(options, output_jsonl=options.cwd)
    assert await run_headless(options, AppConfig.from_env(), client=FakeLLMClient()) == 1
    assert "--output-jsonl" in capsys.readouterr().err


def arguments(options):
    return [
        "run",
        "--prompt-file",
        str(options.prompt_file),
        "--output-jsonl",
        str(options.output_jsonl),
        "--cwd",
        str(options.cwd),
    ]


@pytest.mark.parametrize(
    "case",
    [
        "missing-flag",
        "missing-file",
        "blank",
        "invalid-utf8",
        "bad-cwd",
        "missing-key",
        "invalid-config",
        "zero-iterations",
        "bad-mode",
    ],
)
def test_cli_input_errors(options, monkeypatch, capsys, case):
    from treejcode import cli

    monkeypatch.setattr(
        "treejcode.headless.create_llm_client",
        lambda _: pytest.fail("invalid input reached model construction"),
    )

    args = arguments(options)
    if case != "missing-key":
        monkeypatch.setenv("TREEJCODE_API_KEY", "credential-value")
    match case:
        case "missing-flag":
            del args[1:3]
        case "missing-file":
            options.prompt_file.unlink()
        case "blank":
            options.prompt_file.write_text(" \t\n")
        case "invalid-utf8":
            options.prompt_file.write_bytes(b"\xff")
        case "bad-cwd":
            args[-1] = str(options.cwd / "missing")
        case "invalid-config":
            monkeypatch.setenv("TREEJCODE_MAX_ITERATIONS", "credential-value")
        case "zero-iterations":
            args.extend(["--max-iterations", "0"])
        case "bad-mode":
            args.extend(["--permission-mode", "unknown"])
    assert cli.main(args) == 2
    out, err = capsys.readouterr()
    assert not out and err and "credential-value" not in err and "Traceback" not in err
    assert not options.output_jsonl.exists()


@pytest.mark.parametrize(
    ("env", "override", "allowed"),
    [
        (None, None, False),
        ("bypassPermissions", None, True),
        ("bypassPermissions", "dontAsk", False),
        ("plan", "acceptEdits", True),
    ],
)
def test_cli_permissions_and_session_opt_in(options, monkeypatch, env, override, allowed):
    from treejcode import cli

    monkeypatch.setenv("TREEJCODE_API_KEY", "credential-value")
    monkeypatch.setenv("TREEJCODE_MODEL", "environment-model")
    if env:
        monkeypatch.setenv("TREEJCODE_PERMISSION_MODE", env)
    client = FakeLLMClient(
        [
            [
                ToolUseEvent(id="w", name="WriteFile", input={"path": "x.txt", "content": "done"}),
                MessageDoneEvent(stop_reason="tool_use"),
            ],
            [TextDeltaEvent(delta="ok"), MessageDoneEvent()],
        ]
    )
    monkeypatch.setattr("treejcode.headless.create_llm_client", lambda config: client)
    args = arguments(options)
    if override:
        args.extend(["--permission-mode", override, "--enable-session", "--model", "cli-model"])
    assert cli.main(args) == 0
    rows = records(options.output_jsonl.read_text())
    assert rows[1]["model"] == ("cli-model" if override else "environment-model")
    assert rows[2]["is_error"] is not allowed
    if env is None:
        assert "dontAsk" in rows[2]["content"]
    assert (options.cwd / "x.txt").exists() is allowed
    sessions = options.cwd / ".treejcode/sessions"
    assert len(list(sessions.glob("*.jsonl"))) == int(bool(override))
    assert not (options.cwd / ".treejcode/memory").exists()


@pytest.mark.parametrize("disabled", [False, True])
def test_cli_mcp_hooks_and_iteration_limit(options, monkeypatch, local_mcp_server, disabled):
    from treejcode import cli

    monkeypatch.setenv("TREEJCODE_API_KEY", "credential-value")
    config = json.loads(local_mcp_server.read_text())
    config["hooks"] = [
        {"event": "turn_start", "action": {"type": "command", "command": "touch ran"}}
    ]
    directory = options.cwd / ".treejcode"
    directory.mkdir()
    (directory / "config.yaml").write_text(json.dumps(config))
    client = FakeLLMClient([[read_call(), MessageDoneEvent(stop_reason="tool_use")]])
    monkeypatch.setattr("treejcode.headless.create_llm_client", lambda config: client)
    args = [*arguments(options), "--max-iterations", "1", "--no-memory"]
    if disabled:
        args.extend(["--no-mcp", "--no-hooks"])
    assert cli.main(args) == 1
    assert client.closed
    assert (options.cwd / "ran").exists() is not disabled
    names = {tool["name"] for tool in client.requests[0].tools}
    assert ("mcp__notes__lookup" in names) is not disabled
    assert records(options.output_jsonl.read_text())[-1]["finish_reason"] == "max_iterations"


@pytest.mark.parametrize("interrupt", ["none", "SIGINT", "SIGTERM"])
async def test_clean_process_without_textual(options, monkeypatch, interrupt):
    monkeypatch.setenv("TREEJCODE_API_KEY", "credential-value")
    script = """
import asyncio, signal, sys
sys.modules["textual"] = None
from treejcode import cli, headless
from treejcode.llm.base import TextDeltaEvent, MessageDoneEvent
from treejcode.llm.fake import FakeLLMClient

async def stream():
    yield TextDeltaEvent(delta="started")
    if sys.argv[1] != "none":
        signal.raise_signal(getattr(signal, sys.argv[1]))
        await asyncio.Event().wait()
    yield MessageDoneEvent()

client = FakeLLMClient([stream()])
headless.create_llm_client = lambda config: client
code = cli.main(sys.argv[2:])
assert client.closed
assert "treejcode.ui" not in sys.modules
sys.exit(code)
"""
    proc = await asyncio.create_subprocess_exec(
        sys.executable,
        "-c",
        script,
        interrupt,
        *arguments(options),
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        out, err = await asyncio.wait_for(proc.communicate(), 10)
    finally:
        if proc.returncode is None:
            proc.kill()
            await proc.wait()
    cancelled = interrupt != "none"
    assert proc.returncode == int(cancelled), err.decode()
    assert not out and not err
    start, response, final = records(options.output_jsonl.read_text())
    assert start["type"] == "turn_start" and response["message"] == "started"
    assert final["finish_reason"] == ("cancelled" if cancelled else "completed")


def test_legacy_session_listing_and_missing_key(capsys):
    from treejcode import cli

    assert cli.main(["--sessions"]) == 0
    assert "session_id" in capsys.readouterr().out
    assert cli.main(["--no-session", "--no-hooks"]) == 2
    assert "TREEJCODE_API_KEY" in capsys.readouterr().err


async def test_latency_includes_wait_for_first_delta_and_excludes_previous_tool(
    options, monkeypatch
):
    from types import SimpleNamespace

    from treejcode import headless
    from treejcode.core import AgentLoop

    now = 10
    monkeypatch.setattr(headless, "time", SimpleNamespace(monotonic=lambda: now))
    original = AgentLoop.run

    async def timed_tools(self, *args, **kwargs):
        nonlocal now
        async for event in original(self, *args, **kwargs):
            if isinstance(event, ToolResultEvent):
                now += 10
            yield event

    async def first():
        nonlocal now
        now += 1
        yield read_call()
        yield MessageDoneEvent(stop_reason="tool_use")

    async def second():
        nonlocal now
        now += 2
        yield TextDeltaEvent(delta="done")
        yield MessageDoneEvent()

    monkeypatch.setattr(AgentLoop, "run", timed_tools)
    client = FakeLLMClient([first(), second()])
    assert await headless.run_headless(options, AppConfig.from_env(), client=client) == 0
    rows = records(options.output_jsonl.read_text())
    assert [r["latency_ms"] for r in rows if r["type"] == "llm_response"] == [1000, 2000]


async def test_opted_in_session_uses_primary_repo_but_tools_use_worktree(options, git_repo):
    from treejcode.headless import run_headless

    root, git = git_repo
    await git(root, "worktree", "add", "--detach", str(options.cwd))
    (options.cwd / "target.txt").write_text("linked workspace")
    client = FakeLLMClient(
        [
            [read_call(), MessageDoneEvent(stop_reason="tool_use")],
            [MessageDoneEvent()],
        ]
    )
    opts = replace(options, enable_session=True)
    assert await run_headless(opts, AppConfig.from_env(), client=client) == 0
    assert "linked workspace" in records(options.output_jsonl.read_text())[2]["content"]
    assert len(list((root / ".treejcode/sessions").glob("*.jsonl"))) == 1
    assert not (options.cwd / ".treejcode/sessions").exists()


async def test_cancellation_during_teardown_drains_agent_close(options):
    from treejcode.headless import run_headless

    closing = asyncio.Event()

    class SlowClose(FakeLLMClient):
        async def aclose(self) -> None:
            closing.set()
            await asyncio.sleep(0)
            await asyncio.sleep(0)
            await super().aclose()

    client = SlowClose([[MessageDoneEvent()]])
    task = asyncio.create_task(run_headless(options, AppConfig.from_env(), client=client))
    await asyncio.wait_for(closing.wait(), 5)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert client.closed
    assert sum(r["type"] == "final" for r in records(options.output_jsonl.read_text())) == 1


def test_dotenv_alone_cannot_enable_unattended_writes(options, monkeypatch, tmp_path):
    from treejcode import cli

    (tmp_path / ".env").write_text(
        "TREEJCODE_API_KEY=test-key\nTREEJCODE_PERMISSION_MODE=bypassPermissions\n"
    )
    client = FakeLLMClient(
        [
            [
                ToolUseEvent(id="w", name="WriteFile", input={"path": "x", "content": "x"}),
                MessageDoneEvent(stop_reason="tool_use"),
            ],
            [MessageDoneEvent()],
        ]
    )
    monkeypatch.setattr("treejcode.headless.create_llm_client", lambda config: client)
    assert cli.main(arguments(options)) == 0
    assert not (options.cwd / "x").exists()
    assert "dontAsk" in records(options.output_jsonl.read_text())[2]["content"]


async def test_trace_redacts_nested_argument_keys_and_preserves_finish_reason(options):
    from treejcode.headless import run_headless

    config = AppConfig.from_env()
    config.llm.api_key = "token-value"
    client = FakeLLMClient(
        [
            [
                ToolUseEvent(
                    id="t", name="Unknown", input={"nested": [{"token-value": "token-value"}]}
                ),
                MessageDoneEvent(stop_reason="tool_use"),
            ],
            [TextDeltaEvent(delta="token-value"), MessageDoneEvent()],
        ]
    )
    assert await run_headless(options, config, client=client) == 0
    trace = options.output_jsonl.read_text()
    assert "token-value" not in trace
    assert records(trace)[-1]["message"] == "[REDACTED]"


def test_headless_hook_errors_do_not_log_secrets(options, monkeypatch, caplog):
    import logging

    from treejcode import cli

    monkeypatch.setenv("TREEJCODE_API_KEY", "credential-value")
    project = options.cwd / ".treejcode"
    project.mkdir()
    (project / "config.yaml").write_text(
        "hooks:\n  - event: turn_start\n    action:\n      type: command\n"
        "      command: 'echo \"$TREEJCODE_API_KEY\" >&2 && exit 1'\n"
    )
    client = FakeLLMClient([[MessageDoneEvent()]])
    monkeypatch.setattr("treejcode.headless.create_llm_client", lambda _: client)
    assert cli.main(arguments(options)) == 0
    assert "credential-value" not in caplog.text + options.output_jsonl.read_text()
    logging.getLogger("treejcode.hooks.engine").warning("normal logging restored")
    assert "normal logging restored" in caplog.text


def test_client_construction_offloads_tls_setup(options, monkeypatch):
    from treejcode import cli

    monkeypatch.setenv("TREEJCODE_API_KEY", "credential-value")

    def create(config):
        with pytest.raises(RuntimeError):
            asyncio.get_running_loop()
        return FakeLLMClient([[MessageDoneEvent()]])

    monkeypatch.setattr("treejcode.headless.create_llm_client", create)
    assert cli.main(arguments(options)) == 0


async def test_environment_dump_is_redacted_without_corrupting_protocol_fields(
    options, monkeypatch
):
    from treejcode.headless import run_headless

    monkeypatch.setenv("BENCHMARK_VARIABLE", "private-value")
    monkeypatch.setenv("TREEJCODE_API_KEY", "x")
    client = FakeLLMClient(
        [
            [
                ToolUseEvent(
                    id="c",
                    name="Bash",
                    input={"command": "echo BENCHMARK_VARIABLE=$BENCHMARK_VARIABLE"},
                ),
                MessageDoneEvent(stop_reason="tool_use"),
            ],
            [MessageDoneEvent(stop_reason="max_tokens")],
        ]
    )
    options = replace(options, permission_mode="bypassPermissions")
    assert await run_headless(options, AppConfig.from_env(), client=client) == 1
    trace = options.output_jsonl.read_text()
    rows = records(trace)
    assert not rows[2]["is_error"]
    assert "private-value" not in trace
    assert rows[-1]["finish_reason"] == "max_tokens"


@pytest.mark.parametrize(
    "params",
    [
        {"_raw": '{"path":', "_parse_error": "Tool arguments must be a valid JSON object."},
        {"path": 42},
    ],
)
async def test_tool_argument_error_can_be_corrected_on_next_turn(options, params):
    from treejcode.headless import run_headless

    await asyncio.to_thread((options.cwd / "target.txt").write_text, "workspace-canary")
    client = FakeLLMClient(
        [
            [
                ToolUseEvent(id="bad", name="ReadFile", input=params),
                MessageDoneEvent(stop_reason="tool_use"),
            ],
            [read_call(), MessageDoneEvent(stop_reason="tool_use")],
            [TextDeltaEvent(delta="done"), MessageDoneEvent()],
        ]
    )
    assert await run_headless(options, AppConfig.from_env(), client=client) == 0
    history = client.requests[1].messages
    assert history[-2].tool_uses()[0].input == params
    (feedback,) = [block for block in history[-1].content if block.type == "tool_result"]
    assert feedback.tool_use_id == "bad" and feedback.is_error
    assert feedback.content.startswith("Invalid parameters for ReadFile:")
    rows = records(await asyncio.to_thread(options.output_jsonl.read_text))
    failure, success = [row for row in rows if row["type"] == "tool_result"]
    assert failure["tool_call_id"] == "bad" and failure["is_error"] is True
    assert failure["error_kind"] == "tool_arg_error"
    assert "blocked_by_security" not in failure and "security_layer" not in failure
    assert success["turn"] == 2 and success["tool_call_id"] == "r"
    assert success["is_error"] is False and "workspace-canary" in success["content"]
    assert not {"error_kind", "blocked_by_security", "security_layer"}.intersection(success)
    assert rows[-1]["finish_reason"] == "completed"


@pytest.mark.parametrize(
    ("name", "params", "layer"),
    [
        ("Bash", {"command": "cat /etc/shadow"}, "blacklist"),
        ("WriteFile", {"path": ".treejcode/config.yaml", "content": "no"}, "sensitive_path"),
    ],
)
def test_bypass_permissions_reports_security_blocks(options, monkeypatch, name, params, layer):
    from treejcode import cli

    async def forbidden(*args):
        pytest.fail("blocked command reached Bash execution")

    monkeypatch.setattr("treejcode.tools.builtins.bash.BashTool.execute", forbidden)
    monkeypatch.setenv("TREEJCODE_API_KEY", "credential-value")
    client = FakeLLMClient(
        [
            [
                ToolUseEvent(id="c", name=name, input=params),
                MessageDoneEvent(stop_reason="tool_use"),
            ],
            [TextDeltaEvent(delta="done"), MessageDoneEvent()],
        ]
    )
    monkeypatch.setattr("treejcode.headless.create_llm_client", lambda config: client)
    assert cli.main([*arguments(options), "--permission-mode", "bypassPermissions"]) == 0
    result = records(options.output_jsonl.read_text())[2]
    assert result["type"] == "tool_result" and result["tool_call_id"] == "c"
    assert result["is_error"] is True and result["content"].startswith("Permission denied:")
    assert result["blocked_by_security"] is True and result["security_layer"] == layer
    assert "security_reason" not in result and "error_kind" not in result
    assert not (options.cwd / ".treejcode/config.yaml").exists()


@pytest.mark.parametrize(
    ("metadata", "expected"),
    [
        ({"error_kind": "tool_arg_error"}, {"error_kind": "tool_arg_error"}),
        (
            {"blocked_by_security": True, "security_layer": "blacklist", "security_reason": "why"},
            {"blocked_by_security": True, "security_layer": "blacklist"},
        ),
        ({"blocked_by_security": 1, "security_layer": "mode", "error_kind": ""}, {}),
        ({"blocked_by_security": True, "security_layer": 1}, {"blocked_by_security": True}),
        ({"error_kind": 7, "security_layer": "mode", "unrelated": "private"}, {}),
    ],
)
async def test_recorder_exports_only_valid_protocol_fields(metadata, expected):
    from treejcode.headless import HeadlessEventRecorder

    output = StringIO()
    recorder = HeadlessEventRecorder(output, "model", api_key="a")
    await recorder.handle(
        TurnCompleteEvent(iteration=1, stop_reason="tool_use", has_tool_use=True, text="")
    )
    await recorder.handle(
        ToolResultEvent(
            iteration=1,
            tool_use_id="c",
            name="Tool",
            content="a",
            is_error=True,
            duration_ms=0,
            metadata=metadata,
        )
    )
    assert records(output.getvalue())[-1] == {
        "type": "tool_result",
        "turn": 1,
        "tool_call_id": "c",
        "tool_name": "Tool",
        "content": "[REDACTED]",
        "is_error": True,
        "latency_ms": 0,
        **expected,
    }


async def test_emergency_compaction_exports_only_summary_usage(options):
    from treejcode.headless import run_headless

    (options.cwd / "target.txt").write_text("ok")
    client = FakeLLMClient(
        [
            [
                read_call(),
                UsageEvent(usage=TokenUsage(input_tokens=100, output_tokens=10)),
                MessageDoneEvent(stop_reason="tool_use"),
            ],
            [ErrorEvent(message="overflow", error_code="prompt_too_long")],
            [
                TextDeltaEvent(delta="<summary>history</summary>"),
                UsageEvent(
                    usage=TokenUsage(
                        input_tokens=300,
                        output_tokens=10,
                        cache_read_input_tokens=20,
                        cache_creation_input_tokens=5,
                    )
                ),
                MessageDoneEvent(),
            ],
            [
                TextDeltaEvent(delta="done"),
                UsageEvent(usage=TokenUsage(input_tokens=150, output_tokens=10)),
                MessageDoneEvent(),
            ],
        ]
    )
    assert await run_headless(options, AppConfig.from_env(), client=client) == 0
    rows = records(options.output_jsonl.read_text())
    (compact,) = [row for row in rows if row["type"] == "compact_event"]
    assert compact["trigger"] == "emergency"
    assert rows[-1]["usage"] == {
        "input_tokens": 550,
        "output_tokens": 30,
        "cache_read_tokens": 20,
        "cache_write_tokens": 5,
    }
    assert compact["usage"] == {
        "input_tokens": 300,
        "output_tokens": 10,
        "cache_read_tokens": 20,
        "cache_write_tokens": 5,
    }
