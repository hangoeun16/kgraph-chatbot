import asyncio
from uuid import UUID

import pytest
from pydantic import ValidationError

from graph import queries
from graph.resolver import PersonResolver
from graph.store import GraphMutationError, GraphStore
from models.character import Character
from models.enums import FamilyRelation, Sex
from models.extraction import (
    AttributeExtractionResult,
    ExtractedAttribute,
    ExtractedFamilyRelation,
    ExtractedChildCount,
    ExtractedChildNaming,
    ExtractedChildReference,
    ExtractedRename,
    FamilyExtractionResult,
    SocialExtractionResult,
)
from models.relationship import FamilyEdge
from pipeline.applier import GraphApplier
from pipeline.orchestrator import ChatPipeline
from tests.fakes import FakeGraphStore, FakeTimeline


def _resolver(store):
    counter = 500

    def uuid_factory():
        nonlocal counter
        counter += 1
        return UUID(f"50000000-0000-0000-0000-{counter:012d}")

    return PersonResolver(store, uuid_factory=uuid_factory)


def test_distinct_same_name_people_flow_through_message_local_references():
    async def scenario():
        store = FakeGraphStore()
        applier = GraphApplier(store, FakeTimeline(), _resolver(store))
        result = await applier.apply_all(
            FamilyExtractionResult(),
            AttributeExtractionResult(attributes=[
                ExtractedAttribute(
                    person="Alex", person_reference_id="alex_1",
                    key="occupation", value="pilot",
                ),
                ExtractedAttribute(
                    person="Alex", person_reference_id="alex_2",
                    person_is_distinct=True,
                    person_distinct_evidence="another Alex",
                    key="occupation", value="baker",
                ),
            ]),
            SocialExtractionResult(),
            message="Alex is a pilot and another Alex is a baker.",
        )
        alex_ids = [pid for pid, person in store.people.items()
                    if person["name"] == "Alex"]
        assert len(alex_ids) == 2
        assert {store.attributes[pid]["occupation"] for pid in alex_ids} == {
            "pilot", "baker"
        }
        assert not result.ambiguous

    asyncio.run(scenario())


def test_unverified_llm_distinct_claim_does_not_block_normal_identity_resolution():
    async def scenario():
        store = FakeGraphStore()
        applier = GraphApplier(store, FakeTimeline(), _resolver(store))
        first = await applier.apply_attributes(
            AttributeExtractionResult(attributes=[ExtractedAttribute(
                person="Alex", person_reference_id="alex_1",
                key="occupation", value="pilot",
            )]), message="Alex is a pilot.",
        )
        assert first.applied
        alex_id = next(iter(store.people))
        second = await applier.apply_attributes(
            AttributeExtractionResult(attributes=[ExtractedAttribute(
                person="Alex", person_reference_id="alex_2",
                person_is_distinct=True,
                person_distinct_evidence="another Alex",
                key="occupation", value="baker",
            )]), message="Alex is a baker.",
        )
        assert second.applied
        assert not second.skipped
        assert list(store.people) == [alex_id]
        assert store.attributes[alex_id]["occupation"] == "baker"

    asyncio.run(scenario())


def test_bare_unsubstantiated_distinct_flags_do_not_drop_relationship():
    async def scenario():
        store = FakeGraphStore()
        applier = GraphApplier(store, FakeTimeline(), _resolver(store))
        result = await applier.apply_family(FamilyExtractionResult(
            relationships=[ExtractedFamilyRelation(
                person1="Linda",
                person2="Jake",
                relation=FamilyRelation.SPOUSE_OF,
                person1_reference_id="person_1",
                person2_reference_id="person_2",
                person1_is_distinct=True,
                person2_is_distinct=True,
            )]
        ), message="linda and jake is married")

        assert len(store.people) == 2
        assert len(store.family_edges) == 1
        assert next(iter(store.family_edges))[2] == "spouse_of"
        assert not result.skipped

    asyncio.run(scenario())


def test_named_spouse_relationship_suppresses_redundant_marital_attributes():
    async def scenario():
        store = FakeGraphStore()
        applier = GraphApplier(store, FakeTimeline(), _resolver(store))
        result = await applier.apply_all(
            FamilyExtractionResult(relationships=[ExtractedFamilyRelation(
                person1="Linda",
                person2="Jake",
                relation=FamilyRelation.SPOUSE_OF,
                person1_reference_id="person_1",
                person2_reference_id="person_2",
            )]),
            AttributeExtractionResult(attributes=[
                ExtractedAttribute(
                    person="Linda", person_reference_id="person_1",
                    key="marital_status", value="married",
                ),
                ExtractedAttribute(
                    person="Jake", person_reference_id="person_2",
                    key="marital status", value="married",
                ),
            ]),
            SocialExtractionResult(),
            message="Linda and Jake are married.",
        )

        assert len(store.family_edges) == 1
        assert not any(store.attributes.values())
        assert [operation.kind for operation in result.applied] == [
            "family_relationship"
        ]

    asyncio.run(scenario())


def test_family_role_sex_suppresses_redundant_attribute_extraction():
    async def scenario():
        store = FakeGraphStore()
        applier = GraphApplier(store, FakeTimeline(), _resolver(store))
        result = await applier.apply_all(
            FamilyExtractionResult(relationships=[ExtractedFamilyRelation(
                person1="Kim", person2="Bob",
                relation=FamilyRelation.CHILD_OF,
                person1_sex=Sex.MALE,
                person1_reference_id="family_person_1",
                person2_reference_id="family_person_2",
            )]),
            AttributeExtractionResult(attributes=[ExtractedAttribute(
                person="Kim", person_reference_id="person:copied-context-ref",
                key="sex", value="male", sex=Sex.MALE,
                parent_names=["Bob"],
            )]),
            SocialExtractionResult(),
            message="Kim is Bob's son.",
        )

        kim = next(
            person for person in store.people.values()
            if person["name"] == "Kim"
        )
        assert kim["sex"] == Sex.MALE.value
        assert [operation.kind for operation in result.applied] == [
            "family_relationship"
        ]
        assert not result.skipped and not result.ambiguous

    asyncio.run(scenario())


def test_unspecified_partner_marital_status_remains_an_attribute():
    async def scenario():
        store = FakeGraphStore()
        applier = GraphApplier(store, FakeTimeline(), _resolver(store))
        await applier.apply_all(
            FamilyExtractionResult(),
            AttributeExtractionResult(attributes=[ExtractedAttribute(
                person="Linda", person_reference_id="person_1",
                key="marital_status", value="married",
            )]),
            SocialExtractionResult(),
            message="Linda is married.",
        )

        assert not store.family_edges
        person_id = next(iter(store.people))
        assert store.attributes[person_id]["marital_status"] == "married"

    asyncio.run(scenario())


def test_family_relationship_key_is_never_persisted_as_an_attribute():
    async def scenario():
        store = FakeGraphStore()
        applier = GraphApplier(store, FakeTimeline(), _resolver(store))
        result = await applier.apply_all(
            FamilyExtractionResult(),
            AttributeExtractionResult(attributes=[ExtractedAttribute(
                person="Kim", person_reference_id="person_1",
                key="grandparent_of", value="Jin",
            )]),
            SocialExtractionResult(),
            message="Kim is Jin's grandmother.",
        )

        assert not store.people
        assert not store.attributes
        assert not result.applied

    asyncio.run(scenario())


def test_message_local_reference_collision_is_rejected_not_misapplied():
    async def scenario():
        store = FakeGraphStore()
        applier = GraphApplier(store, FakeTimeline(), _resolver(store))
        result = await applier.apply_all(
            FamilyExtractionResult(),
            AttributeExtractionResult(attributes=[
                ExtractedAttribute(
                    person="Alice", person_reference_id="person_1",
                    key="occupation", value="pilot",
                ),
                ExtractedAttribute(
                    person="Bob", person_reference_id="person_1",
                    key="occupation", value="baker",
                ),
            ]),
            SocialExtractionResult(),
            message="Alice is a pilot and Bob is a baker.",
        )
        assert [p["name"] for p in store.people.values()] == ["Alice"]
        assert result.skipped[0].reason.endswith("assigned to different names")

    asyncio.run(scenario())


def test_symmetric_legacy_orientation_is_reused_without_duplicate():
    async def scenario():
        store = FakeGraphStore()
        first = "50000000-0000-0000-0000-000000000001"
        second = "50000000-0000-0000-0000-000000000002"
        await store.add_character(Character(person_id=first, name="Alice"))
        await store.add_character(Character(person_id=second, name="Bob"))
        # Simulate the opposite direction left by legacy name canonicalization.
        store.family_edges.add((second, first, "spouse_of"))
        await store.add_family_edge(FamilyEdge(
            source_id=first, target_id=second,
            relation=FamilyRelation.SPOUSE_OF, valid_from=9,
        ))
        assert store.family_edges == {(second, first, "spouse_of")}

    asyncio.run(scenario())


def test_child_group_reconciles_known_son_before_creating_daughters():
    async def scenario():
        store = FakeGraphStore()
        applier = GraphApplier(store, FakeTimeline(), _resolver(store))
        await applier.apply_family(FamilyExtractionResult(child_counts=[
            ExtractedChildCount(
                parents=["Alice", "Bob"], count=1,
                children=[ExtractedChildReference(sex=Sex.MALE)],
            )
        ]))
        original_son = next(pid for pid, p in store.people.items()
                            if p["sex"] == Sex.MALE.value)
        result = await applier.apply_family(FamilyExtractionResult(child_counts=[
            ExtractedChildCount(
                parents=["Alice", "Bob"], count=3,
                children=[
                    ExtractedChildReference(sex=Sex.FEMALE),
                    ExtractedChildReference(sex=Sex.FEMALE),
                    ExtractedChildReference(sex=Sex.MALE),
                ],
            )
        ]))
        children = [p for pid, p in store.people.items()
                    if pid not in {
                        next(i for i, x in store.people.items() if x["name"] == "Alice"),
                        next(i for i, x in store.people.items() if x["name"] == "Bob"),
                    }]
        assert store.people[original_son]["sex"] == Sex.MALE.value
        assert sorted(p["sex"] for p in children) == ["female", "female", "male"]
        assert not result.ambiguous

    asyncio.run(scenario())


def test_child_group_counts_named_existing_children_without_duplication():
    async def scenario():
        store = FakeGraphStore()
        applier = GraphApplier(store, FakeTimeline(), _resolver(store))
        await applier.apply_family(FamilyExtractionResult(child_counts=[
            ExtractedChildCount(
                parents=["Alice"], count=1,
                children=[ExtractedChildReference(sex=Sex.FEMALE)],
            )
        ]))
        await applier.apply_family(FamilyExtractionResult(child_namings=[
            ExtractedChildNaming(
                parent="Alice", child_name="Emma", sex=Sex.FEMALE
            )
        ]))
        before = set(store.people)
        result = await applier.apply_family(FamilyExtractionResult(child_counts=[
            ExtractedChildCount(
                parents=["Alice"], count=1,
                children=[ExtractedChildReference(sex=Sex.FEMALE)],
            )
        ]))
        assert set(store.people) == before
        assert not result.applied

    asyncio.run(scenario())


def test_concurrent_new_person_resolution_is_story_serialized():
    class RacingStore(FakeGraphStore):
        async def find_person_candidates(self, name):
            await asyncio.sleep(0.01)
            return await super().find_person_candidates(name)

    async def scenario():
        store = RacingStore()
        applier = GraphApplier(store, FakeTimeline(), _resolver(store))
        extracted = AttributeExtractionResult(attributes=[
            ExtractedAttribute(person="Alice", key="occupation", value="pilot")
        ])
        await asyncio.gather(
            applier.apply_attributes(extracted, story_id="story-1"),
            applier.apply_attributes(extracted, story_id="story-1"),
        )
        assert [p["name"] for p in store.people.values()] == ["Alice"]

    asyncio.run(scenario())


def test_general_rename_preserves_id_relationships_and_sex():
    async def scenario():
        store = FakeGraphStore()
        applier = GraphApplier(store, FakeTimeline(), _resolver(store))
        await applier.apply_family(FamilyExtractionResult(relationships=[]))
        await applier.apply_attributes(AttributeExtractionResult(attributes=[
            ExtractedAttribute(person="Emma", key="sex", value="female")
        ]))
        emma_id = next(iter(store.people))
        parent_id = await store.add_character(Character(
            person_id="50000000-0000-0000-0000-000000009999", name="Alice"
        ))
        await store.add_family_edge(FamilyEdge(
            source_id=parent_id, target_id=emma_id,
            relation=FamilyRelation.PARENT_OF,
        ))
        result = await applier.apply_family(FamilyExtractionResult(renames=[
            ExtractedRename(existing_name="Emma", new_name="Sophia")
        ]), message="Emma is now called Sophia.")
        assert store.people[emma_id]["name"] == "Sophia"
        assert store.people[emma_id]["sex"] == Sex.FEMALE.value
        assert (parent_id, emma_id, "parent_of") in store.family_edges
        assert result.applied[0].person_ids == [emma_id]

    asyncio.run(scenario())


def test_no_timeline_event_for_entirely_rejected_application():
    class Timeline:
        def __init__(self):
            self.calls = []

        async def record_event(self, *args):
            self.calls.append(args)

    async def scenario():
        store = FakeGraphStore()
        applier = GraphApplier(store, FakeTimeline(), _resolver(store))
        await applier.apply_family(FamilyExtractionResult(child_counts=[
            ExtractedChildCount(
                parents=["Alice"], count=2,
                children=[
                    ExtractedChildReference(sex=Sex.FEMALE),
                    ExtractedChildReference(sex=Sex.FEMALE),
                ],
            )
        ]))
        rejected = await applier.apply_family(FamilyExtractionResult(
            child_namings=[ExtractedChildNaming(
                parent="Alice", child_name="Emma", sex=Sex.FEMALE
            )]
        ))
        assert rejected.ambiguous and not rejected.applied

        pipeline = ChatPipeline.__new__(ChatPipeline)
        pipeline._timeline = Timeline()
        await pipeline._record_applied_timeline(rejected, "name her Emma")
        assert pipeline._timeline.calls == []

    asyncio.run(scenario())


def test_legacy_names_are_rejected_and_unmatched_endpoints_fail():
    with pytest.raises(ValidationError, match="must be UUIDs"):
        FamilyEdge(source="Alice", target="Bob", relation="spouse_of")

    async def scenario():
        store = GraphStore("bolt://unused", "neo4j", "unused")

        async def run(query, **params):
            assert query == queries.CREATE_SYMMETRIC_FAMILY_EDGE
            return []

        store._run = run
        with pytest.raises(GraphMutationError, match="endpoints"):
            await store.add_family_edge(FamilyEdge(
                source_id="50000000-0000-0000-0000-000000000001",
                target_id="50000000-0000-0000-0000-000000000002",
                relation=FamilyRelation.SIBLING_OF,
            ))

    asyncio.run(scenario())
