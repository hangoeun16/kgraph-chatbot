"""Pure construction of deterministic active-event Character Map snapshots."""

from __future__ import annotations

from hashlib import sha256

from graph.order_keys import decode_order_key
from graph.relationship_versions import is_symmetric
from models.character_map import (
    CharacterMapFamilyComponent,
    CharacterMapPerson,
    CharacterMapRelationship,
    CharacterMapSnapshot,
    CharacterMapWarning,
    SiblingOrderHint,
)


def _warning(code: str, message: str, *entity_ids: str) -> CharacterMapWarning:
    return CharacterMapWarning(
        code=code, message=message, entity_ids=sorted(set(entity_ids))
    )


def _display_name(person: dict) -> str:
    if person.get("name"):
        return str(person["name"])
    person_id = str(person["person_id"])
    sex = str(person.get("sex") or "unknown").lower()
    noun = {"female": "woman", "male": "man"}.get(sex, "person")
    return f"Unnamed {noun} · {person_id[:8]}"


def _component_id(person_ids: list[str]) -> str:
    digest = sha256("\0".join(person_ids).encode()).hexdigest()[:16]
    return f"family:{digest}"


def build_character_map_snapshot(
    *,
    story_id: str,
    state: dict,
    events: list[dict],
    people: list[dict],
    relationship_rows: list[dict],
    sibling_orders: list[dict],
    unmigrated_legacy_family_count: int = 0,
) -> CharacterMapSnapshot:
    """Build a deterministic snapshot without inventing relationship facts."""
    warnings: list[CharacterMapWarning] = []
    ordered_events = sorted(
        events, key=lambda event: (event.get("order_key") or "", event.get("event_id") or "")
    )
    event_by_id = {
        str(event["event_id"]): event
        for event in ordered_events
        if event.get("event_id") and event.get("order_key")
    }
    active_event_id = state.get("active_event_id")
    active_event = event_by_id.get(str(active_event_id)) if active_event_id else None
    if active_event_id and active_event is None:
        warnings.append(_warning(
            "invalid_active_event",
            "TimelineState references an event that is missing from this story.",
            str(active_event_id),
        ))
        active_event_id = None

    compatibility_order = 0
    active_order = None
    if active_event is not None:
        active_order = decode_order_key(active_event["order_key"])
        compatible = [
            event.get("fact_order", event.get("event_order"))
            for event in ordered_events
            if decode_order_key(event["order_key"]) <= active_order
            and event.get("fact_order", event.get("event_order")) is not None
        ]
        compatibility_order = max(compatible, default=0)
        if active_event.get("fact_order", active_event.get("event_order")) is None:
            warnings.append(_warning(
                "legacy_person_existence_boundary",
                "Person existence uses the nearest preceding legacy fact boundary at this inserted event.",
                str(active_event["event_id"]),
            ))

    visible_people: dict[str, dict] = {}
    for person in people:
        person_id = person.get("person_id")
        if not person_id:
            warnings.append(_warning(
                "person_missing_uuid",
                "A Person without a permanent UUID was excluded from the snapshot.",
            ))
            continue
        exists_from = person.get("exists_from")
        exists_until = person.get("exists_until")
        if exists_from is not None and exists_from > compatibility_order:
            continue
        if exists_until is not None and exists_until < compatibility_order:
            continue
        visible_people[str(person_id)] = person

    persons = [
        CharacterMapPerson(
            person_id=person_id,
            display_name=_display_name(person),
            name=person.get("name"),
            aliases=sorted(set(person.get("aliases") or []), key=str.casefold),
            sex=person.get("sex") or "unknown",
            birth_order=person.get("birth_order"),
            sibling_position=person.get("sibling_position"),
            sex_position=person.get("sex_position"),
            is_placeholder=bool(person.get("placeholder", False)),
        )
        for person_id, person in sorted(visible_people.items())
    ]

    relationships: list[CharacterMapRelationship] = []
    if active_order is not None:
        for row in relationship_rows:
            version = dict(row.get("version") or {})
            if version.get("relation_category") != "family":
                continue
            relationship_id = version.get("relationship_id")
            start_id = version.get("valid_from_event_id")
            end_id = version.get("valid_to_event_id")
            start = event_by_id.get(str(start_id)) if start_id else None
            end = event_by_id.get(str(end_id)) if end_id else None
            if not relationship_id or start is None or (end_id and end is None):
                warnings.append(_warning(
                    "unresolved_relationship_boundary",
                    "A FAMILY RelationshipVersion has an unmappable event boundary and was excluded.",
                    *(str(value) for value in (relationship_id, start_id, end_id) if value),
                ))
                continue
            start_order = decode_order_key(start["order_key"])
            end_order = decode_order_key(end["order_key"]) if end else None
            if end_order is not None and start_order >= end_order:
                warnings.append(_warning(
                    "invalid_relationship_interval",
                    "A FAMILY RelationshipVersion has an empty or inverted interval and was excluded.",
                    str(relationship_id),
                ))
                continue
            if start_order > active_order or (
                end_order is not None and active_order >= end_order
            ):
                continue
            if version.get("target_kind") != "person":
                warnings.append(_warning(
                    "unsupported_family_target",
                    "A FAMILY relationship with a non-Person target was excluded.",
                    str(relationship_id),
                ))
                continue
            source_id = str(version.get("source_id") or "")
            target_id = str(version.get("target_id") or version.get("target_ref") or "")
            if source_id == target_id:
                warnings.append(_warning(
                    "self_family_relationship",
                    "A self-referential FAMILY relationship was excluded.",
                    str(relationship_id), source_id,
                ))
                continue
            missing = sorted({source_id, target_id} - visible_people.keys())
            if missing:
                warnings.append(_warning(
                    "relationship_endpoint_not_visible",
                    "A FAMILY relationship endpoint is not valid at the active event; the relationship was excluded.",
                    str(relationship_id), *missing,
                ))
                continue
            relation_type = str(version.get("relation_type") or "related_to")
            relationships.append(CharacterMapRelationship(
                relationship_id=relationship_id,
                relation_type=relation_type,
                source_id=source_id,
                target_id=target_id,
                symmetric=is_symmetric("family", relation_type),
                valid_from_event_id=start_id,
                valid_to_event_id=end_id,
                provenance_event_id=version.get("provenance_event_id"),
            ))

    relationships.sort(key=lambda item: (
        item.relation_type,
        str(item.source_id),
        str(item.target_id),
        str(item.relationship_id),
    ))
    signatures: dict[tuple[str, str, str], str] = {}
    for relationship in relationships:
        endpoints = sorted((str(relationship.source_id), str(relationship.target_id))) \
            if relationship.symmetric else [str(relationship.source_id), str(relationship.target_id)]
        signature = (relationship.relation_type, *endpoints)
        previous = signatures.get(signature)
        if previous:
            warnings.append(_warning(
                "duplicate_active_family_relationship",
                "Equivalent active FAMILY RelationshipVersions were retained and reported.",
                previous, str(relationship.relationship_id),
            ))
        else:
            signatures[signature] = str(relationship.relationship_id)

    adjacency = {person_id: set() for person_id in visible_people}
    relationship_ids_by_person: dict[str, set[str]] = {
        person_id: set() for person_id in visible_people
    }
    for relationship in relationships:
        source_id, target_id = str(relationship.source_id), str(relationship.target_id)
        adjacency[source_id].add(target_id)
        adjacency[target_id].add(source_id)
        relationship_id = str(relationship.relationship_id)
        relationship_ids_by_person[source_id].add(relationship_id)
        relationship_ids_by_person[target_id].add(relationship_id)

    components: list[CharacterMapFamilyComponent] = []
    visited: set[str] = set()
    for root in sorted(adjacency):
        if root in visited or not adjacency[root]:
            continue
        pending = [root]
        member_ids: set[str] = set()
        while pending:
            person_id = pending.pop()
            if person_id in member_ids:
                continue
            member_ids.add(person_id)
            pending.extend(sorted(adjacency[person_id] - member_ids, reverse=True))
        visited.update(member_ids)
        ordered_members = sorted(member_ids)
        component_relationship_ids = sorted({
            relationship_id
            for person_id in ordered_members
            for relationship_id in relationship_ids_by_person[person_id]
        })
        components.append(CharacterMapFamilyComponent(
            component_id=_component_id(ordered_members),
            person_ids=ordered_members,
            relationship_ids=component_relationship_ids,
        ))
    components.sort(key=lambda component: tuple(map(str, component.person_ids)))
    component_people = {
        str(person_id)
        for component in components
        for person_id in component.person_ids
    }
    standalone = sorted(visible_people.keys() - component_people)

    order_hints = []
    for order in sibling_orders:
        older = str(order.get("older_person_id") or "")
        younger = str(order.get("younger_person_id") or "")
        valid_from = order.get("valid_from")
        valid_until = order.get("valid_until")
        if older not in visible_people or younger not in visible_people:
            continue
        if valid_from is not None and valid_from > compatibility_order:
            continue
        if valid_until is not None and valid_until < compatibility_order:
            continue
        order_hints.append(SiblingOrderHint(
            older_person_id=older, younger_person_id=younger
        ))
    order_hints.sort(key=lambda hint: (
        str(hint.older_person_id), str(hint.younger_person_id)
    ))

    if unmigrated_legacy_family_count:
        warnings.append(_warning(
            "unmigrated_legacy_family_relationships",
            f"{unmigrated_legacy_family_count} legacy FAMILY relationship(s) remain unmigrated and were not guessed into the map.",
        ))
    warnings.sort(key=lambda item: (item.code, item.entity_ids, item.message))

    if active_event is None:
        narrative_label = "Before the first recorded narrative event"
    else:
        narrative_label = str(active_event.get("description") or "").strip()
        if not narrative_label and active_event.get("story_date"):
            narrative_label = str(active_event["story_date"])
        if not narrative_label:
            narrative_label = "Current narrative event"

    return CharacterMapSnapshot(
        story_id=story_id,
        active_event_id=active_event_id,
        narrative_time_label=narrative_label,
        state_revision=int(state.get("state_revision") or 0),
        persons=persons,
        family_relationships=relationships,
        family_components=components,
        standalone_person_ids=standalone,
        sibling_order_hints=order_hints,
        warnings=warnings,
    )
