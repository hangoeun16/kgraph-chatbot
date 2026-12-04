from kgraph.kinship import infer_kinship, kinship_for_story
from kgraph.model import AttrFact, FamilyFact, Story
from kgraph.timeline import append_event, go_to


def test_two_generations_infer_grandparent_from_active_parent_edges():
    result = infer_kinship([
        ("parent_of", "Kim", "Pat"), ("parent_of", "Pat", "Jin"),
    ])
    assert result["grandparents"] == [
        {"grandparent_id": "Kim", "grandchild_id": "Jin"}
    ]


def test_child_of_inverse_is_normalized_for_inference():
    result = infer_kinship([
        ("child_of", "Pat", "Kim"), ("child_of", "Jin", "Pat"),
    ])
    assert result["grandparents"] == [
        {"grandparent_id": "Kim", "grandchild_id": "Jin"}
    ]


def test_sibling_of_parent_infers_aunt_and_two_cousins():
    result = infer_kinship([
        ("sibling_of", "Alice", "Bob"),
        ("parent_of", "Alice", "Emma"),
        ("parent_of", "Bob", "Finn"),
    ])
    assert result["uncles_aunts"] == [
        {"uncle_aunt_id": "Alice", "niece_nephew_id": "Finn"},
        {"uncle_aunt_id": "Bob", "niece_nephew_id": "Emma"},
    ]
    assert result["cousins"] == [
        {"cousin1_id": "Emma", "cousin2_id": "Finn"}
    ]


def test_shared_parent_infers_siblings_and_their_children_as_cousins():
    result = infer_kinship([
        ("parent_of", "Gran", "Alice"),
        ("parent_of", "Gran", "Bob"),
        ("parent_of", "Alice", "Emma"),
        ("parent_of", "Bob", "Finn"),
    ])
    assert {tuple(item.values()) for item in result["siblings"]} == {("Alice", "Bob")}
    assert result["cousins"] == [
        {"cousin1_id": "Emma", "cousin2_id": "Finn"}
    ]


def test_shared_parent_siblings_are_not_misidentified_as_cousins():
    result = infer_kinship([
        ("parent_of", "Pat", "One"),
        ("parent_of", "Pat", "Two"),
    ])
    assert result["cousins"] == []
    assert result["siblings"] == [{"sibling1_id": "One", "sibling2_id": "Two"}]


def test_explicit_higher_order_facts_do_not_invent_unknown_intermediaries():
    result = infer_kinship([
        ("grandparent_of", "Kim", "Jin"),
        ("aunt_or_uncle_of", "Alice", "Bob"),
        ("cousin_of", "Emma", "Daniel"),
    ])
    assert all(not values for values in result.values())


def test_do_not_infer_coparent_from_spouse_or_parent_from_grandparent():
    result = infer_kinship([
        ("spouse_of", "Kim", "Jim"),
        ("parent_of", "Kim", "Emma"),
        ("grandparent_of", "Kim", "Jin"),
    ])
    assert all(not values for values in result.values())


def test_do_not_transitively_merge_half_siblings_or_cousins():
    result = infer_kinship([
        ("sibling_of", "A", "B"),
        ("sibling_of", "B", "C"),
        ("cousin_of", "A", "D"),
        ("cousin_of", "D", "E"),
    ])
    assert result["siblings"] == []
    assert result["cousins"] == []


def test_parent_cycles_do_not_produce_fake_ancestry():
    result = infer_kinship([
        ("parent_of", "A", "B"),
        ("parent_of", "B", "A"),
        ("parent_of", "B", "C"),
    ])
    assert result["grandparents"] == []
    assert result["uncles_aunts"] == []


def test_social_and_concept_edges_never_infer_family_members():
    story = Story.new()
    story.family.append(FamilyFact("parent", "parent_of", "Kim", "Pat", 0))
    story.attrs.extend([
        AttrFact("social", "Pat", "friend", "Jin", 0),
        AttrFact("concept", "Pat", "interest", "music", 0),
    ])
    result = kinship_for_story(story)
    assert all(not values for values in result.values())


def test_inference_reacts_to_active_event_only():
    active_early = [("parent_of", "Kim", "Pat")]
    active_later = active_early + [("parent_of", "Pat", "Jin")]
    assert infer_kinship(active_early)["grandparents"] == []
    assert len(infer_kinship(active_later)["grandparents"]) == 1


def test_grandparent_disappears_before_second_generation_starts():
    story = Story.new()
    early = append_event(story, "Pat is born")
    story.family.append(FamilyFact("first", "parent_of", "Kim", "Pat", early))
    later = append_event(story, "Jin is born")
    story.family.append(FamilyFact("second", "parent_of", "Pat", "Jin", later))

    assert kinship_for_story(story)["grandparents"] == [
        {"grandparent_id": "Kim", "grandchild_id": "Jin"}
    ]
    go_to(story, early)
    assert kinship_for_story(story)["grandparents"] == []
