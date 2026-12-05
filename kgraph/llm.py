from collections import deque
from collections.abc import AsyncIterator

from openai import APIError, AsyncOpenAI, AuthenticationError

from .context import story_context
from .model import Story
from .schema import Extraction


_EXTRACTION_RULES = """Extract only what the latest message states. Use story context to resolve references.
Use names exactly as the user wrote them. Never invent names.
"They have N kids" goes in children, not family. children.count is the TOTAL number
those parents have: three kids followed by "they had two more" gives count 5.
Naming an existing unnamed child goes in namings with birth_order ("the oldest is Mia" gives 1).
Write every family relation as a path: a is b's path[0]'s path[1]'s ...; steps are parent, child,
spouse, sibling. Examples: grandmother -> [parent, parent]; aunt -> [parent, sibling];
cousin -> [parent, sibling, child]; sister-in-law -> [spouse, sibling]. Never add a person who was not named.
Going back or forward to a listed event uses go_to_event with its id.
A clearly later time outside the list uses new_later_event with a short label.
Set event_label to 2-5 words describing what this message adds.
children.parents and namings.parents use the parents' names as they appear in the story context.
Set a_sex, b_sex and sex when the wording makes it clear (wife, husband, son, daughter, he, she); otherwise "unknown".
birth_order: oldest or first is 1, second is 2; youngest is the total number of children when the context gives it.
Attribute keys are short lowercase words such as age, occupation, location.
If nothing is stated, return empty lists."""


def build_extraction_prompt(story: Story, message: str) -> tuple[str, str]:
    events = [
        f"{event.id}: {event.label}" + (" (current)" if event.id == story.cursor else "")
        for event in story.events
    ]
    user = "\n".join(["Events:", *events, "", story_context(story), "", "Message:", message])
    return _EXTRACTION_RULES, user


class LLM:
    def __init__(self, api_key: str, model: str = "gpt-4o"):
        self.client = AsyncOpenAI(api_key=api_key)
        self.model = model

    async def extract(self, story: Story, message: str) -> Extraction:
        system, user = build_extraction_prompt(story, message)
        response = await self.client.beta.chat.completions.parse(
            model=self.model,
            messages=[{"role": "system", "content": system}, {"role": "user", "content": user}],
            response_format=Extraction,
            temperature=0,
        )
        reply = response.choices[0].message
        if reply.parsed is None:
            raise ValueError(reply.refusal or "Missing structured extraction")
        return reply.parsed

    async def stream(
        self, system: str, context: str, history: list[dict], message: str
    ) -> AsyncIterator[str]:
        stream = await self.client.chat.completions.create(
            model=self.model,
            messages=[
                {"role": "system", "content": system},
                {"role": "system", "content": f"Story context:\n{context}"},
                *history,
                {"role": "user", "content": message},
            ],
            temperature=0.7,
            stream=True,
        )
        async with stream:
            async for chunk in stream:
                if chunk.choices and chunk.choices[0].delta.content:
                    yield chunk.choices[0].delta.content

    async def is_safe(self, message: str) -> bool:
        try:
            response = await self.client.moderations.create(input=message)
        except AuthenticationError:
            raise
        except APIError:
            return True
        return not response.results[0].flagged


class FakeLLM:
    def __init__(self, extractions: list[Extraction]):
        self.extractions = deque(extractions)
        self.last_context: str | None = None

    async def extract(self, story: Story, message: str) -> Extraction:
        return self.extractions.popleft()

    async def stream(
        self, system: str, context: str, history: list[dict], message: str
    ) -> AsyncIterator[str]:
        self.last_context = context
        yield "OK"

    async def is_safe(self, message: str) -> bool:
        return True
