"""Async Neo4j persistence using permanent Person and fact UUIDs."""

import json
from uuid import UUID, uuid4

from neo4j import AsyncDriver, AsyncGraphDatabase

from graph import queries
from graph.attribute_versions import (
    AttributeMutationError,
    cardinality_for_key,
    normalize_attribute_key,
    plan_attribute_mutation,
    validate_single_history,
)
from graph.character_map import build_character_map_snapshot
from graph.kinship_inference import infer_kinship_from_active_versions
from graph.order_keys import (
    append_order_key,
    decode_order_key,
    midpoint_order_key,
    rebalanced_order_keys,
)
from graph.relationship_versions import (
    RelationshipMutationError,
    canonical_endpoints,
    plan_relationship_mutation,
)
from models.character import (
    Character, CharacterAttribute, canonical_name, names_partially_match
)
from models.enums import (
    AttributeOperation,
    FamilyRelation,
    RelationshipOperation,
    RelativeOrder,
    Sex,
)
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
    ("grandparent_of", "out"): "is grandparent of",
    ("grandparent_of", "in"): "is grandchild of",
    ("grandchild_of", "out"): "is grandchild of",
    ("grandchild_of", "in"): "is grandparent of",
    ("aunt_or_uncle_of", "out"): "is aunt or uncle of",
    ("aunt_or_uncle_of", "in"): "is niece or nephew of",
    ("niece_or_nephew_of", "out"): "is niece or nephew of",
    ("niece_or_nephew_of", "in"): "is aunt or uncle of",
    ("cousin_of", "out"): "is cousin of",
    ("cousin_of", "in"): "is cousin of",
    ("related_to", "out"): "is related to",
    ("related_to", "in"): "is related to",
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
    if relation is FamilyRelation.GRANDCHILD_OF:
        return target, source, FamilyRelation.GRANDPARENT_OF
    if relation is FamilyRelation.NIECE_OR_NEPHEW_OF:
        return target, source, FamilyRelation.AUNT_OR_UNCLE_OF
    if relation is FamilyRelation.PARENT_OF:
        return source, target, FamilyRelation.PARENT_OF
    if relation in {
        FamilyRelation.SPOUSE_OF, FamilyRelation.SIBLING_OF,
        FamilyRelation.COUSIN_OF, FamilyRelation.RELATED_TO,
    } and source <= target:
        return source, target, relation
    if relation in {
        FamilyRelation.SPOUSE_OF, FamilyRelation.SIBLING_OF,
        FamilyRelation.COUSIN_OF, FamilyRelation.RELATED_TO,
    }:
        return target, source, relation
    return source, target, relation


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


def _timeline_event_record(event) -> dict:
    """Return a stable shape for optional Neo4j TimelineEvent properties."""
    data = dict(event or {})
    for key in ("fact_order", "event_order", "story_date"):
        data.setdefault(key, None)
    data.setdefault("description", "")
    data.setdefault("trigger_utterance", "")
    return data


def _attribute_version_record(version) -> dict:
    data = dict(version or {})
    for key in ("valid_to_event_id", "provenance_event_id"):
        data.setdefault(key, None)
    data.setdefault("source_utterance", "")
    return data


def _relationship_version_record(version) -> dict:
    data = dict(version or {})
    for key in (
        "target_id", "valid_to_event_id", "provenance_event_id",
        "last_corrected_at_event_id",
    ):
        data.setdefault(key, None)
    data.setdefault("source_utterance", "")
    return data


def _serialize_attribute_value(value) -> str:
    return value if isinstance(value, str) else json.dumps(
        value, sort_keys=True, separators=(",", ":")
    )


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
            and record.get("relation") in {
                "spouse_of", "sibling_of", "cousin_of", "related_to",
            }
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


def _validate_attribute_version_merge(records: list[dict]) -> None:
    """Reject a Person merge that would overlap SINGLE histories."""
    grouped: dict[tuple[str, str], list[dict]] = {}
    for record in records:
        version = dict(record.get("version") or {})
        if not version:
            continue
        version["from_order"] = decode_order_key(record["from_order_key"])
        version["to_order"] = (
            decode_order_key(record["to_order_key"])
            if record.get("to_order_key") else None
        )
        grouped.setdefault(
            (version.get("story_id", "default"), version["key_normalized"]), []
        ).append(version)
    try:
        for versions in grouped.values():
            validate_single_history(versions)
    except AttributeMutationError as exc:
        raise GraphMutationError(
            f"Person consolidation rejected conflicting temporal attributes: {exc}"
        ) from exc


def _validate_relationship_version_merge(
    records: list[dict], keep_id: str, duplicate_id: str
) -> None:
    projected = []
    for record in records:
        version = _relationship_version_record(record.get("version"))
        if not version:
            continue
        source = keep_id if version["source_id"] == duplicate_id else version["source_id"]
        target = keep_id if version.get("target_id") == duplicate_id else version.get("target_ref")
        if version.get("target_kind") == "person" and source == target:
            raise GraphMutationError(
                "Person consolidation would create a self RelationshipVersion"
            )
        source, target = canonical_endpoints(
            source, target, category=version["relation_category"],
            relation_type=version["relation_type"],
            target_kind=version.get("target_kind", "person"),
        )
        version["source_id"] = source
        version["target_ref"] = target
        version["from_order"] = decode_order_key(record["from_order_key"])
        version["to_order"] = (
            decode_order_key(record["to_order_key"])
            if record.get("to_order_key") else None
        )
        projected.append(version)
    for index, first in enumerate(projected):
        for second in projected[index + 1:]:
            signature1 = (first.get("story_id"), first["relation_category"],
                          first["relation_type"], first["source_id"],
                          first["target_kind"], first["target_ref"])
            signature2 = (second.get("story_id"), second["relation_category"],
                          second["relation_type"], second["source_id"],
                          second["target_kind"], second["target_ref"])
            if signature1 != signature2:
                continue
            if ((first.get("to_order") is None or second["from_order"] < first["to_order"])
                    and (second.get("to_order") is None or first["from_order"] < second["to_order"])):
                raise GraphMutationError(
                    "Person consolidation rejected overlapping RelationshipVersions"
                )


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

    async def migrate_timeline_events(
        self, story_id: str = "default"
    ) -> dict[str, int]:
        """Add immutable IDs and sortable keys to legacy timeline events.

        The per-story state node is locked for the full migration. Existing
        IDs and keys are never regenerated. Legacy ``event_order`` remains in
        place and is copied to ``fact_order`` as the Phase 2-A compatibility
        boundary for integer graph validity properties.
        """
        if not story_id.strip():
            raise ValueError("story_id cannot be blank")
        await self._run(queries.CREATE_TIMELINE_STATE_CONSTRAINT)

        async def transaction(tx):
            await (await tx.run(
                queries.LOCK_TIMELINE_STATE, story_id=story_id
            )).consume()
            result = await tx.run(
                queries.GET_LEGACY_TIMELINE_EVENTS_FOR_UPDATE,
                story_id=story_id,
            )
            records = await result.data()
            if not records:
                return {"assigned_ids": 0, "assigned_keys": 0, "event_count": 0}

            events = []
            seen_ids = set()
            seen_keys = set()
            assigned_ids = 0
            for record in records:
                data = dict(record["event"])
                event_id = data.get("event_id")
                if event_id:
                    try:
                        event_id = str(UUID(str(event_id)))
                    except ValueError as exc:
                        raise GraphMutationError(
                            f"TimelineEvent has invalid event_id {event_id!r}"
                        ) from exc
                    if event_id in seen_ids:
                        raise GraphMutationError("Duplicate timeline event_id detected")
                else:
                    event_id = str(uuid4())
                    assigned_ids += 1
                seen_ids.add(event_id)

                order_key = data.get("order_key")
                if order_key:
                    try:
                        decode_order_key(order_key)
                    except ValueError as exc:
                        raise GraphMutationError(str(exc)) from exc
                    if order_key in seen_keys:
                        raise GraphMutationError("Duplicate timeline order_key detected")
                    seen_keys.add(order_key)
                fact_order = data.get("fact_order", data.get("event_order"))
                events.append({
                    "element_id": record["element_id"],
                    "event_id": event_id,
                    "order_key": order_key,
                    "fact_order": fact_order,
                })

            missing_keys = [event for event in events if not event["order_key"]]
            if missing_keys:
                fact_orders = [event["fact_order"] for event in events]
                if any(order is None for order in fact_orders):
                    raise GraphMutationError(
                        "Legacy timeline events without order keys require event_order"
                    )
                if len(set(fact_orders)) != len(fact_orders):
                    raise GraphMutationError(
                        "Legacy timeline has ambiguous duplicate event_order values"
                    )
                events.sort(key=lambda event: event["fact_order"])
                existing_in_fact_order = [
                    event["order_key"] for event in events if event["order_key"]
                ]
                if existing_in_fact_order != sorted(existing_in_fact_order):
                    raise GraphMutationError(
                        "Established timeline keys conflict with legacy event ordering"
                    )
                if len(missing_keys) == len(events):
                    keys = rebalanced_order_keys(len(events))
                    for event, order_key in zip(events, keys):
                        event["order_key"] = order_key
                else:
                    for index, event in enumerate(events):
                        if event["order_key"]:
                            continue
                        lower = next(
                            (prior["order_key"] for prior in reversed(events[:index])
                             if prior["order_key"]),
                            None,
                        )
                        upper = next(
                            (later["order_key"] for later in events[index + 1:]
                             if later["order_key"]),
                            None,
                        )
                        order_key = midpoint_order_key(lower, upper)
                        if order_key is None or order_key in seen_keys:
                            raise GraphMutationError(
                                "Legacy timeline needs an explicit order-key rebalance"
                            )
                        event["order_key"] = order_key
                        seen_keys.add(order_key)

            migrated = await tx.run(
                queries.MIGRATE_TIMELINE_EVENTS,
                story_id=story_id,
                events=events,
            )
            await migrated.consume()
            active_event_id = max(
                events, key=lambda event: event["order_key"]
            )["event_id"]
            cursor = await tx.run(
                queries.SET_INITIAL_TIMELINE_CURSOR,
                story_id=story_id,
                active_event_id=active_event_id,
            )
            await cursor.consume()
            return {
                "assigned_ids": assigned_ids,
                "assigned_keys": len(missing_keys),
                "event_count": len(events),
            }

        outcome = await self._execute_write(transaction)
        await self._run(queries.CREATE_TIMELINE_EVENT_ID_CONSTRAINT)
        await self._run(queries.CREATE_TIMELINE_ORDER_CONSTRAINT)
        return outcome

    async def migrate_attribute_versions(
        self, story_id: str = "default"
    ) -> dict:
        """Idempotently copy recoverable legacy Attributes into versions.

        Legacy nodes remain available for recovery but are marked
        ``temporal_migrated`` so read paths cannot return both representations.
        Inclusive legacy ``valid_until`` boundaries map to the following
        fact-bearing TimelineEvent, preserving their old integer meaning.

        Recovery: before deployment, back up the database. To roll back this
        migration, remove only AttributeVersion nodes whose
        ``legacy_attribute_element_id`` is set and clear all
        ``temporal_migrated*`` properties on their corresponding legacy nodes.
        Person, relationship, and TimelineEvent nodes are never rewritten.
        """
        await self.migrate_timeline_events(story_id)
        await self._run(queries.CREATE_ATTRIBUTE_FACT_ID_CONSTRAINT)
        await self._run(queries.CREATE_ATTRIBUTE_LOOKUP_INDEX)

        async def transaction(tx):
            await (await tx.run(
                queries.LOCK_TIMELINE_STATE, story_id=story_id
            )).consume()
            timeline_result = await tx.run(
                queries.GET_TIMELINE_EVENTS_FOR_UPDATE, story_id=story_id
            )
            timeline_rows = await timeline_result.data()
            events = [dict(row["event"]) for row in timeline_rows]
            events.sort(key=lambda event: event["order_key"])
            fact_events = {
                event["fact_order"]: event
                for event in events if event.get("fact_order") is not None
            }
            legacy_result = await tx.run(
                queries.GET_LEGACY_ATTRIBUTES_FOR_MIGRATION
            )
            legacy_rows = await legacy_result.data()
            issues = []
            migrated = 0
            deduplicated = 0
            projected_by_person_key: dict[tuple[str, str], list[dict]] = {}

            for row in legacy_rows:
                person_id = row.get("person_id")
                attribute = dict(row.get("attribute") or {})
                link = dict(row.get("link") or {})
                key = attribute.get("key") or link.get("key")
                value = attribute.get("value")
                issue_prefix = row["attribute_element_id"]
                if not person_id or not key or value is None:
                    issues.append({
                        "attribute_element_id": issue_prefix,
                        "reason": "missing Person ID, key, or value",
                    })
                    continue
                if not events:
                    issues.append({
                        "attribute_element_id": issue_prefix,
                        "reason": "no TimelineEvent exists for boundary mapping",
                    })
                    continue
                legacy_from = attribute.get("valid_from")
                legacy_until = attribute.get("valid_until")
                if legacy_from is None:
                    start = events[0]
                else:
                    start = fact_events.get(legacy_from)
                if start is None:
                    issues.append({
                        "attribute_element_id": issue_prefix,
                        "reason": f"unmappable valid_from={legacy_from!r}",
                    })
                    continue
                end = None
                if legacy_until is not None:
                    if legacy_until not in fact_events:
                        issues.append({
                            "attribute_element_id": issue_prefix,
                            "reason": f"unmappable valid_until={legacy_until!r}",
                        })
                        continue
                    later = [
                        event for order, event in fact_events.items()
                        if order > legacy_until
                    ]
                    end = min(later, key=lambda event: event["fact_order"]) \
                        if later else None

                normalized_key = normalize_attribute_key(str(key))
                cardinality = cardinality_for_key(normalized_key)
                group = (person_id, normalized_key)
                if group not in projected_by_person_key:
                    existing_result = await tx.run(
                        queries.GET_ATTRIBUTE_VERSIONS_FOR_UPDATE,
                        person_id=person_id,
                    )
                    existing_rows = await existing_result.data()
                    existing = []
                    event_by_id = {event["event_id"]: event for event in events}
                    for existing_row in existing_rows:
                        raw = existing_row.get("version")
                        if raw is None or raw.get("story_id") != story_id:
                            continue
                        version = _attribute_version_record(raw)
                        if version.get("key_normalized") != normalized_key:
                            continue
                        start_event = event_by_id.get(version["valid_from_event_id"])
                        end_event = event_by_id.get(version.get("valid_to_event_id"))
                        if start_event is None or (
                            version.get("valid_to_event_id") and end_event is None
                        ):
                            raise GraphMutationError(
                                "Existing AttributeVersion has an invalid boundary"
                            )
                        version["from_order"] = decode_order_key(
                            start_event["order_key"]
                        )
                        version["to_order"] = (
                            decode_order_key(end_event["order_key"])
                            if end_event else None
                        )
                        existing.append(version)
                    projected_by_person_key[group] = existing

                fact_id = str(uuid4())
                candidate = {
                    "fact_id": fact_id,
                    "person_id": person_id,
                    "story_id": story_id,
                    "key": str(key),
                    "key_normalized": normalized_key,
                    "value": _serialize_attribute_value(value),
                    "cardinality": cardinality.value,
                    "valid_from_event_id": start["event_id"],
                    "valid_to_event_id": end["event_id"] if end else None,
                    "from_order": decode_order_key(start["order_key"]),
                    "to_order": decode_order_key(end["order_key"]) if end else None,
                }
                equivalent = next((
                    version for version in projected_by_person_key[group]
                    if version.get("value") == candidate["value"]
                    and version.get("valid_from_event_id")
                    == candidate["valid_from_event_id"]
                    and version.get("valid_to_event_id")
                    == candidate["valid_to_event_id"]
                    and version.get("cardinality") == candidate["cardinality"]
                ), None)
                if equivalent is not None:
                    mark_result = await tx.run(
                        queries.MARK_LEGACY_ATTRIBUTE_MIGRATED,
                        attribute_element_id=issue_prefix,
                        fact_id=equivalent["fact_id"],
                    )
                    if not await mark_result.data():
                        raise GraphMutationError(
                            "Legacy Attribute deduplication marking failed"
                        )
                    deduplicated += 1
                    continue
                projected = projected_by_person_key[group] + [candidate]
                try:
                    validate_single_history(projected)
                except AttributeMutationError as exc:
                    issues.append({
                        "attribute_element_id": issue_prefix,
                        "reason": str(exc),
                    })
                    continue

                create_result = await tx.run(
                    queries.CREATE_ATTRIBUTE_VERSION,
                    person_id=person_id,
                    story_id=story_id,
                    fact_id=fact_id,
                    key=str(key),
                    key_normalized=normalized_key,
                    value=candidate["value"],
                    cardinality=cardinality.value,
                    valid_from_event_id=start["event_id"],
                    valid_to_event_id=end["event_id"] if end else None,
                    provenance_event_id=start["event_id"],
                    source_utterance="",
                    legacy_attribute_element_id=issue_prefix,
                    legacy_valid_from=legacy_from,
                    legacy_valid_until=legacy_until,
                    legacy_metadata_json=json.dumps(
                        attribute, sort_keys=True, default=str
                    ),
                    legacy_link_metadata_json=json.dumps(
                        link, sort_keys=True, default=str
                    ),
                )
                if not await create_result.data():
                    raise GraphMutationError("Legacy Attribute migration creation failed")
                mark_result = await tx.run(
                    queries.MARK_LEGACY_ATTRIBUTE_MIGRATED,
                    attribute_element_id=issue_prefix,
                    fact_id=fact_id,
                )
                if not await mark_result.data():
                    raise GraphMutationError("Legacy Attribute migration marking failed")
                projected_by_person_key[group] = projected
                migrated += 1
            return {
                "migrated": migrated,
                "deduplicated": deduplicated,
                "unresolved": len(issues),
                "issues": issues,
            }

        return await self._execute_write(transaction)

    async def verify_attribute_version_migration(self) -> dict:
        """Return counts used to verify legacy/version migration state."""
        records = await self._run(queries.VERIFY_ATTRIBUTE_VERSION_MIGRATION)
        return records[0] if records else {
            "legacy_total": 0, "legacy_migrated": 0, "version_total": 0
        }

    async def migrate_relationship_versions(
        self, story_id: str = "default"
    ) -> dict:
        """Idempotently copy recoverable legacy FAMILY/SOCIAL edges.

        Legacy inclusive ends are mapped to the next fact-bearing event so
        the resulting interval has equivalent half-open meaning. Source edges
        remain in place for recovery and are marked to prevent double reads.

        Recovery requires a database backup. To roll back only this migration,
        delete RelationshipVersion nodes with ``legacy_element_id`` set and
        clear ``temporal_migrated``/``temporal_migrated_relationship_id`` on
        the corresponding legacy edge. Never delete the retained legacy edge.
        """
        await self.migrate_timeline_events(story_id)
        await self._run(queries.CREATE_RELATIONSHIP_ID_CONSTRAINT)
        await self._run(queries.CREATE_RELATIONSHIP_LOOKUP_INDEX)

        async def transaction(tx):
            await (await tx.run(
                queries.LOCK_TIMELINE_STATE, story_id=story_id
            )).consume()
            timeline_rows = await (await tx.run(
                queries.GET_TIMELINE_EVENTS_FOR_UPDATE, story_id=story_id
            )).data()
            events = [dict(row["event"]) for row in timeline_rows]
            events.sort(key=lambda event: event["order_key"])
            fact_events = {
                event["fact_order"]: event for event in events
                if event.get("fact_order") is not None
            }
            legacy_rows = await (await tx.run(
                queries.GET_LEGACY_RELATIONSHIPS_FOR_MIGRATION
            )).data()
            existing_rows = await (await tx.run(
                queries.GET_STORY_RELATIONSHIP_VERSIONS_FOR_UPDATE,
                story_id=story_id,
            )).data()
            existing = []
            for row in existing_rows:
                version = _relationship_version_record(row["version"])
                version["from_order"] = decode_order_key(row["from_order_key"])
                version["to_order"] = (
                    decode_order_key(row["to_order_key"])
                    if row.get("to_order_key") else None
                )
                existing.append(version)
            migrated = deduplicated = 0
            issues = []
            for row in legacy_rows:
                legacy = dict(row.get("legacy") or {})
                relation = legacy.get("relation")
                source_id = row.get("source_id")
                target_kind = (
                    "person" if "Person" in row.get("target_labels", [])
                    else "concept"
                )
                target_ref = row.get("target_id") if target_kind == "person" \
                    else row.get("target_name")
                element_id = row["legacy_element_id"]
                if not events or not source_id or not target_ref or not relation:
                    issues.append({"legacy_element_id": element_id,
                                   "reason": "missing event or relationship identity"})
                    continue
                start = events[0] if legacy.get("valid_from") is None \
                    else fact_events.get(legacy.get("valid_from"))
                if start is None:
                    issues.append({"legacy_element_id": element_id,
                                   "reason": f"unmappable valid_from={legacy.get('valid_from')!r}"})
                    continue
                end = None
                legacy_until = legacy.get("valid_until")
                if legacy_until is not None:
                    if legacy_until not in fact_events:
                        issues.append({"legacy_element_id": element_id,
                                       "reason": f"unmappable valid_until={legacy_until!r}"})
                        continue
                    later = [event for order, event in fact_events.items()
                             if order > legacy_until]
                    end = min(later, key=lambda event: event["fact_order"]) \
                        if later else None
                if (end is not None
                        and decode_order_key(start["order_key"])
                        >= decode_order_key(end["order_key"])):
                    issues.append({
                        "legacy_element_id": element_id,
                        "reason": "legacy boundaries form an empty or inverted interval",
                    })
                    continue
                category = row["legacy_type"].lower()
                source_id, target_ref = canonical_endpoints(
                    source_id, target_ref, category=category,
                    relation_type=relation, target_kind=target_kind,
                )
                equivalent = next((version for version in existing
                    if version.get("source_id") == source_id
                    and version.get("target_ref") == target_ref
                    and version.get("target_kind") == target_kind
                    and version.get("relation_type") == relation
                    and version.get("relation_category") == category
                    and version.get("valid_from_event_id") == start["event_id"]
                    and version.get("valid_to_event_id") == (
                        end["event_id"] if end else None)), None)
                candidate_from = decode_order_key(start["order_key"])
                candidate_to = decode_order_key(end["order_key"]) if end else None
                conflicting = next((version for version in existing
                    if version.get("source_id") == source_id
                    and version.get("target_ref") == target_ref
                    and version.get("target_kind") == target_kind
                    and version.get("relation_type") == relation
                    and version.get("relation_category") == category
                    and (version.get("to_order") is None
                         or candidate_from < version["to_order"])
                    and (candidate_to is None
                         or version["from_order"] < candidate_to)), None)
                if equivalent is None and conflicting is not None:
                    issues.append({
                        "legacy_element_id": element_id,
                        "reason": "legacy interval overlaps an established equivalent relationship",
                    })
                    continue
                relationship_id = (
                    equivalent["relationship_id"] if equivalent else str(uuid4())
                )
                if not equivalent:
                    created = await (await tx.run(
                        queries.CREATE_RELATIONSHIP_VERSION,
                        source_id=source_id, target_id=(target_ref if target_kind == "person" else None),
                        target_ref=target_ref, target_kind=target_kind,
                        relation_type=relation, relation_category=category,
                        story_id=story_id, relationship_id=relationship_id,
                        valid_from_event_id=start["event_id"],
                        valid_to_event_id=end["event_id"] if end else None,
                        provenance_event_id=start["event_id"], source_utterance="",
                        legacy_relationship_type=row["legacy_type"],
                        legacy_element_id=element_id,
                        legacy_valid_from=legacy.get("valid_from"),
                        legacy_valid_until=legacy_until,
                        legacy_metadata_json=json.dumps(legacy, sort_keys=True, default=str),
                    )).data()
                    if not created:
                        raise GraphMutationError("Relationship migration creation failed")
                    created_version = _relationship_version_record(created[0]["version"])
                    created_version["from_order"] = candidate_from
                    created_version["to_order"] = candidate_to
                    existing.append(created_version)
                    migrated += 1
                else:
                    deduplicated += 1
                marked = await (await tx.run(
                    queries.MARK_LEGACY_RELATIONSHIP_MIGRATED,
                    legacy_element_id=element_id,
                    relationship_id=relationship_id,
                )).data()
                if not marked:
                    raise GraphMutationError("Relationship migration marking failed")
            return {"migrated": migrated, "deduplicated": deduplicated,
                    "unresolved": len(issues), "issues": issues}

        return await self._execute_write(transaction)

    async def verify_relationship_version_migration(self) -> dict:
        records = await self._run(queries.VERIFY_RELATIONSHIP_VERSION_MIGRATION)
        return records[0] if records else {
            "legacy_total": 0, "legacy_migrated": 0, "version_total": 0
        }

    async def get_timeline_events(self, story_id: str = "default") -> list[dict]:
        records = await self._run(
            queries.GET_ALL_TIMELINE_EVENTS, story_id=story_id
        )
        return [_timeline_event_record(record["e"]) for record in records]

    async def get_timeline_state(self, story_id: str = "default") -> dict:
        records = await self._run(queries.GET_TIMELINE_STATE, story_id=story_id)
        state = dict(records[0]["state"]) if records else {}
        state.setdefault("story_id", story_id)
        state.setdefault("active_event_id", None)
        state.setdefault("state_revision", 0)
        return state

    async def create_timeline_event(
        self,
        *,
        story_id: str,
        event_id: str,
        description: str,
        trigger_utterance: str = "",
        story_date: str | None = None,
        mode: str = "append",
        after_event_id: str | None = None,
        before_event_id: str | None = None,
        expected_fact_order: int | None = None,
    ) -> dict:
        """Atomically allocate an event position and advance the cursor."""
        event_id = _id(event_id, "event_id")
        if mode not in {"append", "insert"}:
            raise ValueError("timeline event mode must be 'append' or 'insert'")

        async def transaction(tx):
            await (await tx.run(
                queries.LOCK_TIMELINE_STATE, story_id=story_id
            )).consume()
            result = await tx.run(
                queries.GET_TIMELINE_EVENTS_FOR_UPDATE, story_id=story_id
            )
            records = await result.data()
            events = [dict(record["event"]) for record in records]
            by_id = {event["event_id"]: event for event in events}
            if event_id in by_id:
                existing = by_id[event_id]
                if (
                    existing.get("description") != description
                    or existing.get("trigger_utterance", "") != trigger_utterance
                ):
                    raise GraphMutationError(
                        "Timeline event_id already identifies different content"
                    )
                await (await tx.run(
                    queries.SET_ACTIVE_TIMELINE_EVENT,
                    story_id=story_id,
                    event_id=event_id,
                )).consume()
                return _timeline_event_record(existing)

            rekeyed = False
            if mode == "append":
                order_key = append_order_key(
                    events[-1].get("order_key") if events else None
                )
                if order_key is None:
                    rekeyed = True
                next_fact_order = max(
                    (event.get("fact_order") or 0 for event in events),
                    default=0,
                ) + 1
                if (
                    expected_fact_order is not None
                    and expected_fact_order != next_fact_order
                ):
                    raise GraphMutationError(
                        "Timeline advanced before the graph mutation was recorded"
                    )
                fact_order = next_fact_order
            else:
                fact_order = None
                if not events:
                    lower_key = upper_key = None
                else:
                    if after_event_id is None and before_event_id is None:
                        raise GraphMutationError(
                            "Insertion requires an exact before or after event reference"
                        )
                    if after_event_id is not None and after_event_id not in by_id:
                        raise GraphMutationError("Insertion after-event does not exist")
                    if before_event_id is not None and before_event_id not in by_id:
                        raise GraphMutationError("Insertion before-event does not exist")
                    if after_event_id is not None:
                        after_index = events.index(by_id[after_event_id])
                    else:
                        after_index = -1
                    if before_event_id is not None:
                        before_index = events.index(by_id[before_event_id])
                    else:
                        before_index = len(events)
                    if after_event_id is not None and before_event_id is None:
                        before_index = after_index + 1
                    elif before_event_id is not None and after_event_id is None:
                        after_index = before_index - 1
                    if before_index != after_index + 1:
                        raise GraphMutationError(
                            "Insertion bounds must identify adjacent events"
                        )
                    lower_key = (
                        events[after_index]["order_key"] if after_index >= 0 else None
                    )
                    upper_key = (
                        events[before_index]["order_key"]
                        if before_index < len(events) else None
                    )
                order_key = midpoint_order_key(lower_key, upper_key)
                if order_key is None:
                    rekeyed = True

            if rekeyed:
                new_keys = rebalanced_order_keys(len(events))
                rekey_rows = [
                    {"event_id": event["event_id"], "order_key": key}
                    for event, key in zip(events, new_keys)
                ]
                if rekey_rows:
                    await (await tx.run(
                        queries.TEMPORARILY_REKEY_TIMELINE_EVENTS,
                        story_id=story_id,
                        events=rekey_rows,
                    )).consume()
                    await (await tx.run(
                        queries.FINALIZE_TIMELINE_EVENT_KEYS,
                        story_id=story_id,
                        events=rekey_rows,
                    )).consume()
                    for event, key in zip(events, new_keys):
                        event["order_key"] = key
                if mode == "append":
                    order_key = append_order_key(
                        events[-1].get("order_key") if events else None
                    )
                else:
                    lower_key = (
                        events[after_index]["order_key"]
                        if after_index >= 0 else None
                    )
                    upper_key = (
                        events[before_index]["order_key"]
                        if before_index < len(events) else None
                    )
                    order_key = midpoint_order_key(lower_key, upper_key)
                if order_key is None:
                    raise GraphMutationError("Timeline order-key allocation failed")

            created = await tx.run(
                queries.CREATE_TIMELINE_EVENT,
                story_id=story_id,
                event_id=event_id,
                order_key=order_key,
                fact_order=fact_order,
                description=description,
                trigger_utterance=trigger_utterance,
                story_date=story_date,
            )
            rows = await created.data()
            if not rows:
                raise GraphMutationError("Timeline event creation did not complete")
            await (await tx.run(
                queries.SET_ACTIVE_TIMELINE_EVENT,
                story_id=story_id,
                event_id=event_id,
            )).consume()
            return _timeline_event_record(rows[0]["event"])

        return await self._execute_write(transaction)

    async def set_active_timeline_event(
        self, event_id: UUID | str, story_id: str = "default"
    ) -> dict:
        records = await self._run(
            queries.SET_ACTIVE_TIMELINE_EVENT,
            story_id=story_id,
            event_id=_id(event_id, "event_id"),
        )
        if not records:
            raise GraphMutationError("Timeline event reference does not exist")
        return dict(records[0]["event"])

    async def update_timeline_event_description(
        self,
        event_id: UUID | str,
        description: str,
        trigger_utterance: str,
        story_id: str = "default",
    ) -> None:
        records = await self._run(
            queries.UPDATE_TIMELINE_EVENT_DESCRIPTION,
            story_id=story_id,
            event_id=_id(event_id, "event_id"),
            description=description,
            trigger_utterance=trigger_utterance,
        )
        if not records:
            raise GraphMutationError("Timeline event description target disappeared")

    async def ensure_story(self, story_id: str) -> dict:
        """Persist an empty authoritative state for a newly activated story."""
        if not story_id.strip():
            raise ValueError("story_id cannot be blank")
        records = await self._run(queries.LOCK_TIMELINE_STATE, story_id=story_id)
        return dict(records[0]["state"]) if records else {
            "story_id": story_id, "active_event_id": None, "state_revision": 0
        }

    async def add_character(
        self, character: Character, story_id: str = "default"
    ) -> str:
        """Create a Person by permanent ID.

        The resolver must decide that the Person is genuinely new and assign
        the UUID first. This method deliberately refuses implicit ID creation.
        """
        if character.person_id is None:
            raise ValueError("person_id is required for Person creation")
        person_id = _id(character.person_id)

        async def transaction(tx):
            await (await tx.run(
                queries.LOCK_TIMELINE_STATE, story_id=story_id
            )).consume()
            rows = await (await tx.run(
                queries.CREATE_CHARACTER,
                person_id=person_id,
                story_id=story_id,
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
            )).data()
            if rows:
                await (await tx.run(
                    queries.BUMP_CHARACTER_MAP_REVISION, story_id=story_id
                )).consume()
            return rows

        rows = await self._execute_write(transaction)
        if not rows:
            raise GraphMutationError(f"Person creation failed for {person_id}")
        return person_id

    async def get_person(
        self, person_id: UUID | str, story_id: str = "default"
    ) -> dict | None:
        records = await self._run(
            queries.GET_PERSON_BY_ID, person_id=_id(person_id), story_id=story_id
        )
        await self._enrich_identity_records(records, story_id)
        return _person_record(records[0]) if records else None

    async def find_person_candidates(
        self, name: str, story_id: str = "default"
    ) -> list[dict]:
        """Search by display name or alias; never creates a Person."""
        records = await self._run(
            queries.FIND_PERSON_CANDIDATES_BY_NAME, name=name, story_id=story_id
        )
        await self._enrich_identity_records(records, story_id)
        return [_person_record(record) for record in records]

    async def find_partial_name_candidates(
        self, name: str, story_id: str = "default"
    ) -> list[dict]:
        """Retrieve only strict word-prefix name/alias candidates, by story."""
        normalized = canonical_name(name)
        if not normalized:
            return []
        records = await self._run(
            queries.FIND_PERSON_CANDIDATES_BY_FIRST_NAME,
            first=normalized.casefold().split()[0], story_id=story_id,
        )
        await self._enrich_identity_records(records, story_id)
        people = [_person_record(record) for record in records]
        return [
            person for person in people
            if any(
                names_partially_match(normalized, known)
                for known in (person.get("name"), *(person.get("aliases") or []))
                if known
            )
        ]

    async def canonicalize_person_names(self) -> int:
        """One-time, idempotent display capitalization of stored names."""
        rows = await self._run(queries.LIST_NAMED_PERSONS)
        changed = 0
        for row in rows:
            normalized = canonical_name(row["name"])
            if normalized and normalized != row["name"]:
                await self.rename_person(
                    row["person_id"], normalized, story_id=row["story_id"]
                )
                changed += 1
        return changed

    async def _enrich_identity_records(
        self, records: list[dict], story_id: str = "default"
    ) -> None:
        """Overlay active RelationshipVersions onto legacy identity evidence."""
        if not records:
            return
        state = await self.get_timeline_state(story_id)
        event_id = state.get("active_event_id")
        if not event_id:
            return
        versions = await self.get_relationship_versions_at_event(
            event_id, story_id=story_id
        )
        evidence: dict[str, dict[str, set[str]]] = {}
        for version in versions:
            if (version.get("relation_category") != "family"
                    or version.get("target_kind") != "person"):
                continue
            source, target = version["source_id"], version["target_ref"]
            relation = version["relation_type"]
            evidence.setdefault(source, {})
            evidence.setdefault(target, {})
            if relation == "parent_of":
                evidence[source].setdefault("child_ids", set()).add(target)
                evidence[target].setdefault("parent_ids", set()).add(source)
            elif relation == "spouse_of":
                evidence[source].setdefault("spouse_ids", set()).add(target)
                evidence[target].setdefault("spouse_ids", set()).add(source)
            elif relation == "sibling_of":
                evidence[source].setdefault("sibling_ids", set()).add(target)
                evidence[target].setdefault("sibling_ids", set()).add(source)
        # Candidate clues must reflect the active versioned attributes too.
        # Legacy HAS_ATTRIBUTE nodes alone are not the authoritative store.
        active_single = {}
        for attr in await self.get_attribute_versions_at_event(
            event_id, story_id=story_id
        ):
            if attr.get("cardinality") == "single":
                active_single.setdefault(attr["person_id"], {})[
                    attr.get("key_normalized") or normalize_attribute_key(attr["key"])
                ] = attr.get("value")
        for record in records:
            person_id = (record.get("p") or {}).get("person_id")
            for key, values in evidence.get(person_id, {}).items():
                record[key] = sorted(set(record.get(key, [])) | values)
            current_attributes = {
                normalize_attribute_key(item["key"]): item.get("value")
                for item in record.get("attributes", []) if item.get("key")
            }
            current_attributes.update(active_single.get(person_id, {}))
            record["attributes"] = [
                {"key": key, "value": value}
                for key, value in sorted(current_attributes.items())
            ]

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
        story_id: str = "default",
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
            story_id=story_id,
        )
        active_state = await self.get_timeline_state(story_id)
        if active_state.get("active_event_id"):
            all_unnamed = await self._run(
                queries.GET_ALL_UNNAMED_PERSONS, story_id=story_id
            )
            by_id = {(record.get("p") or {}).get("person_id"): record
                     for record in records}
            for record in all_unnamed:
                by_id.setdefault((record.get("p") or {}).get("person_id"), record)
            records = list(by_id.values())
            await self._enrich_identity_records(records, story_id)
        people = [_person_record(record) for record in records]
        required = {
            "parent_ids": set(parent_ids or []),
            "spouse_ids": set(spouse_ids or []),
            "sibling_ids": set(sibling_ids or []),
            "child_ids": set(child_ids or []),
            "younger_sibling_ids": set(younger_sibling_ids or []),
            "older_sibling_ids": set(older_sibling_ids or []),
        }
        return [person for person in people
                if all(values.issubset(set(person.get(key) or []))
                       for key, values in required.items())
                and (sex is Sex.UNKNOWN or person.get("sex") in {
                    Sex.UNKNOWN.value, sex.value
                })
                and (birth_order is None or person.get("birth_order") is None
                     or person.get("birth_order") == birth_order)
                and (sibling_position is None
                     or person.get("sibling_position") is None
                     or person.get("sibling_position") == sibling_position.value)
                and (sex_position is None or person.get("sex_position") is None
                     or person.get("sex_position") == sex_position.value)]

    async def find_child_candidates(
        self, parent_ids: list[str], story_id: str = "default"
    ) -> list[dict]:
        """Return all shared children, including already-named children."""
        records = await self._run(
            queries.FIND_CHILD_CANDIDATES,
            parent_ids=[_id(value, "parent_id") for value in parent_ids],
            story_id=story_id,
        )
        active = await self._run(
            queries.GET_ALL_PERSONS_IDENTITY, story_id=story_id
        )
        await self._enrich_identity_records(active, story_id)
        by_id = {(record.get("p") or {}).get("person_id"): record
                 for record in records}
        for record in active:
            person = _person_record(record)
            if set(parent_ids).issubset(set(person.get("parent_ids") or [])):
                by_id.setdefault(person["person_id"], record)
        return [_person_record(record) for record in by_id.values()]

    async def find_child_candidates_for_any_parent(
        self, parent_ids: list[str], story_id: str = "default"
    ) -> list[dict]:
        """Return children connected to at least one supplied parent."""
        records = await self._run(
            queries.FIND_CHILD_CANDIDATES_FOR_ANY_PARENT,
            parent_ids=[_id(value, "parent_id") for value in parent_ids],
            story_id=story_id,
        )
        results = []
        for record in records:
            person = _person_record(record)
            person["matched_parent_ids"] = [
                value for value in record.get("matched_parent_ids", []) if value
            ]
            results.append(person)
        active = await self._run(
            queries.GET_ALL_PERSONS_IDENTITY, story_id=story_id
        )
        await self._enrich_identity_records(active, story_id)
        existing_ids = {person["person_id"] for person in results}
        requested = set(parent_ids)
        for record in active:
            person = _person_record(record)
            matched = requested & set(person.get("parent_ids") or [])
            if matched and person["person_id"] not in existing_ids:
                person["matched_parent_ids"] = sorted(matched)
                results.append(person)
        return results

    async def rename_person(
        self, person_id: UUID | str, name: str, story_id: str = "default"
    ) -> bool:
        name = canonical_name(name) or ""
        if not name:
            raise ValueError("A Person display name cannot be blank")

        async def transaction(tx):
            await (await tx.run(
                queries.LOCK_TIMELINE_STATE, story_id=story_id
            )).consume()
            records = await (await tx.run(
                queries.RENAME_PERSON,
                person_id=_id(person_id), name=name,
            )).data()
            if records and records[0].get("changed"):
                await (await tx.run(
                    queries.BUMP_CHARACTER_MAP_REVISION, story_id=story_id
                )).consume()
            return records

        records = await self._execute_write(transaction)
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
        story_id: str = "default",
    ) -> None:
        """Atomically name an existing Person and enrich compatible clues."""
        name = canonical_name(name) or ""
        if not name:
            raise ValueError("A Person display name cannot be blank")

        async def transaction(tx):
            await (await tx.run(
                queries.LOCK_TIMELINE_STATE, story_id=story_id
            )).consume()
            records = await (await tx.run(
                queries.ASSIGN_PERSON_NAME_AND_CLUES,
                person_id=_id(person_id),
                name=name,
                sex=sex.value,
                birth_order=birth_order,
                sibling_position=(
                    sibling_position.value if sibling_position else None
                ),
                sex_position=sex_position.value if sex_position else None,
            )).data()
            if records and records[0].get("changed"):
                await (await tx.run(
                    queries.BUMP_CHARACTER_MAP_REVISION, story_id=story_id
                )).consume()
            return records

        records = await self._execute_write(transaction)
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
        story_id: str = "default",
    ) -> dict[str, bool]:
        """Fill unknown clues, reporting rather than overwriting conflicts."""

        async def transaction(tx):
            await (await tx.run(
                queries.LOCK_TIMELINE_STATE, story_id=story_id
            )).consume()
            records = await (await tx.run(
                queries.UPDATE_PERSON_CLUES,
                person_id=_id(person_id),
                sex=sex.value,
                birth_order=birth_order,
                sibling_position=(
                    sibling_position.value if sibling_position else None
                ),
                sex_position=sex_position.value if sex_position else None,
            )).data()
            if records and records[0].get("changed"):
                await (await tx.run(
                    queries.BUMP_CHARACTER_MAP_REVISION, story_id=story_id
                )).consume()
            return records

        records = await self._execute_write(transaction)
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

    async def add_person_alias(
        self, person_id: UUID | str, alias: str, story_id: str = "default"
    ) -> None:
        alias = canonical_name(alias) or ""
        if not alias:
            raise ValueError("A Person alias cannot be blank")

        async def transaction(tx):
            await (await tx.run(
                queries.LOCK_TIMELINE_STATE, story_id=story_id
            )).consume()
            records = await (await tx.run(
                queries.ADD_PERSON_ALIAS, person_id=_id(person_id), alias=alias
            )).data()
            if records and records[0].get("changed"):
                await (await tx.run(
                    queries.BUMP_CHARACTER_MAP_REVISION, story_id=story_id
                )).consume()
            return records

        records = await self._execute_write(transaction)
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
            affected_stories = {"default"}
            story_result = await tx.run(
                queries.GET_CONSOLIDATION_ATTRIBUTE_STORIES,
                keep_id=keep,
                duplicate_id=duplicate,
            )
            for row in await story_result.data():
                if row.get("story_id"):
                    affected_stories.add(row["story_id"])
            for affected_story in sorted(affected_stories):
                await (await tx.run(
                    queries.LOCK_TIMELINE_STATE,
                    story_id=affected_story,
                )).consume()
            snapshot_result = await tx.run(
                queries.GET_CONSOLIDATION_SNAPSHOT,
                keep_id=keep,
                duplicate_id=duplicate,
            )
            snapshots = await snapshot_result.data()
            if not snapshots:
                existing_result = await tx.run(
                    queries.GET_PERSON_MERGE_STATE, person_id=keep
                )
                existing = await existing_result.data()
                if existing and duplicate in list(
                    existing[0].get("merged_person_ids") or []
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

            version_result = await tx.run(
                queries.GET_CONSOLIDATION_ATTRIBUTE_VERSIONS,
                keep_id=keep,
                duplicate_id=duplicate,
            )
            _validate_attribute_version_merge(await version_result.data())

            relationship_version_result = await tx.run(
                queries.GET_CONSOLIDATION_RELATIONSHIP_VERSIONS,
                keep_id=keep, duplicate_id=duplicate,
            )
            _validate_relationship_version_merge(
                await relationship_version_result.data(), keep, duplicate
            )
            await (await tx.run(
                queries.REASSIGN_CONSOLIDATED_RELATIONSHIP_VERSIONS,
                keep_id=keep, duplicate_id=duplicate,
            )).consume()

            merge_result = await tx.run(
                queries.CONSOLIDATE_PERSONS,
                keep_id=keep,
                duplicate_id=duplicate,
            )
            rows = await merge_result.data()
            if not rows:
                raise GraphMutationError("Person consolidation did not complete")
            for affected_story in sorted(affected_stories):
                await (await tx.run(
                    queries.BUMP_CHARACTER_MAP_REVISION,
                    story_id=affected_story,
                )).consume()
            return rows[0]["person_id"]

        return await self._execute_write(transaction)

    async def set_attribute(
        self, person_id: UUID | str, attr: CharacterAttribute,
        story_id: str = "default",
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

    async def mutate_attribute_version(
        self,
        person_id: UUID | str,
        *,
        story_id: str,
        key: str,
        value,
        operation: AttributeOperation = AttributeOperation.ADD,
        event_id: UUID | str | None = None,
        append_event_id: UUID | str | None = None,
        event_description: str = "Attribute updated",
        trigger_utterance: str = "",
        expected_fact_order: int | None = None,
        target_fact_id: UUID | str | None = None,
        corrected_valid_from_event_id: UUID | str | None = None,
        corrected_valid_to_event_id: UUID | str | None = None,
        clear_valid_to: bool = False,
    ) -> dict:
        """Atomically mutate AttributeVersion history at one stable event.

        When ``append_event_id`` is supplied, the timeline event and Attribute
        transition are committed in the same transaction. A rejected or
        idempotent mutation therefore cannot leave a false event behind.
        """
        person = _id(person_id)
        if bool(event_id) == bool(append_event_id):
            raise ValueError("Supply exactly one existing event_id or append_event_id")
        target_event_id = _id(event_id or append_event_id, "event_id")
        target_fact = (
            _id(target_fact_id, "fact_id") if target_fact_id is not None else None
        )
        corrected_from = (
            _id(corrected_valid_from_event_id, "corrected_valid_from_event_id")
            if corrected_valid_from_event_id is not None else None
        )
        corrected_to = (
            _id(corrected_valid_to_event_id, "corrected_valid_to_event_id")
            if corrected_valid_to_event_id is not None else None
        )
        serialized = _serialize_attribute_value(value)
        cardinality = cardinality_for_key(key)
        new_fact_id = str(uuid4())

        async def transaction(tx):
            await (await tx.run(
                queries.LOCK_TIMELINE_STATE, story_id=story_id
            )).consume()
            timeline_result = await tx.run(
                queries.GET_TIMELINE_EVENTS_FOR_UPDATE, story_id=story_id
            )
            timeline_records = await timeline_result.data()
            events = [dict(record["event"]) for record in timeline_records]
            event_by_id = {event["event_id"]: event for event in events}
            rekey_rows = []
            event_created = append_event_id is not None

            if event_created:
                if target_event_id in event_by_id:
                    raise GraphMutationError("The proposed timeline event_id already exists")
                working_events = [dict(event) for event in events]
                order_key = append_order_key(
                    working_events[-1].get("order_key") if working_events else None
                )
                if order_key is None:
                    new_keys = rebalanced_order_keys(len(working_events))
                    rekey_rows = [
                        {"event_id": existing["event_id"], "order_key": new_key}
                        for existing, new_key in zip(working_events, new_keys)
                    ]
                    for existing, new_key in zip(working_events, new_keys):
                        existing["order_key"] = new_key
                    order_key = append_order_key(
                        working_events[-1].get("order_key")
                        if working_events else None
                    )
                if order_key is None:
                    raise GraphMutationError("Timeline order-key allocation failed")
                next_fact_order = max(
                    (existing.get("fact_order") or 0 for existing in events),
                    default=0,
                ) + 1
                if (
                    expected_fact_order is not None
                    and next_fact_order != expected_fact_order
                ):
                    raise GraphMutationError(
                        "Timeline advanced before the Attribute mutation"
                    )
                target_event = {
                    "event_id": target_event_id,
                    "order_key": order_key,
                    "fact_order": next_fact_order,
                }
                event_by_id = {
                    existing["event_id"]: existing for existing in working_events
                }
                event_by_id[target_event_id] = target_event
            else:
                target_event = event_by_id.get(target_event_id)
                if target_event is None:
                    raise GraphMutationError(
                        "Attribute mutation event does not exist in this story"
                    )

            version_result = await tx.run(
                queries.GET_ATTRIBUTE_VERSIONS_FOR_UPDATE,
                person_id=person,
            )
            version_records = await version_result.data()
            if not version_records:
                raise GraphMutationError(f"No Person matched person_id {person}")
            versions = []
            for record in version_records:
                raw = record.get("version")
                if raw is None:
                    continue
                version = _attribute_version_record(raw)
                if version.get("story_id") != story_id:
                    continue
                start = event_by_id.get(version.get("valid_from_event_id"))
                end_id = version.get("valid_to_event_id")
                end = event_by_id.get(end_id) if end_id else None
                if start is None or (end_id and end is None):
                    raise GraphMutationError(
                        f"AttributeVersion {version.get('fact_id')} has an invalid event boundary"
                    )
                version["from_order"] = decode_order_key(start["order_key"])
                version["to_order"] = (
                    decode_order_key(end["order_key"]) if end else None
                )
                versions.append(version)

            corrected_from_event = (
                event_by_id.get(corrected_from) if corrected_from else None
            )
            corrected_to_event = event_by_id.get(corrected_to) if corrected_to else None
            if corrected_from and corrected_from_event is None:
                raise GraphMutationError("Corrected start event is outside this story")
            if corrected_to and corrected_to_event is None:
                raise GraphMutationError("Corrected end event is outside this story")

            plan = plan_attribute_mutation(
                versions,
                operation=operation,
                event_id=target_event_id,
                event_order=decode_order_key(target_event["order_key"]),
                key=key,
                value=serialized,
                cardinality=cardinality,
                new_fact_id=new_fact_id,
                target_fact_id=target_fact,
                corrected_from_event_id=corrected_from,
                corrected_from_order=(
                    decode_order_key(corrected_from_event["order_key"])
                    if corrected_from_event else None
                ),
                corrected_to_event_id=corrected_to,
                corrected_to_order=(
                    decode_order_key(corrected_to_event["order_key"])
                    if corrected_to_event else None
                ),
                clear_corrected_to=clear_valid_to,
            )
            changed = bool(plan["updates"] or plan["create"])
            if not changed:
                existing = next(
                    version for version in versions
                    if version["fact_id"] == plan["fact_id"]
                )
                return {
                    "version": existing,
                    "event_created": False,
                    "event": None,
                    "idempotent": True,
                }

            if event_created:
                if rekey_rows:
                    await (await tx.run(
                        queries.TEMPORARILY_REKEY_TIMELINE_EVENTS,
                        story_id=story_id,
                        events=rekey_rows,
                    )).consume()
                    await (await tx.run(
                        queries.FINALIZE_TIMELINE_EVENT_KEYS,
                        story_id=story_id,
                        events=rekey_rows,
                    )).consume()
                created_event = await tx.run(
                    queries.CREATE_TIMELINE_EVENT,
                    story_id=story_id,
                    event_id=target_event_id,
                    order_key=target_event["order_key"],
                    fact_order=target_event["fact_order"],
                    description=event_description,
                    trigger_utterance=trigger_utterance,
                    story_date=None,
                )
                event_rows = await created_event.data()
                if not event_rows:
                    raise GraphMutationError("Timeline event creation did not complete")
                await (await tx.run(
                    queries.SET_ACTIVE_TIMELINE_EVENT,
                    story_id=story_id,
                    event_id=target_event_id,
                )).consume()

            persisted = None
            for update in plan["updates"]:
                update_result = await tx.run(
                    queries.UPDATE_ATTRIBUTE_VERSION,
                    person_id=person,
                    fact_id=update["fact_id"],
                    value=update["value"],
                    valid_from_event_id=update["valid_from_event_id"],
                    valid_to_event_id=update.get("valid_to_event_id"),
                    correction_event_id=(
                        target_event_id
                        if operation is AttributeOperation.CORRECT else None
                    ),
                    correction_utterance=(
                        trigger_utterance
                        if operation is AttributeOperation.CORRECT else None
                    ),
                )
                update_rows = await update_result.data()
                if not update_rows:
                    raise GraphMutationError("AttributeVersion update target disappeared")
                if update["fact_id"] == plan["fact_id"]:
                    persisted = _attribute_version_record(update_rows[0]["version"])
            if plan["create"]:
                create = plan["create"]
                create_result = await tx.run(
                    queries.CREATE_ATTRIBUTE_VERSION,
                    person_id=person,
                    story_id=story_id,
                    fact_id=create["fact_id"],
                    key=create["key"],
                    key_normalized=create["key_normalized"],
                    value=create["value"],
                    cardinality=create["cardinality"],
                    valid_from_event_id=create["valid_from_event_id"],
                    valid_to_event_id=create.get("valid_to_event_id"),
                    provenance_event_id=target_event_id,
                    source_utterance=trigger_utterance,
                    legacy_attribute_element_id=None,
                    legacy_valid_from=None,
                    legacy_valid_until=None,
                    legacy_metadata_json=None,
                    legacy_link_metadata_json=None,
                )
                create_rows = await create_result.data()
                if not create_rows:
                    raise GraphMutationError("AttributeVersion creation failed")
                persisted = _attribute_version_record(create_rows[0]["version"])
            return {
                "version": persisted,
                "event_created": event_created,
                "event": target_event if event_created else None,
                "idempotent": False,
            }

        return await self._execute_write(transaction)

    async def get_attribute_versions(
        self, person_id: UUID | str, *, story_id: str = "default"
    ) -> list[dict]:
        person = _id(person_id)
        records = await self._run(
            queries.GET_ATTRIBUTE_VERSIONS_FOR_UPDATE, person_id=person
        )
        return [
            _attribute_version_record(record["version"])
            for record in records
            if record.get("version") is not None
            and record["version"].get("story_id") == story_id
        ]

    async def get_attribute_versions_at_event(
        self, event_id: UUID | str, *, story_id: str = "default"
    ) -> list[dict]:
        normalized_event_id = _id(event_id, "event_id")
        events = await self.get_timeline_events(story_id)
        if normalized_event_id not in {
            event["event_id"] for event in events
        }:
            raise GraphMutationError(
                "Attribute retrieval event does not exist in this story"
            )
        records = await self._run(
            queries.GET_ATTRIBUTE_VERSIONS_AT_EVENT,
            story_id=story_id,
            event_id=normalized_event_id,
        )
        versions = [
            {"person_id": record["person_id"], **_attribute_version_record(record["version"])}
            for record in records
        ]
        seen_single = set()
        for version in versions:
            if version.get("cardinality") != "single":
                continue
            signature = (version["person_id"], version["key_normalized"])
            if signature in seen_single:
                raise GraphMutationError(
                    "Overlapping SINGLE AttributeVersions detected during retrieval"
                )
            seen_single.add(signature)
        return versions

    async def reconcile_child_group(
        self,
        parent_ids: list[str],
        updates: list[dict],
        creations: list[dict],
        valid_from: int | None,
        story_id: str = "default",
    ) -> None:
        """Apply child clues, creations, and all parent edges atomically."""
        normalized_updates = [
            {**row, "person_id": _id(row["person_id"])} for row in updates
        ]
        normalized_creations = [
            {**row, "person_id": _id(row["person_id"])} for row in creations
        ]
        async def transaction(tx):
            await (await tx.run(
                queries.LOCK_TIMELINE_STATE, story_id=story_id
            )).consume()
            records = await (await tx.run(
                queries.RECONCILE_CHILD_GROUP,
                parent_ids=[_id(value, "parent_id") for value in parent_ids],
                updates=normalized_updates,
                creations=normalized_creations,
                valid_from=valid_from,
                story_id=story_id,
            )).data()
            if records and records[0].get("changed"):
                await (await tx.run(
                    queries.BUMP_CHARACTER_MAP_REVISION, story_id=story_id
                )).consume()
            return records

        records = await self._execute_write(transaction)
        if not records:
            raise GraphMutationError(
                "Child group reconciliation failed endpoint or clue validation"
            )

    async def reconcile_child_group_versioned(
        self,
        parent_ids: list[str],
        updates: list[dict],
        creations: list[dict],
        valid_from: int,
        *,
        story_id: str,
        append_event_id: UUID | str,
        event_description: str,
        trigger_utterance: str,
        expected_fact_order: int,
    ) -> dict:
        """Atomically reconcile a counted family and its temporal facts.

        Legacy FAMILY edges remain as resolver compatibility evidence, but are
        marked migrated.  The authoritative facts are RelationshipVersions
        sharing the one event created by this transaction.
        """
        parents = [_id(value, "parent_id") for value in parent_ids]
        normalized_updates = [
            {**row, "person_id": _id(row["person_id"])} for row in updates
        ]
        normalized_creations = [
            {**row, "person_id": _id(row["person_id"])} for row in creations
        ]
        child_ids = [
            row["person_id"] for row in normalized_updates + normalized_creations
        ]
        event_id = _id(append_event_id, "event_id")
        relationship_ids = {
            (parent_id, child_id): str(uuid4())
            for parent_id in parents
            for child_id in child_ids
        }

        async def transaction(tx):
            await (await tx.run(
                queries.LOCK_TIMELINE_STATE, story_id=story_id
            )).consume()
            timeline_rows = await (await tx.run(
                queries.GET_TIMELINE_EVENTS_FOR_UPDATE, story_id=story_id
            )).data()
            events = [dict(row["event"]) for row in timeline_rows]
            if event_id in {row["event_id"] for row in events}:
                raise GraphMutationError("The proposed timeline event_id already exists")

            reconciled = await (await tx.run(
                queries.RECONCILE_CHILD_GROUP,
                parent_ids=parents,
                updates=normalized_updates,
                creations=normalized_creations,
                valid_from=valid_from,
                story_id=story_id,
            )).data()
            if not reconciled:
                raise GraphMutationError(
                    "Child group reconciliation failed endpoint or clue validation"
                )

            version_rows = await (await tx.run(
                queries.GET_STORY_RELATIONSHIP_VERSIONS_FOR_UPDATE,
                story_id=story_id,
            )).data()
            active_parent_pairs = {
                (str(version.get("source_id")), str(version.get("target_ref")))
                for row in version_rows
                for version in [dict(row["version"])]
                if version.get("relation_category") == "family"
                and version.get("relation_type") == "parent_of"
                and version.get("target_kind") == "person"
                and version.get("valid_to_event_id") is None
            }
            missing_pairs = [
                pair for pair in relationship_ids if pair not in active_parent_pairs
            ]
            identity_changed = bool(reconciled[0].get("changed"))
            if not identity_changed and not missing_pairs:
                return {
                    "idempotent": True,
                    "event_created": False,
                    "event": None,
                    "child_ids": child_ids,
                    "relationship_ids": [],
                }

            order_key = append_order_key(
                events[-1].get("order_key") if events else None
            )
            if order_key is None:
                keys = rebalanced_order_keys(len(events))
                rekey_rows = [
                    {"event_id": row["event_id"], "order_key": key}
                    for row, key in zip(events, keys)
                ]
                if rekey_rows:
                    await (await tx.run(
                        queries.TEMPORARILY_REKEY_TIMELINE_EVENTS,
                        story_id=story_id,
                        events=rekey_rows,
                    )).consume()
                    await (await tx.run(
                        queries.FINALIZE_TIMELINE_EVENT_KEYS,
                        story_id=story_id,
                        events=rekey_rows,
                    )).consume()
                    for row, key in zip(events, keys):
                        row["order_key"] = key
                order_key = append_order_key(
                    events[-1].get("order_key") if events else None
                )
            if order_key is None:
                raise GraphMutationError("Timeline order-key allocation failed")
            fact_order = max(
                (row.get("fact_order") or 0 for row in events), default=0
            ) + 1
            if fact_order != expected_fact_order:
                raise GraphMutationError(
                    "Timeline advanced before the child-group mutation"
                )
            created = await (await tx.run(
                queries.CREATE_TIMELINE_EVENT,
                story_id=story_id,
                event_id=event_id,
                order_key=order_key,
                fact_order=fact_order,
                description=event_description,
                trigger_utterance=trigger_utterance,
                story_date=None,
            )).data()
            if not created:
                raise GraphMutationError("Timeline event creation did not complete")
            await (await tx.run(
                queries.SET_ACTIVE_TIMELINE_EVENT,
                story_id=story_id,
                event_id=event_id,
            )).consume()

            persisted_ids = []
            for source_id, target_id in missing_pairs:
                relationship_id = relationship_ids[(source_id, target_id)]
                rows = await (await tx.run(
                    queries.CREATE_RELATIONSHIP_VERSION,
                    relationship_id=relationship_id,
                    story_id=story_id,
                    source_id=source_id,
                    target_id=target_id,
                    target_ref=target_id,
                    target_kind="person",
                    relation_type="parent_of",
                    relation_category="family",
                    valid_from_event_id=event_id,
                    valid_to_event_id=None,
                    provenance_event_id=event_id,
                    source_utterance=trigger_utterance,
                    legacy_relationship_type="FAMILY",
                    legacy_element_id=None,
                    legacy_valid_from=valid_from,
                    legacy_valid_until=None,
                    legacy_metadata_json=None,
                )).data()
                if not rows:
                    raise GraphMutationError(
                        "Child parent RelationshipVersion creation failed"
                    )
                marked = await (await tx.run(
                    queries.MARK_FAMILY_EDGE_MIGRATED,
                    source_id=source_id,
                    target_id=target_id,
                    relation_type="parent_of",
                    relationship_id=relationship_id,
                )).data()
                if not marked or int(marked[0].get("marked") or 0) != 1:
                    raise GraphMutationError(
                        "Child parent compatibility edge migration failed"
                    )
                persisted_ids.append(relationship_id)
            return {
                "idempotent": False,
                "event_created": True,
                "event": dict(created[0]["event"]),
                "child_ids": child_ids,
                "relationship_ids": persisted_ids,
            }

        return await self._execute_write(transaction)

    # ------------------------------------------------------------------
    # Relationships
    # ------------------------------------------------------------------

    async def mutate_relationship_version(
        self, source_id: UUID | str, *, story_id: str, target_ref: UUID | str,
        target_kind: str, relation_type: str, relation_category: str,
        operation: RelationshipOperation = RelationshipOperation.ADD,
        event_id: UUID | str | None = None,
        append_event_id: UUID | str | None = None,
        event_description: str = "Relationship updated",
        trigger_utterance: str = "", expected_fact_order: int | None = None,
        target_relationship_id: UUID | str | None = None,
        previous_relationship_id: UUID | str | None = None,
        corrected_valid_from_event_id: UUID | str | None = None,
        corrected_valid_to_event_id: UUID | str | None = None,
        clear_valid_to: bool = False,
    ) -> dict:
        """Atomically apply one event-bounded relationship mutation."""
        source = _id(source_id)
        target_kind = target_kind.lower()
        if target_kind not in {"person", "concept"}:
            raise ValueError("target_kind must be person or concept")
        target = _id(target_ref, "target_id") if target_kind == "person" \
            else str(target_ref).strip()
        if not target:
            raise ValueError("target_ref cannot be blank")
        relation_category = relation_category.lower()
        relation_type = relation_type.lower()
        if relation_category == "family" and relation_type == "child_of":
            if target_kind != "person":
                raise ValueError("child_of requires a Person target")
            source, target = target, source
            relation_type = "parent_of"
        if bool(event_id) == bool(append_event_id):
            raise ValueError("Supply exactly one existing event_id or append_event_id")
        target_event_id = _id(event_id or append_event_id, "event_id")
        normalize_optional = lambda value, field: (
            _id(value, field) if value is not None else None
        )
        target_relationship = normalize_optional(
            target_relationship_id, "relationship_id"
        )
        previous_relationship = normalize_optional(
            previous_relationship_id, "previous_relationship_id"
        )
        corrected_from = normalize_optional(
            corrected_valid_from_event_id, "corrected_valid_from_event_id"
        )
        corrected_to = normalize_optional(
            corrected_valid_to_event_id, "corrected_valid_to_event_id"
        )
        new_relationship_id = str(uuid4())

        async def transaction(tx):
            await (await tx.run(
                queries.LOCK_TIMELINE_STATE, story_id=story_id
            )).consume()
            timeline_rows = await (await tx.run(
                queries.GET_TIMELINE_EVENTS_FOR_UPDATE, story_id=story_id
            )).data()
            events = [dict(row["event"]) for row in timeline_rows]
            event_by_id = {row["event_id"]: row for row in events}
            rekey_rows = []
            event_created = append_event_id is not None
            if event_created:
                if target_event_id in event_by_id:
                    raise GraphMutationError("The proposed timeline event_id already exists")
                working = [dict(row) for row in events]
                order_key = append_order_key(
                    working[-1].get("order_key") if working else None
                )
                if order_key is None:
                    keys = rebalanced_order_keys(len(working))
                    rekey_rows = [{"event_id": row["event_id"], "order_key": key}
                                  for row, key in zip(working, keys)]
                    for row, key in zip(working, keys):
                        row["order_key"] = key
                    order_key = append_order_key(
                        working[-1].get("order_key") if working else None
                    )
                fact_order = max(
                    (row.get("fact_order") or 0 for row in events), default=0
                ) + 1
                if expected_fact_order is not None and fact_order != expected_fact_order:
                    raise GraphMutationError("Timeline advanced before the relationship mutation")
                target_event = {"event_id": target_event_id,
                                "order_key": order_key, "fact_order": fact_order}
                event_by_id = {row["event_id"]: row for row in working}
                event_by_id[target_event_id] = target_event
            else:
                target_event = event_by_id.get(target_event_id)
                if target_event is None:
                    raise GraphMutationError(
                        "Relationship mutation event does not exist in this story"
                    )

            canonical_source, canonical_target = canonical_endpoints(
                source, target, category=relation_category,
                relation_type=relation_type, target_kind=target_kind,
            )
            endpoint_rows = await (await tx.run(
                queries.VALIDATE_RELATIONSHIP_ENDPOINTS,
                source_id=canonical_source,
                target_id=(canonical_target if target_kind == "person" else None),
                target_ref=canonical_target, target_kind=target_kind,
            )).data()
            if not endpoint_rows or endpoint_rows[0].get("target_reference") is None:
                raise RelationshipMutationError(
                    "Relationship endpoints must already exist in the story"
                )
            target_order = decode_order_key(target_event["order_key"])
            compatible_fact_orders = [
                row.get("fact_order") for row in event_by_id.values()
                if row.get("fact_order") is not None
                and decode_order_key(row["order_key"]) <= target_order
            ]
            compatibility_order = max(compatible_fact_orders, default=None)
            endpoint = endpoint_rows[0]
            for label in ("source", "target"):
                if label == "target" and target_kind != "person":
                    continue
                exists_from = endpoint.get(f"{label}_exists_from")
                exists_until = endpoint.get(f"{label}_exists_until")
                if compatibility_order is None or (
                    exists_from is not None and exists_from > compatibility_order
                ) or (
                    exists_until is not None and exists_until < compatibility_order
                ):
                    raise RelationshipMutationError(
                        f"Relationship cannot be active before its {label} endpoint exists"
                    )

            version_rows = await (await tx.run(
                queries.GET_STORY_RELATIONSHIP_VERSIONS_FOR_UPDATE,
                story_id=story_id,
            )).data()
            versions = []
            for row in version_rows:
                version = _relationship_version_record(row["version"])
                start = event_by_id.get(version.get("valid_from_event_id"))
                end_id = version.get("valid_to_event_id")
                end = event_by_id.get(end_id) if end_id else None
                if start is None or (end_id and end is None):
                    raise GraphMutationError(
                        f"RelationshipVersion {version.get('relationship_id')} has an invalid boundary"
                    )
                version["from_order"] = decode_order_key(start["order_key"])
                version["to_order"] = decode_order_key(end["order_key"]) if end else None
                versions.append(version)
            corrected_from_event = event_by_id.get(corrected_from) if corrected_from else None
            corrected_to_event = event_by_id.get(corrected_to) if corrected_to else None
            if corrected_from and corrected_from_event is None:
                raise RelationshipMutationError("Corrected start event is outside this story")
            if corrected_to and corrected_to_event is None:
                raise RelationshipMutationError("Corrected end event is outside this story")
            plan = plan_relationship_mutation(
                versions, operation=operation, event_id=target_event_id,
                event_order=target_order, source_id=canonical_source,
                target_ref=canonical_target,
                target_kind=target_kind, relation_type=relation_type,
                relation_category=relation_category,
                new_relationship_id=new_relationship_id,
                target_relationship_id=target_relationship,
                previous_relationship_id=previous_relationship,
                corrected_from_event_id=corrected_from,
                corrected_from_order=(decode_order_key(corrected_from_event["order_key"])
                                      if corrected_from_event else None),
                corrected_to_event_id=corrected_to,
                corrected_to_order=(decode_order_key(corrected_to_event["order_key"])
                                    if corrected_to_event else None),
                clear_corrected_to=clear_valid_to,
            )
            changed = bool(plan["updates"] or plan["create"])
            if not changed:
                existing = next(row for row in versions
                                if row["relationship_id"] == plan["relationship_id"])
                return {"version": existing, "event_created": False,
                        "event": None, "idempotent": True}
            if event_created:
                if rekey_rows:
                    await (await tx.run(
                        queries.TEMPORARILY_REKEY_TIMELINE_EVENTS,
                        story_id=story_id, events=rekey_rows,
                    )).consume()
                    await (await tx.run(
                        queries.FINALIZE_TIMELINE_EVENT_KEYS,
                        story_id=story_id, events=rekey_rows,
                    )).consume()
                created = await (await tx.run(
                    queries.CREATE_TIMELINE_EVENT, story_id=story_id,
                    event_id=target_event_id, order_key=target_event["order_key"],
                    fact_order=target_event["fact_order"], description=event_description,
                    trigger_utterance=trigger_utterance, story_date=None,
                )).data()
                if not created:
                    raise GraphMutationError("Timeline event creation did not complete")
                await (await tx.run(
                    queries.SET_ACTIVE_TIMELINE_EVENT, story_id=story_id,
                    event_id=target_event_id,
                )).consume()
            persisted = None
            for update in plan["updates"]:
                rows = await (await tx.run(
                    queries.UPDATE_RELATIONSHIP_VERSION,
                    relationship_id=update["relationship_id"],
                    source_id=update["source_id"],
                    target_id=(update["target_ref"] if update["target_kind"] == "person" else None),
                    target_ref=update["target_ref"], target_kind=update["target_kind"],
                    relation_type=update["relation_type"],
                    relation_category=update["relation_category"],
                    valid_from_event_id=update["valid_from_event_id"],
                    valid_to_event_id=update.get("valid_to_event_id"),
                    correction_event_id=(target_event_id if operation is RelationshipOperation.CORRECT else None),
                    correction_utterance=(trigger_utterance if operation is RelationshipOperation.CORRECT else None),
                )).data()
                if not rows:
                    raise GraphMutationError("RelationshipVersion update target disappeared")
                if update["relationship_id"] == plan["relationship_id"]:
                    persisted = _relationship_version_record(rows[0]["version"])
            if plan["create"]:
                create = plan["create"]
                rows = await (await tx.run(
                    queries.CREATE_RELATIONSHIP_VERSION,
                    relationship_id=create["relationship_id"], story_id=story_id,
                    source_id=create["source_id"],
                    target_id=(create["target_ref"] if create["target_kind"] == "person" else None),
                    target_ref=create["target_ref"], target_kind=create["target_kind"],
                    relation_type=create["relation_type"], relation_category=create["relation_category"],
                    valid_from_event_id=create["valid_from_event_id"],
                    valid_to_event_id=create.get("valid_to_event_id"),
                    provenance_event_id=target_event_id, source_utterance=trigger_utterance,
                    legacy_relationship_type=None, legacy_element_id=None,
                    legacy_valid_from=None, legacy_valid_until=None,
                    legacy_metadata_json=None,
                )).data()
                if not rows:
                    raise GraphMutationError("RelationshipVersion creation failed")
                persisted = _relationship_version_record(rows[0]["version"])
            if relation_category == "family" and not event_created:
                await (await tx.run(
                    queries.BUMP_CHARACTER_MAP_REVISION, story_id=story_id
                )).consume()
            return {"version": persisted, "event_created": event_created,
                    "event": target_event if event_created else None,
                    "idempotent": False}

        return await self._execute_write(transaction)

    async def get_relationship_versions(
        self, *, story_id: str = "default"
    ) -> list[dict]:
        records = await self._run(
            queries.GET_STORY_RELATIONSHIP_VERSIONS_FOR_UPDATE,
            story_id=story_id,
        )
        return [_relationship_version_record(row["version"]) for row in records]

    async def get_relationship_versions_at_event(
        self, event_id: UUID | str, *, story_id: str = "default"
    ) -> list[dict]:
        normalized = _id(event_id, "event_id")
        if normalized not in {event["event_id"] for event in await self.get_timeline_events(story_id)}:
            raise GraphMutationError(
                "Relationship retrieval event does not exist in this story"
            )
        rows = await self._run(
            queries.GET_RELATIONSHIP_VERSIONS_AT_EVENT,
            story_id=story_id, event_id=normalized,
        )
        versions = []
        for row in rows:
            version = _relationship_version_record(row["version"])
            version["source_name"] = row.get("source_name")
            version["target_name"] = row.get("target_name")
            versions.append(version)
        signatures = set()
        for version in versions:
            signature = (
                version["relation_category"], version["relation_type"],
                version["source_id"], version["target_kind"], version["target_ref"],
            )
            if signature in signatures:
                raise GraphMutationError(
                    "Duplicate equivalent active RelationshipVersions detected"
                )
            signatures.add(signature)
        return versions

    async def add_family_edge(
        self, edge: FamilyEdge, story_id: str = "default"
    ) -> None:
        source_id, target_id, relation = _canonical_family_edge(
            edge.source_id, edge.target_id, edge.relation
        )
        query = (
            queries.CREATE_SYMMETRIC_FAMILY_EDGE
            if relation in {
                FamilyRelation.SPOUSE_OF, FamilyRelation.SIBLING_OF,
                FamilyRelation.COUSIN_OF, FamilyRelation.RELATED_TO,
            }
            else queries.CREATE_FAMILY_EDGE
        )
        async def transaction(tx):
            await (await tx.run(
                queries.LOCK_TIMELINE_STATE, story_id=story_id
            )).consume()
            records = await (await tx.run(
                query,
                source_id=source_id,
                target_id=target_id,
                relation=relation.value,
                valid_from=edge.valid_from,
                valid_until=edge.valid_until,
            )).data()
            changed = bool(records) and (
                not records[0].get("reused_existing", False)
                if "reused_existing" in records[0]
                else True
            )
            if changed:
                await (await tx.run(
                    queries.BUMP_CHARACTER_MAP_REVISION, story_id=story_id
                )).consume()
            return records

        if self._driver is None:
            # Preserve the narrow mocked-_run contract used by legacy callers;
            # a real disconnected store still raises from _run.
            records = await self._run(
                query,
                source_id=source_id,
                target_id=target_id,
                relation=relation.value,
                valid_from=edge.valid_from,
                valid_until=edge.valid_until,
            )
        else:
            records = await self._execute_write(transaction)
        if not records:
            raise GraphMutationError(
                "Family relationship endpoints did not match existing Persons"
            )

    async def add_sibling_order(
        self,
        older_id: UUID | str,
        younger_id: UUID | str,
        valid_from: int | None = None,
        story_id: str = "default",
    ) -> None:
        sibling_source, sibling_target, _ = _canonical_family_edge(
            older_id, younger_id, FamilyRelation.SIBLING_OF
        )
        async def transaction(tx):
            await (await tx.run(
                queries.LOCK_TIMELINE_STATE, story_id=story_id
            )).consume()
            records = await (await tx.run(
                queries.CREATE_SIBLING_ORDER,
                older_id=_id(older_id, "older_id"),
                younger_id=_id(younger_id, "younger_id"),
                sibling_source_id=sibling_source,
                sibling_target_id=sibling_target,
                valid_from=valid_from,
            )).data()
            if records and records[0].get("changed"):
                await (await tx.run(
                    queries.BUMP_CHARACTER_MAP_REVISION, story_id=story_id
                )).consume()
            return records

        records = await self._execute_write(transaction)
        if not records:
            raise GraphMutationError(
                "Sibling order endpoints were missing or the order would create a cycle"
            )

    async def add_social_edge(
        self, edge: SocialEdge, story_id: str = "default"
    ) -> None:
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

    async def get_subgraph_at_time(
        self, event_order: int, story_id: str = "default"
    ) -> list[dict]:
        return await self._run(
            queries.FIND_SUBGRAPH_AT_TIME,
            event_order=event_order,
            story_id=story_id,
        )

    async def get_subgraph_at_event(
        self,
        event_id: UUID | str,
        *,
        story_id: str = "default",
        legacy_event_order: int,
    ) -> list[dict]:
        """Combine legacy Person filtering with event-ID attributes/relations."""
        records = await self.get_subgraph_at_time(legacy_event_order, story_id)
        versions = await self.get_attribute_versions_at_event(
            event_id, story_id=story_id
        )
        by_person: dict[str, list[dict]] = {}
        for version in versions:
            by_person.setdefault(version["person_id"], []).append({
                "fact_id": version["fact_id"],
                "key": version["key"],
                "value": version["value"],
                "cardinality": version["cardinality"],
                "valid_from_event_id": version["valid_from_event_id"],
                "valid_to_event_id": version.get("valid_to_event_id"),
            })
        for record in records:
            person_id = (record.get("p") or {}).get("person_id")
            record["attributes"] = (
                list(record.get("attributes") or [])
                + by_person.get(person_id, [])
            )
        relationship_versions = await self.get_relationship_versions_at_event(
            event_id, story_id=story_id
        )
        records_by_person = {
            (record.get("p") or {}).get("person_id"): record for record in records
        }
        for version in relationship_versions:
            source_record = records_by_person.get(version["source_id"])
            if source_record is not None:
                target_label = version.get("target_name")
                if not target_label:
                    target_label = (
                        "Unnamed person"
                        if version["target_kind"] == "person"
                        else version["target_ref"]
                    )
                source_record.setdefault("out_relations", []).append({
                    "relationship_id": version["relationship_id"],
                    "relation": version["relation_type"],
                    "target": target_label,
                })
            if version["target_kind"] == "person":
                target_record = records_by_person.get(version["target_ref"])
                if target_record is not None:
                    target_record.setdefault("in_relations", []).append({
                        "relationship_id": version["relationship_id"],
                        "relation": version["relation_type"],
                        "source": version.get("source_name") or "Unnamed person",
                    })
        return records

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

    async def infer_family_at_event(
        self, event_id: UUID | str, *, story_id: str = "default"
    ) -> dict[str, list[dict]]:
        """Derive supported family facts from active event-versioned edges.

        Inferred facts are returned as read-only data, not persisted edges.
        This method intentionally excludes marriage-based parent assumptions.
        """
        versions = await self.get_relationship_versions_at_event(
            event_id, story_id=story_id
        )
        return infer_kinship_from_active_versions(versions)

    # ------------------------------------------------------------------
    # Context generation
    # ------------------------------------------------------------------

    async def get_all_context(self, story_id: str = "default") -> list[dict]:
        return await self._run(queries.GET_ALL_CONTEXT, story_id=story_id)

    async def get_identity_context(
        self, story_id: str = "default"
    ) -> list[dict]:
        """Return compact evidence for extraction, including unnamed Persons."""
        records = await self._run(
            queries.GET_IDENTITY_CONTEXT, story_id=story_id
        )
        await self._enrich_identity_records(records, story_id)
        names = {
            (record.get("p") or {}).get("person_id"):
                (record.get("p") or {}).get("name")
            for record in records
        }
        for record in records:
            for ids_key, objects_key in (
                ("parent_ids", "parents"),
                ("spouse_ids", "spouses"),
                ("sibling_ids", "siblings"),
            ):
                existing = {item.get("person_id") for item in record.get(objects_key, [])}
                record.setdefault(objects_key, []).extend(
                    {"person_id": person_id, "name": names.get(person_id)}
                    for person_id in record.get(ids_key, [])
                    if person_id not in existing
                )
        return records

    async def build_extraction_context(
        self, story_id: str = "default"
    ) -> str:
        records = await self.get_identity_context(story_id)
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

    async def build_attribute_reference_context(
        self, event_id: UUID | str | None, *, story_id: str = "default"
    ) -> str:
        """Expose exact active fact IDs only to the structured extractor."""
        if event_id is None:
            return "No event-bounded AttributeVersion facts are active."
        versions = await self.get_attribute_versions_at_event(
            event_id, story_id=story_id
        )
        if not versions:
            return "No event-bounded AttributeVersion facts are active."
        return "\n".join(
            f"fact=attribute:{version['fact_id']}; "
            f"person=person:{version['person_id']}; "
            f"key={version['key']}; value={version['value']}"
            for version in versions
        )

    async def build_relationship_reference_context(
        self, event_id: UUID | str | None, *, story_id: str = "default"
    ) -> str:
        """Expose exact active relationship IDs to structured extractors."""
        if event_id is None:
            return "No event-bounded RelationshipVersion facts are active."
        versions = await self.get_relationship_versions_at_event(
            event_id, story_id=story_id
        )
        if not versions:
            return "No event-bounded RelationshipVersion facts are active."
        return "\n".join(
            f"relationship=relationship:{version['relationship_id']}; "
            f"source=person:{version['source_id']}; "
            f"relation={version['relation_type']}; "
            f"target={('person:' if version['target_kind'] == 'person' else 'concept:')}{version['target_ref']}"
            for version in versions
        )

    async def build_context_string(
        self,
        event_order: int,
        *,
        event_id: UUID | str | None = None,
        story_id: str = "default",
    ) -> str:
        records = (
            await self.get_subgraph_at_event(
                event_id,
                story_id=story_id,
                legacy_event_order=event_order,
            )
            if event_id is not None
            else await self.get_subgraph_at_time(event_order, story_id)
        )
        if not records:
            return "No story information recorded yet (knowledge graph is empty)."

        lines: list[str] = []
        for record in records:
            person = record["p"]
            person_id = person.get("person_id", "")
            name = person.get("name") or "Unnamed person"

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

        # The original implementation had inference queries but never fed their
        # results to the answering LLM. Include ONLY safely derived facts at
        # this event, and only for visible, named people. Never persist inferred
        # edges or introduce an unrecorded intermediary into the Family Tree.
        if event_id is not None:
            inferred = await self.infer_family_at_event(
                event_id, story_id=story_id
            )
            visible_names = {
                str((record.get("p") or {}).get("person_id")): str((record.get("p") or {}).get("name"))
                for record in records if (record.get("p") or {}).get("person_id")
                and (record.get("p") or {}).get("name")
            }
            for category, source_key, target_key, wording in (
                ("siblings", "sibling1_id", "sibling2_id", "is sibling of"),
                ("grandparents", "grandparent_id", "grandchild_id", "is grandparent of"),
                ("uncles_aunts", "uncle_aunt_id", "niece_nephew_id", "is aunt or uncle of"),
                ("cousins", "cousin1_id", "cousin2_id", "is cousin of"),
            ):
                for fact in inferred[category]:
                    first = visible_names.get(fact[source_key])
                    second = visible_names.get(fact[target_key])
                    if first and second:
                        lines.append(
                            f"Inferred from recorded family relationships: "
                            f"{first} {wording} {second}."
                        )

        if not lines:
            return "No story information recorded yet (knowledge graph is empty)."
        return "\n".join(lines)

    # ------------------------------------------------------------------
    # Visualization
    # ------------------------------------------------------------------

    async def get_character_map_snapshot(
        self, story_id: str = "default"
    ) -> dict:
        """Return one statement-consistent, presentation-oriented snapshot."""
        if not story_id.strip():
            raise ValueError("story_id cannot be blank")
        records = await self._run(
            queries.GET_CHARACTER_MAP_SNAPSHOT, story_id=story_id
        )
        if not records:
            raise GraphMutationError("Character Map snapshot query returned no row")
        record = records[0]
        snapshot = build_character_map_snapshot(
            story_id=story_id,
            state=dict(record.get("state") or {}),
            events=[dict(event) for event in record.get("events") or []],
            people=[dict(person) for person in record.get("people") or []],
            relationship_rows=[
                {"version": dict(version)}
                for version in record.get("relationship_versions") or []
            ],
            sibling_orders=[
                dict(order) for order in record.get("sibling_orders") or []
            ],
            unmigrated_legacy_family_count=int(
                record.get("unmigrated_legacy_family_count") or 0
            ),
        )
        return snapshot.model_dump(mode="json")

    async def get_graph_data(self, story_id: str = "default") -> dict:
        records = await self._run(queries.GET_GRAPH_DATA, story_id=story_id)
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

    async def clear(self, story_id: str = "default") -> dict:
        """Clear graph data while preserving a monotonic map revision.

        The prior implementation deleted ``TimelineState`` along with the
        graph, which allowed ``state_revision`` to return to zero.  Clear is a
        map-visible commit, so retain the prior revision in the transaction
        and recreate the empty authoritative state at ``revision + 1``.
        """

        async def transaction(tx):
            locked = await (await tx.run(
                queries.LOCK_TIMELINE_STATE, story_id=story_id
            )).data()
            previous_revision = int(
                dict(locked[0]["state"]).get("state_revision") or 0
            )
            await (await tx.run(
                """
                MATCH (person:Person)
                WHERE coalesce(person.story_id, 'default') = $story_id
                DETACH DELETE person
                """,
                story_id=story_id,
            )).consume()
            await (await tx.run(
                "MATCH (event:TimelineEvent {story_id: $story_id}) DETACH DELETE event",
                story_id=story_id,
            )).consume()
            await (await tx.run(
                "MATCH (version:AttributeVersion {story_id: $story_id}) DETACH DELETE version",
                story_id=story_id,
            )).consume()
            await (await tx.run(
                "MATCH (version:RelationshipVersion {story_id: $story_id}) DETACH DELETE version",
                story_id=story_id,
            )).consume()
            await (await tx.run(
                "MATCH (old:TimelineState {story_id: $story_id}) DELETE old",
                story_id=story_id,
            )).consume()
            created = await (await tx.run(
                """
                CREATE (state:TimelineState {
                    story_id: $story_id,
                    active_event_id: null,
                    lock_version: 0,
                    state_revision: $state_revision
                })
                RETURN state
                """,
                story_id=story_id,
                state_revision=previous_revision + 1,
            )).data()
            state = dict(created[0]["state"])
            state.setdefault("active_event_id", None)
            return state

        return await self._execute_write(transaction)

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
