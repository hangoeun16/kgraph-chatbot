import asyncio
from uuid import UUID

from graph.resolver import (
    PersonReference,
    PersonResolver,
    ResolutionStatus,
)
from models.enums import Sex
from tests.fakes import FakeGraphStore

UUIDS = iter(
    [
        UUID("00000000-0000-0000-0000-000000000001"),
        UUID("00000000-0000-0000-0000-000000000002"),
        UUID("00000000-0000-0000-0000-000000000003"),
        UUID("00000000-0000-0000-0000-000000000004"),
    ]
)


def test_repeated_alice_references_reuse_person_id():
    async def scenario():
        store = FakeGraphStore()
        ids = iter(
            [
                UUID("10000000-0000-0000-0000-000000000001"),
                UUID("10000000-0000-0000-0000-000000000002"),
            ]
        )
        resolver = PersonResolver(store, uuid_factory=lambda: next(ids))
        async with resolver.session() as session:
            first = await session.resolve(
                PersonReference(name="Alice"), allow_create=True
            )
            second = await session.resolve(
                PersonReference(name="Alice"), allow_create=True
            )

        assert first.person_id == second.person_id
        assert len(store.people) == 1

    asyncio.run(scenario())


def test_confirmed_distinct_people_can_share_the_name_alex():
    async def scenario():
        store = FakeGraphStore()
        resolver = PersonResolver(store, uuid_factory=lambda: next(UUIDS))
        async with resolver.session() as session:
            first = await session.resolve(
                PersonReference(name="Alex", reference_key="alex-one"),
                confirmed_new=True,
            )
            second = await session.resolve(
                PersonReference(name="Alex", reference_key="alex-two"),
                confirmed_new=True,
            )
            unresolved = await session.resolve(PersonReference(name="Alex"))

        assert first.person_id != second.person_id
        assert [p["name"] for p in store.people.values()] == ["Alex", "Alex"]

        assert unresolved.status is ResolutionStatus.AMBIGUOUS

    asyncio.run(scenario())


def test_unnamed_person_gets_uuid_and_unknown_sex_can_be_enriched():
    async def scenario():
        store = FakeGraphStore()
        resolver = PersonResolver(store, uuid_factory=lambda: next(UUIDS))
        async with resolver.session() as session:
            child = await session.resolve(
                PersonReference(name=None, is_placeholder=True),
                confirmed_new=True,
            )
        assert UUID(child.person_id)
        assert store.people[child.person_id]["name"] is None
        assert store.people[child.person_id]["sex"] == Sex.UNKNOWN.value

        async with resolver.session() as session:
            enriched = await session.resolve(
                PersonReference(name=None, sex=Sex.FEMALE),
                allow_create=False,
            )
        assert enriched.status is ResolutionStatus.NO_MATCH

        update = await store.update_person_clues(child.person_id, Sex.FEMALE)
        assert not update["sex_conflict"]
        assert store.people[child.person_id]["sex"] == Sex.FEMALE.value

    asyncio.run(scenario())


def test_conflicting_known_sex_is_not_overwritten():
    async def scenario():
        store = FakeGraphStore()
        resolver = PersonResolver(store, uuid_factory=lambda: next(UUIDS))
        async with resolver.session() as session:
            alice = await session.resolve(
                PersonReference(name="Alice", sex=Sex.FEMALE),
                confirmed_new=True,
            )
        async with resolver.session() as session:
            conflict = await session.resolve(
                PersonReference(name="Alice", sex=Sex.MALE), allow_create=True
            )
        assert conflict.status is ResolutionStatus.CONFLICT
        assert store.people[alice.person_id]["sex"] == Sex.FEMALE.value

    asyncio.run(scenario())
