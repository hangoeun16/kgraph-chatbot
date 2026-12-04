"""Pure regression coverage for Phase 2-B interval semantics."""

from copy import deepcopy

import pytest

from graph.attribute_versions import (
    AttributeAmbiguityError,
    AttributeMutationError,
    cardinality_for_key,
    plan_attribute_mutation,
    validate_single_history,
)
from models.enums import AttributeCardinality, AttributeOperation, FamilyRelation
from models.extraction import (
    AttributeExtractionResult,
    ExtractedFamilyRelation,
    FamilyExtractionResult,
    SocialExtractionResult,
)
from pipeline.applier import GraphApplier
from tests.fakes import FakeGraphStore, FakeTimeline


def _apply(versions, plan):
    by_id = {version["fact_id"]: deepcopy(version) for version in versions}
    for update in plan["updates"]:
        by_id[update["fact_id"]] = deepcopy(update)
    if plan["create"]:
        by_id[plan["create"]["fact_id"]] = deepcopy(plan["create"])
    return list(by_id.values())


def _mutate(
    versions, operation, event, order, value, fact_id, *, key="occupation", **kwargs
):
    plan = plan_attribute_mutation(
        versions,
        operation=operation,
        event_id=event,
        event_order=order,
        key=key,
        value=value,
        cardinality=cardinality_for_key(key),
        new_fact_id=fact_id,
        **kwargs,
    )
    return _apply(versions, plan), plan


def _active(versions, order):
    return sorted(
        version["value"]
        for version in versions
        if version["from_order"] <= order
        and (version.get("to_order") is None or order < version["to_order"])
    )


def test_student_engineer_doctor_historical_split_preserves_later_transition():
    versions, _ = _mutate(
        [], AttributeOperation.ADD, "event-a", 10, "Student", "fact-student"
    )
    versions, _ = _mutate(
        versions, AttributeOperation.CHANGE, "event-d", 40, "Doctor", "fact-doctor"
    )
    doctor_id = next(v["fact_id"] for v in versions if v["value"] == "Doctor")

    versions, _ = _mutate(
        versions, AttributeOperation.CHANGE, "event-b", 20, "Engineer", "fact-engineer"
    )

    assert sorted(
        (v["value"], v["valid_from_event_id"], v.get("valid_to_event_id"))
        for v in versions
    ) == [
        ("Doctor", "event-d", None),
        ("Engineer", "event-b", "event-d"),
        ("Student", "event-a", "event-b"),
    ]
    assert next(v["fact_id"] for v in versions if v["value"] == "Doctor") == doctor_id
    assert _active(versions, 10) == ["Student"]
    assert _active(versions, 20) == ["Engineer"]
    assert _active(versions, 40) == ["Doctor"]


def test_identical_mutation_is_idempotent_and_single_overlap_is_rejected():
    versions, _ = _mutate(
        [], AttributeOperation.ADD, "event-a", 10, "Student", "fact-student"
    )
    unchanged, plan = _mutate(
        versions, AttributeOperation.CHANGE, "event-b", 20, "Student", "unused"
    )
    assert unchanged == versions
    assert plan["create"] is None and plan["updates"] == []
    assert plan["fact_id"] == "fact-student"

    overlapping = versions + [{
        **versions[0],
        "fact_id": "fact-overlap",
        "value": "Doctor",
        "valid_from_event_id": "event-b",
        "from_order": 20,
    }]
    with pytest.raises(AttributeMutationError, match="overlap"):
        validate_single_history(overlapping)


def test_multi_values_coexist_and_end_boundary_is_exclusive():
    assert cardinality_for_key("hobby") is AttributeCardinality.MULTI
    versions, _ = _mutate(
        [], AttributeOperation.ADD, "event-a", 10, "chess", "fact-chess",
        key="hobby",
    )
    versions, _ = _mutate(
        versions, AttributeOperation.ADD, "event-b", 20, "painting", "fact-paint",
        key="hobby",
    )
    assert _active(versions, 20) == ["chess", "painting"]

    versions, plan = _mutate(
        versions,
        AttributeOperation.END,
        "event-c",
        30,
        "chess",
        "unused",
        key="hobby",
        target_fact_id="fact-chess",
    )
    assert plan["fact_id"] == "fact-chess"
    assert _active(versions, 29) == ["chess", "painting"]
    assert _active(versions, 30) == ["painting"]


def test_correct_preserves_fact_id_and_ambiguous_correction_does_nothing():
    versions, _ = _mutate(
        [], AttributeOperation.ADD, "event-a", 10, "Studnt", "fact-student"
    )
    before = deepcopy(versions)
    with pytest.raises(AttributeAmbiguityError):
        _mutate(
            versions, AttributeOperation.CORRECT, "event-b", 20,
            "Student", "unused",
        )
    assert versions == before

    versions, plan = _mutate(
        versions,
        AttributeOperation.CORRECT,
        "event-b",
        20,
        "Student",
        "unused",
        target_fact_id="fact-student",
    )
    assert plan["fact_id"] == "fact-student"
    assert versions[0]["fact_id"] == "fact-student"
    assert versions[0]["value"] == "Student"
    repeated, repeated_plan = _mutate(
        versions,
        AttributeOperation.CORRECT,
        "event-b",
        20,
        "Student",
        "unused-again",
        target_fact_id="fact-student",
    )
    assert repeated == versions
    assert repeated_plan["updates"] == []


def test_failed_historical_split_does_not_modify_input():
    versions, _ = _mutate(
        [], AttributeOperation.ADD, "event-a", 10, "Student", "fact-student"
    )
    versions, _ = _mutate(
        versions, AttributeOperation.CHANGE, "event-d", 40, "Doctor", "fact-doctor"
    )
    snapshot = deepcopy(versions)
    with pytest.raises(AttributeMutationError, match="already starts"):
        _mutate(
            versions, AttributeOperation.CHANGE, "event-d", 40,
            "Engineer", "fact-engineer",
        )
    assert versions == snapshot


def test_order_key_rebalance_keeps_event_id_boundaries_and_results():
    versions, _ = _mutate(
        [], AttributeOperation.ADD, "event-a", 10, "Student", "fact-student"
    )
    versions, _ = _mutate(
        versions, AttributeOperation.CHANGE, "event-b", 20, "Engineer", "fact-engineer"
    )
    ids_before = [
        (v["fact_id"], v["valid_from_event_id"], v.get("valid_to_event_id"))
        for v in versions
    ]
    # Rebalancing changes sortable positions, not event references.
    for version in versions:
        version["from_order"] = {"event-a": 1_000, "event-b": 2_000}[
            version["valid_from_event_id"]
        ]
        version["to_order"] = (
            {"event-a": 1_000, "event-b": 2_000}[version["valid_to_event_id"]]
            if version.get("valid_to_event_id") else None
        )
    assert ids_before == [
        (v["fact_id"], v["valid_from_event_id"], v.get("valid_to_event_id"))
        for v in versions
    ]
    assert _active(versions, 1_500) == ["Student"]
    assert _active(versions, 2_000) == ["Engineer"]


def test_inserted_event_still_rejects_relationship_mutations():
    async def scenario():
        store = FakeGraphStore()
        applier = GraphApplier(store, FakeTimeline())
        result = await applier.apply_all(
            FamilyExtractionResult(relationships=[ExtractedFamilyRelation(
                person1="Alex",
                person2="Sam",
                relation=FamilyRelation.SPOUSE_OF,
            )]),
            AttributeExtractionResult(),
            SocialExtractionResult(),
            historical_attribute_only=True,
            temporal_event_id="00000000-0000-0000-0000-000000000001",
        )
        assert result.applied == []
        assert result.skipped[0].kind == "historical_non_attribute"
        assert store.people == {}
        assert store.family_edges == set()

    import asyncio

    asyncio.run(scenario())
