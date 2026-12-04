from uuid import UUID

import pytest

from kgraph.model import AttrFact, Event, FamilyFact, Person, Story, new_id


def populated_story():
    story = Story.new()
    kim = Person(name="Kim", aliases=["K"], sex="female", birth_order=2)
    jim = Person(name="Jim", exists_from=1)
    story.events.append(Event(1, "Married"))
    story.cursor = 1
    story.people = {p.id: p for p in (kim, jim)}
    story.family.append(FamilyFact(new_id(), "spouse_of", kim.id, jim.id, 1))
    story.attrs.append(AttrFact(new_id(), kim.id, "home", "Montréal", 0, 1))
    story.turns.append({"messages": ["Married"]})
    return story


def test_new_story():
    assert Story.new() == Story([Event(0, "Story start")], 0, {}, [], [], [])


def test_person_defaults():
    first, second = Person(), Person()
    assert UUID(first.id).version == 4 and UUID(first.id).hex == first.id
    assert first.id != second.id
    assert (first.name, first.sex, first.birth_order, first.exists_from) == (
        None, "unknown", None, 0
    )
    first.aliases.append("K")
    assert second.aliases == []


def test_round_trip(tmp_path):
    story = populated_story()
    assert Story.from_dict(story.to_dict()) == story
    path = tmp_path / "story.json"
    Story.new().save(path)
    story.save(path)
    assert Story.load(path) == story


def test_copy_is_independent():
    story = populated_story()
    clone = story.copy()
    assert clone == story
    next(iter(clone.people.values())).aliases.clear()
    clone.family[0].valid_to = 2
    clone.turns[0]["messages"].append("Later")
    assert next(iter(story.people.values())).aliases == ["K"]
    assert story.family[0].valid_to is None
    assert story.turns == [{"messages": ["Married"]}]


@pytest.mark.parametrize("kind,symmetric", [
    ("spouse_of", True), ("sibling_of", True), ("parent_of", False)
])
def test_has_family(kind, symmetric):
    story = Story.new()
    fact = FamilyFact(new_id(), kind, "a", "b", 1)
    story.family.append(fact)
    assert story.has_family(kind, "a", "b")
    assert story.has_family(kind, "b", "a") is symmetric
    fact.valid_to = 2
    assert not story.has_family(kind, "a", "b")
