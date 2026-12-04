"""Pure planning and validation for half-open RelationshipVersion histories."""

from __future__ import annotations

from copy import deepcopy

from models.enums import RelationshipOperation


class RelationshipMutationError(ValueError):
    """A requested relationship mutation would violate temporal integrity."""


class RelationshipAmbiguityError(RelationshipMutationError):
    """A destructive mutation did not identify one exact relationship."""


SYMMETRIC_FAMILY = frozenset({
    "spouse_of", "sibling_of", "cousin_of", "related_to",
})
SYMMETRIC_SOCIAL = frozenset({"friends_with", "works_with"})
PERSISTENT_FAMILY = frozenset({
    "parent_of", "child_of", "sibling_of", "grandparent_of",
    "grandchild_of", "aunt_or_uncle_of", "niece_or_nephew_of",
    "cousin_of", "related_to",
})


def is_symmetric(category: str, relation_type: str) -> bool:
    category = category.lower()
    relation_type = relation_type.lower()
    return (
        category == "family" and relation_type in SYMMETRIC_FAMILY
    ) or (
        category == "social" and relation_type in SYMMETRIC_SOCIAL
    )


def canonical_endpoints(
    source_id: str,
    target_ref: str,
    *,
    category: str,
    relation_type: str,
    target_kind: str = "person",
) -> tuple[str, str]:
    """Return deterministic endpoint order for symmetric Person relations."""
    if target_kind == "concept":
        target_ref = target_ref.strip().casefold()
    if target_kind == "person" and is_symmetric(category, relation_type):
        return tuple(sorted((source_id, target_ref)))
    return source_id, target_ref


def intervals_overlap(a_from, a_to, b_from, b_to) -> bool:
    return (a_to is None or b_from < a_to) and (b_to is None or a_from < b_to)


def _signature(version: dict) -> tuple:
    source, target = canonical_endpoints(
        version["source_id"], version["target_ref"],
        category=version["relation_category"],
        relation_type=version["relation_type"],
        target_kind=version.get("target_kind", "person"),
    )
    return (
        version["relation_category"], version["relation_type"], source,
        version.get("target_kind", "person"), target,
    )


def _validate(history: list[dict]) -> None:
    for version in history:
        start, end = version["from_order"], version.get("to_order")
        if end is not None and start >= end:
            raise RelationshipMutationError(
                f"RelationshipVersion {version['relationship_id']} has an empty or inverted interval"
            )
    for index, first in enumerate(history):
        for second in history[index + 1:]:
            if _signature(first) != _signature(second):
                continue
            if intervals_overlap(
                first["from_order"], first.get("to_order"),
                second["from_order"], second.get("to_order"),
            ):
                raise RelationshipMutationError(
                    "Equivalent RelationshipVersions cannot overlap"
                )


def plan_relationship_mutation(
    versions: list[dict], *, operation: RelationshipOperation,
    event_id: str, event_order, source_id: str, target_ref: str,
    target_kind: str, relation_type: str, relation_category: str,
    new_relationship_id: str, target_relationship_id: str | None = None,
    previous_relationship_id: str | None = None,
    corrected_from_event_id: str | None = None,
    corrected_from_order=None, corrected_to_event_id: str | None = None,
    corrected_to_order=None, clear_corrected_to: bool = False,
) -> dict:
    """Plan one atomic relationship mutation without changing input records."""
    operation = RelationshipOperation(operation)
    relation_type = relation_type.lower()
    relation_category = relation_category.lower()
    source_id, target_ref = canonical_endpoints(
        source_id, target_ref, category=relation_category,
        relation_type=relation_type, target_kind=target_kind,
    )
    working = deepcopy(versions)
    _validate(working)
    by_id = {row["relationship_id"]: row for row in working}
    candidate = {
        "relationship_id": new_relationship_id,
        "source_id": source_id,
        "target_ref": target_ref,
        "target_kind": target_kind,
        "relation_type": relation_type,
        "relation_category": relation_category,
        "valid_from_event_id": event_id,
        "valid_to_event_id": None,
        "from_order": event_order,
        "to_order": None,
    }
    signature = _signature(candidate)
    equivalent = [row for row in working if _signature(row) == signature]
    active = [
        row for row in equivalent
        if row["from_order"] <= event_order
        and (row.get("to_order") is None or event_order < row["to_order"])
    ]
    updates: list[dict] = []
    create = None

    if operation is RelationshipOperation.ADD:
        if active:
            return {"updates": [], "create": None,
                    "relationship_id": active[0]["relationship_id"]}
        later = sorted(
            (row for row in equivalent if row["from_order"] > event_order),
            key=lambda row: (row["from_order"], row["relationship_id"]),
        )
        if later:
            candidate["valid_to_event_id"] = later[0]["valid_from_event_id"]
            candidate["to_order"] = later[0]["from_order"]
        create = candidate

    elif operation is RelationshipOperation.END:
        if target_relationship_id:
            target = by_id.get(target_relationship_id)
            if target is None:
                raise RelationshipMutationError("END target relationship does not exist")
            if _signature(target) != signature:
                raise RelationshipMutationError("END target does not match the extracted relationship")
            if target.get("to_order") == event_order:
                return {"updates": [], "create": None,
                        "relationship_id": target["relationship_id"]}
            targets = [target] if (
                target["from_order"] < event_order
                and (target.get("to_order") is None or event_order <= target["to_order"])
            ) else []
        else:
            targets = [row for row in active if row["from_order"] < event_order]
        if len(targets) != 1:
            if not targets and any(
                row.get("to_order") == event_order for row in equivalent
            ):
                ended = next(row for row in equivalent if row.get("to_order") == event_order)
                return {"updates": [], "create": None,
                        "relationship_id": ended["relationship_id"]}
            raise RelationshipAmbiguityError(
                "END must identify exactly one relationship active before the event"
            )
        target = targets[0]
        if target["relation_category"] == "family" and target["relation_type"] in PERSISTENT_FAMILY:
            raise RelationshipMutationError(
                f"{target['relation_type']} is persistent and cannot be ended without correction"
            )
        target["valid_to_event_id"] = event_id
        target["to_order"] = event_order
        updates.append(target)

    elif operation is RelationshipOperation.CHANGE:
        if not previous_relationship_id:
            raise RelationshipAmbiguityError(
                "CHANGE requires the exact previous_relationship_id; use ADD when no relationship ends"
            )
        previous = by_id.get(previous_relationship_id)
        if previous is None:
            raise RelationshipMutationError("CHANGE predecessor does not exist")
        if previous["relation_category"] != relation_category:
            raise RelationshipMutationError(
                "CHANGE predecessor must have the same relationship category"
            )
        shares_subject = (
            bool({previous["source_id"], previous["target_ref"]}
                 & {source_id, target_ref})
            if previous.get("target_kind") == target_kind == "person"
            else previous["source_id"] == source_id
        )
        if not shares_subject:
            raise RelationshipMutationError(
                "CHANGE predecessor does not share the relationship subject"
            )
        retried_transition = [
            row for row in active
            if row["from_order"] == event_order
            and row["relationship_id"] != previous_relationship_id
        ]
        if previous.get("to_order") == event_order and len(retried_transition) == 1:
            return {"updates": [], "create": None,
                    "relationship_id": retried_transition[0]["relationship_id"]}
        if not (
            previous["from_order"] < event_order
            and (previous.get("to_order") is None or event_order < previous["to_order"])
        ):
            raise RelationshipMutationError("CHANGE predecessor is not active at this event")
        if previous["relation_category"] == "family" and previous["relation_type"] in PERSISTENT_FAMILY:
            raise RelationshipMutationError(
                f"{previous['relation_type']} is not an endable state transition"
            )
        previous["valid_to_event_id"] = event_id
        previous["to_order"] = event_order
        updates.append(previous)
        if active:
            if active[0]["relationship_id"] == previous_relationship_id:
                raise RelationshipMutationError("CHANGE must introduce a different relationship")
            return {"updates": updates, "create": None,
                    "relationship_id": active[0]["relationship_id"]}
        later = sorted(
            (row for row in equivalent if row["from_order"] > event_order),
            key=lambda row: (row["from_order"], row["relationship_id"]),
        )
        if later:
            candidate["valid_to_event_id"] = later[0]["valid_from_event_id"]
            candidate["to_order"] = later[0]["from_order"]
        create = candidate

    else:  # CORRECT
        if not target_relationship_id:
            raise RelationshipAmbiguityError("CORRECT requires an exact relationship_id")
        target = by_id.get(target_relationship_id)
        if target is None:
            raise RelationshipMutationError("CORRECT target relationship does not exist")
        if target["relation_category"] != relation_category:
            raise RelationshipMutationError(
                "CORRECT cannot change a relationship category"
            )
        before = (
            target["source_id"], target["target_ref"], target["target_kind"],
            target["relation_type"], target["relation_category"],
            target["valid_from_event_id"], target.get("valid_to_event_id"),
        )
        target["source_id"] = source_id
        target["target_ref"] = target_ref
        target["target_kind"] = target_kind
        target["relation_type"] = relation_type
        target["relation_category"] = relation_category
        if corrected_from_event_id:
            target["valid_from_event_id"] = corrected_from_event_id
            target["from_order"] = corrected_from_order
        if corrected_to_event_id:
            target["valid_to_event_id"] = corrected_to_event_id
            target["to_order"] = corrected_to_order
        elif clear_corrected_to:
            target["valid_to_event_id"] = None
            target["to_order"] = None
        after = (
            target["source_id"], target["target_ref"], target["target_kind"],
            target["relation_type"], target["relation_category"],
            target["valid_from_event_id"], target.get("valid_to_event_id"),
        )
        if before == after:
            return {"updates": [], "create": None,
                    "relationship_id": target["relationship_id"]}
        updates.append(target)

    proposed = [row for row in working if row["relationship_id"] not in {
        update["relationship_id"] for update in updates
    }] + updates + ([create] if create else [])
    _validate(proposed)
    chosen_id = create["relationship_id"] if create else updates[-1]["relationship_id"]
    return {"updates": updates, "create": create, "relationship_id": chosen_id}
