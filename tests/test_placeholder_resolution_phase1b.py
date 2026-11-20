import asyncio
from uuid import UUID

from graph.resolver import PersonResolver
from models.application import GraphApplyResult
from models.character import Character
from models.enums import FamilyRelation, PairwiseOrder, RelativeOrder, Sex
from models.extraction import (
    AttributeExtractionResult,
    ExtractedAttribute,
    ExtractedChildCount,
    ExtractedChildNaming,
    ExtractedChildReference,
    ExtractedEquivalence,
    ExtractedFamilyRelation,
    ExtractedPersonEnrichment,
    FamilyExtractionResult,
)
from models.relationship import FamilyEdge
from pipeline.applier import GraphApplier
from pipeline.orchestrator import ChatPipeline
from tests.fakes import FakeGraphStore, FakeTimeline


def _resolver(store):
    counter = 800

    def uuid_factory():
        nonlocal counter
        counter += 1
        return UUID(f"80000000-0000-0000-0000-{counter:012d}")

    return PersonResolver(store, uuid_factory=uuid_factory)


def _applier():
    store = FakeGraphStore()
    return store, GraphApplier(store, FakeTimeline(), _resolver(store))


def _children(store, parent_name="Alice"):
    parent_id = next(
        person_id for person_id, person in store.people.items()
        if person["name"] == parent_name
    )
    child_ids = {
        target for source, target, relation in store.family_edges
        if source == parent_id and relation == "parent_of"
    }
    return [store.people[person_id] for person_id in child_ids]


def test_three_unnamed_children_have_distinct_ids_and_references_do_not_duplicate():
    async def scenario():
        store, applier = _applier()
        group = FamilyExtractionResult(child_counts=[ExtractedChildCount(
            parents=["Alice"], count=3
        )])
        await applier.apply_family(group)
        before = {person["person_id"] for person in _children(store)}
        assert len(before) == 3
        await applier.apply_family(group)
        assert {person["person_id"] for person in _children(store)} == before

    asyncio.run(scenario())


def test_incremental_sex_order_name_and_age_enrichment_keeps_three_children():
    async def scenario():
        store, applier = _applier()
        await applier.apply_family(FamilyExtractionResult(child_counts=[
            ExtractedChildCount(parents=["Alice", "Bob"], count=3)
        ]))
        await applier.apply_family(FamilyExtractionResult(person_enrichments=[
            ExtractedPersonEnrichment(
                parents=["Alice", "Bob"], sex=Sex.MALE,
                sibling_position=RelativeOrder.ELDEST,
                description="Their oldest is a boy",
            )
        ]))
        await applier.apply_family(FamilyExtractionResult(person_enrichments=[
            ExtractedPersonEnrichment(
                parents=["Alice", "Bob"], sex=Sex.FEMALE,
                sibling_position=RelativeOrder.YOUNGEST,
                description="Their youngest is a girl",
            )
        ]))
        youngest = next(
            child for child in _children(store)
            if child["sibling_position"] == RelativeOrder.YOUNGEST.value
        )
        youngest_id = youngest["person_id"]
        named = await applier.apply_family(FamilyExtractionResult(child_namings=[
            ExtractedChildNaming(
                parent="Alice", child_name="Emma", sex=Sex.FEMALE,
                sex_position=RelativeOrder.YOUNGEST,
            )
        ]))
        assert named.applied
        assert store.people[youngest_id]["name"] == "Emma"
        await applier.apply_attributes(AttributeExtractionResult(attributes=[
            ExtractedAttribute(person="Emma", key="age", value="5")
        ]))
        assert store.attributes[youngest_id]["age"] == "5"
        assert len(_children(store)) == 3

    asyncio.run(scenario())


def test_absolute_order_and_youngest_daughter_are_distinct_from_youngest_child():
    async def scenario():
        store, applier = _applier()
        await applier.apply_family(FamilyExtractionResult(child_counts=[
            ExtractedChildCount(
                parents=["Alice"], count=3,
                children=[
                    ExtractedChildReference(sex=Sex.FEMALE, birth_order=1),
                    ExtractedChildReference(sex=Sex.FEMALE, birth_order=2),
                    ExtractedChildReference(
                        sex=Sex.MALE, birth_order=3,
                        sibling_position=RelativeOrder.YOUNGEST,
                    ),
                ],
            )
        ]))
        result = await applier.apply_family(FamilyExtractionResult(child_namings=[
            ExtractedChildNaming(
                parent="Alice", child_name="Emma", sex=Sex.FEMALE,
                sex_position=RelativeOrder.YOUNGEST,
            )
        ]))
        emma = next(person for person in store.people.values()
                    if person["name"] == "Emma")
        assert result.applied
        assert emma["birth_order"] == 2
        youngest_child = next(child for child in _children(store)
                              if child["birth_order"] == 3)
        assert youngest_child["sex"] == Sex.MALE.value

    asyncio.run(scenario())


def test_sex_distribution_does_not_assign_birth_order():
    async def scenario():
        store, applier = _applier()
        await applier.apply_family(FamilyExtractionResult(child_counts=[
            ExtractedChildCount(
                parents=["Alice"], count=3,
                children=[
                    ExtractedChildReference(sex=Sex.FEMALE),
                    ExtractedChildReference(sex=Sex.FEMALE),
                    ExtractedChildReference(sex=Sex.MALE),
                ],
            )
        ]))
        assert all(child["birth_order"] is None for child in _children(store))

    asyncio.run(scenario())


def test_unnamed_spouse_can_be_named_and_nickname_reuses_uuid():
    async def scenario():
        store, applier = _applier()
        await applier.apply_family(FamilyExtractionResult(relationships=[
            ExtractedFamilyRelation(
                person1="Alice", person2=None,
                person2_sex=Sex.MALE,
                relation=FamilyRelation.SPOUSE_OF,
            )
        ]))
        spouse_id = next(person_id for person_id, person in store.people.items()
                         if person["name"] is None)
        await applier.apply_family(FamilyExtractionResult(relationships=[
            ExtractedFamilyRelation(
                person1="Alice", person2="James",
                person2_sex=Sex.MALE,
                relation=FamilyRelation.SPOUSE_OF,
            )
        ]))
        assert store.people[spouse_id]["name"] == "James"
        await applier.apply_attributes(AttributeExtractionResult(attributes=[
            ExtractedAttribute(person="James", key="nickname", value="Jim")
        ]))
        assert store.people[spouse_id]["name"] == "James"
        assert "Jim" in store.people[spouse_id]["aliases"]
        assert len(store.people) == 2

    asyncio.run(scenario())


def test_new_parent_is_attached_to_the_existing_child_group():
    async def scenario():
        store, applier = _applier()
        await applier.apply_family(FamilyExtractionResult(child_counts=[
            ExtractedChildCount(
                parents=["Alice"], count=2,
                children=[
                    ExtractedChildReference(sex=Sex.FEMALE),
                    ExtractedChildReference(sex=Sex.FEMALE),
                ],
            )
        ]))
        before = {child["person_id"] for child in _children(store)}
        result = await applier.apply_family(FamilyExtractionResult(child_counts=[
            ExtractedChildCount(
                parents=["Alice", "Bob"], count=2,
                children=[
                    ExtractedChildReference(sex=Sex.FEMALE),
                    ExtractedChildReference(sex=Sex.FEMALE),
                ],
            )
        ]))
        assert not result.ambiguous
        assert {child["person_id"] for child in _children(store, "Bob")} == before
        assert len(store.people) == 4

    asyncio.run(scenario())


def test_named_and_unnamed_children_share_total_count_and_correction_is_safe():
    async def scenario():
        store, applier = _applier()
        await applier.apply_family(FamilyExtractionResult(child_counts=[
            ExtractedChildCount(parents=["Alice"], count=3)
        ]))
        first_id = _children(store)[0]["person_id"]
        await applier.apply_family(FamilyExtractionResult(child_namings=[
            ExtractedChildNaming(
                parent="Alice", child_name="Emma",
                existing_person_ref=f"person:{first_id}",
            )
        ]))
        before = set(store.people)
        await applier.apply_family(FamilyExtractionResult(child_counts=[
            ExtractedChildCount(parents=["Alice"], count=3)
        ]))
        correction = await applier.apply_family(FamilyExtractionResult(child_counts=[
            ExtractedChildCount(parents=["Alice"], count=2)
        ]))
        assert set(store.people) == before
        assert correction.ambiguous

    asyncio.run(scenario())


def test_ambiguous_daughter_naming_and_conflicting_evidence_do_not_mutate():
    async def scenario():
        store, applier = _applier()
        await applier.apply_family(FamilyExtractionResult(child_counts=[
            ExtractedChildCount(
                parents=["Alice"], count=2,
                children=[
                    ExtractedChildReference(sex=Sex.FEMALE),
                    ExtractedChildReference(sex=Sex.FEMALE),
                ],
            )
        ]))
        before = {child["person_id"] for child in _children(store)}
        ambiguous = await applier.apply_family(FamilyExtractionResult(child_namings=[
            ExtractedChildNaming(parent="Alice", child_name="Emma", sex=Sex.FEMALE)
        ]))
        assert ambiguous.ambiguous
        assert {child["person_id"] for child in _children(store)} == before
        assert not any(child["name"] for child in _children(store))

        daughter_id = next(iter(before))
        await store.update_person_clues(daughter_id, Sex.FEMALE)
        conflict = await applier.apply_family(FamilyExtractionResult(
            person_enrichments=[ExtractedPersonEnrichment(
                existing_person_ref=f"person:{daughter_id}", sex=Sex.MALE
            )]
        ))
        assert conflict.skipped
        assert store.people[daughter_id]["sex"] == Sex.FEMALE.value

    asyncio.run(scenario())


def test_same_name_people_stay_distinct_and_equivalence_is_only_proposed():
    async def scenario():
        store, applier = _applier()
        result = await applier.apply_attributes(AttributeExtractionResult(attributes=[
            ExtractedAttribute(
                person="Alex", person_reference_id="alex1",
                key="occupation", value="pilot",
            ),
            ExtractedAttribute(
                person="Alex", person_reference_id="alex2",
                person_is_distinct=True,
                person_distinct_evidence="another Alex",
                key="occupation", value="baker",
            ),
        ]), message="Alex is a pilot and another Alex is a baker.")
        assert not result.ambiguous
        alex_ids = [person_id for person_id, person in store.people.items()
                    if person["name"] == "Alex"]
        assert len(alex_ids) == 2
        proposal = await applier.apply_family(FamilyExtractionResult(equivalences=[
            ExtractedEquivalence(
                person1_existing_ref=f"person:{alex_ids[0]}",
                person2_existing_ref=f"person:{alex_ids[1]}",
                evidence="they are the same Alex",
            )
        ]))
        assert proposal.merge_proposals
        assert len(store.people) == 2

    asyncio.run(scenario())


def test_consolidation_preserves_edges_attributes_temporal_data_and_is_idempotent():
    async def scenario():
        store = FakeGraphStore()
        keep = await store.add_character(Character(
            person_id="81000000-0000-0000-0000-000000000001",
            name=None, sex=Sex.FEMALE, exists_from=4,
        ))
        duplicate = await store.add_character(Character(
            person_id="81000000-0000-0000-0000-000000000002",
            name="Emma", sex=Sex.FEMALE, exists_from=7,
        ))
        parent = await store.add_character(Character(
            person_id="81000000-0000-0000-0000-000000000003", name="Alice"
        ))
        friend = await store.add_character(Character(
            person_id="81000000-0000-0000-0000-000000000004", name="Maya"
        ))
        await store.add_family_edge(FamilyEdge(
            source_id=parent, target_id=duplicate,
            relation=FamilyRelation.PARENT_OF, valid_from=2,
        ))
        store.social_edges.add((duplicate, friend, "friends_with"))
        store.attributes[duplicate]["age"] = "5"
        assert await store.consolidate_persons(keep, duplicate) == keep
        assert await store.consolidate_persons(keep, duplicate) == keep
        assert store.people[keep]["name"] == "Emma"
        assert store.people[keep]["exists_from"] == 4
        assert (parent, keep, "parent_of") in store.family_edges
        assert (keep, friend, "friends_with") in store.social_edges
        assert store.attributes[keep]["age"] == "5"

    asyncio.run(scenario())


def test_concurrent_resolution_does_not_duplicate_and_rejection_has_no_timeline_event():
    class RacingStore(FakeGraphStore):
        async def find_person_candidates(self, name):
            await asyncio.sleep(0.01)
            return await super().find_person_candidates(name)

    class Timeline:
        def __init__(self):
            self.calls = []

        async def record_event(self, *args):
            self.calls.append(args)

    async def scenario():
        store = RacingStore()
        applier = GraphApplier(store, FakeTimeline(), _resolver(store))
        extraction = AttributeExtractionResult(attributes=[
            ExtractedAttribute(person="Alice", key="occupation", value="pilot")
        ])
        await asyncio.gather(
            applier.apply_attributes(extraction, story_id="story"),
            applier.apply_attributes(extraction, story_id="story"),
        )
        assert [person["name"] for person in store.people.values()] == ["Alice"]

        pipeline = ChatPipeline.__new__(ChatPipeline)
        pipeline._timeline = Timeline()
        rejected = GraphApplyResult(ambiguous=[])
        await pipeline._record_applied_timeline(rejected, "rejected")
        assert pipeline._timeline.calls == []

    asyncio.run(scenario())


def test_invalid_internal_reference_is_rejected_without_creating_a_person():
    async def scenario():
        store, applier = _applier()
        result = await applier.apply_attributes(AttributeExtractionResult(attributes=[
            ExtractedAttribute(
                person=None,
                existing_person_ref="person:not-a-uuid",
                key="age",
                value="5",
            )
        ]))
        assert result.skipped
        assert "UUID" in result.skipped[0].reason
        assert not store.people

    asyncio.run(scenario())


def test_older_brother_uses_pairwise_order_without_inventing_birth_order():
    async def scenario():
        store, applier = _applier()
        await applier.apply_family(FamilyExtractionResult(relationships=[
            ExtractedFamilyRelation(
                person1="Alice", person2=None,
                person2_sex=Sex.MALE,
                relation=FamilyRelation.SIBLING_OF,
            )
        ]))
        brother_id = next(
            person_id for person_id, person in store.people.items()
            if person["name"] is None
        )
        result = await applier.apply_family(FamilyExtractionResult(
            person_enrichments=[ExtractedPersonEnrichment(
                subject_name=None,
                sex=Sex.MALE,
                relative_order=PairwiseOrder.OLDER,
                relative_to_name="Alice",
                description="Alice's older brother",
            )]
        ))
        alice_id = next(person_id for person_id, person in store.people.items()
                        if person["name"] == "Alice")
        assert result.applied
        assert (brother_id, alice_id) in store.sibling_order_edges
        assert store.people[brother_id]["birth_order"] is None

        await applier.apply_family(FamilyExtractionResult(relationships=[
            ExtractedFamilyRelation(
                person1="Alice", person2="James",
                person2_sex=Sex.MALE,
                relation=FamilyRelation.SIBLING_OF,
            )
        ]))
        assert store.people[brother_id]["name"] == "James"
        assert len(store.people) == 2

    asyncio.run(scenario())


def test_message_local_reference_guide_is_reused_across_extractors():
    family = FamilyExtractionResult(relationships=[ExtractedFamilyRelation(
        person1="Alice", person2="Bob",
        person1_reference_id="person_1",
        person2_reference_id="person_2",
        relation=FamilyRelation.SPOUSE_OF,
    )])
    entries = ChatPipeline._message_reference_guide(family)
    context = ChatPipeline._with_reference_guide("story", entries)
    assert "person_1=Alice" in context
    assert "person_2=Bob" in context
    assert "reuse these exactly" in context
