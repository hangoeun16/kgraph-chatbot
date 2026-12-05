import pytest

from kgraph.apply import Question, plan
from kgraph.chat import Session
from kgraph.context import question_text
from kgraph.llm import FakeLLM
from kgraph.model import Story
from kgraph.schema import Extraction
from tests_v1.test_chat_e2e import send, types


PARENTS = ["Kim", "Jim"]


def naming(name, order, sex="unknown", **fields):
    return Extraction(namings=[dict(name=name, parents=PARENTS, birth_order=order, sex=sex)],
                      **fields)


def family(*names):
    story = plan(Story.new(), Extraction(children=[dict(parents=PARENTS, count=3)])).story
    for order, name in enumerate(names, 1):
        story = plan(story, naming(name, order)).story
    return story


def children(story):
    groups = []
    for name in PARENTS:
        parent, = (p for p in story.people.values() if p.name == name)
        groups.append({f.b for f in story.family if f.kind == "parent_of" and f.a == parent.id})
    assert groups[0] == groups[1]
    return sorted((story.people[i] for i in groups[0]), key=lambda p: p.birth_order)


def order(story):
    return [(p.name, p.birth_order) for p in children(story)]


def test_conflict_question():
    story = family("Lucy")
    before = story.to_dict()
    question = plan(story, naming("Henry", 1))
    assert isinstance(question, Question)
    assert question.kind == "birth_order_conflict"
    assert question.candidate_ids == (children(story)[0].id,)
    assert story.to_dict() == before
    prompt, choices = question_text(story, question)
    assert choices == ["REORDER", "KEEP"]
    assert prompt.splitlines()[:3] == [
        "Lucy is recorded as Kim and Jim's first child. Is Henry their first child?",
        "1. Yes — Henry is the first child (Lucy and the children after them move down one place)",
        "2. No — keep it as recorded",
    ]


def test_reorder_unnamed():
    story = family("Lucy")
    lucy, second, third = children(story)
    result = plan(story, naming("Henry", 1, "male"), {"henry": "REORDER"}).story
    assert order(result) == [("Henry", 1), ("Lucy", 2), (None, 3)]
    assert [p.id for p in children(result)] == [second.id, lucy.id, third.id]
    assert result.people[second.id].sex == "male"


def test_reorder_named_middle():
    story = family("A", "B", "C")
    result = plan(story, naming("D", 2), {"d": "REORDER"}).story
    assert order(result) == [("A", 1), ("D", 2), ("B", 3), ("C", 4)]


def test_keep_applies_other_items():
    extraction = naming("Henry", 1, attributes=[dict(person="Jim", key="age", value="40")])
    result = plan(family("Lucy"), extraction, {"henry": "KEEP"}).story
    assert all(p.name != "Henry" for p in result.people.values())
    fact, = result.attrs
    assert (result.people[fact.person].name, fact.key, fact.value) == ("Jim", "age", "40")


def test_new_child_without_conflict():
    story = plan(Story.new(), naming("Lucy", 2, "female")).story
    child, = children(story)
    assert (child.name, child.sex, child.birth_order) == ("Lucy", "female", 2)
    assert all(f.valid_from == story.cursor for f in story.family)


@pytest.mark.parametrize("answer", ["1", "2"])
def test_chat_answer(tmp_path, answer):
    story = family("Lucy")
    path = tmp_path / "story.json"
    story.save(path)
    before = story.to_dict()
    session = Session(story, path, FakeLLM([naming("Henry", 1)]))
    events = send(session, "Henry is their first child")
    assert types(events) == ["question", "done"]
    assert "Is Henry their first child?" in events[0]["content"]
    assert Story.load(path).to_dict() == before
    assert types(send(session, answer)) == ["token", "done"]
    saved = Story.load(path)
    if answer == "1":
        assert order(saved) == [("Henry", 1), ("Lucy", 2), (None, 3)]
    else:
        assert saved.to_dict() == before
