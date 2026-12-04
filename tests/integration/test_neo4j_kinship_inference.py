"""Real Neo4j proof that derived kinship respects event-bound RelationshipVersions.

Set NEO4J_TEST_URI and NEO4J_TEST_PASSWORD for a disposable database only.
"""

import asyncio
import os
from uuid import uuid4

import pytest

from graph.store import GraphStore
from models.character import Character
from models.enums import RelationshipOperation

pytestmark = pytest.mark.skipif(
    not os.getenv("NEO4J_TEST_URI") or not os.getenv("NEO4J_TEST_PASSWORD"),
    reason="Dedicated disposable Neo4j integration credentials required",
)


def test_real_grandparent_aunt_cousin_are_derived_at_correct_event():
    async def scenario():
        story = f"kinship-{uuid4().hex}"
        store = GraphStore(
            os.environ["NEO4J_TEST_URI"],
            os.getenv("NEO4J_TEST_USER", "neo4j"),
            os.environ["NEO4J_TEST_PASSWORD"],
        )
        people = {name: str(uuid4()) for name in (
            "Gran", "Alice", "Bob", "Emma", "Finn",
        )}
        await store.connect()
        try:
            for name, person_id in people.items():
                await store.add_character(
                    Character(person_id=person_id, name=name), story_id=story
                )

            async def append(source, target, relation, order):
                return await store.mutate_relationship_version(
                    people[source], story_id=story,
                    target_ref=people[target], target_kind="person",
                    relation_type=relation, relation_category="family",
                    operation=RelationshipOperation.ADD,
                    append_event_id=str(uuid4()), expected_fact_order=order,
                    event_description=f"{source} {relation} {target}",
                )

            first = await append("Gran", "Alice", "parent_of", 1)
            second = await append("Gran", "Bob", "parent_of", 2)
            third = await append("Alice", "Emma", "parent_of", 3)
            fourth = await append("Bob", "Finn", "parent_of", 4)

            at_second = await store.infer_family_at_event(
                second["event"]["event_id"], story_id=story
            )
            assert at_second["grandparents"] == []
            at_third = await store.infer_family_at_event(
                third["event"]["event_id"], story_id=story
            )
            assert at_third["grandparents"] == [{
                "grandparent_id": people["Gran"],
                "grandchild_id": people["Emma"],
            }]
            at_fourth = await store.infer_family_at_event(
                fourth["event"]["event_id"], story_id=story
            )
            assert {tuple(pair.values()) for pair in at_fourth["cousins"]} == {
                tuple(sorted((people["Emma"], people["Finn"])))
            }
            assert len(at_fourth["uncles_aunts"]) == 2
            context = await store.build_context_string(
                4, event_id=fourth["event"]["event_id"], story_id=story
            )
            assert "Inferred from recorded family relationships:" in context
            assert "Gran is grandparent of Emma" in context
            assert people["Gran"] not in context
        finally:
            await store._run(
                "MATCH (v:RelationshipVersion {story_id:$story}) DETACH DELETE v",
                story=story,
            )
            await store._run(
                "MATCH (e:TimelineEvent {story_id:$story}) DETACH DELETE e",
                story=story,
            )
            await store._run(
                "MATCH (s:TimelineState {story_id:$story}) DETACH DELETE s",
                story=story,
            )
            await store._run(
                "MATCH (p:Person {story_id:$story}) DETACH DELETE p",
                story=story,
            )
            await store.close()

    asyncio.run(scenario())
