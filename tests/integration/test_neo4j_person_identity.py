import asyncio
import os
from uuid import uuid4

import pytest

from graph.resolver import PersonResolver
from graph.store import GraphMutationError, GraphStore
from models.character import Character, CharacterAttribute, canonical_name
from models.enums import FamilyRelation, RelativeOrder, Sex, SocialRelation
from models.extraction import (
    ExtractedChildCount,
    ExtractedChildNaming,
    ExtractedChildReference,
    FamilyExtractionResult,
)
from models.relationship import FamilyEdge, SocialEdge
from pipeline.applier import GraphApplier
from tests.fakes import FakeTimeline

pytestmark = pytest.mark.skipif(
    not (
        os.getenv("NEO4J_TEST_URI")
        and os.getenv("NEO4J_TEST_PASSWORD")
    ),
    reason="Set NEO4J_TEST_URI and NEO4J_TEST_PASSWORD for integration tests",
)


def test_real_neo4j_migration_preserves_legacy_nodes_and_relationships():
    async def scenario():
        store = GraphStore(
            os.environ["NEO4J_TEST_URI"],
            os.getenv("NEO4J_TEST_USER", "neo4j"),
            os.environ["NEO4J_TEST_PASSWORD"],
        )
        token = uuid4().hex
        await store.connect()
        try:
            await store._run(
                "CREATE (p:Person {name: $name, name_lower: toLower($name), "
                "migration_test_token: $token}) "
                "CREATE (q:Person {name: $other_name, name_lower: toLower($other_name), "
                "migration_test_token: $token}) "
                "CREATE (p)-[:MIGRATION_TEST {relation: 'spouse_of', "
                "valid_from: 3, valid_until: 7}]->(q)",
                name=f"Legacy-{token}",
                other_name=f"Other-{token}",
                token=token,
            )
            first = await store.migrate_person_ids()
            rows = await store._run(
                "MATCH (p:Person {migration_test_token: $token})-[r:MIGRATION_TEST]->"
                "(q:Person {migration_test_token: $token}) "
                "RETURN p.person_id AS source_id, q.person_id AS target_id, "
                "p.name AS source_name, q.name AS target_name, properties(r) AS properties",
                token=token,
            )
            second = await store.migrate_person_ids()
            rows_again = await store._run(
                "MATCH (p:Person {migration_test_token: $token})-[r:MIGRATION_TEST]->"
                "(q:Person {migration_test_token: $token}) "
                "RETURN p.person_id AS source_id, q.person_id AS target_id, "
                "p.name AS source_name, q.name AS target_name, properties(r) AS properties",
                token=token,
            )
            assert first["assigned"] >= 2
            assert second["assigned"] == 0
            assert rows == rows_again
            assert rows[0]["source_name"] == f"Legacy-{token}"
            assert rows[0]["target_name"] == f"Other-{token}"
            assert rows[0]["source_id"] and rows[0]["target_id"]
            assert rows[0]["properties"] == {
                "relation": "spouse_of", "valid_from": 3, "valid_until": 7
            }
        finally:
            await store._run(
                "MATCH (p:Person {migration_test_token: $token}) DETACH DELETE p",
                token=token,
            )
            await store.close()

    asyncio.run(scenario())


def test_real_neo4j_id_based_person_relationships_and_sex_updates():
    async def scenario():
        store = GraphStore(
            os.environ["NEO4J_TEST_URI"],
            os.getenv("NEO4J_TEST_USER", "neo4j"),
            os.environ["NEO4J_TEST_PASSWORD"],
        )
        alice_id = str(uuid4())
        bob_id = str(uuid4())
        await store.connect()
        try:
            await store.migrate_person_ids()
            await store.add_character(Character(person_id=alice_id, name="Alex"))
            await store.add_character(
                Character(person_id=bob_id, name="Alex", sex=Sex.MALE)
            )
            update = await store.update_person_clues(alice_id, Sex.FEMALE)
            await store.add_family_edge(
                FamilyEdge(
                    source_id=alice_id,
                    target_id=bob_id,
                    relation=FamilyRelation.SIBLING_OF,
                )
            )
            await store.add_social_edge(
                SocialEdge(
                    source_id=alice_id,
                    target="Alex",
                    target_id=bob_id,
                    relation=SocialRelation.KNOWS,
                    target_is_person=True,
                )
            )
            rows = await store._run(
                "MATCH (a:Person {person_id: $alice_id})"
                "-[r:FAMILY|SOCIAL]-(b:Person {person_id: $bob_id}) "
                "RETURN a.sex AS sex, collect(type(r)) AS relationship_types",
                alice_id=alice_id,
                bob_id=bob_id,
            )
            assert update["sex_conflict"] is False
            assert rows[0]["sex"] == Sex.FEMALE.value
            assert set(rows[0]["relationship_types"]) == {"FAMILY", "SOCIAL"}
        finally:
            await store._run(
                "MATCH (p:Person) WHERE p.person_id IN $person_ids DETACH DELETE p",
                person_ids=[alice_id, bob_id],
            )
            await store.close()

    asyncio.run(scenario())


def test_real_neo4j_legacy_symmetric_edge_is_not_duplicated():
    async def scenario():
        store = GraphStore(
            os.environ["NEO4J_TEST_URI"],
            os.getenv("NEO4J_TEST_USER", "neo4j"),
            os.environ["NEO4J_TEST_PASSWORD"],
        )
        first_id = str(uuid4())
        second_id = str(uuid4())
        await store.connect()
        try:
            await store.migrate_person_ids()
            await store.add_character(Character(person_id=first_id, name="Zed"))
            await store.add_character(Character(person_id=second_id, name="Amy"))
            # Deliberately use the opposite of UUID canonical direction.
            await store._run(
                "MATCH (a:Person {person_id: $first_id}), "
                "(b:Person {person_id: $second_id}) "
                "CREATE (b)-[:FAMILY {relation: 'spouse_of', valid_from: 2, "
                "valid_until: 8}]->(a)",
                first_id=first_id,
                second_id=second_id,
            )
            await store.add_family_edge(FamilyEdge(
                source_id=first_id,
                target_id=second_id,
                relation=FamilyRelation.SPOUSE_OF,
                valid_from=99,
            ))
            rows = await store._run(
                "MATCH (a:Person {person_id: $first_id})-[r:FAMILY]-"
                "(b:Person {person_id: $second_id}) "
                "WHERE r.relation = 'spouse_of' "
                "RETURN count(r) AS count, collect(properties(r)) AS properties",
                first_id=first_id,
                second_id=second_id,
            )
            assert rows[0]["count"] == 1
            assert rows[0]["properties"] == [{
                "relation": "spouse_of", "valid_from": 2, "valid_until": 8
            }]
        finally:
            await store._run(
                "MATCH (p:Person) WHERE p.person_id IN $person_ids DETACH DELETE p",
                person_ids=[first_id, second_id],
            )
            await store.close()

    asyncio.run(scenario())


def test_real_neo4j_placeholder_naming_and_order_persistence():
    async def scenario():
        store = GraphStore(
            os.environ["NEO4J_TEST_URI"],
            os.getenv("NEO4J_TEST_USER", "neo4j"),
            os.environ["NEO4J_TEST_PASSWORD"],
        )
        token = uuid4().hex
        created_ids = []
        await store.connect()
        try:
            await store.migrate_person_ids()
            applier = GraphApplier(store, FakeTimeline(), PersonResolver(store))
            group = await applier.apply_family(FamilyExtractionResult(child_counts=[
                ExtractedChildCount(
                    parents=[f"Alice-{token}"], count=2,
                    children=[
                        ExtractedChildReference(
                            sex=Sex.FEMALE, birth_order=1,
                            sibling_position=RelativeOrder.ELDEST,
                        ),
                        ExtractedChildReference(
                            sex=Sex.MALE, birth_order=2,
                            sibling_position=RelativeOrder.YOUNGEST,
                        ),
                    ],
                )
            ]))
            created_ids = group.applied[0].person_ids
            parent_id = created_ids[0]
            children = await store.find_child_candidates([parent_id])
            daughter = next(child for child in children
                            if child["sex"] == Sex.FEMALE.value)
            naming = await applier.apply_family(FamilyExtractionResult(
                child_namings=[ExtractedChildNaming(
                    parent=f"Alice-{token}", child_name=f"Emma-{token}",
                    sex=Sex.FEMALE, birth_order=1,
                    sibling_position=RelativeOrder.ELDEST,
                )]
            ))
            assert naming.applied
            persisted = await store.get_person(daughter["person_id"])
            assert persisted["name"] == canonical_name(f"Emma-{token}")
            assert persisted["sex"] == Sex.FEMALE.value
            assert persisted["birth_order"] == 1
            assert persisted["sibling_position"] == RelativeOrder.ELDEST.value
        finally:
            if created_ids:
                await store._run(
                    "MATCH (p:Person) WHERE p.person_id IN $ids DETACH DELETE p",
                    ids=created_ids,
                )
            await store.close()

    asyncio.run(scenario())


def test_real_neo4j_shared_children_and_ambiguous_naming_do_not_duplicate():
    async def scenario():
        store = GraphStore(
            os.environ["NEO4J_TEST_URI"],
            os.getenv("NEO4J_TEST_USER", "neo4j"),
            os.environ["NEO4J_TEST_PASSWORD"],
        )
        token = uuid4().hex
        cleanup_ids = []
        await store.connect()
        try:
            applier = GraphApplier(store, FakeTimeline(), PersonResolver(store))
            first = await applier.apply_family(FamilyExtractionResult(child_counts=[
                ExtractedChildCount(
                    parents=[f"Alice-{token}"], count=2,
                    children=[
                        ExtractedChildReference(sex=Sex.FEMALE),
                        ExtractedChildReference(sex=Sex.FEMALE),
                    ],
                )
            ]))
            cleanup_ids.extend(first.applied[0].person_ids)
            shared = await applier.apply_family(FamilyExtractionResult(child_counts=[
                ExtractedChildCount(
                    parents=[f"Alice-{token}", f"Bob-{token}"], count=2,
                    children=[
                        ExtractedChildReference(sex=Sex.FEMALE),
                        ExtractedChildReference(sex=Sex.FEMALE),
                    ],
                )
            ]))
            cleanup_ids.extend(shared.applied[0].person_ids)
            alice_id = (await store.find_person_candidates(f"Alice-{token}"))[0][
                "person_id"
            ]
            bob_id = (await store.find_person_candidates(f"Bob-{token}"))[0][
                "person_id"
            ]
            alice_children = await store.find_child_candidates([alice_id])
            bob_children = await store.find_child_candidates([bob_id])
            before_ids = {child["person_id"] for child in alice_children}
            assert before_ids == {child["person_id"] for child in bob_children}
            assert len(before_ids) == 2

            naming = await applier.apply_family(FamilyExtractionResult(
                child_namings=[ExtractedChildNaming(
                    parent=f"Alice-{token}", child_name=f"Emma-{token}",
                    sex=Sex.FEMALE,
                )]
            ))
            assert naming.ambiguous and not naming.applied
            after = await store.find_child_candidates([alice_id])
            assert {child["person_id"] for child in after} == before_ids
            assert all(child.get("name") is None for child in after)
        finally:
            cleanup_ids = list(set(cleanup_ids))
            if cleanup_ids:
                await store._run(
                    "MATCH (p:Person) WHERE p.person_id IN $ids DETACH DELETE p",
                    ids=cleanup_ids,
                )
            await store.close()

    asyncio.run(scenario())


def test_real_neo4j_consolidation_preserves_relationships_and_is_idempotent():
    async def scenario():
        store = GraphStore(
            os.environ["NEO4J_TEST_URI"],
            os.getenv("NEO4J_TEST_USER", "neo4j"),
            os.environ["NEO4J_TEST_PASSWORD"],
        )
        keep_id, duplicate_id, parent_id, friend_id = [str(uuid4()) for _ in range(4)]
        attribute_element_ids = []
        await store.connect()
        try:
            await store.add_character(Character(
                person_id=keep_id, name="Emma", sex=Sex.FEMALE,
                exists_from=3, exists_until=12,
            ))
            await store.add_character(Character(
                person_id=duplicate_id, name="Emmy", sex=Sex.FEMALE,
                exists_from=7, exists_until=9,
            ))
            await store.add_person_alias(duplicate_id, "Em")
            await store.add_character(Character(person_id=parent_id, name="Alice"))
            await store.add_character(Character(person_id=friend_id, name="Maya"))
            await store.add_family_edge(FamilyEdge(
                source_id=parent_id, target_id=duplicate_id,
                relation=FamilyRelation.PARENT_OF, valid_from=2, valid_until=9,
            ))
            await store.add_social_edge(SocialEdge(
                source_id=duplicate_id, target="Maya", target_id=friend_id,
                relation=SocialRelation.FRIENDS_WITH, target_is_person=True,
                valid_from=4, valid_until=8,
            ))
            await store.add_family_edge(FamilyEdge(
                source_id=duplicate_id, target_id=friend_id,
                relation=FamilyRelation.SIBLING_OF,
            ))
            await store.add_sibling_order(
                duplicate_id, friend_id, valid_from=11
            )
            await store.set_attribute(
                duplicate_id,
                CharacterAttribute(
                    key="age", value="5", valid_from=5, valid_until=7
                ),
            )
            attribute_element_ids = [
                row["element_id"] for row in await store._run(
                    "MATCH (:Person {person_id: $person_id})"
                    "-[:HAS_ATTRIBUTE]->(a:Attribute) "
                    "RETURN elementId(a) AS element_id",
                    person_id=duplicate_id,
                )
            ]
            await store.add_family_edge(FamilyEdge(
                source_id=keep_id, target_id=friend_id,
                relation=FamilyRelation.SPOUSE_OF,
                valid_from=6, valid_until=10,
            ))
            await store._run(
                "MATCH (duplicate:Person {person_id: $duplicate_id}), "
                "(friend:Person {person_id: $friend_id}) "
                "CREATE (friend)-[:FAMILY {relation: 'spouse_of', "
                "valid_from: 6, valid_until: 10}]->(duplicate)",
                duplicate_id=duplicate_id,
                friend_id=friend_id,
            )
            assert await store.consolidate_persons(keep_id, duplicate_id) == keep_id
            assert await store.consolidate_persons(keep_id, duplicate_id) == keep_id
            rows = await store._run(
                "MATCH (p:Person {person_id: $keep_id}) "
                "OPTIONAL MATCH (parent:Person)-[f:FAMILY {relation: 'parent_of'}]->(p) "
                "OPTIONAL MATCH (p)-[s:SOCIAL]->(friend:Person) "
                "OPTIONAL MATCH (p)-[:HAS_ATTRIBUTE]->(a:Attribute) "
                "RETURN p.name AS name, p.aliases AS aliases, "
                "p.exists_from AS exists_from, p.exists_until AS exists_until, "
                "properties(f) AS family, parent.person_id AS parent_id, "
                "properties(s) AS social, friend.person_id AS friend_id, "
                "properties(a) AS attribute",
                keep_id=keep_id,
            )
            assert rows[0]["name"] == "Emma"
            assert set(rows[0]["aliases"]) == {"Emmy", "Em"}
            assert rows[0]["exists_from"] == 3
            assert rows[0]["exists_until"] == 12
            assert rows[0]["parent_id"] == parent_id
            assert rows[0]["family"] == {
                "relation": "parent_of", "valid_from": 2, "valid_until": 9
            }
            assert rows[0]["friend_id"] == friend_id
            assert rows[0]["social"] == {
                "relation": "friends_with", "valid_from": 4,
                "valid_until": 8,
            }
            assert rows[0]["attribute"] == {
                "key": "age", "value": "5", "valid_from": 5,
                "valid_until": 7,
            }
            symmetric = await store._run(
                "MATCH (a:Person {person_id: $keep_id})-[r:FAMILY]-"
                "(b:Person {person_id: $friend_id}) "
                "WHERE r.relation = 'spouse_of' RETURN count(r) AS count",
                keep_id=keep_id,
                friend_id=friend_id,
            )
            assert symmetric[0]["count"] == 1
            ordering = await store._run(
                "MATCH (a:Person {person_id: $keep_id})"
                "-[r:SIBLING_ORDER]->(b:Person {person_id: $friend_id}) "
                "RETURN properties(r) AS properties",
                keep_id=keep_id,
                friend_id=friend_id,
            )
            assert ordering == [{"properties": {
                "relation": "older_than", "valid_from": 11
            }}]
            with pytest.raises(GraphMutationError, match="cycle"):
                await store.add_sibling_order(friend_id, keep_id)
        finally:
            await store._run(
                "MATCH (p:Person) WHERE p.person_id IN $ids DETACH DELETE p",
                ids=[keep_id, duplicate_id, parent_id, friend_id],
            )
            if attribute_element_ids:
                await store._run(
                    "MATCH (a:Attribute) WHERE elementId(a) IN $ids DELETE a",
                    ids=attribute_element_ids,
                )
            await store.close()

    asyncio.run(scenario())


def test_real_neo4j_identity_update_rolls_back_and_missing_endpoint_fails():
    async def scenario():
        store = GraphStore(
            os.environ["NEO4J_TEST_URI"],
            os.getenv("NEO4J_TEST_USER", "neo4j"),
            os.environ["NEO4J_TEST_PASSWORD"],
        )
        person_id = str(uuid4())
        await store.connect()
        try:
            await store.add_character(Character(
                person_id=person_id, sex=Sex.FEMALE, is_placeholder=True
            ))
            with pytest.raises(GraphMutationError, match="clues conflicted"):
                await store.assign_person_name_and_clues(
                    person_id, "Emma", sex=Sex.MALE
                )
            person = await store.get_person(person_id)
            assert person.get("name") is None
            assert person["sex"] == Sex.FEMALE.value

            with pytest.raises(GraphMutationError, match="endpoints"):
                await store.add_family_edge(FamilyEdge(
                    source_id=person_id, target_id=str(uuid4()),
                    relation=FamilyRelation.PARENT_OF,
                ))
        finally:
            await store._run(
                "MATCH (p:Person {person_id: $person_id}) DETACH DELETE p",
                person_id=person_id,
            )
            await store.close()

    asyncio.run(scenario())
