from treejcode.config import CompactionConfig
from treejcode.session.models import ToolResultBlock


async def test_single(tmp_path):
    from treejcode.core.compaction.spill import spill_single_result

    config = CompactionConfig(spill_dir=tmp_path)
    content = "start" + "a" * 50000 + "end"
    args = dict(config=config, session_id="../", tool_use_id="../call", content=content)
    result = await spill_single_result("Bash", **args)
    assert result.path.resolve().is_relative_to(tmp_path) and result.path.read_text() == content
    assert (
        result.content.startswith("<persisted-output>")
        and "start" in result.content
        and "end" in result.content
        and str(result.path) in result.content
    )
    assert (await spill_single_result("ReadFile", **args)).content == content
    config.spill_dir = result.path
    degraded = await spill_single_result("Bash", **args)
    assert "Disk persistence unavailable" in degraded.content and len(degraded.content) < 4000


async def test_aggregate(tmp_path):
    from treejcode.core.compaction.spill import enforce_turn_result_budget

    blocks = [
        ToolResultBlock(tool_use_id=str(i), content="x" * 40000, is_error=True) for i in range(10)
    ]
    names = {str(i): "Bash" for i in range(10)}
    names["0"] = "ReadFile"
    output = await enforce_turn_result_budget(
        blocks, names, config=CompactionConfig(spill_dir=tmp_path), session_id="test"
    )
    assert sum(len(b.content) for b in output) <= 200000
    assert output[0] == blocks[0] and all(b.is_error for b in output)
    assert len(list(tmp_path.rglob("*.txt"))) == 6


async def test_small_limits_still_reduce_inline_output(tmp_path):
    from treejcode.core.compaction.spill import enforce_turn_result_budget

    blocks = [ToolResultBlock(tool_use_id=str(i), content="x" * 2200) for i in range(3)]
    output = await enforce_turn_result_budget(
        blocks,
        {str(i): "Probe" for i in range(3)},
        config=CompactionConfig(spill_dir=tmp_path, turn_results_max_chars=4000),
        session_id="s",
    )
    assert sum(len(b.content) for b in output) <= 4000
    assert all("ReadFile" in b.content for b in output)
