"""Real Neo4j checks for V-5 revision and notification preconditions."""

import asyncio
import os
from uuid import uuid4

import pytest

from graph.store import GraphStore
from graph.temporal import TimelineManager
from models.character import Character
from models.enums import RelationshipOperation

pytestmark = pytest.mark.skipif(
    not os.getenv("NEO4J_TEST_URI") or not os.getenv("NEO4J_TEST_PASSWORD"),
    reason="Use a dedicated disposable Neo4j with NEO4J_TEST_* credentials",
)


def test_real_revisions_advance_only_for_committed_map_changes_and_clear_is_monotonic():
    async def scenario():
        store = GraphStore(
            os.environ["NEO4J_TEST_URI"],
            os.getenv("NEO4J_TEST_USER", "neo4j"),
            os.environ["NEO4J_TEST_PASSWORD"],
        )
        alice, bob = str(uuid4()), str(uuid4())
        await store.connect()
        try:
            # This test owns the disposable database and validates reset itself.
            await store.clear()
            await store.migrate_timeline_events("default")
            await store.migrate_relationship_versions("default")
            await store.add_character(Character(person_id=alice, name="Alice"))
            await store.add_character(Character(person_id=bob, name="Bob"))

            timeline = TimelineManager(store)
            await timeline.load()
            first = await timeline.append_event("Alice arrives", "Alice arrives")
            second = await timeline.append_event("Bob arrives", "Bob arrives")
            before_navigation = await store.get_timeline_state()

            await timeline.navigate_to_event(first.event_id)
            after_navigation = await store.get_timeline_state()
            assert after_navigation["active_event_id"] == str(first.event_id)
            assert after_navigation["state_revision"] == (
                before_navigation["state_revision"] + 1
            )

            await timeline.navigate_to_event(first.event_id)
            assert (await store.get_timeline_state())["state_revision"] == (
                after_navigation["state_revision"]
            )

            await store.mutate_relationship_version(
                alice,
                story_id="default",
                target_ref=bob,
                target_kind="person",
                relation_type="spouse_of",
                relation_category="family",
                operation=RelationshipOperation.ADD,
                event_id=first.event_id,
            )
            after_family = await store.get_timeline_state()
            assert after_family["state_revision"] == (
                after_navigation["state_revision"] + 1
            )

            await store.mutate_relationship_version(
                alice,
                story_id="default",
                target_ref=bob,
                target_kind="person",
                relation_type="friends_with",
                relation_category="social",
                operation=RelationshipOperation.ADD,
                event_id=first.event_id,
            )
            assert (await store.get_timeline_state())["state_revision"] == (
                after_family["state_revision"]
            )

            cleared = await store.clear()
            assert cleared["active_event_id"] is None
            assert cleared["state_revision"] == after_family["state_revision"] + 1
            empty = await store.get_character_map_snapshot("default")
            assert empty["state_revision"] == cleared["state_revision"]
            assert empty["active_event_id"] is None
            assert empty["persons"] == []
            assert empty["family_relationships"] == []

            # Keep the second event referenced so static analysis does not hide
            # that navigation moved backward from a distinct active event.
            assert second.event_id != first.event_id
        finally:
            await store.close()

    asyncio.run(scenario())
