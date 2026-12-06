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


@pytest.mark.parametrize(("existing_sex", "new_sex", "description"), [
    ("female", "male", "the first daughter, not the first child"),
    ("unknown", "unknown", "the second child"),
    ("male", "male", "the second child"),
])
def test_conflict_question(existing_sex, new_sex, description):
    story = plan(family(), naming("Julie", 1, existing_sex)).story
    kim, = (p for p in story.people.values() if p.name == "Kim")
    kim.aliases.append("Kimmy")
    extraction = naming("Dic", 1, new_sex)
    extraction.namings[0].parents = ["kimmy", "JIM"]
    before = story.to_dict()
    question = plan(story, extraction)
    assert isinstance(question, Question)
    assert question.kind == "birth_order_conflict"
    assert question.candidate_ids == (children(story)[0].id,)
    assert story.to_dict() == before
    prompt, choices = question_text(story, question)
    assert choices == ["REORDER", "REORDER_AFTER"]
    assert all(word not in label.lower() for label in prompt.splitlines()[1:-1]
               for word in ("move", "slot", "birth order", "recorded order"))
    assert prompt.splitlines()[:-1] == [
        "Julie is recorded as Kim and Jim's first child. Is Dic their first child?",
        f"1. Yes — Dic is the first child, and Julie is {description}",
        "2. No, my mistake — Julie is the first child, and Dic is the second child",
    ]


def test_rank_among_sons():
    story = family("A", "B", "C")
    for child, sex in zip(children(story), ["male", "female", "male"]):
        child.sex = sex
    question = plan(story, naming("D", 3, "female"))
    prompt, _ = question_text(story, question)
    assert prompt.splitlines()[1] == "1. Yes — D is the third child, and C is the second son, not the third child"
    assert prompt.splitlines()[2] == "2. No, my mistake — C is the third child, and D is the fourth child"


@pytest.mark.parametrize("choice", ["REORDER", "REORDER_AFTER"])
def test_reorder_unnamed(choice):
    story = family("Julie")
    julie, second, third = children(story)
    result = plan(story, naming("Dic", 1, "male"), {"dic": choice}).story
    if choice == "REORDER":
        assert order(result) == [("Dic", 1), ("Julie", 2), (None, 3)]
        assert [p.id for p in children(result)] == [second.id, julie.id, third.id]
    else:
        assert order(result) == [("Julie", 1), ("Dic", 2), (None, 3)]
        assert [p.id for p in children(result)] == [julie.id, second.id, third.id]
    assert result.people[second.id].sex == "male"


@pytest.mark.parametrize(("k", "choice"), [(2, "REORDER"), (1, "REORDER_AFTER")])
def test_reorder_named_middle(k, choice):
    story = family("A", "B", "C")
    result = plan(story, naming("D", k), {"d": choice}).story
    assert order(result) == [("A", 1), ("D", 2), ("B", 3), ("C", 4)]


def test_reorder_after_applies_other_items():
    extraction = naming("Dic", 1, attributes=[dict(person="Jim", key="age", value="40")])
    result = plan(family("Julie"), extraction, {"dic": "REORDER_AFTER"}).story
    assert order(result) == [("Julie", 1), ("Dic", 2), (None, 3)]
    fact, = result.attrs
    assert (result.people[fact.person].name, fact.key, fact.value) == ("Jim", "age", "40")


def test_new_child_without_conflict():
    story = plan(Story.new(), naming("Julie", 2, "female")).story
    child, = children(story)
    assert (child.name, child.sex, child.birth_order) == ("Julie", "female", 2)
    assert all(f.valid_from == story.cursor for f in story.family)


@pytest.mark.parametrize("answer", ["1", "2", "cancel"])
def test_chat_answer(tmp_path, answer):
    story = family("Julie")
    path = tmp_path / "story.json"
    story.save(path)
    before = story.to_dict()
    session = Session(story, path, FakeLLM([naming("Dic", 1)]))
    events = send(session, "Dic is their first child")
    assert types(events) == ["question", "done"]
    assert "Is Dic their first child?" in events[0]["content"]
    assert Story.load(path).to_dict() == before
    reply = send(session, answer)
    assert types(reply) == ["token", "done"]
    saved = Story.load(path)
    if answer != "cancel":
        assert reply[0]["content"] == "OK"
        assert "Dic" in session.llm.last_context
        assert saved.turns == session.story.turns == [
            {"role": "user", "content": "Dic is their first child"},
            {"role": "assistant", "content": "OK"},
        ]
    if answer == "1":
        assert order(saved) == [("Dic", 1), ("Julie", 2), (None, 3)]
    elif answer == "2":
        assert order(saved) == [("Julie", 1), ("Dic", 2), (None, 3)]
    else:
        assert reply[0]["content"] == "Okay — I left the story as it was."
        assert session.story.to_dict() == before
        assert saved.to_dict() == before
