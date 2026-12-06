import asyncio

import pytest

from kgraph.chat import Session
from kgraph.llm import FakeLLM
from kgraph.model import Person, Story
from kgraph.schema import Extraction


def send(session, message):
    async def collect():
        return [event async for event in session.handle(message)]

    events = asyncio.run(collect())
    assert all(set(e) == {"type", "content"} and isinstance(e["content"], str) for e in events)
    return [e for e in events if e["type"] != "status"]


def types(events):
    return [e["type"] for e in events]


class RecordingLLM(FakeLLM):
    def __init__(self, extractions):
        super().__init__(extractions)
        self.calls = []

    async def stream(self, system, context, history, message):
        self.calls.append((context, history, message))
        yield "O"
        yield "K"


def test_honeymoon(tmp_path):
    parents = ["Kim", "Jim"]
    llm = RecordingLLM([
        Extraction(event_label="Honeymoon", family=[dict(a="Kim", b="Jim", relation="spouse_of")]),
        Extraction(children=[dict(parents=parents, count=3)]),
        Extraction(namings=[dict(parents=parents, name="Mia", birth_order=1)],
                   attributes=[dict(person="Mia", key="age", value="15")]),
        Extraction(time_action=dict(kind="go_to_event", event_id=1)),
        Extraction(time_action=dict(kind="go_to_event", event_id=2)),
    ])
    path = tmp_path / "story.json"
    story = Story.new()
    story.turns = [{"role": role, "content": str(i)} for i in range(12)
                   for role in ("user", "assistant")]
    session = Session(story, str(path), llm)
    history = story.turns.copy()
    for message in ("Kim married Jim", "They had 3 kids", "The oldest is Mia, she is 15",
                    "Go back to the honeymoon", "Go to event 2"):
        events = send(session, message)
        assert types(events) == ["token", "token", "done"]
        assert [e["content"] for e in events[:-1]] == ["O", "K"]
        assert llm.calls[-1][1:] == (history[-20:], message)
        history.extend([{"role": "user", "content": message}, {"role": "assistant", "content": "OK"}])
        assert Story.load(path).turns == history
    contexts = [call[0] for call in llm.calls]
    assert "3 unnamed children" in contexts[1]
    assert "Mia's age is 15" in contexts[2]
    assert "Honeymoon" in contexts[3] and "married" in contexts[3]
    assert all(word not in contexts[3] for word in ("child", "parent", "Mia"))
    assert "parent of Mia" in contexts[4] and Story.load(path).cursor == 2


def kim_session(tmp_path, mention="Kim", original="Kim"):
    path = tmp_path / "story.json"
    story = Story.new()
    story.people["original"] = Person(id="original", name=original, sex="female")
    story.save(path)
    extraction = Extraction(family=[dict(a=mention, a_sex="male", b="Bob", relation="child_of")])
    llm = RecordingLLM([extraction, Extraction()])
    return Session(story, str(path), llm), path, llm


def ask(session, path, llm):
    before = path.read_bytes()
    events = send(session, "Bob has a son")
    assert types(events) == ["question", "done"]
    assert "1." in events[0]["content"] and "2." in events[0]["content"]
    assert session.pending and not llm.calls and path.read_bytes() == before


def test_same_name(tmp_path):
    session, path, llm = kim_session(tmp_path)
    ask(session, path, llm)
    events = send(session, "2")
    assert types(events) == ["token", "token", "done"]
    assert [e["content"] for e in events[:-1]] == ["O", "K"]
    assert llm.calls[-1][2] == "Bob has a son"
    assert sum(p.name == "Kim" for p in Story.load(path).people.values()) == 2
    assert session.pending is None and len(llm.calls) == 1


@pytest.mark.parametrize("mention,original", [("Kim Lee", "Kim"), ("Kim", "Kim Lee")])
def test_partial_name(tmp_path, mention, original):
    session, path, llm = kim_session(tmp_path, mention, original)
    ask(session, path, llm)
    assert types(send(session, "1")) == ["token", "token", "done"]
    story = Story.load(path)
    assert len(story.people) == 2
    assert (story.people["original"].name, story.people["original"].aliases) == ("Kim Lee", ["Kim"])
    assert story.family[0].b == "original"


@pytest.mark.parametrize("answer", ["cancel", "취소", "Tell me about Kim"])
def test_drop_question(tmp_path, answer):
    session, path, llm = kim_session(tmp_path)
    before = path.read_bytes()
    ask(session, path, llm)
    events = send(session, answer)
    assert session.pending is None
    if answer == "Tell me about Kim":
        assert Story.load(path).turns[0] == {"role": "user", "content": answer}
        assert len(Story.load(path).people) == 1
    else:
        assert types(events) == ["token", "done"]
        assert events[0]["content"] == "Okay — I left the story as it was."
        assert path.read_bytes() == before


def test_extract_error(tmp_path):
    session, path, llm = kim_session(tmp_path)
    llm.extractions.clear()
    before = path.read_bytes()
    assert send(session, "Hello") == [
        {"type": "error", "content": "Something went wrong. Nothing was changed."}]
    assert path.read_bytes() == before


@pytest.mark.parametrize("existing", [True, False])
def test_stream_failure_rolls_back(tmp_path, existing):
    path = tmp_path / "story.json"
    story = Story.new()
    if existing:
        story.save(path)
    before = path.read_bytes() if existing else None
    during = []

    class BrokenStream(FakeLLM):
        async def stream(self, system, context, history, message):
            during.append(Story.load(path).cursor)
            yield "Hello"
            raise RuntimeError("disconnected")

    llm = BrokenStream([Extraction(attributes=[dict(person="Kim", key="age", value="15")])])
    session = Session(story, str(path), llm)
    assert types(send(session, "Kim is 15")) == ["token", "error"]
    assert during == [1] and session.story.to_dict() == Story.new().to_dict()
    assert (path.read_bytes() if path.exists() else None) == before


def test_identity_then_attribute_choice(tmp_path):
    story = Story.new()
    path = tmp_path / "story.json"
    llm = RecordingLLM([Extraction(attributes=[dict(person=name, key="age", value=age)])
                        for name, age in [("Kim", "15"), ("Kim Lee", "16")]])
    session = Session(story, str(path), llm)
    send(session, "Kim is 15")
    before = path.read_bytes()
    assert types(send(session, "Kim Lee is 16")) == ["question", "done"]
    assert types(send(session, "1")) == ["question", "done"]
    assert session.pending.message == "Kim Lee is 16"
    assert session.pending.kind == "attr_conflict" and path.read_bytes() == before
    assert types(send(session, "1")) == ["token", "token", "done"]
    saved = Story.load(path)
    assert llm.calls[-1][2] == "Kim Lee is 16"
    person, = saved.people.values()
    assert person.name == "Kim Lee" and saved.attrs[0].value == "16"


def test_rejected_answer_preserves_question(tmp_path, monkeypatch):
    session, path, llm = kim_session(tmp_path)
    ask(session, path, llm)
    pending = session.pending
    before = path.read_bytes()

    async def unsafe(message):
        return False

    monkeypatch.setattr(llm, "is_safe", unsafe)
    assert types(send(session, "2")) == ["rejected"]
    assert session.pending is pending and path.read_bytes() == before
