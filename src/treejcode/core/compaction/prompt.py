import json
import re
from collections.abc import Sequence

from treejcode.session.models import Message, TextBlock, ToolResultBlock, ToolUseBlock


def build_compaction_instruction(
    *, include_analysis: bool, custom_instructions: str | None = None
) -> str:
    parts = [
        "CRITICAL: You are performing context compaction. Do NOT invoke any tools, "
        "do NOT emit pseudo tool-call tags, and do NOT ask to read files. "
        "Output ONLY plain text based strictly on the conversation above."
    ]
    if include_analysis:
        parts.append(
            "First review chronology, decisions, files and errors in <analysis>...</analysis>."
        )
    parts.append("""Write the final handoff inside <summary>...</summary> using these sections:
1. Primary Request & Intent
2. Key Technical Concepts & Architecture
3. Files & Code Changes
4. Errors & Fixes
5. Decisions & Rationale
6. Critical Context & Constraints
7. Pending Tasks
8. Current Work
9. Suggested Next Step""")
    if custom_instructions:
        parts.append("Additional focus: " + custom_instructions)
    parts.append(
        "REMINDER: Do NOT call any tools. Produce only the structured handoff summary now."
    )
    return "\n\n".join(parts)


def extract_summary(text: str) -> str | None:
    cleaned = re.sub(r"<analysis>.*?(?:</analysis>|$)", "", text, flags=re.I | re.S)
    match = re.search(r"<summary>(.*?)</summary>", cleaned, re.I | re.S)
    return (match[1] if match else cleaned).strip() or None


def transcript(messages: Sequence[Message], *, strip_results: bool) -> str:
    lines = []
    for msg in messages:
        for block in msg.content:
            if isinstance(block, TextBlock):
                lines.append(f"[{msg.role.title()}] {block.text}")
            elif isinstance(block, ToolUseBlock):
                lines.append(
                    f"[ToolUse {block.name}({json.dumps(block.input, ensure_ascii=False)})]"
                )
            elif isinstance(block, ToolResultBlock):
                text = block.content
                if strip_results and len(text) > 500:
                    text = text[:200] + f"[... {len(text) - 200} chars omitted for compaction]"
                status = "error" if block.is_error else "ok"
                lines.append(f"[ToolResult {block.tool_use_id} ({status})] {text}")
    return "\n".join(lines)
