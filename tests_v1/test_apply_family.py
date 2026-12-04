import pytest

from kgraph.apply import Plan, Question, commit, plan
from kgraph.identity import NEW
from kgraph.model import Person, Story
from kgraph.schema import ChildrenItem, Extraction, FamilyItem, NamingItem, TimeAction


def checked(story, extraction, **choices):
    before = story.to_dict()
    result = plan(story, extraction, **choices)
    assert story.to_dict() == before
    return result


def updated(story, **items):
    result = checked(story, Extraction(**items))
    assert isinstance(result, Plan)
    return result.story


def edge(a, relation, b, **sex):
    return FamilyItem(a=a, relation=relation, b=b, **sex)


def named(story, name):
    person, = (p for p in story.people.values() if p.name == name)
    return person


@pytest.fixture
def household():
    married = updated(Story.new(), family=[edge("Kim", "spouse_of", "Jim")], event_label="married")
    return updated(married, children=[ChildrenItem(parents=["Kim", "Jim"], count=3)])


def test_marriage_then_children(household):
    s = household
    assert [e.label for e in s.events] == ["Story start", "married", "update"]
    parents = {named(s, n).id for n in ("Kim", "Jim")}
    children = [p for p in s.people.values() if p.name is None]
    assert sorted(p.birth_order for p in children) == [1, 2, 3]
    assert all(p.exists_from == 2 for p in children)
    marriage, *links = s.family
    assert (marriage.kind, marriage.valid_from, {marriage.a, marriage.b}) == ("spouse_of", 1, parents)
    assert sorted((f.kind, f.a, f.b, f.valid_from) for f in links) == sorted(
        ("parent_of", parent, child.id, 2) for parent in parents for child in children
    )


def test_naming_first_child(household):
    first = next(p for p in household.people.values() if p.birth_order == 1)
    s = updated(household, namings=[
        NamingItem(parents=["Kim", "Jim"], name=" mia ", birth_order=1, sex="female")
    ])
    assert s.people.keys() == household.people.keys()
    assert (s.people[first.id].name, s.people[first.id].sex) == ("Mia", "female")


def test_continued_birth_order(household):
    s = updated(household, children=[ChildrenItem(parents=["Jim", "Kim"], count=5)])
    assert sorted(p.birth_order for p in s.people.values() if p.exists_from == 3) == [4, 5]


def test_sister_of_grandchild():
    s = updated(Story.new(), family=[edge("A", "spouse_of", "B")])
    s = updated(s, family=[edge("D", "child_of", "B"), edge("C", "child_of", "D")])
    s = updated(s, family=[edge("C", "sibling_of", "F", b_sex="female")])
    for parent, child in [("B", "D"), ("D", "C")]:
        assert s.has_family("parent_of", named(s, parent).id, named(s, child).id)
    assert s.has_family("sibling_of", named(s, "C").id, named(s, "F").id)
    assert named(s, "F").sex == "female"


@pytest.fixture
def kim():
    story = Story.new()
    story.people["original"] = Person(id="original", name="Kim", sex="female")
    return story


def son():
    return edge("Kim", "child_of", "Bob", a_sex="male")


def test_same_name_conflict(kim):
    extraction = Extraction(family=[son()])
    result = checked(kim, extraction)
    assert isinstance(result, Question)
    assert (result.kind, result.name, tuple(result.candidate_ids)) == (
        "same_name_conflict", "Kim", ("original",)
    )
    assert result.extraction == extraction


@pytest.mark.parametrize("choice", [NEW, "original"])
def test_override(kim, choice):
    result = checked(kim, Extraction(family=[son()]), overrides={"kim": choice})
    assert isinstance(result, Plan)
    s = result.story
    assert s.people["original"].sex == "female"
    if choice == NEW:
        second, = (p for p in s.people.values() if p.name == "Kim" and p.id != "original")
        assert second.sex == "male"
        child = second.id
    else:
        assert len(s.people) == 2
        child = "original"
    assert s.has_family("parent_of", named(s, "Bob").id, child)


def test_partial_name(kim):
    result = checked(kim, Extraction(family=[edge("Kim Lee", "parent_of", "Ann", a_sex="female")]))
    assert isinstance(result, Question)
    assert (result.kind, tuple(result.candidate_ids)) == ("partial_name", ("original",))


def test_second_item_question_is_atomic(kim):
    result = checked(kim, Extraction(family=[edge("Joe", "spouse_of", "Ann"), son()]))
    assert isinstance(result, Question)
    assert result.kind == "same_name_conflict"
    assert set(kim.people) == {"original"}


def test_go_to_only_moves_cursor(household):
    s = updated(household, time_action=TimeAction(kind="go_to_event", event_id=1))
    assert s.to_dict() == {**household.to_dict(), "cursor": 1}
    past = updated(s, family=[edge("Al", "parent_of", "Ed")])
    assert past.events == s.events
    assert past.family[-1].valid_from == 1


def test_explicit_later_event_and_commit(monkeypatch):
    item = edge("kim", "spouse_of", "Jim")
    result = checked(Story.new(), Extraction(
        time_action=TimeAction(kind="new_later_event", label="Wedding"),
        family=[item, edge("Jim", "spouse_of", "KIM")],
    ))
    assert isinstance(result, Plan)
    assert [e.label for e in result.story.events] == ["Story start", "Wedding"]
    assert len(result.story.people) == 2 and len(result.story.family) == 1
    assert "Kim spouse_of Jim" in result.summary
    calls = []
    monkeypatch.setattr(Story, "save", lambda story, path: calls.append((story, path)))
    assert commit("story.json", result) is result.story
    assert calls == [(result.story, "story.json")]


def test_attribute_person_can_prompt(kim):
    result = checked(kim, Extraction(attributes=[dict(person="Kim Lee", key="home", value="Seoul")]))
    assert isinstance(result, Question)
    assert result.kind == "partial_name"


def test_repeating_child_count_does_not_duplicate_children():
    from kgraph.apply import plan
    from kgraph.model import Story
    from kgraph.schema import ChildrenItem, Extraction, FamilyItem

    story = plan(Story.new(), Extraction(
        family=[FamilyItem(a="Kim", b="Jim", relation="spouse_of")]
    )).story
    three = Extraction(children=[ChildrenItem(parents=["Kim", "Jim"], count=3)])
    story = plan(story, three).story
    story = plan(story, three).story
    assert sorted(p.birth_order for p in story.people.values() if p.name is None) == [1, 2, 3]

    four = Extraction(children=[ChildrenItem(parents=["Kim", "Jim"], count=4)])
    story = plan(story, four).story
    assert sorted(p.birth_order for p in story.people.values() if p.name is None) == [1, 2, 3, 4]
