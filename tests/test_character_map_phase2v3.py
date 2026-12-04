import asyncio
import json
from copy import deepcopy
from uuid import UUID

import pytest
from starlette.requests import Request

import app as app_module
from app import _character_map_etag, _if_none_match_matches
from graph.character_map import build_character_map_snapshot
from graph.order_keys import encode_order_key

ALICE = "11111111-1111-4111-8111-111111111111"
BOB = "22222222-2222-4222-8222-222222222222"
CHILD_ONE = "33333333-3333-4333-8333-333333333333"
CHILD_TWO = "44444444-4444-4444-8444-444444444444"
CASEY = "55555555-5555-4555-8555-555555555555"
DANA = "66666666-6666-4666-8666-666666666666"
EVENT_A = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaa1"
EVENT_B = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaa2"
EVENT_C = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaa3"


def _event(event_id, order, description, fact_order=None):
    return {
        "event_id": event_id,
        "order_key": encode_order_key(order),
        "fact_order": order if fact_order is None else fact_order,
        "description": description,
    }


def _person(person_id, name, *, exists_from=0, placeholder=False, **metadata):
    return {
        "person_id": person_id,
        "name": name,
        "sex": metadata.pop("sex", "unknown"),
        "placeholder": placeholder,
        "exists_from": exists_from,
        "exists_until": metadata.pop("exists_until", None),
        **metadata,
    }


def _relationship(
    relationship_id,
    source_id,
    target_id,
    relation_type,
    start=EVENT_A,
    end=None,
    category="family",
):
    return {
        "version": {
            "relationship_id": relationship_id,
            "story_id": "default",
            "source_id": source_id,
            "target_id": target_id,
            "target_ref": target_id,
            "target_kind": "person",
            "relation_type": relation_type,
            "relation_category": category,
            "valid_from_event_id": start,
            "valid_to_event_id": end,
            "provenance_event_id": start,
        }
    }


def _snapshot(
    people,
    relationships=(),
    *,
    active=EVENT_A,
    events=None,
    revision=7,
    sibling_orders=(),
):
    events = events or [_event(EVENT_A, 1, "At the beginning")]
    return build_character_map_snapshot(
        story_id="default",
        state={"active_event_id": active, "state_revision": revision},
        events=events,
        people=people,
        relationship_rows=list(relationships),
        sibling_orders=list(sibling_orders),
    )


def _membership(snapshot):
    component_ids = [
        str(person_id)
        for component in snapshot.family_components
        for person_id in component.person_ids
    ]
    return component_ids + [str(value) for value in snapshot.standalone_person_ids]


def test_one_family_multiple_children_and_standalone_partition_people_once():
    people = [
        _person(ALICE, "Alice"), _person(BOB, "Bob"),
        _person(CHILD_ONE, "One"), _person(CHILD_TWO, "Two"),
        _person(CASEY, "Casey"),
    ]
    relationships = [
        _relationship(str(UUID(int=1)), ALICE, BOB, "spouse_of"),
        _relationship(str(UUID(int=2)), ALICE, CHILD_ONE, "parent_of"),
        _relationship(str(UUID(int=3)), BOB, CHILD_ONE, "parent_of"),
        _relationship(str(UUID(int=4)), ALICE, CHILD_TWO, "parent_of"),
        _relationship(str(UUID(int=5)), BOB, CHILD_TWO, "parent_of"),
    ]

    snapshot = _snapshot(people, relationships)

    assert len(snapshot.family_components) == 1
    assert set(map(str, snapshot.family_components[0].person_ids)) == {
        ALICE, BOB, CHILD_ONE, CHILD_TWO
    }
    assert list(map(str, snapshot.standalone_person_ids)) == [CASEY]
    assert sorted(_membership(snapshot)) == sorted(person["person_id"] for person in people)
    assert len(_membership(snapshot)) == len(set(_membership(snapshot)))


def test_two_families_stay_separate_and_social_edges_never_connect_them():
    people = [
        _person(ALICE, "Alice"), _person(BOB, "Bob"),
        _person(CASEY, "Casey"), _person(DANA, "Dana"),
    ]
    relationships = [
        _relationship(str(UUID(int=10)), ALICE, BOB, "spouse_of"),
        _relationship(str(UUID(int=11)), CASEY, DANA, "sibling_of"),
        _relationship(
            str(UUID(int=12)), BOB, CASEY, "friends_with", category="social"
        ),
    ]

    snapshot = _snapshot(people, relationships)

    assert [set(map(str, component.person_ids)) for component in snapshot.family_components] == [
        {ALICE, BOB}, {CASEY, DANA}
    ]
    assert len(snapshot.family_relationships) == 2


@pytest.mark.parametrize(
    "relation_type",
    [
        "spouse_of",
        "grandparent_of",
        "sibling_of",
        "aunt_or_uncle_of",
        "cousin_of",
        "related_to",
    ],
)
def test_every_supported_family_relation_connects_a_two_person_component(
    relation_type,
):
    snapshot = _snapshot(
        [_person(ALICE, "Alice"), _person(BOB, "Bob")],
        [_relationship(str(UUID(int=100)), ALICE, BOB, relation_type)],
    )

    assert len(snapshot.family_components) == 1
    assert set(map(str, snapshot.family_components[0].person_ids)) == {
        ALICE, BOB,
    }
    assert snapshot.standalone_person_ids == []
    assert snapshot.family_relationships[0].relation_type == relation_type


def test_direct_grandparent_fact_needs_no_intermediate_person():
    snapshot = _snapshot(
        [_person(ALICE, "Kim"), _person(BOB, "Jin")],
        [_relationship(str(UUID(int=101)), ALICE, BOB, "grandparent_of")],
    )

    assert len(snapshot.persons) == 2
    assert len(snapshot.family_relationships) == 1
    assert len(snapshot.family_components) == 1
    assert snapshot.standalone_person_ids == []


def test_two_family_components_become_one_only_through_active_family_fact():
    events = [_event(EVENT_A, 1, "Separate"), _event(EVENT_B, 2, "Connected")]
    people = [
        _person(ALICE, "Alice"), _person(BOB, "Bob"),
        _person(CASEY, "Casey"), _person(DANA, "Dana"),
    ]
    relationships = [
        _relationship(str(UUID(int=13)), ALICE, BOB, "sibling_of"),
        _relationship(str(UUID(int=14)), CASEY, DANA, "sibling_of"),
        _relationship(
            str(UUID(int=15)), BOB, CASEY, "spouse_of", start=EVENT_B
        ),
    ]

    separate = _snapshot(
        people, relationships, active=EVENT_A, events=events
    )
    connected = _snapshot(
        people, relationships, active=EVENT_B, events=events
    )

    assert len(separate.family_components) == 2
    assert len(connected.family_components) == 1
    assert set(map(str, connected.family_components[0].person_ids)) == {
        ALICE, BOB, CASEY, DANA
    }


def test_component_joins_and_splits_at_exclusive_relationship_boundary():
    events = [
        _event(EVENT_A, 1, "Separate"),
        _event(EVENT_B, 2, "Joined"),
        _event(EVENT_C, 3, "Separate again"),
    ]
    people = [_person(ALICE, "Alice"), _person(BOB, "Bob")]
    relationship = _relationship(
        str(UUID(int=20)), ALICE, BOB, "spouse_of", start=EVENT_B, end=EVENT_C
    )

    before = _snapshot(people, [relationship], active=EVENT_A, events=events)
    joined = _snapshot(people, [relationship], active=EVENT_B, events=events)
    ended = _snapshot(people, [relationship], active=EVENT_C, events=events)

    assert len(before.standalone_person_ids) == 2
    assert len(joined.family_components) == 1
    assert len(ended.standalone_person_ids) == 2
    assert ended.family_relationships == []


def test_divorce_does_not_split_parents_who_remain_connected_through_child():
    events = [_event(EVENT_A, 1, "Married"), _event(EVENT_B, 2, "Divorced")]
    people = [
        _person(ALICE, "Alice"), _person(BOB, "Bob"),
        _person(CHILD_ONE, "Child"),
    ]
    relationships = [
        _relationship(
            str(UUID(int=30)), ALICE, BOB, "spouse_of", end=EVENT_B
        ),
        _relationship(str(UUID(int=31)), ALICE, CHILD_ONE, "parent_of"),
        _relationship(str(UUID(int=32)), BOB, CHILD_ONE, "parent_of"),
    ]

    snapshot = _snapshot(people, relationships, active=EVENT_B, events=events)

    assert len(snapshot.family_components) == 1
    assert {item.relation_type for item in snapshot.family_relationships} == {
        "parent_of"
    }


def test_half_siblings_and_multiple_parents_reuse_each_person_uuid():
    people = [
        _person(ALICE, "Alice"), _person(BOB, "Bob"),
        _person(CASEY, "Casey"), _person(CHILD_ONE, "One"),
        _person(CHILD_TWO, "Two"),
    ]
    relationships = [
        _relationship(str(UUID(int=40)), ALICE, CHILD_ONE, "parent_of"),
        _relationship(str(UUID(int=41)), BOB, CHILD_ONE, "parent_of"),
        _relationship(str(UUID(int=42)), CASEY, CHILD_ONE, "parent_of"),
        _relationship(str(UUID(int=43)), ALICE, CHILD_TWO, "parent_of"),
        _relationship(str(UUID(int=44)), BOB, CHILD_TWO, "parent_of"),
    ]

    snapshot = _snapshot(people, relationships)

    assert len(snapshot.family_components) == 1
    assert len(_membership(snapshot)) == len(set(_membership(snapshot))) == 5


def test_historical_navigation_excludes_future_person_and_restores_same_uuid():
    events = [_event(EVENT_A, 1, "Newlyweds"), _event(EVENT_B, 2, "Birth")]
    people = [
        _person(ALICE, "Alice"), _person(BOB, "Bob"),
        _person(CHILD_ONE, "Child", exists_from=2),
    ]
    relationships = [
        _relationship(str(UUID(int=50)), ALICE, BOB, "spouse_of"),
        _relationship(
            str(UUID(int=51)), ALICE, CHILD_ONE, "parent_of", start=EVENT_B
        ),
    ]

    past = _snapshot(people, relationships, active=EVENT_A, events=events)
    future = _snapshot(people, relationships, active=EVENT_B, events=events)

    assert {str(person.person_id) for person in past.persons} == {ALICE, BOB}
    assert {str(person.person_id) for person in future.persons} == {
        ALICE, BOB, CHILD_ONE
    }


def test_placeholder_naming_changes_label_without_changing_identity():
    unnamed = _person(CHILD_ONE, None, placeholder=True, sex="female")
    before = _snapshot([unnamed])
    named = deepcopy(unnamed)
    named.update({"name": "Carol", "placeholder": False})
    after = _snapshot([named], revision=8)

    assert before.persons[0].person_id == after.persons[0].person_id
    assert before.persons[0].display_name == "Unnamed woman · 33333333"
    assert after.persons[0].display_name == "Carol"


def test_explicit_sibling_order_is_a_hint_and_does_not_create_component():
    snapshot = _snapshot(
        [_person(ALICE, "Alice"), _person(BOB, "Bob")],
        sibling_orders=[{
            "older_person_id": ALICE,
            "younger_person_id": BOB,
            "valid_from": 1,
            "valid_until": None,
        }],
    )

    assert len(snapshot.sibling_order_hints) == 1
    assert snapshot.family_components == []
    assert set(map(str, snapshot.standalone_person_ids)) == {ALICE, BOB}


def test_unresolved_temporal_data_warns_instead_of_guessing():
    invalid = _relationship(str(UUID(int=60)), ALICE, BOB, "spouse_of")
    invalid["version"]["valid_from_event_id"] = EVENT_C
    snapshot = _snapshot(
        [_person(ALICE, "Alice"), _person(BOB, "Bob")], [invalid]
    )

    assert snapshot.family_relationships == []
    assert {warning.code for warning in snapshot.warnings} == {
        "unresolved_relationship_boundary"
    }


def test_deterministic_output_is_independent_of_database_row_order():
    people = [_person(BOB, "Bob"), _person(ALICE, "Alice"), _person(CASEY, "Casey")]
    relationships = [
        _relationship(str(UUID(int=71)), BOB, CASEY, "sibling_of"),
        _relationship(str(UUID(int=70)), ALICE, BOB, "spouse_of"),
    ]
    first = _snapshot(people, relationships)
    second = _snapshot(list(reversed(people)), list(reversed(relationships)))

    assert first.model_dump(mode="json") == second.model_dump(mode="json")


def test_revision_etag_is_strong_and_supports_conditional_requests():
    etag = _character_map_etag("default", 42)

    assert etag == '"character-map:default:42"'
    assert _if_none_match_matches(etag, etag)
    assert _if_none_match_matches(f'"other", W/{etag}', etag)
    assert _if_none_match_matches("*", etag)
    assert not _if_none_match_matches('"character-map:default:41"', etag)


def test_character_map_route_returns_snapshot_and_honors_etag(monkeypatch):
    snapshot = _snapshot([_person(ALICE, "Alice")], revision=42).model_dump(
        mode="json"
    )

    class FakePipeline:
        async def get_character_map(self, story_id):
            assert story_id == "default"
            return snapshot

    monkeypatch.setattr(app_module, "pipeline", FakePipeline())

    first_request = Request({
        "type": "http",
        "method": "GET",
        "path": "/character-map",
        "headers": [],
    })
    response = asyncio.run(app_module.character_map(first_request))
    assert response.status_code == 200
    assert response.headers["etag"] == '"character-map:default:42"'
    assert json.loads(response.body)["persons"][0]["person_id"] == ALICE

    cached_request = Request({
        "type": "http",
        "method": "GET",
        "path": "/character-map",
        "headers": [(b"if-none-match", b'"character-map:default:42"')],
    })
    cached = asyncio.run(app_module.character_map(cached_request))
    assert cached.status_code == 304
    assert cached.body == b""
