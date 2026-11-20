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
        result = await store.migrate_person_ids()
    finally:
        await store.close()

    print(
        f"Person ID migration complete: {result['assigned']} assigned, "
        f"{result['person_count']} Persons verified."
    )


if __name__ == "__main__":
    asyncio.run(main())
