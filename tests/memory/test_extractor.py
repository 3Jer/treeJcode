import asyncio
import json

from treejcode.llm.base import MessageDoneEvent, TextDeltaEvent
from treejcode.llm.fake import FakeLLMClient


def reply(*actions):
    body = json.dumps({"actions": actions})
    return [TextDeltaEvent(delta="```json\n" + body + "\n```"), MessageDoneEvent()]


def put(filename="a.md", body="body"):
    return dict(
        op="upsert", filename=filename, body=body, name="user", description="desc", type="user"
    )


async def test_actions(store):
    from treejcode.memory import MemoryExtractor

    client = FakeLLMClient(
        [
            reply(put(), put("../bad.md"), put("b.md") | {"type": "bad"}),
            reply(put()),
            reply(put(body="updated")),
            reply({"op": "delete", "filename": "a.md"}),
            reply(),
            [TextDeltaEvent(delta="{"), MessageDoneEvent()],
        ]
    )
    extractor = MemoryExtractor(client, store)

    async def run():
        return await extractor.extract("a" * 20000, "reply", ["ReadFile: a.py"])

    assert (await run()).added == ("a.md",)
    req = client.requests[0]
    assert req.tools is None and req.max_tokens == 2048
    text = req.messages[0].text_content()
    assert text.count("a" * 1000) < 13 and "a.py" in text and "reply" in text
    assert not (await run()).updated
    assert "a.md" in client.requests[1].messages[0].text_content()
    assert (await run()).updated == ("a.md",)
    assert (await run()).deleted == ("a.md",)
    assert not (await run()).error
    assert (await run()).error and not (await store.load_index_for_prompt())


async def test_concurrent_extraction(store):
    from treejcode.memory import MemoryExtractor

    client = FakeLLMClient([reply(put(f"{i}.md")) for i in range(5)])
    extractor = MemoryExtractor(client, store)
    await asyncio.gather(*(extractor.extract("q", "a", []) for _ in range(5)))
    assert len((await store.load_index_for_prompt()).splitlines()) == 5


async def test_later_correction_observes_previous_turn(store):
    from treejcode.memory import MemoryExtractor

    extractor = MemoryExtractor(
        FakeLLMClient([reply(put(body="first")), reply(put(body="latest"))]), store
    )
    async with store.lock:
        jobs = [asyncio.create_task(extractor.extract(q, "a", [])) for q in ("first", "correction")]
        async with asyncio.timeout(2):
            while not extractor.client.requests:
                await asyncio.sleep(0)
    await asyncio.gather(*jobs)
    assert "a.md" in extractor.client.requests[1].messages[0].text_content()
    assert (await store.read("a.md")).body == "latest"


async def test_one_unwritable_target_keeps_other_successes_indexed(store):
    from treejcode.memory import MemoryExtractor

    (store.memory_dir / "blocked.md").mkdir(parents=True)
    client = FakeLLMClient([reply(put("first.md"), put("blocked.md"), put("last.md"))])
    result = await MemoryExtractor(client, store).extract("q", "a", [])
    assert result.added == ("first.md", "last.md") and result.error
    index = await store.load_index_for_prompt()
    assert "first.md" in index and "last.md" in index and "blocked.md" not in index
