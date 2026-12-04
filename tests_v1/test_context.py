import pytest

from kgraph.apply import Question
from kgraph.context import question_text, story_context
from kgraph.identity import NEW
from kgraph.model import AttrFact, Event, FamilyFact, Person, Story
from kgraph.schema import Extraction


@pytest.fixture
def family():
    story = Story.new()
    story.events.extend([Event(1, "Honeymoon"), Event(2, "Family reunion")])
    story.cursor = 2
    for pid, name, event in [("k", "Kim", 1), ("j", "Jim", 1), ("m", "Mia", 2),
                             ("l", "Leo", 2), ("u", None, 2), ("v", None, 2)]:
        story.people[pid] = Person(pid, name, exists_from=event)
    story.people["k"].sex = "female"
    story.family.append(FamilyFact("marriage", "spouse_of", "k", "j", 1))
    for parent, child in [("k", "m"), ("j", "m"), ("m", "l"), ("j", "u"),
                          ("k", "u"), ("k", "v"), ("j", "v")]:
        story.family.append(FamilyFact(parent + child, "parent_of", parent, child, 2))
    story.attrs.append(AttrFact("age", "m", "age", "15", 2))
    return story


def test_context_follows_cursor(family):
    family.cursor = 1
    assert story_context(family).splitlines() == [
        "Current point in the story: Honeymoon", "Kim is married to Jim."
    ]
    family.cursor = 2
    lines = story_context(family).splitlines()
    assert lines[0] == "Current point in the story: Family reunion"
    assert "Mia's age is 15." in lines
    assert "Kim is a parent of Mia." in lines
    assert [line for line in lines if "unnamed" in line] == ["Kim and Jim have 2 unnamed children."]
    assert "Kim is a grandparent of Leo." in lines
    family.cursor = 0
    assert "The story graph is empty at this point." in story_context(family).splitlines()


@pytest.mark.parametrize("kind,name,ids,prompt", [
    ("partial_name", "Kim Lee", ("k",), 'Is "Kim Lee" someone already in the story?'),
    ("ambiguous", "Kim", ("second", "k"), "Which Kim do you mean?"),
    ("same_name_conflict", "Kim", ("k",),
     "Kim is already in the story, but this message describes Kim differently. Which Kim do you mean?"),
])
def test_identity_choices(family, kind, name, ids, prompt):
    family.people["second"] = Person("second", "Kim")
    family.cursor = 1
    question = Question(kind, name, ids, Extraction(), {}, {})
    text, choices = question_text(family, question)
    assert choices == [*ids, NEW]
    first, *labels, last = text.splitlines()
    assert first == prompt
    assert last == "Reply with the number, or 'cancel'."
    assert len(labels) == len(choices)
    assert "Kim (female, spouse of Jim)" in labels[ids.index("k")]
    assert "Mia" not in text
    if kind == "partial_name":
        assert labels == ["1. Yes — Kim (female, spouse of Jim)", '2. No — "Kim Lee" is a new person']


def test_candidate_relationships(family):
    question = Question("ambiguous", "Mia", ("m",), Extraction(), {}, {})
    text, _ = question_text(family, question)
    assert "child of Kim and Jim" in text
    assert "parent of Leo" in text


def test_attribute_choices(family):
    q = Question("attr_conflict", "Mia", (), Extraction(), {}, {}, "m", "age", "4", "6")
    text, choices = question_text(family, q)
    assert choices == ["correct", "changed"]
    assert text.splitlines() == [
        "Mia's age is recorded as 4. Is 6 a correction, or has it changed since then?",
        "1. Correction (it was always 6)", "2. It changed from now on",
        "Reply with the number, or 'cancel'.",
    ]


def test_ambiguous_unnamed_children_are_distinguishable():
    from kgraph.apply import Question
    from kgraph.context import question_text
    from kgraph.model import FamilyFact, Person, Story, new_id
    from kgraph.schema import Extraction

    story = Story.new()
    kim = Person(name="Kim")
    story.people[kim.id] = kim
    kids = [Person(birth_order=i) for i in (1, 2)]
    for kid in kids:
        story.people[kid.id] = kid
        story.family.append(FamilyFact(new_id(), "parent_of", kim.id, kid.id, 0))
    q = Question("ambiguous", "Mia", tuple(k.id for k in kids), Extraction(), {}, {})
    text, _ = question_text(story, q)
    assert "birth order 1" in text and "birth order 2" in text
