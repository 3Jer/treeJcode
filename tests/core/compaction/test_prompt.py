def test_instruction_and_parser():
    from treejcode.core.compaction.prompt import build_compaction_instruction, extract_summary

    prompt = build_compaction_instruction(include_analysis=True, custom_instructions="focus")
    assert "<analysis>" in prompt and "focus" in prompt and "Suggested Next Step" in prompt
    assert "<analysis>" not in build_compaction_instruction(include_analysis=False)
    assert extract_summary("<ANALYSIS>hidden\nnotes</analysis> plain ") == "plain"
    assert extract_summary("prefix<summary> final </summary>") == "final"
    assert extract_summary("<analysis>x</analysis><summary> </summary>") is None
