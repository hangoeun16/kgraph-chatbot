"""Real Neo4j verification for the Phase 2-V3 Character Map read model."""

import asyncio
import os
from uuid import uuid4

import pytest

from graph.store import GraphMutationError, GraphStore
from graph.temporal import TimelineManager
from models.character import Character
from models.enums import RelationshipOperation

pytestmark = pytest.mark.skipif(
    not os.getenv("NEO4J_TEST_URI") or not os.getenv("NEO4J_TEST_PASSWORD"),
    reason="Use a dedicated disposable Neo4j with NEO4J_TEST_* credentials",
)


def _store():
    return GraphStore(
        os.environ["NEO4J_TEST_URI"],
        os.getenv("NEO4J_TEST_USER", "neo4j"),
        os.environ["NEO4J_TEST_PASSWORD"],
    )


async def _cleanup(store, story_id, person_ids=()):
    await store._run(
        "MATCH (version:RelationshipVersion {story_id: $story_id}) "
        "DETACH DELETE version",
        story_id=story_id,
    )
    await store._run(
        "MATCH (event:TimelineEvent {story_id: $story_id}) DETACH DELETE event",
        story_id=story_id,
    )
    await store._run(
        "MATCH (state:TimelineState {story_id: $story_id}) DETACH DELETE state",
        story_id=story_id,
    )
    if person_ids:
        await store._run(
            "MATCH (person:Person) WHERE person.person_id IN $ids "
            "DETACH DELETE person",
            ids=list(person_ids),
        )


async def _append(
    store,
    story_id,
    source_id,
    target_id,
    relation_type,
    order,
    *,
    category="family",
    operation=RelationshipOperation.ADD,
    **kwargs,
):
    return await store.mutate_relationship_version(
        source_id,
        story_id=story_id,
        target_ref=target_id,
        target_kind="person",
        relation_type=relation_type,
        relation_category=category,
        operation=operation,
        append_event_id=str(uuid4()),
        expected_fact_order=order,
        event_description=f"{operation.value} {relation_type}",
        **kwargs,
    )


def test_real_character_map_components_standalones_and_social_exclusion():
    async def scenario():
        store, story = _store(), f"phase2v3-{uuid4().hex}"
        alice, bob, casey, dana, standalone = (str(uuid4()) for _ in range(5))
        people = (alice, bob, casey, dana, standalone)
        await store.connect()
        try:
            await store.migrate_relationship_versions(story)
            for person_id, name in zip(
                people, ("Alice", "Bob", "Casey", "Dana", "Standalone")
            ):
                await store.add_character(
                    Character(person_id=person_id, name=name), story
                )
            first = await _append(
                store, story, alice, bob, "spouse_of", 1
            )
            await store.mutate_relationship_version(
                casey,
                story_id=story,
                target_ref=dana,
                target_kind="person",
                relation_type="sibling_of",
                relation_category="family",
                operation=RelationshipOperation.ADD,
                event_id=first["event"]["event_id"],
            )
            before_social = await store.get_character_map_snapshot(story)
            await store.mutate_relationship_version(
                bob,
                story_id=story,
                target_ref=casey,
                target_kind="person",
                relation_type="friends_with",
                relation_category="social",
                operation=RelationshipOperation.ADD,
                event_id=first["event"]["event_id"],
            )
            after_social = await store.get_character_map_snapshot(story)

            # Component order is deterministic by permanent UUID, while these UUIDs
            # are randomized per run. Membership, not creation order, is semantic.
            assert {
                frozenset(group["person_ids"])
                for group in after_social["family_components"]
            } == {frozenset({alice, bob}), frozenset({casey, dana})}
            assert after_social["standalone_person_ids"] == [standalone]
            assert len(after_social["family_relationships"]) == 2
            assert after_social["state_revision"] == before_social["state_revision"]
            assert after_social == await store.get_character_map_snapshot(story)
        finally:
            await _cleanup(store, story, people)
            await store.close()

    asyncio.run(scenario())


def test_real_historical_visibility_exclusive_end_and_uuid_restoration():
    async def scenario():
        store, story = _store(), f"phase2v3-{uuid4().hex}"
        alice, bob, child = (str(uuid4()) for _ in range(3))
        await store.connect()
        try:
            await store.migrate_relationship_versions(story)
            await store.add_character(
                Character(person_id=alice, name="Alice"), story
            )
            await store.add_character(
                Character(person_id=bob, name="Bob"), story
            )
            await store.add_character(Character(
                person_id=child, name="Child", exists_from=2
            ), story)
            marriage = await _append(
                store, story, alice, bob, "spouse_of", 1
            )
            parenthood = await _append(
                store, story, alice, child, "parent_of", 2
            )
            timeline = TimelineManager(store, story)
            await timeline.load()
            event_a = timeline.validate_event_reference(
                marriage["event"]["event_id"]
            )
            event_b = timeline.validate_event_reference(
                parenthood["event"]["event_id"]
            )
            await timeline.navigate_to_event(event_a.event_id)
            historical = await store.get_character_map_snapshot(story)
            assert {person["person_id"] for person in historical["persons"]} == {
                alice, bob
            }
            await timeline.navigate_to_event(event_b.event_id)
            forward = await store.get_character_map_snapshot(story)
            assert {person["person_id"] for person in forward["persons"]} == {
                alice, bob, child
            }

            inserted = await timeline.insert_event(
                "Divorce",
                after_event_id=event_a.event_id,
                before_event_id=event_b.event_id,
            )
            await store.mutate_relationship_version(
                alice,
                story_id=story,
                target_ref=bob,
                target_kind="person",
                relation_type="spouse_of",
                relation_category="family",
                operation=RelationshipOperation.END,
                event_id=inserted.event_id,
                target_relationship_id=marriage["version"]["relationship_id"],
            )
            at_end = await store.get_character_map_snapshot(story)
            assert at_end["family_relationships"] == []
            assert set(at_end["standalone_person_ids"]) == {alice, bob}
            assert any(
                warning["code"] == "legacy_person_existence_boundary"
                for warning in at_end["warnings"]
            )
        finally:
            await _cleanup(store, story, (alice, bob, child))
            await store.close()

    asyncio.run(scenario())


def test_real_divorce_with_child_preserves_connectivity_and_multiple_parents():
    async def scenario():
        store, story = _store(), f"phase2v3-{uuid4().hex}"
        alice, bob, casey, child = (str(uuid4()) for _ in range(4))
        people = (alice, bob, casey, child)
        await store.connect()
        try:
            await store.migrate_relationship_versions(story)
            for person_id, name in zip(people, ("Alice", "Bob", "Casey", "Child")):
                await store.add_character(
                    Character(person_id=person_id, name=name), story
                )
            marriage = await _append(
                store, story, alice, bob, "spouse_of", 1
            )
            for source in (alice, bob, casey):
                await store.mutate_relationship_version(
                    source,
                    story_id=story,
                    target_ref=child,
                    target_kind="person",
                    relation_type="parent_of",
                    relation_category="family",
                    operation=RelationshipOperation.ADD,
                    event_id=marriage["event"]["event_id"],
                )
            divorce = await _append(
                store,
                story,
                alice,
                bob,
                "spouse_of",
                2,
                operation=RelationshipOperation.END,
                target_relationship_id=marriage["version"]["relationship_id"],
            )
            snapshot = await store.get_character_map_snapshot(story)

            assert snapshot["active_event_id"] == divorce["event"]["event_id"]
            assert len(snapshot["family_components"]) == 1
            assert set(snapshot["family_components"][0]["person_ids"]) == set(people)
            assert {row["relation_type"] for row in snapshot["family_relationships"]} == {
                "parent_of"
            }
        finally:
            await _cleanup(store, story, people)
            await store.close()

    asyncio.run(scenario())


def test_real_revision_idempotency_rename_merge_and_invalid_navigation():
    async def scenario():
        store, story = _store(), "default"
        keep, duplicate = str(uuid4()), str(uuid4())
        await store.connect()
        try:
            await _cleanup(store, story, (keep, duplicate))
            await store.migrate_timeline_events(story)
            await store.add_character(Character(person_id=keep, name="Alex"))
            await store.add_character(Character(person_id=duplicate, name="Alex"))
            first = await _append(
                store, story, keep, duplicate, "sibling_of", 1
            )
            initial = await store.get_character_map_snapshot(story)

            repeated = await store.mutate_relationship_version(
                keep,
                story_id=story,
                target_ref=duplicate,
                target_kind="person",
                relation_type="sibling_of",
                relation_category="family",
                operation=RelationshipOperation.ADD,
                event_id=first["event"]["event_id"],
            )
            assert repeated["idempotent"] is True
            assert (await store.get_character_map_snapshot(story))["state_revision"] == initial[
                "state_revision"
            ]

            await store.rename_person(keep, "Alex")
            assert (await store.get_character_map_snapshot(story))["state_revision"] == initial[
                "state_revision"
            ]
            await store.rename_person(keep, "Alexander")
            renamed = await store.get_character_map_snapshot(story)
            assert renamed["state_revision"] == initial["state_revision"] + 1

            with pytest.raises(GraphMutationError):
                await store.set_active_timeline_event(str(uuid4()), story)
            assert (await store.get_character_map_snapshot(story))["state_revision"] == renamed[
                "state_revision"
            ]

            await store.mutate_relationship_version(
                keep,
                story_id=story,
                target_ref=duplicate,
                target_kind="person",
                relation_type="sibling_of",
                relation_category="family",
                operation=RelationshipOperation.CORRECT,
                event_id=first["event"]["event_id"],
                target_relationship_id=first["version"]["relationship_id"],
            )
            # The no-op correction is idempotent; consolidation is rejected
            # because it would turn this exact relationship into a self-edge.
            with pytest.raises(GraphMutationError):
                await store.consolidate_persons(keep, duplicate)
            after_rejection = await store.get_character_map_snapshot(story)
            assert after_rejection["state_revision"] == renamed["state_revision"]
            assert len(after_rejection["persons"]) == 2

            await store._run(
                "MATCH (version:RelationshipVersion {relationship_id: $id}) "
                "DETACH DELETE version",
                id=first["version"]["relationship_id"],
            )
            await store.consolidate_persons(keep, duplicate)
            merged = await store.get_character_map_snapshot(story)
            assert merged["state_revision"] == renamed["state_revision"] + 1
            assert [person["person_id"] for person in merged["persons"]] == [keep]
        finally:
            await _cleanup(store, story, (keep, duplicate))
            await store.close()

    asyncio.run(scenario())


def test_real_concurrent_family_change_never_returns_torn_snapshot():
    async def scenario():
        store, story = _store(), f"phase2v3-{uuid4().hex}"
        alice, bob, child = (str(uuid4()) for _ in range(3))
        people = (alice, bob, child)
        await store.connect()
        try:
            await store.migrate_relationship_versions(story)
            for person_id, name in zip(people, ("Alice", "Bob", "Child")):
                await store.add_character(
                    Character(person_id=person_id, name=name), story
                )
            marriage = await _append(
                store, story, alice, bob, "spouse_of", 1
            )

            async def add_parenthood():
                return await store.mutate_relationship_version(
                    alice,
                    story_id=story,
                    target_ref=child,
                    target_kind="person",
                    relation_type="parent_of",
                    relation_category="family",
                    operation=RelationshipOperation.ADD,
                    event_id=marriage["event"]["event_id"],
                )

            outcomes = await asyncio.gather(
                add_parenthood(),
                *(store.get_character_map_snapshot(story) for _ in range(12)),
            )
            snapshots = outcomes[1:]
            for snapshot in snapshots:
                person_ids = {person["person_id"] for person in snapshot["persons"]}
                memberships = [
                    person_id
                    for component in snapshot["family_components"]
                    for person_id in component["person_ids"]
                ] + snapshot["standalone_person_ids"]
                assert sorted(memberships) == sorted(person_ids)
                assert len(memberships) == len(set(memberships))
                assert all(
                    relationship["source_id"] in person_ids
                    and relationship["target_id"] in person_ids
                    for relationship in snapshot["family_relationships"]
                )
        finally:
            await _cleanup(store, story, people)
            await store.close()

    asyncio.run(scenario())
