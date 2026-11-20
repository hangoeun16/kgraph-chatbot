import asyncio
from uuid import UUID

from graph.resolver import PersonReference, PersonResolver
from models.enums import FamilyRelation, Sex, SocialRelation
from models.extraction import (
    AttributeExtractionResult,
    ExtractedAttribute,
    ExtractedChildCount,
    ExtractedChildNaming,
    ExtractedChildReference,
    ExtractedFamilyRelation,
    ExtractedSocialRelation,
    FamilyExtractionResult,
    SocialExtractionResult,
)
from pipeline.applier import GraphApplier
from tests.fakes import FakeGraphStore, FakeTimeline


def _resolver(store):
    counter = 100

    def uuid_factory():
        nonlocal counter
        counter += 1
        return UUID(f"20000000-0000-0000-0000-{counter:012d}")

    return PersonResolver(store, uuid_factory=uuid_factory)


def test_two_daughters_of_same_parents_remain_distinct():
    async def scenario():
        store = FakeGraphStore()
        applier = GraphApplier(store, FakeTimeline(), _resolver(store))
        result = FamilyExtractionResult(
            child_counts=[
                ExtractedChildCount(
                    parents=["Alice", "Bob"],
                    count=2,
                    children=[
                        ExtractedChildReference(sex=Sex.FEMALE),
                        ExtractedChildReference(sex=Sex.FEMALE),
                    ],
                )
            ]
        )
        await applier.apply_family(result)

        daughters = [
            p for p in store.people.values() if p["sex"] == Sex.FEMALE.value
        ]
        assert len(daughters) == 2
        assert daughters[0]["person_id"] != daughters[1]["person_id"]
        for daughter in daughters:
            parent_edges = [
                edge for edge in store.family_edges if edge[1] == daughter["person_id"]
            ]
            assert len(parent_edges) == 2

    asyncio.run(scenario())


def test_ambiguous_placeholder_naming_does_not_rename_or_duplicate():
    async def scenario():
        store = FakeGraphStore()
        resolver = _resolver(store)
        applier = GraphApplier(store, FakeTimeline(), resolver)
        await applier.apply_family(
            FamilyExtractionResult(
                child_counts=[
                    ExtractedChildCount(
                        parents=["Alice", "Bob"],
                        count=2,
                        children=[
                            ExtractedChildReference(sex=Sex.FEMALE),
                            ExtractedChildReference(sex=Sex.FEMALE),
                        ],
                    )
                ]
            )
        )
        before_ids = set(store.people)

        await applier.apply_family(
            FamilyExtractionResult(
                child_namings=[
                    ExtractedChildNaming(
                        parent="Alice", child_name="Emma", sex=Sex.FEMALE
                    )
                ]
            )
        )

        assert not store.rename_calls
        assert set(store.people) == before_ids
        assert applier.resolution_issues[0]["status"] == "ambiguous"

    asyncio.run(scenario())


def test_naming_single_placeholder_preserves_id_and_sex():
    async def scenario():
        store = FakeGraphStore()
        applier = GraphApplier(store, FakeTimeline(), _resolver(store))
        await applier.apply_family(
            FamilyExtractionResult(
                child_counts=[
                    ExtractedChildCount(
                        parents=["Alice"],
                        count=1,
                        children=[ExtractedChildReference(sex=Sex.FEMALE)],
                    )
                ]
            )
        )
        child_id = next(
            pid for pid, person in store.people.items() if person["name"] is None
        )

        await applier.apply_family(
            FamilyExtractionResult(
                child_namings=[
                    ExtractedChildNaming(
                        parent="Alice", child_name="Emma", sex=Sex.FEMALE
                    )
                ]
            )
        )
        assert store.people[child_id]["name"] == "Emma"
        assert store.people[child_id]["sex"] == Sex.FEMALE.value
        assert store.people[child_id]["placeholder"] is False

    asyncio.run(scenario())


def test_sex_attribute_is_structured_and_unknown_is_updated():
    async def scenario():
        store = FakeGraphStore()
        resolver = _resolver(store)
        applier = GraphApplier(store, FakeTimeline(), resolver)
        await applier.apply_attributes(
            AttributeExtractionResult(
                attributes=[
                    ExtractedAttribute(person="Sam", key="occupation", value="pilot")
                ]
            )
        )
        sam_id = next(iter(store.people))
        assert store.people[sam_id]["sex"] == Sex.UNKNOWN.value

        await applier.apply_attributes(
            AttributeExtractionResult(
                attributes=[
                    ExtractedAttribute(person="Sam", key="sex", value="female")
                ]
            )
        )
        assert store.people[sam_id]["sex"] == Sex.FEMALE.value
        assert "sex" not in store.attributes[sam_id]

    asyncio.run(scenario())


def test_family_and_social_edges_use_resolved_ids():
    async def scenario():
        store = FakeGraphStore()
        applier = GraphApplier(store, FakeTimeline(), _resolver(store))
        await applier.apply_all(
            FamilyExtractionResult(
                relationships=[
                    ExtractedFamilyRelation(
                        person1="Alice",
                        person2="Bob",
                        relation=FamilyRelation.SPOUSE_OF,
                    )
                ]
            ),
            AttributeExtractionResult(),
            SocialExtractionResult(
                relationships=[
                    ExtractedSocialRelation(
                        person="Alice",
                        relation=SocialRelation.FRIENDS_WITH,
                        target="Carol",
                        target_is_person=True,
                    )
                ]
            ),
        )
        by_name = {p["name"]: pid for pid, p in store.people.items()}
        assert any(
            {edge[0], edge[1]} == {by_name["Alice"], by_name["Bob"]}
            for edge in store.family_edges
        )
        assert (by_name["Alice"], by_name["Carol"], "friends_with") in store.social_edges

    asyncio.run(scenario())


def test_new_co_parent_relationship_does_not_duplicate_named_child():
    async def scenario():
        store = FakeGraphStore()
        applier = GraphApplier(store, FakeTimeline(), _resolver(store))
        await applier.apply_family(
            FamilyExtractionResult(
                relationships=[
                    ExtractedFamilyRelation(
                        person1="Alice",
                        person2="Emma",
                        relation=FamilyRelation.PARENT_OF,
                    )
                ]
            )
        )
        emma_id = next(
            pid for pid, person in store.people.items() if person["name"] == "Emma"
        )
        await applier.apply_family(
            FamilyExtractionResult(
                relationships=[
                    ExtractedFamilyRelation(
                        person1="Bob",
                        person2="Emma",
                        relation=FamilyRelation.PARENT_OF,
                    )
                ]
            )
        )
        assert [p["name"] for p in store.people.values()].count("Emma") == 1
        parent_edges = [edge for edge in store.family_edges if edge[1] == emma_id]
        assert len(parent_edges) == 2

    asyncio.run(scenario())


def test_rename_preserves_person_id_relationships_and_alias_lookup():
    async def scenario():
        store = FakeGraphStore()
        resolver = _resolver(store)
        async with resolver.session() as session:
            emma = await session.resolve(
                PersonReference(name="Emma"), confirmed_new=True
            )
            parent = await session.resolve(
                PersonReference(name="Alice"), confirmed_new=True
            )
        from models.relationship import FamilyEdge

        await store.add_family_edge(
            FamilyEdge(
                source_id=parent.person_id,
                target_id=emma.person_id,
                relation=FamilyRelation.PARENT_OF,
            )
        )
        await store.rename_person(emma.person_id, "Sophia")

        assert store.people[emma.person_id]["name"] == "Sophia"
        assert any(edge[1] == emma.person_id for edge in store.family_edges)
        old_alias_match = await store.find_person_candidates("Emma")
        assert old_alias_match[0]["person_id"] == emma.person_id

    asyncio.run(scenario())
