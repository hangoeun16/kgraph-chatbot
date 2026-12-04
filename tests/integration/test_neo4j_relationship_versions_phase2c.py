"""Real Neo4j verification for Phase 2-C RelationshipVersion semantics."""

import asyncio
import os
from uuid import uuid4

import pytest

from graph.relationship_versions import RelationshipMutationError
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
        os.environ["NEO4J_TEST_URI"], os.getenv("NEO4J_TEST_USER", "neo4j"),
        os.environ["NEO4J_TEST_PASSWORD"],
    )


async def _cleanup(store, story_id, person_ids=()):
    await store._run(
        "MATCH (version:RelationshipVersion {story_id: $story_id}) DETACH DELETE version",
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
            "MATCH (person:Person) WHERE person.person_id IN $ids DETACH DELETE person",
            ids=list(person_ids),
        )


async def _append(store, source, target, story_id, relation, operation, order,
                  *, category="family", target_kind="person", **kwargs):
    return await store.mutate_relationship_version(
        source, story_id=story_id, target_ref=target, target_kind=target_kind,
        relation_type=relation, relation_category=category, operation=operation,
        append_event_id=str(uuid4()), expected_fact_order=order,
        event_description=f"{operation.value} {relation}", **kwargs,
    )


def test_real_marriage_historical_divorce_and_future_transition():
    async def scenario():
        store, story = _store(), f"phase2c-{uuid4().hex}"
        alice, bob, chris = (str(uuid4()) for _ in range(3))
        await store.connect()
        try:
            await store.migrate_relationship_versions(story)
            for person_id, name in ((alice, "Alice"), (bob, "Bob"), (chris, "Chris")):
                await store.add_character(Character(person_id=person_id, name=name))
            bob_fact = await _append(
                store, alice, bob, story, "spouse_of", RelationshipOperation.ADD, 1
            )
            chris_fact = await _append(
                store, alice, chris, story, "spouse_of", RelationshipOperation.ADD, 2
            )
            timeline = TimelineManager(store, story)
            await timeline.load()
            event_a, event_d = timeline.events
            event_b = await timeline.insert_event(
                "Alice divorces Bob", after_event_id=event_a.event_id,
                before_event_id=event_d.event_id,
            )
            ended = await store.mutate_relationship_version(
                alice, story_id=story, target_ref=bob, target_kind="person",
                relation_type="spouse_of", relation_category="family",
                operation=RelationshipOperation.END, event_id=event_b.event_id,
                target_relationship_id=bob_fact["version"]["relationship_id"],
            )
            assert ended["version"]["relationship_id"] == bob_fact["version"]["relationship_id"]
            before = await store.get_relationship_versions_at_event(event_a.event_id, story_id=story)
            middle = await store.get_relationship_versions_at_event(event_b.event_id, story_id=story)
            after = await store.get_relationship_versions_at_event(event_d.event_id, story_id=story)
            assert len(before) == 1
            assert {before[0]["source_id"], before[0]["target_ref"]} == {alice, bob}
            assert all(v["relationship_id"] != bob_fact["version"]["relationship_id"]
                       for v in middle)
            assert len(after) == 1
            assert {after[0]["source_id"], after[0]["target_ref"]} == {alice, chris}
            versions = await store.get_relationship_versions(story_id=story)
            assert chris_fact["version"]["relationship_id"] in {v["relationship_id"] for v in versions}
        finally:
            await _cleanup(store, story, (alice, bob, chris))
            await store.close()
    asyncio.run(scenario())


def test_real_symmetric_dedup_and_concurrent_add():
    async def scenario():
        store, story = _store(), f"phase2c-{uuid4().hex}"
        left, right = str(uuid4()), str(uuid4())
        await store.connect()
        try:
            await store.migrate_relationship_versions(story)
            await store.add_character(Character(person_id=left, name="Left"))
            await store.add_character(Character(person_id=right, name="Right"))
            outcomes = await asyncio.gather(
                _append(store, left, right, story, "sibling_of", RelationshipOperation.ADD, 1),
                _append(store, right, left, story, "sibling_of", RelationshipOperation.ADD, 1),
                return_exceptions=True,
            )
            assert sum(isinstance(value, GraphMutationError) for value in outcomes) == 1
            assert sum(isinstance(value, dict) and not value["idempotent"]
                       for value in outcomes) == 1
            versions = await store.get_relationship_versions(story_id=story)
            assert len(versions) == 1
            assert len(await store.get_timeline_events(story)) == 1
        finally:
            await _cleanup(store, story, (left, right))
            await store.close()
    asyncio.run(scenario())


def test_real_social_concept_end_and_family_inference():
    async def scenario():
        store, story = _store(), f"phase2c-{uuid4().hex}"
        grandparent, parent, child = (str(uuid4()) for _ in range(3))
        await store.connect()
        try:
            await store.migrate_relationship_versions(story)
            for person_id, name in ((grandparent, "Gran"), (parent, "Pat"), (child, "Child")):
                await store.add_character(Character(person_id=person_id, name=name))
            first = await _append(store, grandparent, parent, story, "parent_of",
                                  RelationshipOperation.ADD, 1)
            second = await _append(store, parent, child, story, "parent_of",
                                   RelationshipOperation.ADD, 2)
            likes = await _append(store, child, "music", story, "likes",
                                  RelationshipOperation.ADD, 3,
                                  category="social", target_kind="concept")
            end = await _append(
                store, child, "music", story, "likes", RelationshipOperation.END, 4,
                category="social", target_kind="concept",
                target_relationship_id=likes["version"]["relationship_id"],
            )
            timeline = TimelineManager(store, story)
            await timeline.load()
            assert (await store.infer_family_at_event(
                first["event"]["event_id"], story_id=story
            ))["grandparents"] == []
            inferred = await store.infer_family_at_event(
                second["event"]["event_id"], story_id=story
            )
            assert inferred["grandparents"] == [{
                "grandparent_id": grandparent, "grandchild_id": child
            }]
            at_end = await store.get_relationship_versions_at_event(
                end["event"]["event_id"], story_id=story
            )
            assert all(v["relationship_id"] != likes["version"]["relationship_id"] for v in at_end)
        finally:
            await _cleanup(store, story, (grandparent, parent, child))
            await store.close()
    asyncio.run(scenario())


def test_real_migration_is_idempotent_and_preserves_inclusive_end():
    async def scenario():
        store, story = _store(), f"phase2c-{uuid4().hex}"
        source, target = str(uuid4()), str(uuid4())
        await store.connect()
        try:
            await store.add_character(Character(person_id=source, name="Source"))
            await store.add_character(Character(person_id=target, name="Target"))
            timeline = TimelineManager(store, story)
            await timeline.load()
            first = await timeline.append_event("First", expected_fact_order=1)
            second = await timeline.append_event("Second", expected_fact_order=2)
            await store._run(
                "MATCH (a:Person {person_id: $source}), (b:Person {person_id: $target}) "
                "CREATE (a)-[:SOCIAL {relation: 'knows', valid_from: 1, valid_until: 1}]->(b)",
                source=source, target=target,
            )
            migrated = await store.migrate_relationship_versions(story)
            repeated = await store.migrate_relationship_versions(story)
            assert migrated["migrated"] == 1 and migrated["unresolved"] == 0
            assert repeated["migrated"] == repeated["deduplicated"] == 0
            assert len(await store.get_relationship_versions_at_event(first.event_id, story_id=story)) == 1
            assert await store.get_relationship_versions_at_event(second.event_id, story_id=story) == []
        finally:
            await _cleanup(store, story, (source, target))
            await store.close()
    asyncio.run(scenario())


def test_real_failed_endpoint_and_ambiguous_end_roll_back_event():
    async def scenario():
        store, story = _store(), f"phase2c-{uuid4().hex}"
        source, missing = str(uuid4()), str(uuid4())
        await store.connect()
        try:
            await store.migrate_relationship_versions(story)
            await store.add_character(Character(person_id=source, name="Source"))
            with pytest.raises(RelationshipMutationError):
                await _append(store, source, missing, story, "spouse_of",
                              RelationshipOperation.ADD, 1)
            assert await store.get_timeline_events(story) == []
            with pytest.raises(RelationshipMutationError):
                await _append(store, source, "music", story, "likes",
                              RelationshipOperation.END, 1,
                              category="social", target_kind="concept")
            assert await store.get_timeline_events(story) == []
        finally:
            await _cleanup(store, story, (source,))
            await store.close()
    asyncio.run(scenario())


def test_real_person_consolidation_rewrites_or_rejects_relationship_history():
    async def scenario():
        store, story = _store(), f"phase2c-{uuid4().hex}"
        keep, duplicate, friend = (str(uuid4()) for _ in range(3))
        await store.connect()
        try:
            await store.migrate_relationship_versions(story)
            for person_id, name in ((keep, "Alex"), (duplicate, "A. Lex"), (friend, "Friend")):
                await store.add_character(Character(person_id=person_id, name=name))
            fact = await _append(
                store, duplicate, friend, story, "knows",
                RelationshipOperation.ADD, 1, category="social",
            )
            await store.consolidate_persons(keep, duplicate)
            versions = await store.get_relationship_versions(story_id=story)
            preserved = next(v for v in versions
                             if v["relationship_id"] == fact["version"]["relationship_id"])
            assert preserved["source_id"] == keep

            other = str(uuid4())
            await store.add_character(Character(person_id=other, name="Other Alex"))
            event_id = (await store.get_timeline_events(story))[0]["event_id"]
            await store.mutate_relationship_version(
                other, story_id=story, target_ref=friend, target_kind="person",
                relation_type="knows", relation_category="social",
                operation=RelationshipOperation.ADD, event_id=event_id,
            )
            with pytest.raises(GraphMutationError, match="overlapping RelationshipVersions"):
                await store.consolidate_persons(keep, other)
            remaining = await store._run(
                "MATCH (person:Person {person_id: $person_id}) RETURN person",
                person_id=other,
            )
            assert len(remaining) == 1
        finally:
            await _cleanup(store, story, (keep, duplicate, friend, locals().get("other")))
            await store.close()
    asyncio.run(scenario())
