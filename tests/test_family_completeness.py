"""Single-pass GPT family extraction normalization regressions.

These deterministic tests validate plumbing only.  Live tests provide proof of
natural-language understanding.
"""

import asyncio

from extraction.family_reconciliation import normalize_family_extraction
from extraction.service import ExtractionService
from models.enums import FamilyRelation, Sex
from models.extraction import (
    AttributeExtractionResult,
    ExtractedChildCount,
    ExtractedFamilyRelation,
    FamilyExtractionResult,
    SocialExtractionResult,
)
from pipeline.applier import GraphApplier
from tests.fakes import FakeGraphStore, FakeTimeline


MESSAGE = "A and B are married. C is A's child."


def _complete_message_result():
    return FamilyExtractionResult(relationships=[
        ExtractedFamilyRelation(
            person1="A", person2="B", relation=FamilyRelation.SPOUSE_OF,
            person1_reference_id="person_1", person2_reference_id="person_2",
            source_text="A and B are married",
        ),
        ExtractedFamilyRelation(
            person1="A", person2="C", relation=FamilyRelation.PARENT_OF,
            person1_reference_id="different_label",
            person2_reference_id="person_3",
            source_text="C is A's child",
        ),
    ])


def test_family_extraction_is_one_gpt_call_and_preserves_every_clause():
    class Client:
        def __init__(self):
            self.calls = 0

        async def extract(self, **_kwargs):
            self.calls += 1
            return _complete_message_result()

    client = Client()
    result = asyncio.run(ExtractionService(client).extract_family(
        MESSAGE, context="No story information recorded yet.",
        existing_people=[], timeline_summary="No events recorded yet.",
    ))

    assert client.calls == 1
    assert [(item.relation, item.person1, item.person2) for item in result.relationships] == [
        (FamilyRelation.SPOUSE_OF, "A", "B"),
        (FamilyRelation.PARENT_OF, "A", "C"),
    ]
    assert (
        result.relationships[0].person1_reference_id
        == result.relationships[1].person1_reference_id
    )


def test_no_keyword_fallback_invents_a_fact_when_gpt_returns_none():
    class EmptyClient:
        async def extract(self, **_kwargs):
            return FamilyExtractionResult()

    result = asyncio.run(ExtractionService(EmptyClient()).extract_family(
        "Kim is Jim's wife.", context="", existing_people=[],
        timeline_summary="",
    ))
    assert result.relationships == []


def test_inverse_duplicates_do_not_import_unsupported_endpoint_clues():
    extracted = FamilyExtractionResult(relationships=[
        ExtractedFamilyRelation(
            person1="Kim", person2="Jim",
            relation=FamilyRelation.PARENT_OF,
            person1_sex=Sex.UNKNOWN, person2_sex=Sex.MALE,
            source_text="Jim is Kim's son",
        ),
        ExtractedFamilyRelation(
            person1="Jim", person2="Kim",
            relation=FamilyRelation.CHILD_OF,
            person1_sex=Sex.MALE, person2_sex=Sex.FEMALE,
            source_text="Jim is Kim's son",
        ),
    ])

    result = normalize_family_extraction(extracted)

    assert len(result.relationships) == 1
    relation = result.relationships[0]
    assert relation.person1 == "Kim"
    assert relation.person1_sex is Sex.UNKNOWN
    assert relation.person2 == "Jim"
    assert relation.person2_sex is Sex.MALE


def test_counted_child_parents_receive_distinct_stable_references():
    result = normalize_family_extraction(FamilyExtractionResult(
        child_counts=[ExtractedChildCount(
            parents=["Kim", "Jim"], count=3,
            source_text="They have three children",
        )]
    ))
    references = result.child_counts[0].parent_reference_ids
    assert len(references) == 2
    assert len(set(references)) == 2


def test_explicit_same_name_distinct_people_keep_separate_references():
    result = normalize_family_extraction(FamilyExtractionResult(relationships=[
        ExtractedFamilyRelation(
            person1="Alex", person2="Sam",
            relation=FamilyRelation.SPOUSE_OF,
            person1_reference_id="person_1",
        ),
        ExtractedFamilyRelation(
            person1="Alex", person2="Dana",
            relation=FamilyRelation.SPOUSE_OF,
            person1_reference_id="person_1",
            person1_is_distinct=True,
            person1_distinct_evidence="another Alex",
        ),
    ]))
    assert (
        result.relationships[0].person1_reference_id
        != result.relationships[1].person1_reference_id
    )


def test_complete_message_result_reaches_graph_application_together():
    async def scenario():
        family = normalize_family_extraction(_complete_message_result())
        store = FakeGraphStore()
        applied = await GraphApplier(store, FakeTimeline()).apply_all(
            family, AttributeExtractionResult(), SocialExtractionResult(),
            message=MESSAGE,
        )
        by_name = {
            person["name"]: person_id
            for person_id, person in store.people.items()
        }
        assert set(by_name) == {"A", "B", "C"}
        assert len(store.family_edges) == 2
        assert (by_name["A"], by_name["C"], "parent_of") in store.family_edges
        assert any(edge[2] == "spouse_of" for edge in store.family_edges)
        assert len(applied.applied) == 2
        assert not applied.skipped and not applied.ambiguous

    asyncio.run(scenario())
