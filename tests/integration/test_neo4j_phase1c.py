"""Run only against a dedicated disposable Neo4j database.

These tests are skipped without explicit NEO4J_TEST_* credentials.
"""

import asyncio
import os
from uuid import uuid4

import pytest

from graph.resolver import PersonResolver
from graph.store import GraphStore
from models.application import GraphApplyResult, GraphOperation
from models.character import Character
from models.enums import FamilyRelation
from models.relationship import FamilyEdge
from pipeline.clarification import ClarificationManager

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


def test_real_neo4j_confirmed_placeholder_naming_only_changes_selected_id():
    async def scenario():
        store = _store()
        parent, child_a, child_b = [str(uuid4()) for _ in range(3)]
        await store.connect()
        try:
            await store.add_character(Character(person_id=parent, name="Parent"))
            for ordinal, child in enumerate((child_a, child_b), 1):
                await store.add_character(Character(
                    person_id=child, is_placeholder=True, birth_order=ordinal
                ))
                await store.add_family_edge(FamilyEdge(
                    source_id=parent, target_id=child,
                    relation=FamilyRelation.PARENT_OF
                ))
            manager = ClarificationManager(store, PersonResolver(store))
            result = GraphApplyResult(ambiguous=[GraphOperation(
                kind="child_naming", reference="Emma", description="Name child Emma",
                candidate_ids=[child_a, child_b],
                details={"parent_id": parent, "new_name": "Emma", "sex": "unknown"}
            )])
            assert await manager.propose(result)
            assert (await store.get_person(child_a))["name"] is None
            _, _, applied = await manager.respond("2")
            assert applied and applied.applied
            assert (await store.get_person(child_a))["name"] is None
            assert (await store.get_person(child_b))["name"] == "Emma"
            assert (await manager.respond("2"))[0] is False
        finally:
            await store._run(
                "MATCH (p:Person) WHERE p.person_id IN $ids DETACH DELETE p",
                ids=[parent, child_a, child_b],
            )
            await store.close()
    asyncio.run(scenario())


def test_real_neo4j_confirmed_merge_requires_explicit_yes():
    async def scenario():
        store = _store()
        person_a, person_b = str(uuid4()), str(uuid4())
        await store.connect()
        try:
            await store.add_character(Character(person_id=person_a, name="Emma"))
            await store.add_character(Character(person_id=person_b, name="Emmy"))
            manager = ClarificationManager(store, PersonResolver(store))
            proposal = GraphApplyResult(merge_proposals=[GraphOperation(
                kind="person_equivalence", description="Possible same person",
                person_ids=[person_a, person_b], reason="Explicit equivalence"
            )])
            await manager.propose(proposal)
            assert await store.get_person(person_b) is not None
            assert (await manager.respond("cancel"))[0]
            assert await store.get_person(person_b) is not None
            await manager.propose(proposal)
            _, _, applied = await manager.respond("yes")
            assert applied and applied.applied
            assert await store.get_person(person_b) is None
            keep = await store.get_person(person_a)
            assert keep is not None and person_b in keep.get("merged_person_ids", [])
        finally:
            await store._run(
                "MATCH (p:Person) WHERE p.person_id IN $ids DETACH DELETE p",
                ids=[person_a, person_b],
            )
            await store.close()
    asyncio.run(scenario())
