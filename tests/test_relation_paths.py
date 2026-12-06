import pytest
from pydantic import ValidationError

from kgraph.apply import Plan, plan
from kgraph.context import story_context
from kgraph.model import Story
from kgraph.relations import canonical, inverse, kin_term, offset, primitive
from kgraph.schema import Extraction, FamilyItem


def test_path_direction():
    path = ["parent", "sibling"]
    assert inverse(path) == ["sibling", "child"]
    assert offset(path) == -1
    assert offset(["spouse", "sibling", "child", "child"]) == 2
    assert canonical("Mia", "Kim", path) == ("Kim", "Mia", ("sibling", "child"))
    assert canonical("Kim", "Mia", inverse(path)) == canonical("Mia", "Kim", path)
    assert primitive("A", "B", path) is None


@pytest.mark.parametrize("step,expected", [
    ("parent", ("parent_of", "A", "B")), ("child", ("parent_of", "B", "A")),
    ("sibling", ("sibling_of", "A", "B")), ("spouse", ("spouse_of", "A", "B")),
])
def test_primitive(step, expected):
    assert primitive("A", "B", [step]) == expected


@pytest.mark.parametrize("steps,term", [
    ("parent parent", "grandparent"), ("parent parent parent", "great-grandparent"),
    ("parent parent parent parent", "great-great-grandparent"), ("child child", "grandchild"),
    ("parent sibling", "aunt or uncle"), ("parent parent sibling", "great-aunt or great-uncle"),
    ("sibling child", "niece or nephew"), ("sibling child child", "great-niece or great-nephew"),
    ("parent sibling child", "first cousin"), ("parent parent sibling child child", "second cousin"),
    ("parent sibling child child", "first cousin once removed"),
    ("parent parent parent sibling child", "first cousin twice removed"),
    ("spouse sibling", "spouse's sibling"), ("sibling parent", "sibling's parent"),
    ("spouse", "spouse"), ("sibling", "sibling"),
])
def test_kin_term(steps, term):
    assert kin_term(steps.split()) == term


@pytest.mark.parametrize("fields", [
    {}, {"path": []},
    {"path": ["parent"] * 7}, {"path": ["cousin"]},
])
def test_invalid_family_item(fields):
    with pytest.raises(ValidationError):
        FamilyItem(a="A", b="B", **fields)


def add(story, a, b, **fields):
    result = plan(story, Extraction(family=[FamilyItem(a=a, b=b, **fields)]))
    assert isinstance(result, Plan)
    return result.story


def test_grandchild_then_sister():
    story = add(Story.new(), "C", "B", path=["child", "child"])
    fact, = story.family
    assert fact.kind == "path" and fact.path == ["child", "child"]
    assert {p.name for p in story.people.values()} == {"C", "B"}
    story = add(Story.from_dict(story.to_dict()), "B", "C", path=["parent", "parent"])
    assert story.family == [fact]
    story = add(story, "F", "C", path=["sibling"], a_sex="female")
    assert sorted(p.name for p in story.people.values()) == ["B", "C", "F"]
    sister = story.family[-1]
    assert sister.kind == "sibling_of" and sister.b == fact.a
    assert story.people[sister.a].sex == "female"


def test_stored_grandparent_suppresses_derived_line():
    story = add(Story.new(), "B", "C", path=["parent", "parent"])
    story = add(story, "B", "P", relation="parent_of")
    story = add(story, "P", "C", relation="parent_of")
    assert [line for line in story_context(story).splitlines() if "grandparent" in line] == [
        "B is C's grandparent."
    ]


def test_legacy_spouse_matches_single_step_while_active():
    story = add(Story.new(), "A", "B", relation="spouse_of")
    story = add(story, "B", "A", path=["spouse"])
    fact, = story.family
    assert fact.kind == "spouse_of" and fact.path is None
    assert story.has_relation(fact.b, fact.a, ["spouse"])
    fact.valid_to = story.cursor
    assert not story.has_relation(fact.b, fact.a, ["spouse"])


def test_structured_output_with_both_relation_and_path_uses_path():
    from kgraph.schema import FamilyItem

    both = FamilyItem(a="Kim", b="Jim", relation="spouse_of", path=["spouse"])
    assert both.path == ["spouse"]
    empty = FamilyItem(a="Kim", b="Mia", relation="parent_of", path=[])
    assert empty.path is None and empty.relation == "parent_of"
