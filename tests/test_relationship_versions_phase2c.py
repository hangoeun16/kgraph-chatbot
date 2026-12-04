"""Phase 2-C relationship-history invariants independent of Neo4j."""

from fractions import Fraction
from uuid import uuid4

import pytest

from graph.relationship_versions import (
    RelationshipAmbiguityError,
    RelationshipMutationError,
    canonical_endpoints,
    plan_relationship_mutation,
)
from models.enums import RelationshipOperation


def _id():
    return str(uuid4())


def _version(source, target, start, start_order, *, end=None, end_order=None,
             relation="spouse_of", category="family", relationship_id=None,
             target_kind="person"):
    return {
        "relationship_id": relationship_id or _id(),
        "story_id": "default", "source_id": source, "target_ref": target,
        "target_kind": target_kind, "relation_type": relation,
        "relation_category": category, "valid_from_event_id": start,
        "valid_to_event_id": end, "from_order": Fraction(start_order),
        "to_order": Fraction(end_order) if end_order is not None else None,
    }


def _plan(history, operation, event, order, source, target, **kwargs):
    return plan_relationship_mutation(
        history, operation=operation, event_id=event,
        event_order=Fraction(order), source_id=source, target_ref=target,
        target_kind=kwargs.pop("target_kind", "person"),
        relation_type=kwargs.pop("relation_type", "spouse_of"),
        relation_category=kwargs.pop("relation_category", "family"),
        new_relationship_id=kwargs.pop("new_relationship_id", _id()), **kwargs,
    )


def test_marriage_divorce_and_reformation_are_half_open():
    alice, bob, event_a, event_b, event_c = [_id() for _ in range(5)]
    marriage = _version(alice, bob, event_a, 1)
    ended = _plan([marriage], RelationshipOperation.END, event_b, 2,
                  alice, bob, target_relationship_id=marriage["relationship_id"])
    assert ended["updates"][0]["valid_to_event_id"] == event_b
    history = ended["updates"]
    remarriage = _plan(history, RelationshipOperation.ADD, event_c, 3,
                       bob, alice)
    assert remarriage["create"]["relationship_id"] != marriage["relationship_id"]
    assert remarriage["create"]["valid_to_event_id"] is None


def test_historical_divorce_preserves_later_marriage():
    alice, bob, chris, event_a, event_b, event_d = [_id() for _ in range(6)]
    bob_marriage = _version(alice, bob, event_a, 1)
    chris_marriage = _version(alice, chris, event_d, 4)
    plan = _plan([bob_marriage, chris_marriage], RelationshipOperation.END,
                 event_b, 2, alice, bob,
                 target_relationship_id=bob_marriage["relationship_id"])
    assert plan["updates"][0]["valid_to_event_id"] == event_b
    assert chris_marriage["valid_to_event_id"] is None


def test_inserted_add_is_bounded_by_same_later_formation():
    alice, bob, event_b, event_d = [_id() for _ in range(4)]
    later = _version(alice, bob, event_d, 4)
    plan = _plan([later], RelationshipOperation.ADD, event_b, 2, alice, bob)
    assert plan["create"]["valid_to_event_id"] == event_d


def test_symmetric_relationship_identity_is_direction_independent():
    left, right = _id(), _id()
    assert canonical_endpoints(
        left, right, category="family", relation_type="sibling_of"
    ) == canonical_endpoints(
        right, left, category="family", relation_type="sibling_of"
    )


@pytest.mark.parametrize("relation_type", ["cousin_of", "related_to"])
def test_extended_symmetric_family_identity_is_direction_independent(relation_type):
    left, right = _id(), _id()
    assert canonical_endpoints(
        left, right, category="family", relation_type=relation_type
    ) == canonical_endpoints(
        right, left, category="family", relation_type=relation_type
    )


def test_reverse_direction_add_is_idempotent():
    alice, bob, event = _id(), _id(), _id()
    current = _version(*canonical_endpoints(
        alice, bob, category="family", relation_type="spouse_of"
    ), event, 1)
    plan = _plan([current], RelationshipOperation.ADD, event, 1, bob, alice)
    assert plan["create"] is None
    assert plan["relationship_id"] == current["relationship_id"]


def test_parenthood_is_not_ended_by_divorce_semantics():
    parent, child, event_a, event_b = [_id() for _ in range(4)]
    fact = _version(parent, child, event_a, 1, relation="parent_of")
    with pytest.raises(RelationshipMutationError, match="persistent"):
        _plan([fact], RelationshipOperation.END, event_b, 2, parent, child,
              relation_type="parent_of",
              target_relationship_id=fact["relationship_id"])


@pytest.mark.parametrize(
    "relation_type",
    ["grandparent_of", "aunt_or_uncle_of", "cousin_of", "related_to"],
)
def test_explicit_kinship_is_persistent_without_correction(relation_type):
    first, second, event_a, event_b = [_id() for _ in range(4)]
    fact = _version(first, second, event_a, 1, relation=relation_type)
    with pytest.raises(RelationshipMutationError, match="persistent"):
        _plan(
            [fact], RelationshipOperation.END, event_b, 2, first, second,
            relation_type=relation_type,
            target_relationship_id=fact["relationship_id"],
        )


def test_end_without_exact_unambiguous_target_works():
    alice, bob, event_a, event_b = [_id() for _ in range(4)]
    fact = _version(alice, bob, event_a, 1)
    plan = _plan([fact], RelationshipOperation.END, event_b, 2, alice, bob)
    assert plan["relationship_id"] == fact["relationship_id"]


def test_repeated_end_at_same_boundary_is_idempotent():
    alice, bob, event_a, event_b = [_id() for _ in range(4)]
    fact = _version(alice, bob, event_a, 1, end=event_b, end_order=2)
    plan = _plan([fact], RelationshipOperation.END, event_b, 2, alice, bob,
                 target_relationship_id=fact["relationship_id"])
    assert plan["updates"] == [] and plan["create"] is None


def test_ambiguous_or_missing_end_does_not_plan_mutation():
    alice, bob, event = _id(), _id(), _id()
    with pytest.raises(RelationshipAmbiguityError):
        _plan([], RelationshipOperation.END, event, 2, alice, bob)


def test_change_requires_exact_previous_relationship():
    alice, bob, event = _id(), _id(), _id()
    with pytest.raises(RelationshipAmbiguityError, match="previous_relationship_id"):
        _plan([], RelationshipOperation.CHANGE, event, 2, alice, bob)


def test_correction_preserves_relationship_id():
    alice, bob, event_a, event_c, correction = [_id() for _ in range(5)]
    fact = _version(alice, bob, event_a, 1)
    plan = _plan([fact], RelationshipOperation.CORRECT, correction, 4,
                 alice, bob, target_relationship_id=fact["relationship_id"],
                 corrected_from_event_id=event_c,
                 corrected_from_order=Fraction(3))
    assert plan["updates"][0]["relationship_id"] == fact["relationship_id"]
    assert plan["updates"][0]["valid_from_event_id"] == event_c


def test_correction_requires_exact_id():
    with pytest.raises(RelationshipAmbiguityError):
        _plan([], RelationshipOperation.CORRECT, _id(), 2, _id(), _id())


def test_zero_length_correction_is_rejected():
    alice, bob, event = _id(), _id(), _id()
    fact = _version(alice, bob, event, 1)
    with pytest.raises(RelationshipMutationError, match="empty or inverted"):
        _plan([fact], RelationshipOperation.CORRECT, _id(), 4, alice, bob,
              target_relationship_id=fact["relationship_id"],
              corrected_to_event_id=event,
              corrected_to_order=Fraction(1))


def test_concept_social_relationships_remain_directional():
    alice, event = _id(), _id()
    plan = _plan([], RelationshipOperation.ADD, event, 1, alice, "Jazz",
                 target_kind="concept", relation_type="likes",
                 relation_category="social")
    assert plan["create"]["target_ref"] == "jazz"
    assert plan["create"]["target_kind"] == "concept"


def test_equivalent_overlapping_history_is_rejected():
    alice, bob, a, b = _id(), _id(), _id(), _id()
    first = _version(alice, bob, a, 1)
    second = _version(alice, bob, b, 2)
    with pytest.raises(RelationshipMutationError, match="overlap"):
        _plan([first, second], RelationshipOperation.CORRECT, _id(), 4,
              alice, bob, target_relationship_id=first["relationship_id"])
