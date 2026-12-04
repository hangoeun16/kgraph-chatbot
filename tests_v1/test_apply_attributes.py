import pytest

from kgraph.apply import Plan, Question, plan
from kgraph.model import Story
from kgraph.schema import AttributeItem, Extraction
from kgraph.timeline import visible_attrs


def age(value, **items):
    return Extraction(attributes=[AttributeItem(person="mia", key=" AGE ", value=value)], **items)


@pytest.fixture
def mia():
    result = plan(Story.new(), age(" 4 "))
    assert isinstance(result, Plan)
    story = result.story
    person_id, = story.people
    fact, = story.attrs
    assert (fact.person, fact.key, fact.value, fact.valid_from) == (person_id, "age", "4", story.cursor)
    return story, person_id


def values(story, event):
    return [fact.value for fact in visible_attrs(story, event)]


def test_conflict_leaves_story_unchanged(mia):
    story, person_id = mia
    before = story.to_dict()
    extraction = age(" 6 ")
    extraction.attributes.insert(0, AttributeItem(person="Joe", key="home", value="Seoul"))
    question = plan(story, extraction)
    assert isinstance(question, Question)
    assert (question.kind, question.name, question.person_id, question.key, question.old, question.new) == (
        "attr_conflict", "Mia", person_id, "age", "4", "6"
    )
    assert story.to_dict() == before


def test_correct_overwrites_the_original_fact(mia):
    story, person_id = mia
    result = plan(story, age("6"), attr_choices={(person_id, "age"): "correct"})
    assert isinstance(result, Plan)
    fact, = result.story.attrs
    assert (fact.id, fact.value) == (story.attrs[0].id, "6")
    assert values(result.story, story.cursor) == ["6"]


@pytest.mark.parametrize("later", [False, True], ids=["changed", "new_later_event"])
def test_age_changes_at_target_event(mia, later):
    story, person_id = mia
    extraction = age("6", time_action={"kind": "new_later_event"}) if later else age("6")
    choices = {} if later else {(person_id, "age"): "changed"}
    result = plan(story, extraction, attr_choices=choices)
    assert isinstance(result, Plan)
    updated = result.story
    old, new = updated.attrs
    assert old.valid_to == new.valid_from == updated.cursor
    assert values(updated, story.cursor) == ["4"]
    assert values(updated, updated.cursor) == ["6"]


def test_repeated_value_preserves_fact(mia):
    story, _ = mia
    result = plan(story, age("4"))
    assert isinstance(result, Plan)
    assert result.story.attrs == story.attrs


def test_no_change_does_not_add_an_event(mia):
    story, _ = mia
    result = plan(story, age("4"))
    assert isinstance(result, Plan)
    assert result.story.events == story.events
    assert result.story.cursor == story.cursor
