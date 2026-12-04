"""CLI for the idempotent Person ID migration."""

import asyncio
import os

from graph.store import GraphStore


async def main() -> None:
    password = os.getenv("NEO4J_PASSWORD")
    if not password:
        raise RuntimeError("Missing required environment variable: NEO4J_PASSWORD")

    store = GraphStore(
        os.getenv("NEO4J_URI", "bolt://localhost:7687"),
        os.getenv("NEO4J_USER", "neo4j"),
        password,
    )
    await store.connect()
    try:
        people = await store.migrate_person_ids()
        timeline = await store.migrate_timeline_events()
        attributes = await store.migrate_attribute_versions()
        relationships = await store.migrate_relationship_versions()
    finally:
        await store.close()

    print(
        f"Person ID migration complete: {people['assigned']} assigned, "
        f"{people['person_count']} Persons verified. Timeline migration: "
        f"{timeline['assigned_ids']} event IDs and "
        f"{timeline['assigned_keys']} order keys assigned across "
        f"{timeline['event_count']} events. AttributeVersion migration: "
        f"{attributes['migrated']} migrated, "
        f"{attributes['deduplicated']} deduplicated, "
        f"{attributes['unresolved']} unresolved."
        f" RelationshipVersion migration: {relationships['migrated']} migrated, "
        f"{relationships['deduplicated']} deduplicated, "
        f"{relationships['unresolved']} unresolved."
    )


if __name__ == "__main__":
    asyncio.run(main())
