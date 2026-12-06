import asyncio

from kgraph.llm import FakeLLM, build_extraction_prompt
from kgraph.model import Event, Person, Story
from kgraph.schema import Extraction


def test_prompt_reflects_the_cursor_and_message():
    story = Story.new()
    story.events.extend([Event(1, "Meet at school"), Event(2, "Graduation")])
    story.cursor = 1
    story.people = {
        "a": Person("a", "Avery"),
        "b": Person("b", "Blair", exists_from=1),
        "c": Person("c", "Casey", exists_from=2),
    }
    message = "They became friends."
    system, user = build_extraction_prompt(story, message)
    prompt = system + "\n" + user
    for event in story.events:
        line, = (line for line in prompt.splitlines() if f"{event.id}: {event.label}" in line)
        assert ("current" in line.lower()) == (event.id == story.cursor)
    assert "Avery" in prompt and "Blair" in prompt
    assert "Casey" not in prompt
    assert message in user


def test_fake_llm_returns_queued_extractions_in_order():
    first = Extraction(event_label="New neighbors")
    second = Extraction(event_label="Dinner together")
    fake = FakeLLM([first, second])

    async def conversation():
        story = Story.new()
        assert await fake.extract(story, "first") == first
        assert await fake.extract(story, "second") == second
        assert [chunk async for chunk in fake.stream("", "", [], "hello")] == ["OK"]
        assert await fake.is_safe("hello") is True

    asyncio.run(conversation())
