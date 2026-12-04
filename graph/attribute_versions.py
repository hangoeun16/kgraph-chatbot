"""Deterministic planning and validation for temporal AttributeVersion facts."""

from copy import deepcopy
from itertools import pairwise

from models.enums import AttributeCardinality, AttributeOperation

# Unknown keys are deliberately MULTI. Destructive replacement is enabled only
# for keys whose single-valued meaning is stable and explicit.
_SINGLE_KEYS = {
    "age",
    "occupation",
    "primary occupation",
    "primary_occupation",
    "location",
    "residence",
    "primary residence",
    "primary_residence",
    "employer",
    "job title",
    "job_title",
}


class AttributeMutationError(ValueError):
    """A requested AttributeVersion change would violate temporal integrity."""


class AttributeAmbiguityError(AttributeMutationError):
    """A destructive operation did not identify exactly one version."""


def normalize_attribute_key(key: str) -> str:
    normalized = " ".join(key.strip().lower().split())
    if not normalized:
        raise AttributeMutationError("Attribute key cannot be blank")
    return normalized


def cardinality_for_key(key: str) -> AttributeCardinality:
    """Return conservative backend cardinality; unknown keys remain MULTI."""
    return (
        AttributeCardinality.SINGLE
        if normalize_attribute_key(key) in _SINGLE_KEYS
        else AttributeCardinality.MULTI
    )


def _active(version: dict, position: int) -> bool:
    return version["from_order"] <= position and (
        version.get("to_order") is None or position < version["to_order"]
    )


def _overlap(left: dict, right: dict) -> bool:
    left_end = left.get("to_order")
    right_end = right.get("to_order")
    return (
        (right_end is None or left["from_order"] < right_end)
        and (left_end is None or right["from_order"] < left_end)
    )


def validate_single_history(versions: list[dict]) -> None:
    """Reject zero/inverted intervals and overlapping SINGLE versions."""
    singles = sorted(
        (
            version for version in versions
            if version["cardinality"] == AttributeCardinality.SINGLE.value
        ),
        key=lambda version: (version["from_order"], version["fact_id"]),
    )
    for version in versions:
        end = version.get("to_order")
        if end is not None and version["from_order"] >= end:
            raise AttributeMutationError(
                f"AttributeVersion {version['fact_id']} has a zero or inverted interval"
            )
    for previous, current in pairwise(singles):
        if _overlap(previous, current):
            raise AttributeMutationError(
                "SINGLE AttributeVersion intervals overlap: "
                f"{previous['fact_id']} and {current['fact_id']}"
            )


def plan_attribute_mutation(
    versions: list[dict],
    *,
    operation: AttributeOperation,
    event_id: str,
    event_order: int,
    key: str,
    value: str,
    cardinality: AttributeCardinality,
    new_fact_id: str,
    target_fact_id: str | None = None,
    corrected_from_event_id: str | None = None,
    corrected_from_order: int | None = None,
    corrected_to_event_id: str | None = None,
    corrected_to_order: int | None = None,
    clear_corrected_to: bool = False,
) -> dict:
    """Plan one atomic mutation without changing the input collection.

    Returns ``updates``, an optional ``create`` row, and ``fact_id``. The
    caller persists the plan and validates the resulting history in the same
    database transaction.
    """
    normalized_key = normalize_attribute_key(key)
    relevant = [
        deepcopy(version) for version in versions
        if version["key_normalized"] == normalized_key
    ]
    inconsistent = [
        version for version in relevant
        if version.get("cardinality") != cardinality.value
    ]
    if inconsistent:
        raise AttributeMutationError(
            "Existing AttributeVersion cardinality conflicts with the key schema"
        )
    validate_single_history(relevant)
    updates: list[dict] = []

    if operation is AttributeOperation.CORRECT:
        if not target_fact_id:
            raise AttributeAmbiguityError(
                "CORRECT requires one exact AttributeVersion fact_id"
            )
        matches = [v for v in relevant if v["fact_id"] == target_fact_id]
        if len(matches) != 1:
            raise AttributeAmbiguityError(
                "The corrected AttributeVersion is missing or ambiguous"
            )
        target = matches[0]
        original = deepcopy(target)
        target["value"] = value
        if corrected_from_event_id is not None:
            target["valid_from_event_id"] = corrected_from_event_id
            target["from_order"] = corrected_from_order
        if clear_corrected_to:
            target["valid_to_event_id"] = None
            target["to_order"] = None
        elif corrected_to_event_id is not None:
            target["valid_to_event_id"] = corrected_to_event_id
            target["to_order"] = corrected_to_order
        projected = [target if v["fact_id"] == target_fact_id else v for v in relevant]
        validate_single_history(projected)
        if target == original:
            return {"updates": [], "create": None, "fact_id": target_fact_id}
        updates.append(target)
        return {"updates": updates, "create": None, "fact_id": target_fact_id}

    if operation is AttributeOperation.END:
        if target_fact_id:
            matches = [v for v in relevant if v["fact_id"] == target_fact_id]
        else:
            matches = [
                v for v in relevant
                if v["value"] == value and _active(v, event_order)
            ]
        if len(matches) != 1:
            raise AttributeAmbiguityError(
                "END requires one exact active AttributeVersion"
            )
        target = matches[0]
        if target.get("valid_to_event_id") == event_id:
            return {"updates": [], "create": None, "fact_id": target["fact_id"]}
        if event_order <= target["from_order"]:
            raise AttributeMutationError("END would create a zero or inverted interval")
        if target.get("to_order") is not None and event_order > target["to_order"]:
            raise AttributeMutationError("END cannot extend an already ended fact")
        target["valid_to_event_id"] = event_id
        target["to_order"] = event_order
        projected = [target if v["fact_id"] == target["fact_id"] else v for v in relevant]
        validate_single_history(projected)
        return {"updates": [target], "create": None, "fact_id": target["fact_id"]}

    active = [v for v in relevant if _active(v, event_order)]
    same_active = [v for v in active if v["value"] == value]
    if same_active:
        if len(same_active) > 1 and cardinality is AttributeCardinality.SINGLE:
            raise AttributeMutationError("Corrupt overlapping SINGLE history")
        return {"updates": [], "create": None, "fact_id": same_active[0]["fact_id"]}

    if operation is AttributeOperation.ADD:
        if cardinality is AttributeCardinality.SINGLE and active:
            raise AttributeMutationError(
                "ADD cannot replace an active SINGLE value; use CHANGE"
            )
        later = [v for v in relevant if v["from_order"] > event_order]
        if cardinality is AttributeCardinality.SINGLE:
            next_start = min(later, key=lambda v: v["from_order"]) if later else None
        else:
            same_value_later = [v for v in later if v["value"] == value]
            next_start = (
                min(same_value_later, key=lambda v: v["from_order"])
                if same_value_later else None
            )
        end_id = next_start["valid_from_event_id"] if next_start else None
        end_order = next_start["from_order"] if next_start else None
    elif operation is AttributeOperation.CHANGE:
        if cardinality is not AttributeCardinality.SINGLE:
            raise AttributeMutationError(
                "CHANGE is only valid for configured SINGLE attributes; use ADD or END"
            )
        if len(active) > 1:
            raise AttributeMutationError("Corrupt overlapping SINGLE history")
        current = active[0] if active else None
        if current and current["from_order"] == event_order:
            raise AttributeMutationError(
                "A different SINGLE transition already starts at this event; use CORRECT"
            )
        later = [v for v in relevant if v["from_order"] > event_order]
        next_start = min(later, key=lambda v: v["from_order"]) if later else None
        if current:
            end_id = current.get("valid_to_event_id")
            end_order = current.get("to_order")
            current["valid_to_event_id"] = event_id
            current["to_order"] = event_order
            updates.append(current)
        else:
            end_id = next_start["valid_from_event_id"] if next_start else None
            end_order = next_start["from_order"] if next_start else None
    else:
        raise AttributeMutationError(f"Unsupported Attribute operation: {operation}")

    created = {
        "fact_id": new_fact_id,
        "key": key.strip(),
        "key_normalized": normalized_key,
        "value": value,
        "cardinality": cardinality.value,
        "valid_from_event_id": event_id,
        "valid_to_event_id": end_id,
        "from_order": event_order,
        "to_order": end_order,
    }
    projected = relevant + [created]
    for update in updates:
        projected = [
            update if version["fact_id"] == update["fact_id"] else version
            for version in projected
        ]
    validate_single_history(projected)
    return {"updates": updates, "create": created, "fact_id": new_fact_id}
