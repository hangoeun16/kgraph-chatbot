import asyncio

from graph import queries
from graph.store import GraphStore


def test_graph_visualization_uses_person_ids_and_unnamed_labels():
    async def scenario():
        store = GraphStore("bolt://unused", "neo4j", "unused")
        alice_id = "30000000-0000-0000-0000-000000000001"
        child_id = "30000000-0000-0000-0000-000000000002"

        async def run(query, **params):
            assert query == queries.GET_GRAPH_DATA
            return [
                {
                    "p": {"person_id": alice_id, "name": "Alice", "sex": "female"},
                    "edges": [
                        {"relation": "parent_of", "target_person_id": child_id}
                    ],
                },
                {
                    "p": {"person_id": child_id, "name": None, "placeholder": True},
                    "edges": [],
                },
            ]

        store._run = run
        data = await store.get_graph_data()
        assert [node["id"] for node in data["nodes"]] == [alice_id, child_id]
        assert data["nodes"][1]["name"].startswith("Unnamed person")
        assert data["edges"] == [
            {"from": alice_id, "to": child_id, "relation": "parent_of"}
        ]

    asyncio.run(scenario())


def test_migration_preserves_records_and_is_idempotent():
    async def scenario():
        store = GraphStore("bolt://unused", "neo4j", "unused")
        people = {
            "legacy-a": {"name": "Alice", "person_id": None, "sex": None},
            "legacy-b": {
                "name": "Bob",
                "person_id": "40000000-0000-0000-0000-000000000002",
                "sex": "male",
            },
        }
        relationship = {
            "source_element_id": "legacy-a",
            "target_element_id": "legacy-b",
            "type": "FAMILY",
            "properties": {
                "relation": "spouse_of", "valid_from": 4, "valid_until": 9
            },
        }
        relationship_before = {
            "source_element_id": relationship["source_element_id"],
            "target_element_id": relationship["target_element_id"],
            "type": relationship["type"],
            "properties": dict(relationship["properties"]),
        }
        constraint_calls = 0

        async def run(query, **params):
            nonlocal constraint_calls
            if query == queries.FIND_PERSONS_MISSING_ID:
                return [
                    {"element_id": key}
                    for key, value in people.items()
                    if value["person_id"] is None
                ]
            if query == queries.ASSIGN_PERSON_ID:
                person = people[params["element_id"]]
                if person["person_id"] is not None:
                    return []
                person["person_id"] = params["person_id"]
                return [{"person_id": params["person_id"]}]
            if query == queries.NORMALIZE_PERSON_DEFAULTS:
                for person in people.values():
                    person["sex"] = person["sex"] or "unknown"
                return [{"person_count": len(people)}]
            if query == queries.CREATE_PERSON_ID_CONSTRAINT:
                constraint_calls += 1
                return []
            raise AssertionError("unexpected query")

        store._run = run
        first = await store.migrate_person_ids()
        alice_id = people["legacy-a"]["person_id"]
        bob_id = people["legacy-b"]["person_id"]
        second = await store.migrate_person_ids()

        assert first == {"assigned": 1, "person_count": 2}
        assert second == {"assigned": 0, "person_count": 2}
        assert people["legacy-a"]["person_id"] == alice_id
        assert people["legacy-b"]["person_id"] == bob_id
        assert relationship == relationship_before
        assert relationship["source_element_id"] in people
        assert relationship["target_element_id"] in people
        assert people[relationship["source_element_id"]]["person_id"] == alice_id
        assert people[relationship["target_element_id"]]["person_id"] == bob_id
        assert relationship["properties"] == {
            "relation": "spouse_of", "valid_from": 4, "valid_until": 9
        }
        assert constraint_calls == 2

    asyncio.run(scenario())
