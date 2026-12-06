import pytest

from kgraph.identity import (
    NEW, Ask, Create, Match, Mention, canonical_name, name_key,
    names_partially_match, resolve,
)
from kgraph.model import FamilyFact, Person, Story, new_id
from kgraph.timeline import append_event, go_to


@pytest.mark.parametrize(("name", "expected"), [
    ("kim", "Kim"), ("KIM LEE", "Kim Lee"), ("  mary-jane   o'neil ", "Mary-Jane O'Neil"),
    ("McDonald", "McDonald"), ("mcDonald", "McDonald"), (" \t ", None), (None, None),
])
def test_canonical_name(name, expected):
    assert canonical_name(name) == expected
    assert name_key(name) == (expected.casefold() if expected else None)


@pytest.mark.parametrize(("left", "right", "expected"), [
    ("Kim", "Kim Lee", True), ("Kim Lee", "Kim Park", False), ("kim", "KIM", False),
    ("Kim", "Kimberly", False), ("Lee", "Kim Lee", False), (" ", "Kim", False),
])
def test_word_prefix(left, right, expected):
    assert names_partially_match(left, right) is expected
    assert names_partially_match(right, left) is expected


def story_with(*people):
    story = Story.new()
    story.people = {person.id: person for person in people}
    return story


def test_empty_story():
    assert resolve(Story.new(), Mention("Kim"), {}) == Create()


def test_named_person():
    kim = Person(name="Kim", sex="female")
    story = story_with(kim)
    before = story.to_dict()
    assert resolve(story, Mention("kim"), {}) == Match(kim.id)
    assert resolve(story, Mention("Kim", sex="male"), {}) == Ask(
        "same_name_conflict", "Kim", (kim.id,)
    )
    assert resolve(story, Mention("Kim Lee"), {}) == Ask("partial_name", "Kim Lee", (kim.id,))
    assert story.to_dict() == before


def test_partial_then_exact_alias():
    kim = Person(name="Kim Lee", aliases=["Jamie Lee"])
    story = story_with(kim)
    for name in ("Kim", "Jamie"):
        assert resolve(story, Mention(name), {}) == Ask("partial_name", name, (kim.id,))
    kim.aliases.append("Kim")
    assert resolve(story, Mention("Kim"), {}) == Match(kim.id)


def test_ambiguous_candidates_and_compatibility():
    first = Person(name="Kim", aliases=["kim"], birth_order=1)
    second = Person(name="Kim", birth_order=2)
    story = story_with(first, second)
    result = resolve(story, Mention("Kim"), {})
    assert isinstance(result, Ask) and result.kind == "ambiguous" and result.name == "Kim"
    assert sorted(result.candidate_ids) == sorted((first.id, second.id))
    assert resolve(story, Mention("Kim", birth_order=2), {}) == Match(second.id)


def test_overrides_take_priority():
    story = story_with(Person(id="kim", name="Kim"), Person(id="jim", name="Jim"))
    assert resolve(story, Mention("KIM"), {"kim": NEW}) == Create()
    assert resolve(story, Mention("Kim"), {"kim": "jim"}) == Match("jim")


def test_unnamed_children():
    kim, jim = Person(name="Kim"), Person(name="Jim")
    children = [Person(birth_order=n) for n in (1, 2, 3)]
    story = story_with(kim, jim, *children)
    parents = (kim.id, jim.id)
    for child in children:
        for parent in parents:
            story.family.append(FamilyFact(new_id(), "parent_of", parent, child.id, 0))
    before = story.to_dict()
    assert resolve(story, Mention("Mia", parent_ids=parents, birth_order=1), {}) == Match(children[0].id)
    result = resolve(story, Mention("Mia", parent_ids=parents), {})
    assert isinstance(result, Ask) and result.kind == "ambiguous" and result.name == "Mia"
    assert sorted(result.candidate_ids) == sorted(child.id for child in children)
    assert resolve(story, Mention(None), {}) == Create()
    assert story.to_dict() == before


def test_cursor_controls_name_and_parent_visibility():
    child = Person()
    story = story_with(Person(name="Kim", exists_from=1), Person(id="p"), Person(id="q"), child)
    story.family.extend([
        FamilyFact(new_id(), "parent_of", "p", child.id, 0),
        FamilyFact(new_id(), "parent_of", "q", child.id, 1, 2),
    ])
    mention = Mention("Mia", parent_ids=("p", "q"))
    append_event(story, "Second parent")
    assert resolve(story, mention, {}) == Match(child.id)
    append_event(story, "Relationship ended")
    assert resolve(story, mention, {}) == Create()
    go_to(story, 0)
    assert resolve(story, mention, {}) == Create()
    kim_id = next(p.id for p in story.people.values() if p.name == "Kim")
    assert resolve(story, Mention("Kim"), {}) == Match(kim_id)


def test_name_lookup_includes_people_who_appear_later():
    from kgraph.identity import Match, Mention, resolve
    from kgraph.model import Person, Story
    from kgraph.timeline import append_event, go_to

    story = Story.new()
    append_event(story, "married")
    append_event(story, "kids")
    mia = Person(name="Mia", exists_from=2)
    story.people[mia.id] = mia
    go_to(story, 1)
    assert resolve(story, Mention(name="Mia"), {}) == Match(mia.id)
    assert resolve(story, Mention(name="Mia Lee"), {}).kind == "partial_name"
