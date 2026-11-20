"""Async Neo4j persistence using permanent Person UUIDs."""

from uuid import UUID, uuid4

from neo4j import AsyncDriver, AsyncGraphDatabase

from graph import queries
from models.character import Character, CharacterAttribute
from models.enums import FamilyRelation, RelativeOrder, Sex
from models.relationship import FamilyEdge, SocialEdge

_FAMILY_PHRASE = {
    ("parent_of", "out"): "is parent of",
    ("parent_of", "in"): "is child of",
    ("spouse_of", "out"): "is spouse of",
    ("spouse_of", "in"): "is spouse of",
    ("sibling_of", "out"): "is sibling of",
    ("sibling_of", "in"): "is sibling of",
    ("child_of", "out"): "is child of",
    ("child_of", "in"): "is parent of",
}


class GraphMutationError(RuntimeError):
    """A requested mutation could not target the intended graph objects."""


def _id(value: UUID | str, field: str = "person_id") -> str:
    try:
        return str(UUID(str(value)))
    except (TypeError, ValueError) as exc:
        raise ValueError(
            f"{field} must be a UUID Person ID; got {value!r}"
        ) from exc


def _canonical_family_edge(
    source_id: UUID | str,
    target_id: UUID | str,
    relation: FamilyRelation,
) -> tuple[str, str, FamilyRelation]:
    """Return the one persisted direction for a family edge.

    Parent/child direction retains its domain meaning. Symmetric relations are
    oriented by immutable UUID rather than mutable display name.
    """
    source = _id(source_id, "source_id")
    target = _id(target_id, "target_id")
    if relation is FamilyRelation.CHILD_OF:
        return target, source, FamilyRelation.PARENT_OF
    if relation is FamilyRelation.PARENT_OF:
        return source, target, FamilyRelation.PARENT_OF
    if source <= target:
        return source, target, relation
    return target, source, relation


def _person_record(record: dict) -> dict:
    person = record.get("p") or {}
    data = dict(person)
    # Neo4j removes properties assigned ``null``.  Keep the persistence
    # contract aligned with Character/FakeGraphStore so callers can safely
    # distinguish a known-but-unnamed Person from a malformed record without
    # depending on which optional properties happen to exist on the node.
    for key in (
        "name", "name_lower", "birth_order", "sibling_position",
        "sex_position", "exists_from", "exists_until",
    ):
        data.setdefault(key, None)
    data.setdefault("aliases", [])
    data.setdefault("sex", Sex.UNKNOWN.value)
    data.setdefault("placeholder", False)
    for key in (
        "parent_ids", "spouse_ids", "sibling_ids", "child_ids",
        "younger_sibling_ids", "older_sibling_ids",
    ):
        data[key] = [value for value in record.get(key, []) if value is not None]
    data["attributes"] = {
        item["key"]: item.get("value")
        for item in record.get("attributes", [])
        if item.get("key") is not None
    }
    return data


def _validate_consolidation_snapshot(snapshot: dict) -> None:
    keep = dict(snapshot.get("keep") or {})
    duplicate = dict(snapshot.get("duplicate") or {})
    conflicts = []
    if snapshot.get("order_conflict"):
        conflicts.append("sibling_order")
    for key, unknown in (
        ("sex", Sex.UNKNOWN.value),
        ("birth_order", None),
        ("sibling_position", None),
        ("sex_position", None),
    ):
        left = keep.get(key, unknown)
        right = duplicate.get(key, unknown)
        if left not in {None, unknown} and right not in {None, unknown} and left != right:
            conflicts.append(key)

    keep_attributes = {
        item["key"]: item.get("value")
        for item in snapshot.get("keep_attributes", [])
        if item.get("key") is not None
    }
    duplicate_attributes = {
        item["key"]: item.get("value")
        for item in snapshot.get("duplicate_attributes", [])
        if item.get("key") is not None
    }
    conflicts.extend(
        f"attribute:{key}"
        for key in keep_attributes.keys() & duplicate_attributes.keys()
        if keep_attributes[key] != duplicate_attributes[key]
    )
    if conflicts:
        raise GraphMutationError(
            "Person consolidation rejected conflicting evidence: "
            + ", ".join(conflicts)
        )


def _validate_consolidation_relationships(
    relationships: list[dict], keep_id: str, duplicate_id: str
) -> None:
    facts: dict[tuple, dict] = {}
    for record in relationships:
        source = record.get("source_person_id")
        target = record.get("target_person_id")
        source = keep_id if source == duplicate_id else source
        target = keep_id if target == duplicate_id else target
        # A relationship directly between the two equivalent nodes disappears.
        if source == target == keep_id:
            continue
        if (
            record.get("relationship_type") == "FAMILY"
            and record.get("relation") in {"spouse_of", "sibling_of"}
            and source is not None
            and target is not None
        ):
            source, target = sorted((source, target))
        signature = (
            record.get("relationship_type"),
            record.get("relation"),
            source,
            target,
            record.get("concept_key"),
        )
        properties = dict(record.get("properties") or {})
        prior = facts.get(signature)
        if prior is not None and prior != properties:
            raise GraphMutationError(
                "Person consolidation rejected conflicting relationship properties"
            )
        facts[signature] = properties


class GraphStore:
    """Neo4j wrapper whose mutation API identifies Persons only by UUID."""

    def __init__(self, uri: str, user: str, password: str) -> None:
        self._uri = uri
        self._user = user
        self._password = password
        self._driver: AsyncDriver | None = None

    async def connect(self) -> None:
        self._driver = AsyncGraphDatabase.driver(
            self._uri, auth=(self._user, self._password)
        )

    async def close(self) -> None:
        if self._driver:
            await self._driver.close()

    async def _run(self, query: str, **params):
        if self._driver is None:
            raise RuntimeError("GraphStore is not connected")
        async with self._driver.session() as session:
            result = await session.run(query, **params)
            return await result.data()

    async def _execute_write(self, callback):
        """Run a multi-query mutation in one Neo4j write transaction."""
        if self._driver is None:
            raise RuntimeError("GraphStore is not connected")
        async with self._driver.session() as session:
            return await session.execute_write(callback)

    # ------------------------------------------------------------------
    # Migration and Person identity
    # ------------------------------------------------------------------

    async def migrate_person_ids(self) -> dict[str, int]:
        """Idempotently assign UUIDs to legacy Persons and add the constraint.

        Existing nodes, relationships, and IDs are never replaced or merged.
        UUID generation happens in Python, not in the LLM or a Cypher plugin.
        """
        missing = await self._run(queries.FIND_PERSONS_MISSING_ID)
        assigned = 0
        for record in missing:
            rows = await self._run(
                queries.ASSIGN_PERSON_ID,
                element_id=record["element_id"],
                person_id=str(uuid4()),
            )
            assigned += len(rows)

        normalized = await self._run(queries.NORMALIZE_PERSON_DEFAULTS)
        await self._run(queries.CREATE_PERSON_ID_CONSTRAINT)
        person_count = normalized[0].get("person_count", 0) if normalized else 0
        return {"assigned": assigned, "person_count": person_count}

    async def add_character(self, character: Character) -> str:
        """Create a Person by permanent ID.

        The resolver must decide that the Person is genuinely new and assign
        the UUID first. This method deliberately refuses implicit ID creation.
        """
        if character.person_id is None:
            raise ValueError("person_id is required for Person creation")
        person_id = _id(character.person_id)
        rows = await self._run(
            queries.CREATE_CHARACTER,
            person_id=person_id,
            name=character.name,
            sex=character.sex.value,
            is_placeholder=character.is_placeholder,
            birth_order=character.birth_order,
            sibling_position=(
                character.sibling_position.value
                if character.sibling_position is not None else None
            ),
            sex_position=(
                character.sex_position.value
                if character.sex_position is not None else None
            ),
            exists_from=character.exists_from,
            exists_until=character.exists_until,
        )
        if not rows:
            raise GraphMutationError(f"Person creation failed for {person_id}")
        return person_id

    async def get_person(self, person_id: UUID | str) -> dict | None:
        records = await self._run(
            queries.GET_PERSON_BY_ID, person_id=_id(person_id)
        )
        return _person_record(records[0]) if records else None

    async def find_person_candidates(self, name: str) -> list[dict]:
        """Search by display name or alias; never creates a Person."""
        records = await self._run(
            queries.FIND_PERSON_CANDIDATES_BY_NAME, name=name
        )
        return [_person_record(record) for record in records]

    async def find_unnamed_person_candidates(
        self,
        parent_ids: list[str] | None = None,
        sex: Sex = Sex.UNKNOWN,
        birth_order: int | None = None,
        spouse_ids: list[str] | None = None,
        sibling_ids: list[str] | None = None,
        child_ids: list[str] | None = None,
        sibling_position: RelativeOrder | None = None,
        sex_position: RelativeOrder | None = None,
        younger_sibling_ids: list[str] | None = None,
        older_sibling_ids: list[str] | None = None,
    ) -> list[dict]:
        records = await self._run(
            queries.FIND_UNNAMED_PERSON_CANDIDATES,
            parent_ids=[_id(value, "parent_id") for value in (parent_ids or [])],
            spouse_ids=[_id(value, "spouse_id") for value in (spouse_ids or [])],
            sibling_ids=[_id(value, "sibling_id") for value in (sibling_ids or [])],
            child_ids=[_id(value, "child_id") for value in (child_ids or [])],
            younger_sibling_ids=[
                _id(value, "younger_sibling_id")
                for value in (younger_sibling_ids or [])
            ],
            older_sibling_ids=[
                _id(value, "older_sibling_id")
                for value in (older_sibling_ids or [])
            ],
            sex=sex.value,
            birth_order=birth_order,
            sibling_position=(sibling_position.value if sibling_position else None),
            sex_position=(sex_position.value if sex_position else None),
        )
        return [_person_record(record) for record in records]

    async def find_child_candidates(self, parent_ids: list[str]) -> list[dict]:
        """Return all shared children, including already-named children."""
        records = await self._run(
            queries.FIND_CHILD_CANDIDATES,
            parent_ids=[_id(value, "parent_id") for value in parent_ids],
        )
        return [_person_record(record) for record in records]

    async def find_child_candidates_for_any_parent(
        self, parent_ids: list[str]
    ) -> list[dict]:
        """Return children connected to at least one supplied parent."""
        records = await self._run(
            queries.FIND_CHILD_CANDIDATES_FOR_ANY_PARENT,
            parent_ids=[_id(value, "parent_id") for value in parent_ids],
        )
        results = []
        for record in records:
            person = _person_record(record)
            person["matched_parent_ids"] = [
                value for value in record.get("matched_parent_ids", []) if value
            ]
            results.append(person)
        return results

    async def rename_person(self, person_id: UUID | str, name: str) -> bool:
        if not name.strip():
            raise ValueError("A Person display name cannot be blank")
        records = await self._run(
            queries.RENAME_PERSON, person_id=_id(person_id), name=name.strip()
        )
        if not records:
            raise GraphMutationError(f"No Person matched person_id {person_id}")
        return True

    async def assign_person_name_and_clues(
        self,
        person_id: UUID | str,
        name: str,
        sex: Sex = Sex.UNKNOWN,
        birth_order: int | None = None,
        sibling_position: RelativeOrder | None = None,
        sex_position: RelativeOrder | None = None,
    ) -> None:
        """Atomically name an existing Person and enrich compatible clues."""
        if not name.strip():
            raise ValueError("A Person display name cannot be blank")
        records = await self._run(
            queries.ASSIGN_PERSON_NAME_AND_CLUES,
            person_id=_id(person_id),
            name=name.strip(),
            sex=sex.value,
            birth_order=birth_order,
            sibling_position=(sibling_position.value if sibling_position else None),
            sex_position=(sex_position.value if sex_position else None),
        )
        if not records:
            raise GraphMutationError(
                "Person naming failed because the endpoint was missing or clues conflicted"
            )

    async def update_person_clues(
        self,
        person_id: UUID | str,
        sex: Sex = Sex.UNKNOWN,
        birth_order: int | None = None,
        sibling_position: RelativeOrder | None = None,
        sex_position: RelativeOrder | None = None,
    ) -> dict[str, bool]:
        """Fill unknown clues, reporting rather than overwriting conflicts."""
        records = await self._run(
            queries.UPDATE_PERSON_CLUES,
            person_id=_id(person_id),
            sex=sex.value,
            birth_order=birth_order,
            sibling_position=(sibling_position.value if sibling_position else None),
            sex_position=(sex_position.value if sex_position else None),
        )
        if not records:
            raise GraphMutationError(f"No Person matched person_id {person_id}")
        record = records[0]
        return {
            "found": True,
            "sex_conflict": bool(record.get("sex_conflict")),
            "birth_order_conflict": bool(record.get("birth_order_conflict")),
            "sibling_position_conflict": bool(
                record.get("sibling_position_conflict")
            ),
            "sex_position_conflict": bool(record.get("sex_position_conflict")),
        }

    async def add_person_alias(self, person_id: UUID | str, alias: str) -> None:
        alias = alias.strip()
        if not alias:
            raise ValueError("A Person alias cannot be blank")
        records = await self._run(
            queries.ADD_PERSON_ALIAS, person_id=_id(person_id), alias=alias
        )
        if not records:
            raise GraphMutationError(f"No Person matched person_id {person_id}")

    async def consolidate_persons(
        self, keep_id: UUID | str, duplicate_id: UUID | str
    ) -> str:
        """Atomically consolidate two proven-equivalent Persons.

        The method is deliberately conservative: conflicting structured clues,
        attribute values, or duplicate relationship facts reject the merge.
        A successful retry is idempotent through ``merged_person_ids``.
        """
        keep = _id(keep_id, "keep_id")
        duplicate = _id(duplicate_id, "duplicate_id")
        if keep == duplicate:
            return keep

        async def transaction(tx):
            snapshot_result = await tx.run(
                queries.GET_CONSOLIDATION_SNAPSHOT,
                keep_id=keep,
                duplicate_id=duplicate,
            )
            snapshots = await snapshot_result.data()
            if not snapshots:
                existing_result = await tx.run(
                    queries.GET_PERSON_BY_ID, person_id=keep
                )
                existing = await existing_result.data()
                if existing and duplicate in list(
                    (existing[0].get("p") or {}).get("merged_person_ids", [])
                ):
                    return keep
                raise GraphMutationError(
                    "Person consolidation endpoints did not match existing Persons"
                )
            snapshot = snapshots[0]
            _validate_consolidation_snapshot(snapshot)

            relationship_result = await tx.run(
                queries.GET_CONSOLIDATION_RELATIONSHIPS,
                keep_id=keep,
                duplicate_id=duplicate,
            )
            relationships = await relationship_result.data()
            _validate_consolidation_relationships(
                relationships, keep, duplicate
            )

            merge_result = await tx.run(
                queries.CONSOLIDATE_PERSONS,
                keep_id=keep,
                duplicate_id=duplicate,
            )
            rows = await merge_result.data()
            if not rows:
                raise GraphMutationError("Person consolidation did not complete")
            return rows[0]["person_id"]

        return await self._execute_write(transaction)

    async def set_attribute(
        self, person_id: UUID | str, attr: CharacterAttribute
    ) -> None:
        records = await self._run(
            queries.SET_ATTRIBUTE,
            person_id=_id(person_id),
            key=attr.key,
            value=attr.value,
            valid_from=attr.valid_from,
            valid_until=attr.valid_until,
        )
        if not records:
            raise GraphMutationError(f"No Person matched person_id {person_id}")

    async def reconcile_child_group(
        self,
        parent_ids: list[str],
        updates: list[dict],
        creations: list[dict],
        valid_from: int | None,
    ) -> None:
        """Apply child clues, creations, and all parent edges atomically."""
        normalized_updates = [
            {**row, "person_id": _id(row["person_id"])} for row in updates
        ]
        normalized_creations = [
            {**row, "person_id": _id(row["person_id"])} for row in creations
        ]
        records = await self._run(
            queries.RECONCILE_CHILD_GROUP,
            parent_ids=[_id(value, "parent_id") for value in parent_ids],
            updates=normalized_updates,
            creations=normalized_creations,
            valid_from=valid_from,
        )
        if not records:
            raise GraphMutationError(
                "Child group reconciliation failed endpoint or clue validation"
            )

    # ------------------------------------------------------------------
    # Relationships
    # ------------------------------------------------------------------

    async def add_family_edge(self, edge: FamilyEdge) -> None:
        source_id, target_id, relation = _canonical_family_edge(
            edge.source_id, edge.target_id, edge.relation
        )
        query = (
            queries.CREATE_SYMMETRIC_FAMILY_EDGE
            if relation in {FamilyRelation.SPOUSE_OF, FamilyRelation.SIBLING_OF}
            else queries.CREATE_FAMILY_EDGE
        )
        records = await self._run(
            query,
            source_id=source_id,
            target_id=target_id,
            relation=relation.value,
            valid_from=edge.valid_from,
            valid_until=edge.valid_until,
        )
        if not records:
            raise GraphMutationError(
                "Family relationship endpoints did not match existing Persons"
            )

    async def add_sibling_order(
        self,
        older_id: UUID | str,
        younger_id: UUID | str,
        valid_from: int | None = None,
    ) -> None:
        sibling_source, sibling_target, _ = _canonical_family_edge(
            older_id, younger_id, FamilyRelation.SIBLING_OF
        )
        records = await self._run(
            queries.CREATE_SIBLING_ORDER,
            older_id=_id(older_id, "older_id"),
            younger_id=_id(younger_id, "younger_id"),
            sibling_source_id=sibling_source,
            sibling_target_id=sibling_target,
            valid_from=valid_from,
        )
        if not records:
            raise GraphMutationError(
                "Sibling order endpoints were missing or the order would create a cycle"
            )

    async def add_social_edge(self, edge: SocialEdge) -> None:
        if edge.target_is_person:
            if edge.target_id is None:
                raise ValueError("target_id is required for Person social edges")
            records = await self._run(
                queries.CREATE_SOCIAL_EDGE_TO_PERSON,
                source_id=_id(edge.source_id),
                target_id=_id(edge.target_id),
                relation=edge.relation.value,
                valid_from=edge.valid_from,
                valid_until=edge.valid_until,
            )
            if not records:
                raise GraphMutationError(
                    "Social relationship endpoints did not match existing Persons"
                )
            return

        records = await self._run(
            queries.CREATE_SOCIAL_EDGE,
            source_id=_id(edge.source_id),
            target=edge.target,
            relation=edge.relation.value,
            valid_from=edge.valid_from,
            valid_until=edge.valid_until,
        )
        if not records:
            raise GraphMutationError(
                "Social relationship source did not match an existing Person"
            )

    # ------------------------------------------------------------------
    # Temporal retrieval and inferred relationships
    # ------------------------------------------------------------------

    async def get_subgraph_at_time(self, event_order: int) -> list[dict]:
        return await self._run(
            queries.FIND_SUBGRAPH_AT_TIME, event_order=event_order
        )

    async def get_character_subgraph(
        self, person_id: UUID | str, event_order: int
    ) -> list[dict]:
        return await self._run(
            queries.FIND_CHARACTER_SUBGRAPH_AT_TIME,
            person_id=_id(person_id),
            event_order=event_order,
        )

    async def find_grandparents(self, event_order: int) -> list[dict]:
        return await self._run(queries.FIND_GRANDPARENT, event_order=event_order)

    async def find_uncles_aunts(self, event_order: int) -> list[dict]:
        return await self._run(queries.FIND_UNCLE_AUNT, event_order=event_order)

    async def find_cousins(self, event_order: int) -> list[dict]:
        return await self._run(queries.FIND_COUSIN, event_order=event_order)

    # ------------------------------------------------------------------
    # Context generation
    # ------------------------------------------------------------------

    async def get_all_context(self) -> list[dict]:
        return await self._run(queries.GET_ALL_CONTEXT)

    async def get_identity_context(self) -> list[dict]:
        """Return compact evidence for extraction, including unnamed Persons."""
        return await self._run(queries.GET_IDENTITY_CONTEXT)

    async def build_extraction_context(self) -> str:
        records = await self.get_identity_context()
        if not records:
            return "No identity records yet."
        lines = []
        for record in records:
            person = dict(record.get("p") or {})
            person_id = person.get("person_id")
            if not person_id:
                continue
            parts = [
                f"ref=person:{person_id}",
                f"name={person.get('name') or '<unnamed>'}",
                f"sex={person.get('sex') or Sex.UNKNOWN.value}",
            ]
            for key in ("birth_order", "sibling_position", "sex_position"):
                if person.get(key) is not None:
                    parts.append(f"{key}={person[key]}")
            aliases = person.get("aliases") or []
            if aliases:
                parts.append(f"aliases={','.join(aliases)}")
            parents = [
                item.get("name") or f"person:{str(item.get('person_id'))[:8]}"
                for item in record.get("parents", [])
                if item.get("person_id")
            ]
            if parents:
                parts.append(f"parents={','.join(parents)}")
            for key in ("older_siblings", "younger_siblings"):
                names = [
                    item.get("name") or f"person:{str(item.get('person_id'))[:8]}"
                    for item in record.get(key, [])
                    if item.get("person_id")
                ]
                if names:
                    parts.append(f"{key}={','.join(names)}")
            attributes = [
                f"{item['key']}={item.get('value')}"
                for item in record.get("attributes", [])
                if item.get("key")
            ]
            if attributes:
                parts.append(f"attributes={','.join(attributes)}")
            lines.append("[" + "; ".join(parts) + "]")
        return "\n".join(lines) if lines else "No identity records yet."

    async def build_context_string(self, event_order: int) -> str:
        records = await self.get_subgraph_at_time(event_order)
        if not records:
            return "No story information recorded yet (knowledge graph is empty)."

        lines: list[str] = []
        for record in records:
            person = record["p"]
            person_id = person.get("person_id", "")
            name = person.get("name") or f"Unnamed person {person_id[:8]}"

            sex = person.get("sex")
            if sex and sex != Sex.UNKNOWN.value:
                lines.append(f"{name}'s sex is {sex}.")

            for attr in record.get("attributes", []):
                key = attr.get("key")
                value = attr.get("value")
                if key and value is not None:
                    lines.append(f"{name}'s {key} is {value}.")

            for rel in record.get("out_relations", []):
                phrase = _FAMILY_PHRASE.get((rel.get("relation"), "out"))
                target = rel.get("target")
                if phrase and target:
                    lines.append(f"{name} {phrase} {target}.")

            for rel in record.get("in_relations", []):
                phrase = _FAMILY_PHRASE.get((rel.get("relation"), "in"))
                source = rel.get("source")
                if phrase and source:
                    lines.append(f"{name} {phrase} {source}.")

            unnamed = record.get("unnamed_children", 0) or 0
            if unnamed > 0:
                noun = "child" if unnamed == 1 else "children"
                lines.append(f"{name} has {unnamed} unnamed {noun}.")

        if not lines:
            return "No story information recorded yet (knowledge graph is empty)."
        return "\n".join(lines)

    # ------------------------------------------------------------------
    # Visualization
    # ------------------------------------------------------------------

    async def get_graph_data(self) -> dict:
        records = await self._run(queries.GET_GRAPH_DATA)
        nodes: list[dict] = []
        edges: list[dict] = []

        for record in records:
            person = record["p"]
            person_id = person.get("person_id")
            if not person_id:
                # Startup migration should make this impossible; avoid emitting
                # an unstable fallback ID if a caller skipped migration.
                continue
            name = person.get("name") or f"Unnamed person {person_id[:8]}"

            attributes = {}
            skip = {"person_id", "name", "name_lower", "aliases", "placeholder"}
            for key, value in person.items():
                if key not in skip and value is not None:
                    attributes[key] = str(value)

            nodes.append({"id": person_id, "name": name, "attributes": attributes})

            for edge in record.get("edges", []):
                target_id = edge.get("target_person_id")
                if target_id:
                    edges.append(
                        {
                            "from": person_id,
                            "to": target_id,
                            "relation": edge.get("relation") or "related",
                        }
                    )

        return {"nodes": nodes, "edges": edges}

    # ------------------------------------------------------------------
    # Utilities
    # ------------------------------------------------------------------

    async def clear(self) -> None:
        await self._run("MATCH (n) DETACH DELETE n")

    async def person_exists(self, person_id: UUID | str) -> bool:
        records = await self._run(
            queries.CHECK_PERSON_EXISTS, person_id=_id(person_id)
        )
        return bool(records and records[0].get("exists"))

    async def count_placeholder_children(self, parent_id: UUID | str) -> int:
        records = await self._run(
            queries.COUNT_PLACEHOLDER_CHILDREN, parent_id=_id(parent_id)
        )
        return records[0].get("placeholder_count", 0) if records else 0
