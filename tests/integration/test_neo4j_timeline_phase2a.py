"""Real Neo4j verification for Phase 2-A timeline architecture."""

import asyncio
import os
from uuid import UUID, uuid4

import pytest

from graph.store import GraphStore
from graph.temporal import TimelineManager, TimelineReferenceError
from models.character import Character, canonical_name
from models.enums import FamilyRelation
from models.relationship import FamilyEdge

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


def test_real_neo4j_timeline_migration_preserves_history_and_is_idempotent():
    async def scenario():
        store = _store()
        token = uuid4().hex
        story_id = f"phase2a-{token}"
        person_id = str(uuid4())
        relative_id = str(uuid4())
        await store.connect()
        try:
            await store._run(
                "CREATE (:TimelineEvent {event_order: 1, description: $first, "
                "trigger_utterance: 'first trigger', migration_token: $token}) "
                "CREATE (:TimelineEvent {event_order: 2, description: $second, "
                "trigger_utterance: 'second trigger', migration_token: $token})",
                first=f"First-{token}", second=f"Second-{token}", token=token,
            )
            await store.add_character(Character(
                person_id=person_id, name=f"Person-{token}", exists_from=2
            ))
            await store.add_character(Character(
                person_id=relative_id, name=f"Relative-{token}", exists_from=1
            ))
            await store.add_family_edge(FamilyEdge(
                source_id=person_id,
                target_id=relative_id,
                relation=FamilyRelation.PARENT_OF,
                valid_from=2,
                valid_until=7,
            ))

            first = await store.migrate_timeline_events(story_id)
            events = await store.get_timeline_events(story_id)
            snapshot = [
                (event["event_id"], event["order_key"], event["fact_order"],
                 event["event_order"], event["description"],
                 event["trigger_utterance"])
                for event in events
            ]
            second = await store.migrate_timeline_events(story_id)
            events_again = await store.get_timeline_events(story_id)
            assert first == {"assigned_ids": 2, "assigned_keys": 2, "event_count": 2}
            assert second == {"assigned_ids": 0, "assigned_keys": 0, "event_count": 2}
            assert snapshot == [
                (event["event_id"], event["order_key"], event["fact_order"],
                 event["event_order"], event["description"],
                 event["trigger_utterance"])
                for event in events_again
            ]
            assert [event[2] for event in snapshot] == [1, 2]
            assert [event[3] for event in snapshot] == [1, 2]
            assert len({event[0] for event in snapshot}) == 2
            assert all(str(UUID(event[0])) == event[0] for event in snapshot)
            person = await store.get_person(person_id)
            assert person["name"] == canonical_name(f"Person-{token}")
            assert person["exists_from"] == 2
            facts = await store._run(
                "MATCH (:Person {person_id: $source})-[r:FAMILY]->"
                "(:Person {person_id: $target}) "
                "RETURN r.relation AS relation, r.valid_from AS valid_from, "
                "r.valid_until AS valid_until",
                source=person_id,
                target=relative_id,
            )
            assert facts == [{
                "relation": "parent_of", "valid_from": 2, "valid_until": 7
            }]

            constraints = await store._run(
                "SHOW CONSTRAINTS YIELD name WHERE name IN "
                "['timeline_event_id_unique', 'timeline_story_order_unique'] "
                "RETURN collect(name) AS names"
            )
            assert set(constraints[0]["names"]) == {
                "timeline_event_id_unique", "timeline_story_order_unique"
            }
        finally:
            await _cleanup(store, story_id, [person_id, relative_id])
            await store.close()

    asyncio.run(scenario())


def test_real_neo4j_navigation_insertion_reload_and_invalid_reference():
    async def scenario():
        store = _store()
        story_id = f"phase2a-{uuid4().hex}"
        await store.connect()
        try:
            timeline = TimelineManager(store, story_id)
            await timeline.load()
            events = [
                await timeline.append_event(f"Event {index}")
                for index in range(1, 11)
            ]
            original_ids = [event.event_id for event in events]
            await timeline.navigate_to_event(events[2].event_id)
            assert len(timeline.events) == 10
            assert [event.event_id for event in timeline.events] == original_ids

            before_cursor = timeline.active_event_id
            with pytest.raises(TimelineReferenceError):
                await timeline.navigate_to_event(uuid4())
            assert timeline.active_event_id == before_cursor
            assert len(timeline.events) == 10

            inserted = await timeline.insert_event(
                "Inserted", after_event_id=events[2].event_id,
                before_event_id=events[3].event_id,
            )
            assert inserted.fact_order is None
            assert [event.event_id for event in timeline.events[2:5]] == [
                events[2].event_id, inserted.event_id, events[3].event_id
            ]
            assert original_ids == [
                event.event_id for event in timeline.events if event.fact_order is not None
            ]

            reloaded = TimelineManager(store, story_id)
            await reloaded.load()
            assert reloaded.active_event_id == str(inserted.event_id)
            assert [event.event_id for event in reloaded.events] == [
                event.event_id for event in timeline.events
            ]
        finally:
            await _cleanup(store, story_id)
            await store.close()

    asyncio.run(scenario())


def test_real_neo4j_concurrent_appends_have_unique_ids_keys_and_fact_orders():
    async def scenario():
        store = _store()
        story_id = f"phase2a-{uuid4().hex}"
        await store.connect()
        try:
            first = TimelineManager(store, story_id)
            second = TimelineManager(store, story_id)
            await asyncio.gather(first.load(), second.load())
            created = await asyncio.gather(
                first.append_event("Concurrent first"),
                second.append_event("Concurrent second"),
            )
            events = await store.get_timeline_events(story_id)
            assert len(events) == 2
            assert len({event.event_id for event in created}) == 2
            assert len({event["event_id"] for event in events}) == 2
            assert len({event["order_key"] for event in events}) == 2
            assert [event["fact_order"] for event in events] == [1, 2]
        finally:
            await _cleanup(store, story_id)
            await store.close()

    asyncio.run(scenario())


def test_real_neo4j_inserted_event_keeps_integer_fact_filtering_read_only():
    async def scenario():
        store = _store()
        story_id = f"phase2a-{uuid4().hex}"
        person_id = str(uuid4())
        await store.connect()
        try:
            timeline = TimelineManager(store, story_id)
            await timeline.load()
            first = await timeline.append_event("Fact boundary one")
            second = await timeline.append_event("Fact boundary two")
            await store.add_character(Character(
                person_id=person_id, name="Future Person", exists_from=2
            ))
            inserted = await timeline.insert_event(
                "Between boundaries", after_event_id=first.event_id,
                before_event_id=second.event_id,
            )
            assert inserted.fact_order is None
            assert timeline.active_event_order == 1
            context = await store.build_context_string(timeline.active_event_order)
            assert "Future Person" not in context

            appended = await timeline.append_event(
                "Forward after past navigation", expected_fact_order=3
            )
            assert appended.fact_order == 3
            persisted = await store.get_timeline_events(story_id)
            assert [event["event_id"] for event in persisted if event.get("fact_order")] == [
                str(first.event_id), str(second.event_id), str(appended.event_id)
            ]
            assert [event["fact_order"] for event in persisted] == [1, None, 2, 3]
        finally:
            await _cleanup(store, story_id, [person_id])
            await store.close()

    asyncio.run(scenario())
