import asyncio
import logging
from collections.abc import AsyncIterator
from pathlib import Path
from tempfile import NamedTemporaryFile

from .apply import Plan, Question, commit, plan
from .context import question_text, relationship_lines, story_context
from .identity import name_key
from .llm import FakeLLM, LLM
from .model import Story


_SYSTEM = """You are a storytelling partner.
The person chatting with you is the user, never one of the characters.
Use only the facts in the story context. If the context does not mention something, you do not know it.
The context describes the story at its current point in time: anyone or anything not listed does not exist yet at this point.
Never mention internal ids, event numbers, or how the story is stored.
Never tell the user they are wrong about the story; if something conflicts, the system asks them.
Keep replies short and continue the story naturally."""


logger = logging.getLogger(__name__)


def _event(kind: str, content: str = "") -> dict[str, str]:
    return {"type": kind, "content": content}


def _restore(path: Path, previous: bytes | None) -> None:
    if previous is None:
        path.unlink(missing_ok=True)
        return
    temp = NamedTemporaryFile(dir=path.parent, delete=False)
    try:
        with temp:
            temp.write(previous)
        Path(temp.name).replace(path)
    finally:
        Path(temp.name).unlink(missing_ok=True)


class Session:
    def __init__(self, story: Story, path: str, llm: LLM | FakeLLM):
        self.story = story
        self.path = Path(path)
        self.llm = llm
        self.pending: Question | None = None
        self._lock = asyncio.Lock()

    def _answer(self, question: Question, answer: str) -> Plan | Question | None:
        _, choices = question_text(self.story, question)
        numbered = {str(i): choice for i, choice in enumerate(choices, 1)}
        if answer not in numbered:
            return None
        choice = numbered[answer]
        overrides = question.overrides.copy()
        attrs = question.attr_choices.copy()
        if question.kind == "attr_conflict":
            attrs[question.person_id, question.key] = choice
        else:
            overrides[name_key(question.name)] = choice
        return plan(self.story, question.extraction, overrides, attrs)

    async def handle(self, message: str) -> AsyncIterator[dict[str, str]]:
        async with self._lock:
            try:
                if not await self.llm.is_safe(message):
                    yield _event("rejected", "Message rejected.")
                    return

                result = None
                if self.pending is not None:
                    answer = message.strip()
                    if answer.casefold() in {"cancel", "취소"}:
                        self.pending = None
                        yield _event("token", "Cancelled. Nothing was changed.")
                        yield _event("done")
                        return
                    result = self._answer(self.pending, answer)
                    if result is None:
                        self.pending = None

                if result is None:
                    extraction = await self.llm.extract(self.story, message)
                    result = plan(self.story, extraction)

                if isinstance(result, Question):
                    prompt, _ = question_text(self.story, result)
                    self.pending = result
                    yield _event("question", prompt)
                elif self.pending is not None:
                    self.story = commit(self.path, result)
                    self.pending = None
                    yield _event("token", "\n".join(["Saved.", *result.summary]))
                else:
                    try:
                        previous = self.path.read_bytes()
                    except FileNotFoundError:
                        previous = None
                    updated = commit(self.path, result)
                    finished = False
                    try:
                        chunks = []
                        context = "\n".join([story_context(updated), *relationship_lines(updated, message)])
                        async for chunk in self.llm.stream(
                            _SYSTEM,
                            context, updated.turns[-20:], message,
                        ):
                            chunks.append(chunk)
                            yield _event("token", chunk)
                        updated.turns.extend([
                            {"role": "user", "content": message},
                            {"role": "assistant", "content": "".join(chunks)},
                        ])
                        updated.save(self.path)
                        self.story = updated
                        finished = True
                    finally:
                        if not finished:
                            _restore(self.path, previous)
                yield _event("done")
            except Exception:
                logger.exception("chat request failed")
                yield _event("error", "Something went wrong. Nothing was changed.")
