import pytest

from kgraph.model import AttrFact, Event, FamilyFact, Person, Story, new_id
from kgraph.timeline import (
    append_event, go_to, is_at_latest, is_visible, visible_attrs,
    visible_family, visible_people,
)


def test_honeymoon_timeline():
    story = Story.new()
    kim, jim = Person(name="Kim"), Person(name="Jim")
    story.people = {p.id: p for p in (kim, jim)}
    assert append_event(story, "married") == 1
    marriage = FamilyFact(new_id(), "spouse_of", kim.id, jim.id, 1)
    story.family.append(marriage)
    assert append_event(story, "3 kids") == 2
    assert story.events[-1] == Event(2, "3 kids")
    assert story.cursor == 2
    for _ in range(3):
        child = Person(exists_from=2)
        story.people[child.id] = child
        for parent in (kim, jim):
            story.family.append(FamilyFact(new_id(), "parent_of", parent.id, child.id, 2))

    go_to(story, 1)
    assert not is_at_latest(story)
    assert {p.id for p in visible_people(story, story.cursor)} == {kim.id, jim.id}
    assert visible_family(story, story.cursor) == [marriage]
    go_to(story, 2)
    assert is_at_latest(story)
    assert {p.id for p in visible_people(story, story.cursor)} == set(story.people)
    assert visible_family(story, story.cursor) == story.family


def test_fact_interval():
    story = Story.new()
    fact = AttrFact(new_id(), "kim", "location", "abroad", 1, 2)
    story.attrs.append(fact)
    for event_id, expected in [(0, False), (1, True), (2, False)]:
        assert is_visible(fact, event_id) is expected
        assert visible_attrs(story, event_id) == ([fact] if expected else [])


def test_invalid_event_preserves_cursor():
    story = Story.new()
    with pytest.raises(ValueError):
        go_to(story, 99)
    assert story.cursor == 0
