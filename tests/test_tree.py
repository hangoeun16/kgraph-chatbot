import pytest

from kgraph.model import FamilyFact, Person, Story
from kgraph.timeline import append_event, go_to
from kgraph.tree import family_tree


def family(*people):
    story = Story.new()
    story.people = {p: Person(id=p, name=p) for p in people}
    return story


def fact(story, a, kind, b, path=None):
    story.family.append(FamilyFact(str(len(story.family)), kind, a, b, story.cursor, path=path))


def levels(tree):
    return {n["id"]: n["generation"] for n in tree["nodes"]}


def test_three_generations_and_separate_component():
    s = family("B", "Y", "A", "X", "C")
    for a, b in [("A", "B"), ("B", "C"), ("X", "Y")]:
        fact(s, a, "parent_of", b)
    tree = family_tree(s)
    assert levels(tree) == {"A": 0, "B": 1, "C": 2, "X": 0, "Y": 1}
    assert {n["id"]: n["component"] for n in tree["nodes"]} == {
        "A": 0, "B": 0, "C": 0, "X": 1, "Y": 1}


@pytest.mark.parametrize("path,gap,label,reverse", [
    (["parent", "parent"], 2, "grandparent", False),
    (["child", "child"], 2, "grandparent", True),
    (["parent"] * 3, 3, "great-grandparent", False),
    (["parent", "sibling"], 1, "aunt or uncle", False),
    (["parent", "sibling", "child"], 0, "first cousin", False),
])
def test_path_without_intermediate_people(path, gap, label, reverse):
    s = family("Young", "Old")
    a, b = ("Young", "Old") if reverse else ("Old", "Young")
    fact(s, a, "path", b, path)
    tree = family_tree(s)
    assert levels(tree) == {"Old": 0, "Young": gap}
    assert len(tree["nodes"]) == 2
    assert tree["relation_links"] == [{"from": "Old", "to": "Young", "label": label, "offset": gap}]


def test_shared_children_and_in_married_spouse():
    s = family("A", "B", "Z", "Y", "X", "W", "Partner")
    fact(s, "A", "spouse_of", "B")
    for child in ["Z", "Y", "X"]:
        for parent in ["B", "A"]:
            fact(s, parent, "parent_of", child)
    fact(s, "A", "parent_of", "W")
    fact(s, "X", "sibling_of", "Z")
    fact(s, "Y", "spouse_of", "Partner")
    s.people["Z"].birth_order = 1
    tree = family_tree(s)
    assert levels(tree)["Partner"] == levels(tree)["Y"] == levels(tree)["X"] == 1
    assert sorted(map(sorted, tree["spouses"])) == [["A", "B"], ["Partner", "Y"]]
    parents = {j["id"]: j for j in tree["junctions"] if j["kind"] == "parents"}
    assert parents == {
        "j:A-B": dict(id="j:A-B", kind="parents", generation=0, parents=["A", "B"], children=["Z", "X", "Y"]),
        "j:A": dict(id="j:A", kind="parents", generation=0, parents=["A"], children=["W"]),
    }
    other = [j for j in tree["junctions"] if j["kind"] != "parents"]
    assert len(other) == 1 and other[0]["kind"] == "couple"
    assert other[0]["children"] == [] and set(other[0]["parents"]) == {"Y", "Partner"}


def test_sibling_group_and_unnamed_node():
    s = family("A", "B", "C")
    s.people["C"].name = None
    s.people["C"].sex = "female"
    s.people["C"].birth_order = 2
    fact(s, "A", "sibling_of", "B")
    fact(s, "B", "sibling_of", "C")
    tree = family_tree(s)
    assert levels(tree) == {"A": 0, "B": 0, "C": 0}
    assert tree["nodes"][-1] == dict(id="C", label="?", unnamed=True, sex="female",
                                     birth_order=2, generation=0, component=0)
    j, = tree["junctions"]
    assert (j["kind"], j["parents"], j["children"]) == ("siblings", [], ["C", "A", "B"])


def test_contradiction_preserves_first_assignment():
    s = family("A", "B")
    fact(s, "A", "parent_of", "B")
    fact(s, "B", "parent_of", "A")
    tree = family_tree(s)
    assert levels(tree) == {"A": 0, "B": 1}
    assert tree["conflicts"] == [{"a": "B", "b": "A", "path": ["parent"]}]


def test_honeymoon_at_married_event():
    s = family("Kim", "Jim", "Mia")
    married = append_event(s, "married")
    fact(s, "Kim", "spouse_of", "Jim")
    s.people["Mia"].exists_from = append_event(s, "children")
    fact(s, "Kim", "parent_of", "Mia")
    go_to(s, married)
    tree = family_tree(s)
    assert tree["cursor"] == married
    assert tree["events"][married] == {"id": married, "label": "married"}
    assert levels(tree) == {"Kim": 0, "Jim": 0}
    assert all(not j["children"] for j in tree["junctions"])


def test_primitive_kind_determines_generation_even_with_stored_path():
    s = family("A", "B", "C", "D")
    fact(s, "A", "parent_of", "B", ["child"])
    fact(s, "B", "spouse_of", "C", ["parent"])
    fact(s, "C", "sibling_of", "D", ["child"])
    tree = family_tree(s)
    assert levels(tree) == {"A": 0, "B": 1, "C": 1, "D": 1}
    assert tree["conflicts"] == []
    assert tree["relation_links"] == []


def test_expired_facts_and_absent_people_do_not_connect_components():
    s = family("A", "B", "C")
    fact(s, "A", "path", "B", ["parent", "parent"])
    s.family[0].valid_to = append_event(s, "apart")
    fact(s, "B", "parent_of", "C")
    s.people["C"].exists_from = s.cursor + 1
    tree = family_tree(s)
    assert [(n["id"], n["component"], n["generation"]) for n in tree["nodes"]] == [
        ("A", 0, 0), ("B", 1, 0)]
    assert tree["junctions"] == tree["relation_links"] == tree["conflicts"] == []
