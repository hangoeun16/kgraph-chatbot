"""Real Neo4j verification for Phase 2-B AttributeVersion semantics."""

import asyncio
import os
from uuid import uuid4

import pytest

from graph.attribute_versions import AttributeAmbiguityError, AttributeMutationError
from graph.store import GraphMutationError, GraphStore
from graph.temporal import TimelineManager
from models.character import Character, CharacterAttribute
from models.enums import AttributeOperation
from models.extraction import AttributeExtractionResult, ExtractedAttribute
from pipeline.applier import GraphApplier

pytestmark = pytest.mark.skipif(
    not os.getenv("NEO4J_TEST_URI") or not os.getenv("NEO4J_TEST_PASSWORD"),
    reason="Use a dedicated disposable Neo4j with NEO4J_TEST_* credentials",
)


def _store():
    return GraphStore(
        os.environ["NEO4J_TEST_URI"],
        os.getenv("NEO4J_TEST_USER", "neo4j"),
        os.environ["NEO4J_TEST_PASSWORD"],
    )


async def _prepare(store, story_id):
    await store.migrate_attribute_versions(story_id)
    return TimelineManager(store, story_id)


async def _cleanup(store, story_id, person_ids=(), legacy_token=None):
    await store._run(
        "MATCH (version:AttributeVersion {story_id: $story_id}) DETACH DELETE version",
        story_id=story_id,
    )
    await store._run(
        "MATCH (event:TimelineEvent {story_id: $story_id}) DETACH DELETE event",
        story_id=story_id,
    )
    await store._run(
        "MATCH (state:TimelineState {story_id: $story_id}) DETACH DELETE state",
        story_id=story_id,
    )
    if person_ids:
        await store._run(
            "MATCH (person:Person) WHERE person.person_id IN $ids DETACH DELETE person",
            ids=list(person_ids),
        )
    if legacy_token:
        await store._run(
            "MATCH (attribute:Attribute {phase2b_token: $token}) DETACH DELETE attribute",
            token=legacy_token,
        )


async def _append_mutation(
    store, person_id, story_id, key, value, operation, expected_order, **kwargs
):
    return await store.mutate_attribute_version(
        person_id,
        story_id=story_id,
        key=key,
        value=value,
        operation=operation,
        append_event_id=str(uuid4()),
        event_description=f"{key} {operation.value} {value}",
        trigger_utterance=f"{key}: {value}",
        expected_fact_order=expected_order,
        **kwargs,
    )


def test_real_neo4j_historical_split_retrieval_and_context():
    async def scenario():
        store = _store()
        story_id = f"phase2b-{uuid4().hex}"
        person_id = str(uuid4())
        await store.connect()
        try:
            timeline = await _prepare(store, story_id)
            await store.add_character(
                Character(person_id=person_id, name="Alex"), story_id
            )
            student = await _append_mutation(
                store, person_id, story_id, "occupation", "Student",
                AttributeOperation.ADD, 1,
            )
            doctor = await _append_mutation(
                store, person_id, story_id, "occupation", "Doctor",
                AttributeOperation.CHANGE, 2,
            )
            await timeline.load()
            event_a, event_d = timeline.events
            event_b = await timeline.insert_event(
                "Historical career transition",
                after_event_id=event_a.event_id,
                before_event_id=event_d.event_id,
            )
            engineer = await store.mutate_attribute_version(
                person_id,
                story_id=story_id,
                key="occupation",
                value="Engineer",
                operation=AttributeOperation.CHANGE,
                event_id=event_b.event_id,
            )

            versions = await store.get_attribute_versions(person_id, story_id=story_id)
            assert {
                (v["value"], v["valid_from_event_id"], v["valid_to_event_id"])
                for v in versions
            } == {
                ("Student", str(event_a.event_id), str(event_b.event_id)),
                ("Engineer", str(event_b.event_id), str(event_d.event_id)),
                ("Doctor", str(event_d.event_id), None),
            }
            assert student["version"]["fact_id"] in {v["fact_id"] for v in versions}
            assert doctor["version"]["fact_id"] in {v["fact_id"] for v in versions}
            assert engineer["version"]["fact_id"] in {v["fact_id"] for v in versions}

            for event, expected in (
                (event_a, "Student"), (event_b, "Engineer"), (event_d, "Doctor")
            ):
                active = await store.get_attribute_versions_at_event(
                    event.event_id, story_id=story_id
                )
                assert [version["value"] for version in active] == [expected]
                context = await store.build_context_string(
                    event.fact_order or 1,
                    event_id=event.event_id,
                    story_id=story_id,
                )
                assert f"Alex's occupation is {expected}." in context
        finally:
            await _cleanup(store, story_id, [person_id])
            await store.close()

    asyncio.run(scenario())


def test_real_neo4j_multi_end_correct_idempotency_and_no_false_event():
    async def scenario():
        store = _store()
        story_id = f"phase2b-{uuid4().hex}"
        person_id = str(uuid4())
        await store.connect()
        try:
            await _prepare(store, story_id)
            await store.add_character(
                Character(person_id=person_id, name="Mia"), story_id
            )
            chess = await _append_mutation(
                store, person_id, story_id, "hobby", "chess",
                AttributeOperation.ADD, 1,
            )
            painting = await _append_mutation(
                store, person_id, story_id, "hobby", "painting",
                AttributeOperation.ADD, 2,
            )
            end = await _append_mutation(
                store, person_id, story_id, "hobby", "chess",
                AttributeOperation.END, 3,
                target_fact_id=chess["version"]["fact_id"],
            )
            events = await store.get_timeline_events(story_id)
            before_count = len(events)
            duplicate = await _append_mutation(
                store, person_id, story_id, "hobby", "painting",
                AttributeOperation.ADD, 4,
            )
            assert duplicate["idempotent"] is True
            assert len(await store.get_timeline_events(story_id)) == before_count

            corrected = await store.mutate_attribute_version(
                person_id,
                story_id=story_id,
                key="hobby",
                value="chess club",
                operation=AttributeOperation.CORRECT,
                event_id=events[-1]["event_id"],
                target_fact_id=chess["version"]["fact_id"],
            )
            assert corrected["version"]["fact_id"] == chess["version"]["fact_id"]
            snapshot = await store.get_attribute_versions(person_id, story_id=story_id)
            with pytest.raises(AttributeAmbiguityError):
                await store.mutate_attribute_version(
                    person_id,
                    story_id=story_id,
                    key="hobby",
                    value="wrong",
                    operation=AttributeOperation.CORRECT,
                    event_id=events[-1]["event_id"],
                )
            assert await store.get_attribute_versions(person_id, story_id=story_id) == snapshot
            assert painting["version"]["fact_id"] != end["version"]["fact_id"]

            at_end = await store.get_attribute_versions_at_event(
                end["event"]["event_id"], story_id=story_id
            )
            assert [version["value"] for version in at_end] == ["painting"]
        finally:
            await _cleanup(store, story_id, [person_id])
            await store.close()

    asyncio.run(scenario())


def test_real_neo4j_concurrent_single_mutations_and_failed_split_roll_back():
    async def scenario():
        store = _store()
        story_id = f"phase2b-{uuid4().hex}"
        person_id = str(uuid4())
        await store.connect()
        try:
            timeline = await _prepare(store, story_id)
            await store.add_character(
                Character(person_id=person_id, name="Rin"), story_id
            )
            await _append_mutation(
                store, person_id, story_id, "occupation", "Student",
                AttributeOperation.ADD, 1,
            )
            with pytest.raises(AttributeMutationError):
                await _append_mutation(
                    store, person_id, story_id, "occupation", "Doctor",
                    AttributeOperation.ADD, 2,
                )
            assert len(await store.get_timeline_events(story_id)) == 1
            await timeline.load()
            inserted = await timeline.insert_event(
                "Concurrent transition", after_event_id=timeline.events[0].event_id
            )

            async def change(value):
                return await store.mutate_attribute_version(
                    person_id,
                    story_id=story_id,
                    key="occupation",
                    value=value,
                    operation=AttributeOperation.CHANGE,
                    event_id=inserted.event_id,
                )

            outcomes = await asyncio.gather(
                change("Engineer"), change("Doctor"), return_exceptions=True
            )
            assert sum(not isinstance(outcome, Exception) for outcome in outcomes) == 1
            assert sum(isinstance(outcome, AttributeMutationError) for outcome in outcomes) == 1
            versions = await store.get_attribute_versions(person_id, story_id=story_id)
            assert len(versions) == 2

            snapshot = list(versions)
            winning_value = next(v["value"] for v in versions if v["value"] != "Student")
            losing_value = "Doctor" if winning_value == "Engineer" else "Engineer"
            with pytest.raises(AttributeMutationError):
                await store.mutate_attribute_version(
                    person_id,
                    story_id=story_id,
                    key="occupation",
                    value=losing_value,
                    operation=AttributeOperation.CHANGE,
                    event_id=inserted.event_id,
                )
            assert await store.get_attribute_versions(person_id, story_id=story_id) == snapshot
        finally:
            await _cleanup(store, story_id, [person_id])
            await store.close()

    asyncio.run(scenario())


def test_real_neo4j_migration_is_idempotent_and_preserves_legacy_boundaries():
    async def scenario():
        store = _store()
        token = uuid4().hex
        story_id = f"phase2b-{token}"
        person_id = str(uuid4())
        await store.connect()
        try:
            timeline = TimelineManager(store, story_id)
            await timeline.load()
            events = [await timeline.append_event(f"Event {index}") for index in range(1, 4)]
            await store.add_character(
                Character(person_id=person_id, name="Legacy"), story_id
            )
            await store.set_attribute(person_id, CharacterAttribute(
                key="occupation", value="Student", valid_from=1, valid_until=2
            ), story_id)
            await store._run(
                "MATCH (:Person {person_id: $person_id})-[:HAS_ATTRIBUTE]->(a:Attribute) "
                "SET a.phase2b_token = $token",
                person_id=person_id,
                token=token,
            )

            first = await store.migrate_attribute_versions(story_id)
            snapshot = await store.get_attribute_versions(person_id, story_id=story_id)
            second = await store.migrate_attribute_versions(story_id)
            assert first["migrated"] == 1 and first["unresolved"] == 0
            assert second["migrated"] == 0 and second["unresolved"] == 0
            assert await store.get_attribute_versions(person_id, story_id=story_id) == snapshot
            assert snapshot[0]["valid_from_event_id"] == str(events[0].event_id)
            assert snapshot[0]["valid_to_event_id"] == str(events[2].event_id)
            assert token in snapshot[0]["legacy_metadata_json"]
            assert [v["value"] for v in await store.get_attribute_versions_at_event(
                events[1].event_id, story_id=story_id
            )] == ["Student"]
            assert await store.get_attribute_versions_at_event(
                events[2].event_id, story_id=story_id
            ) == []
            verification = await store.verify_attribute_version_migration()
            assert verification["legacy_migrated"] >= 1
            schema = await store._run(
                "SHOW CONSTRAINTS YIELD name WHERE name = "
                "'attribute_version_fact_id_unique' RETURN name"
            )
            indexes = await store._run(
                "SHOW INDEXES YIELD name WHERE name = "
                "'attribute_version_person_key' RETURN name"
            )
            assert schema == [{"name": "attribute_version_fact_id_unique"}]
            assert indexes == [{"name": "attribute_version_person_key"}]

            await store._run(
                "MATCH (person:Person {person_id: $person_id}) "
                "CREATE (attribute:Attribute {key: 'hobby', value: 'chess', "
                "valid_from: 99, phase2b_token: $token}) "
                "CREATE (person)-[:HAS_ATTRIBUTE {key: 'hobby'}]->(attribute)",
                person_id=person_id,
                token=token,
            )
            unresolved = await store.migrate_attribute_versions(story_id)
            assert unresolved["migrated"] == 0
            assert unresolved["unresolved"] == 1
            assert "unmappable valid_from" in unresolved["issues"][0]["reason"]
            unmapped = await store._run(
                "MATCH (a:Attribute {phase2b_token: $token, key: 'hobby'}) "
                "RETURN coalesce(a.temporal_migrated, false) AS migrated",
                token=token,
            )
            assert unmapped == [{"migrated": False}]
        finally:
            await _cleanup(store, story_id, [person_id], token)
            await store.close()

    asyncio.run(scenario())


def test_real_neo4j_rebalance_does_not_change_attribute_boundaries():
    async def scenario():
        store = _store()
        story_id = f"phase2b-{uuid4().hex}"
        person_id = str(uuid4())
        await store.connect()
        try:
            timeline = await _prepare(store, story_id)
            await store.add_character(
                Character(person_id=person_id, name="Kai"), story_id
            )
            await _append_mutation(
                store, person_id, story_id, "occupation", "Student",
                AttributeOperation.ADD, 1,
            )
            await _append_mutation(
                store, person_id, story_id, "occupation", "Doctor",
                AttributeOperation.CHANGE, 2,
            )
            await timeline.load()
            first, second = timeline.events
            await store._run(
                "MATCH (event:TimelineEvent {story_id: $story_id}) "
                "SET event.order_key = CASE event.event_id "
                "WHEN $first THEN $first_key ELSE $second_key END",
                story_id=story_id,
                first=str(first.event_id),
                first_key="0" * 63 + "1",
                second_key="0" * 63 + "2",
            )
            await timeline.load()
            inserted = await timeline.insert_event(
                "Forces transactional rebalance",
                after_event_id=first.event_id,
                before_event_id=second.event_id,
            )
            assert [v["value"] for v in await store.get_attribute_versions_at_event(
                first.event_id, story_id=story_id
            )] == ["Student"]
            assert [v["value"] for v in await store.get_attribute_versions_at_event(
                inserted.event_id, story_id=story_id
            )] == ["Student"]
            assert [v["value"] for v in await store.get_attribute_versions_at_event(
                second.event_id, story_id=story_id
            )] == ["Doctor"]
        finally:
            await _cleanup(store, story_id, [person_id])
            await store.close()

    asyncio.run(scenario())


def test_real_neo4j_person_merge_moves_compatible_and_rejects_conflicting_history():
    async def scenario():
        store = _store()
        story_id = f"phase2b-{uuid4().hex}"
        keep_id, duplicate_id, conflict_id = (str(uuid4()) for _ in range(3))
        await store.connect()
        try:
            timeline = await _prepare(store, story_id)
            for person_id, name in (
                (keep_id, "Taylor"), (duplicate_id, None), (conflict_id, "Other")
            ):
                await store.add_character(Character(
                    person_id=person_id, name=name, is_placeholder=name is None
                ), story_id)
            await _append_mutation(
                store, keep_id, story_id, "occupation", "Student",
                AttributeOperation.ADD, 1,
            )
            await timeline.load()
            boundary = await timeline.append_event("Career boundary", expected_fact_order=2)
            keep_version = (await store.get_attribute_versions(
                keep_id, story_id=story_id
            ))[0]
            await store.mutate_attribute_version(
                keep_id,
                story_id=story_id,
                key="occupation",
                value="Student",
                operation=AttributeOperation.END,
                event_id=boundary.event_id,
                target_fact_id=keep_version["fact_id"],
            )
            await store.mutate_attribute_version(
                duplicate_id,
                story_id=story_id,
                key="occupation",
                value="Engineer",
                operation=AttributeOperation.ADD,
                event_id=boundary.event_id,
            )
            duplicate_history = await store.get_attribute_versions(
                duplicate_id, story_id=story_id
            )
            await store.rename_person(duplicate_id, "Taylor", story_id)
            assert await store.get_attribute_versions(
                duplicate_id, story_id=story_id
            ) == duplicate_history
            assert await store.consolidate_persons(keep_id, duplicate_id) == keep_id
            merged = await store.get_attribute_versions(keep_id, story_id=story_id)
            assert {version["value"] for version in merged} == {"Student", "Engineer"}

            await store.mutate_attribute_version(
                conflict_id,
                story_id=story_id,
                key="occupation",
                value="Doctor",
                operation=AttributeOperation.ADD,
                event_id=boundary.event_id,
            )
            with pytest.raises(GraphMutationError, match="temporal attributes"):
                await store.consolidate_persons(keep_id, conflict_id)
            assert await store.get_person(conflict_id, story_id) is not None
            assert (await store.get_attribute_versions(
                conflict_id, story_id=story_id
            ))[0]["value"] == "Doctor"
        finally:
            await _cleanup(
                store, story_id, [keep_id, duplicate_id, conflict_id]
            )
            await store.close()

    asyncio.run(scenario())


def test_real_applier_creates_atomic_event_and_writes_inserted_attribute():
    async def scenario():
        store = _store()
        story_id = f"phase2b-{uuid4().hex}"
        person_id = str(uuid4())
        await store.connect()
        try:
            timeline = await _prepare(store, story_id)
            await timeline.load()
            await store.add_character(
                Character(person_id=person_id, name="Ari"), story_id
            )
            applier = GraphApplier(store, timeline)
            initial = AttributeExtractionResult(attributes=[ExtractedAttribute(
                person="Ari",
                key="occupation",
                value="Student",
                existing_person_ref=f"person:{person_id}",
            )])
            applied = await applier.apply_attributes(
                initial,
                message="Ari is a student",
                story_id=story_id,
                temporal_order=1,
            )
            assert len(applied.applied) == 1
            assert applied.timeline_event_created is True
            assert len(timeline.events) == 1
            first_event = timeline.events[0]

            repeated = await applier.apply_attributes(
                initial,
                message="Ari is a student",
                story_id=story_id,
                temporal_order=2,
            )
            assert repeated.applied == []
            assert len(timeline.events) == 1

            inserted = await timeline.insert_event(
                "Ari changes careers", after_event_id=first_event.event_id
            )
            changed = await applier.apply_attributes(
                AttributeExtractionResult(attributes=[ExtractedAttribute(
                    person="Ari",
                    key="occupation",
                    value="Engineer",
                    operation=AttributeOperation.CHANGE,
                    existing_person_ref=f"person:{person_id}",
                )]),
                message="Ari became an engineer",
                story_id=story_id,
                temporal_event_id=str(inserted.event_id),
                historical_attribute_only=True,
            )
            assert len(changed.applied) == 1
            assert changed.timeline_event_created is False
            assert changed.timeline_event_id == str(inserted.event_id)
            assert [v["value"] for v in await store.get_attribute_versions_at_event(
                inserted.event_id, story_id=story_id
            )] == ["Engineer"]
        finally:
            await _cleanup(store, story_id, [person_id])
            await store.close()

    asyncio.run(scenario())
