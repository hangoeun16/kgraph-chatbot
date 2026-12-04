"""Semantic family-inference regressions (from active RelationshipVersions)."""

from graph.kinship_inference import infer_kinship_from_active_versions
from models.enums import FamilyRelation
from models.extraction import ExtractedFamilyRelation
from extraction.family_reconciliation import normalize_family_extraction
from models.extraction import FamilyExtractionResult


def fact(source, relation, target, *, category="family", target_kind="person"):
    return {
        "source_id": source, "relation_type": relation, "target_ref": target,
        "relation_category": category, "target_kind": target_kind,
    }


def test_two_generations_infer_grandparent_from_active_parent_edges():
    result = infer_kinship_from_active_versions([
        fact("Kim", "parent_of", "Pat"), fact("Pat", "parent_of", "Jin"),
    ])
    assert result["grandparents"] == [
        {"grandparent_id": "Kim", "grandchild_id": "Jin"}
    ]


def test_child_of_inverse_is_normalized_for_inference():
    result = infer_kinship_from_active_versions([
        fact("Pat", "child_of", "Kim"), fact("Jin", "child_of", "Pat"),
    ])
    assert result["grandparents"] == [
        {"grandparent_id": "Kim", "grandchild_id": "Jin"}
    ]


def test_sibling_of_parent_infers_aunt_and_two_cousins():
    result = infer_kinship_from_active_versions([
        fact("Alice", "sibling_of", "Bob"),
        fact("Alice", "parent_of", "Emma"),
        fact("Bob", "parent_of", "Finn"),
    ])
    assert result["uncles_aunts"] == [
        {"uncle_aunt_id": "Alice", "niece_nephew_id": "Finn"},
        {"uncle_aunt_id": "Bob", "niece_nephew_id": "Emma"},
    ]
    assert result["cousins"] == [
        {"cousin1_id": "Emma", "cousin2_id": "Finn"}
    ]


def test_shared_parent_infers_siblings_and_their_children_as_cousins():
    result = infer_kinship_from_active_versions([
        fact("Gran", "parent_of", "Alice"),
        fact("Gran", "parent_of", "Bob"),
        fact("Alice", "parent_of", "Emma"),
        fact("Bob", "parent_of", "Finn"),
    ])
    assert {tuple(item.values()) for item in result["siblings"]} == {("Alice", "Bob")}
    assert result["cousins"] == [
        {"cousin1_id": "Emma", "cousin2_id": "Finn"}
    ]


def test_shared_parent_siblings_are_not_misidentified_as_cousins():
    result = infer_kinship_from_active_versions([
        fact("Pat", "parent_of", "One"),
        fact("Pat", "parent_of", "Two"),
    ])
    assert result["cousins"] == []
    assert result["siblings"] == [{"sibling1_id": "One", "sibling2_id": "Two"}]


def test_explicit_higher_order_facts_do_not_invent_unknown_intermediaries():
    result = infer_kinship_from_active_versions([
        fact("Kim", "grandparent_of", "Jin"),
        fact("Alice", "aunt_or_uncle_of", "Bob"),
        fact("Emma", "cousin_of", "Daniel"),
    ])
    assert all(not values for values in result.values())


def test_do_not_infer_coparent_from_spouse_or_parent_from_grandparent():
    result = infer_kinship_from_active_versions([
        fact("Kim", "spouse_of", "Jim"),
        fact("Kim", "parent_of", "Emma"),
        fact("Kim", "grandparent_of", "Jin"),
    ])
    assert all(not values for values in result.values())


def test_do_not_transitively_merge_half_siblings_or_cousins():
    result = infer_kinship_from_active_versions([
        fact("A", "sibling_of", "B"),
        fact("B", "sibling_of", "C"),
        fact("A", "cousin_of", "D"),
        fact("D", "cousin_of", "E"),
    ])
    assert result["siblings"] == []
    assert result["cousins"] == []


def test_parent_cycles_do_not_produce_fake_ancestry():
    result = infer_kinship_from_active_versions([
        fact("A", "parent_of", "B"),
        fact("B", "parent_of", "A"),
        fact("B", "parent_of", "C"),
    ])
    assert result["grandparents"] == []
    assert result["uncles_aunts"] == []


def test_social_and_concept_edges_never_infer_family_members():
    result = infer_kinship_from_active_versions([
        fact("Kim", "parent_of", "Pat"),
        fact("Pat", "parent_of", "Jin", category="social"),
        fact("Pat", "parent_of", "music", target_kind="concept"),
    ])
    assert all(not values for values in result.values())


def test_inference_reacts_to_active_event_only():
    active_early = [fact("Kim", "parent_of", "Pat")]
    active_later = active_early + [fact("Pat", "parent_of", "Jin")]
    assert infer_kinship_from_active_versions(active_early)["grandparents"] == []
    assert len(infer_kinship_from_active_versions(active_later)["grandparents"]) == 1


def test_generation_difference_is_fixed_from_relation_semantics_not_llm_guess():
    relation = ExtractedFamilyRelation(
        person1="Kim", person2="Jin", relation=FamilyRelation.GRANDPARENT_OF,
        generation_difference=0,
    )
    assert relation.generation_difference == 2
    child = ExtractedFamilyRelation(
        person1="Jin", person2="Kim", relation=FamilyRelation.GRANDCHILD_OF,
        generation_difference=2,
    )
    assert child.generation_difference == -2
    assert ExtractedFamilyRelation(
        relation=FamilyRelation.RELATED_TO, generation_difference=2
    ).generation_difference is None


def test_family_normalization_deduplicates_inverse_relation_forms():
    result = normalize_family_extraction(FamilyExtractionResult(relationships=[
        ExtractedFamilyRelation(
            person1="A", person2="C", relation=FamilyRelation.PARENT_OF,
        ),
        ExtractedFamilyRelation(
            person1="C", person2="A", relation=FamilyRelation.CHILD_OF,
        ),
    ]))
    assert [(r.person1, r.person2) for r in result.relationships] == [("A", "C")]
