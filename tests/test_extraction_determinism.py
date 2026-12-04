import asyncio
import logging
import os
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from extraction.client import LLMClient
from extraction.service import ExtractionService
from models.enums import FamilyRelation, Sex
from models.extraction import (
    ExtractedFamilyRelation,
    FamilyExtractionResult,
)
from models.timeline import (
    TemporalAction,
    TemporalActionPlan,
    TemporalActionType,
)

logger = logging.getLogger(__name__)


class EmptyFamilyClient:
    async def extract(self, **_kwargs):
        return FamilyExtractionResult()


def test_structured_extraction_uses_deterministic_temperature():
    parsed = FamilyExtractionResult()
    parse = AsyncMock(return_value=SimpleNamespace(
        choices=[SimpleNamespace(message=SimpleNamespace(parsed=parsed))]
    ))
    client = LLMClient("sk-test", temperature=0.7)
    client._client = SimpleNamespace(beta=SimpleNamespace(
        chat=SimpleNamespace(completions=SimpleNamespace(parse=parse))
    ))

    result = asyncio.run(client.extract(
        system="Extract family relationships.",
        user="Kim and Jim are married.",
        response_model=FamilyExtractionResult,
    ))

    assert result is parsed
    assert parse.await_args.kwargs["temperature"] == 0.0


def test_marriage_extraction_remains_structured_output_driven():
    service = ExtractionService(EmptyFamilyClient())

    result = asyncio.run(service.extract_family(
        message="kim and jim is married",
        context="The knowledge graph is empty.",
        existing_people=[],
        timeline_summary="No events recorded yet.",
    ))

    assert result.relationships == []


def test_structured_marriage_relationship_is_preserved_for_application():
    class MarriageClient:
        async def extract(self, **_kwargs):
            return FamilyExtractionResult(relationships=[
                ExtractedFamilyRelation(
                    person1="Linda",
                    person2="Jake",
                    relation=FamilyRelation.SPOUSE_OF,
                    generation_difference=0,
                    person1_reference_id="person_1",
                    person2_reference_id="person_2",
                )
            ])

    service = ExtractionService(MarriageClient())

    result = asyncio.run(service.extract_family(
        message="linda and jake is married",
        context="The knowledge graph is empty.",
        existing_people=[],
        timeline_summary="No events recorded yet.",
    ))

    assert len(result.relationships) == 1
    assert result.relationships[0].relation is FamilyRelation.SPOUSE_OF
    assert result.relationships[0].generation_difference == 0


def test_direct_kinship_vocabulary_is_available_to_structured_extraction():
    captured = {}

    class KinshipClient:
        async def extract(self, **kwargs):
            captured.update(kwargs)
            return FamilyExtractionResult(relationships=[
                ExtractedFamilyRelation(
                    person1="Kim",
                    person2="Jin",
                    relation=FamilyRelation.GRANDPARENT_OF,
                    generation_difference=2,
                ),
                ExtractedFamilyRelation(
                    person1="Alice",
                    person2="Bob",
                    relation=FamilyRelation.AUNT_OR_UNCLE_OF,
                    generation_difference=1,
                ),
                ExtractedFamilyRelation(
                    person1="Emma",
                    person2="Daniel",
                    relation=FamilyRelation.COUSIN_OF,
                    generation_difference=0,
                ),
            ])

    result = asyncio.run(ExtractionService(KinshipClient()).extract_family(
        message=(
            "Kim is Jin's grandmother. Alice is Bob's aunt. "
            "Emma and Daniel are cousins."
        ),
        context="The knowledge graph is empty.",
        existing_people=[],
        timeline_summary="No events recorded yet.",
    ))

    assert [item.relation for item in result.relationships] == [
        FamilyRelation.GRANDPARENT_OF,
        FamilyRelation.AUNT_OR_UNCLE_OF,
        FamilyRelation.COUSIN_OF,
    ]
    assert "grandparent_of" in captured["user"]
    assert "aunt_or_uncle_of" in captured["user"]
    assert "Do not fabricate intermediate" in captured["user"]


def test_one_structured_result_preserves_every_relationship_and_direction():
    class MultiRelationshipClient:
        async def extract(self, **_kwargs):
            return FamilyExtractionResult(relationships=[
                ExtractedFamilyRelation(
                    person1="A", person2="B",
                    relation=FamilyRelation.SPOUSE_OF,
                    generation_difference=0,
                ),
                ExtractedFamilyRelation(
                    person1="A", person2="C",
                    relation=FamilyRelation.PARENT_OF,
                    generation_difference=1,
                ),
            ])

    result = asyncio.run(ExtractionService(
        MultiRelationshipClient()
    ).extract_family(
        message="A and B are married, C is child of A.",
        context="The knowledge graph is empty.",
        existing_people=[],
        timeline_summary="No events recorded yet.",
    ))

    assert [
        (item.person1, item.relation, item.person2, item.generation_difference)
        for item in result.relationships
    ] == [
        ("A", FamilyRelation.SPOUSE_OF, "B", 0),
        ("A", FamilyRelation.PARENT_OF, "C", 1),
    ]


@pytest.mark.skipif(
    os.getenv("KGRAPH_LIVE_OPENAI_TESTS") != "1"
    or not os.getenv("OPENAI_API_KEY"),
    reason="Set KGRAPH_LIVE_OPENAI_TESTS=1 with a development API key",
)
def test_live_structured_extraction_preserves_direct_higher_order_kinship():
    service = ExtractionService(LLMClient(os.environ["OPENAI_API_KEY"]))
    result = asyncio.run(service.extract_family(
        message=(
            "A and B are married, C is child of A. "
            "Kim is Jin's grandmother. "
            "Lily and Timmy are brother and sister. "
            "Alice is Bob's aunt. "
            "Emma and Daniel are cousins."
        ),
        context="The knowledge graph is empty.",
        existing_people=[],
        timeline_summary="No events recorded yet.",
    ))

    extracted = {
        (item.relation, frozenset((item.person1, item.person2)))
        for item in result.relationships
    }
    assert extracted == {
        (FamilyRelation.SPOUSE_OF, frozenset(("A", "B"))),
        (FamilyRelation.PARENT_OF, frozenset(("A", "C"))),
        (FamilyRelation.GRANDPARENT_OF, frozenset(("Kim", "Jin"))),
        (FamilyRelation.SIBLING_OF, frozenset(("Lily", "Timmy"))),
        (FamilyRelation.AUNT_OR_UNCLE_OF, frozenset(("Alice", "Bob"))),
        (FamilyRelation.COUSIN_OF, frozenset(("Emma", "Daniel"))),
    }
    assert {
        item.relation: item.generation_difference
        for item in result.relationships
    } == {
        FamilyRelation.SPOUSE_OF: 0,
        FamilyRelation.PARENT_OF: 1,
        FamilyRelation.GRANDPARENT_OF: 2,
        FamilyRelation.SIBLING_OF: 0,
        FamilyRelation.AUNT_OR_UNCLE_OF: 1,
        FamilyRelation.COUSIN_OF: 0,
    }


@pytest.mark.skipif(
    os.getenv("KGRAPH_LIVE_OPENAI_TESTS") != "1"
    or not os.getenv("OPENAI_API_KEY"),
    reason="Set KGRAPH_LIVE_OPENAI_TESTS=1 with a development API key",
)
def test_live_family_role_semantics_assign_sex_to_the_correct_person():
    service = ExtractionService(LLMClient(os.environ["OPENAI_API_KEY"]))
    cases = [
        ("Kim is Jim's wife.", "Kim", Sex.FEMALE, "Jim"),
        ("Kim is Bob's son.", "Kim", Sex.MALE, "Bob"),
        ("Jim is Kim's son.", "Jim", Sex.MALE, "Kim"),
        ("Kim has a daughter named Ann.", "Ann", Sex.FEMALE, "Kim"),
        ("Kim is Bob's mother.", "Kim", Sex.FEMALE, "Bob"),
        ("C has a sister named F.", "F", Sex.FEMALE, "C"),
        ("F is B's sister.", "F", Sex.FEMALE, "B"),
    ]

    async def extract_all():
        results = []
        for message, *_expected in cases:
            results.append(await service.extract_family(
                message=message,
                context="The knowledge graph is empty.",
                existing_people=[],
                timeline_summary="No events recorded yet.",
            ))
        compound = await service.extract_family(
            message=(
                "Kim is Jim's wife, and Jim is Pat's son. "
                "A and B are married. C is A's child."
            ),
            context="The knowledge graph is empty.",
            existing_people=[],
            timeline_summary="No events recorded yet.",
        )
        nonfacts = await service.extract_family(
            message=(
                "Kim is not Bob's son. If Kim were Bob's daughter, "
                "would that make Jim her brother?"
            ),
            context="The knowledge graph is empty.",
            existing_people=[],
            timeline_summary="No events recorded yet.",
        )
        return results, compound, nonfacts

    results, compound, nonfacts = asyncio.run(extract_all())
    logger.info(
        "live family-role extraction=%s",
        [
            {
                "message": message,
                "facts": [
                    {
                        "person1": relation.person1,
                        "relation": relation.relation.value,
                        "person2": relation.person2,
                        "person1_sex": relation.person1_sex.value,
                        "person2_sex": relation.person2_sex.value,
                        "evidence": relation.source_text,
                    }
                    for relation in result.relationships
                ],
            }
            for result, (message, *_expected) in zip(results, cases, strict=True)
        ],
    )
    for result, (_message, entailed_name, entailed_sex, other_name) in zip(
        results, cases, strict=True
    ):
        endpoint_sexes = {}
        for relation in result.relationships:
            endpoint_sexes[relation.person1] = relation.person1_sex
            endpoint_sexes[relation.person2] = relation.person2_sex
        assert endpoint_sexes[entailed_name] is entailed_sex
        assert endpoint_sexes[other_name] is Sex.UNKNOWN

    compound_sexes = {
        name: sex
        for relation in compound.relationships
        for name, sex in (
            (relation.person1, relation.person1_sex),
            (relation.person2, relation.person2_sex),
        )
        if sex is not Sex.UNKNOWN
    }
    assert compound_sexes == {"Kim": Sex.FEMALE, "Jim": Sex.MALE}
    compound_facts = set()
    for relation in compound.relationships:
        if relation.relation is FamilyRelation.CHILD_OF:
            compound_facts.add((
                FamilyRelation.PARENT_OF, relation.person2, relation.person1
            ))
        elif relation.relation is FamilyRelation.SPOUSE_OF:
            compound_facts.add((
                FamilyRelation.SPOUSE_OF,
                *sorted((relation.person1, relation.person2)),
            ))
        else:
            compound_facts.add((
                relation.relation, relation.person1, relation.person2
            ))
    assert compound_facts == {
        (FamilyRelation.SPOUSE_OF, "Jim", "Kim"),
        (FamilyRelation.PARENT_OF, "Pat", "Jim"),
        (FamilyRelation.SPOUSE_OF, "A", "B"),
        (FamilyRelation.PARENT_OF, "A", "C"),
    }
    assert nonfacts.relationships == []


def test_counted_child_assertion_uses_structured_fact_action_without_workaround():
    class TemporalClient:
        async def extract(self, **_kwargs):
            return TemporalActionPlan(actions=[TemporalAction(
                action_type=TemporalActionType.ASSERT_FACT,
                text_span="they have three children",
                evidence="This asserts a family fact at the active position.",
            )])

    service = ExtractionService(TemporalClient())

    result = asyncio.run(service.plan_temporal_actions(
        message="they have three children",
        context="Kim is spouse of Jim.",
        timeline_summary="One marriage event.",
    ))

    assert [action.action_type for action in result.actions] == [
        TemporalActionType.ASSERT_FACT
    ]


def test_unresolved_historical_navigation_preserves_reference_for_validation():
    class HistoricalClient:
        async def extract(self, **_kwargs):
            return TemporalActionPlan(actions=[TemporalAction(
                action_type=TemporalActionType.NAVIGATE,
                text_span="go back to before they met",
                target_event_reference="before they met",
                evidence="The user explicitly asks to move the cursor.",
            )])

    service = ExtractionService(HistoricalClient())

    result = asyncio.run(service.plan_temporal_actions(
        message="go back to before they met",
        context="Kim is spouse of Jim.",
        timeline_summary="One marriage event.",
    ))

    assert result.actions[0].action_type is TemporalActionType.NAVIGATE
    assert result.actions[0].target_event_id is None
    assert result.actions[0].target_event_reference == "before they met"


@pytest.mark.skipif(
    os.getenv("KGRAPH_LIVE_OPENAI_TESTS") != "1"
    or not os.getenv("OPENAI_API_KEY"),
    reason="Set KGRAPH_LIVE_OPENAI_TESTS=1 with a development API key",
)
def test_live_structured_temporal_action_classification_accuracy():
    service = ExtractionService(LLMClient(os.environ["OPENAI_API_KEY"]))
    wedding_id = "11111111-1111-4111-8111-111111111111"
    honeymoon_id = "22222222-2222-4222-8222-222222222222"
    timeline_summary = (
        "Current timeline (active event_id: " + honeymoon_id + "):\n"
        "  Event 1: event_id=" + wedding_id
        + ", order_key=100, fact_order=1: Kim and Jim married\n"
        "  Event 2: event_id=" + honeymoon_id
        + ", order_key=200, fact_order=2: Kim and Jim took their honeymoon <-- active"
    )
    cases = [
        ("Kim is Jin's grandmother.", [TemporalActionType.ASSERT_FACT]),
        ("They have three children.", [TemporalActionType.ASSERT_FACT]),
        ("Alex is Sam's older brother.", [TemporalActionType.ASSERT_FACT]),
        ("Let's revisit their honeymoon.", [TemporalActionType.NAVIGATE]),
        ("What happened before their wedding?", [TemporalActionType.QUERY_HISTORY]),
        (
            "At their wedding, Alice was still a student.",
            [TemporalActionType.INSERT_HISTORICAL_FACT],
        ),
        ("Actually, they married earlier.", [TemporalActionType.CORRECT_FACT]),
        (
            "Go back to their honeymoon, and establish that Alice was still a student then.",
            [TemporalActionType.NAVIGATE, TemporalActionType.ASSERT_FACT],
        ),
    ]

    async def classify_all():
        return [
            await service.plan_temporal_actions(
                message=message,
                context="Kim is spouse of Jim.",
                timeline_summary=timeline_summary,
            )
            for message, _expected in cases
        ]

    plans = asyncio.run(classify_all())
    assert [
        [action.action_type for action in plan.actions] for plan in plans
    ] == [expected for _message, expected in cases]
