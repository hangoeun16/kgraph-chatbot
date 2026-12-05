import asyncio

from kgraph.chat import Session
from kgraph.context import relationship_lines, story_context
from kgraph.llm import FakeLLM
from kgraph.model import FamilyFact, Person, Story
from kgraph.reasoning import inferred_lines, relationship, relationships_from, simplify
from kgraph.schema import Extraction


def family(*edges):
    story = Story.new()
    for a, b, relation in edges:
        for pid in (a, b):
            story.people.setdefault(pid, Person(pid, pid))
        path = relation.split() if not relation.endswith("_of") else None
        story.family.append(FamilyFact(str(len(story.family)), "path" if path else relation,
                                       a, b, 0, path=path))
    return story


def test_composite_fact_and_sibling():
    story = family(("G", "C", "parent parent"), ("F", "C", "sibling_of"))
    assert relationship(story, "F", "G") == {
        "path": ["parent", "parent"], "term": "grandparent", "via": ["C"]}
    assert relationship(story, "G", "F")["term"] == "grandchild"
    assert "G is F's grandparent." in story_context(story).splitlines()


def test_simplification():
    assert simplify("sibling sibling parent child spouse spouse".split()) == ["sibling"]
    assert simplify(["child", "parent"]) == ["child", "parent"]


def test_grandparents_siblings_and_cousins():
    story = family(("A", "B", "parent_of"), ("B", "C", "parent_of"),
                   ("A", "D", "parent_of"), ("D", "E", "parent_of"))
    lines = story_context(story).splitlines()
    assert "A is C's grandparent." in lines
    assert "B is D's sibling." in lines
    assert "C is E's first cousin." in lines


def test_aunt_and_in_law():
    story = family(("K", "C", "parent sibling"), ("F", "C", "sibling_of"))
    assert "K is F's aunt or uncle." in inferred_lines(story)
    story = family(("B", "A", "spouse_of"), ("C", "B", "parent_of"))
    assert relationship(story, "A", "C")["term"] == "spouse's parent"


def test_long_path_alias_and_unnamed_intermediate():
    story = family(("G", "C", "parent parent"), ("C", "F", "parent parent"))
    story.people["C"].name = None
    story.people["F"].aliases = ["Finn"]
    assert "great-great-grandparent" not in story_context(story)
    assert relationship_lines(story, "FI poffin G") == []
    assert relationship_lines(story, "g and FINN?") == [
        "Relationship: G is F's great-great-grandparent (via an unnamed person)."]


def test_visibility_and_stored_pairs():
    story = family(("A", "B", "parent_of"), ("B", "C", "parent_of"), ("A", "C", "spouse_of"))
    assert inferred_lines(story) == []
    story.family[1].valid_from = story.family[2].valid_from = 1
    assert relationship(story, "A", "C") is None
    assert relationship_lines(story, "A and C") == [
        "Relationship: A and C are not connected in the story so far."]
    assert relationship_lines(story, "B and A") == ["Relationship: A is B's parent."]


def test_fewest_facts_then_fewest_steps():
    story = family(("B", "A", "parent parent"), ("D", "B", "parent"),
                   ("C", "A", "sibling"), ("D", "C", "parent"))
    assert "D" not in relationships_from(story, "A", max_facts=1)
    assert relationship(story, "A", "D") == {"path": ["parent"], "term": "parent", "via": ["C"]}


def test_chat_stream_receives_message_relationship(tmp_path):
    story = family(("G", "C", "parent parent"), ("F", "C", "sibling_of"))
    llm = FakeLLM([Extraction()])
    session = Session(story, tmp_path / "story.json", llm)

    async def chat():
        return [event["type"] async for event in session.handle("What is G to F?")]

    assert asyncio.run(chat()) == ["token", "done"]
    assert llm.last_context.endswith("Relationship: G is F's grandparent (via C).")


def test_spouse_is_never_assumed_to_be_a_parent():
    from kgraph.model import FamilyFact, Person, Story, new_id
    from kgraph.reasoning import relationship

    s = Story.new()
    kim, jim, mia = Person(name="Kim"), Person(name="Jim"), Person(name="Mia")
    for p in (kim, jim, mia):
        s.people[p.id] = p
    s.family += [FamilyFact(new_id(), "spouse_of", kim.id, jim.id, 0),
                 FamilyFact(new_id(), "parent_of", jim.id, mia.id, 0)]
    assert relationship(s, mia.id, kim.id)["term"] == "parent's spouse"


def test_parent_cycle_does_not_crash():
    from kgraph.context import story_context
    from kgraph.model import FamilyFact, Person, Story, new_id

    s = Story.new()
    a, b = Person(name="A"), Person(name="B")
    s.people[a.id], s.people[b.id] = a, b
    s.family += [FamilyFact(new_id(), "parent_of", a.id, b.id, 0),
                 FamilyFact(new_id(), "parent_of", b.id, a.id, 0)]
    story_context(s)
