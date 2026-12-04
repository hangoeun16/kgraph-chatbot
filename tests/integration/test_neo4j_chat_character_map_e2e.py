"""HTTP-to-Neo4j regression for an explicit marriage chat message."""

import json
import logging
import os
import re
from uuid import uuid4

import httpx
import pytest
from openai import AuthenticationError

import app as app_module
import pipeline.orchestrator as orchestrator_module
from extraction.service import ExtractionService
from graph.store import GraphStore
from graph.temporal import TimelineManager
from models.character import Character
from models.enums import FamilyRelation, RelationshipOperation
from models.events import ModerationResult
from models.extraction import (
    AttributeExtractionResult,
    ExtractedAttribute,
    ExtractedChildCount,
    ExtractedFamilyRelation,
    FamilyExtractionResult,
    SocialExtractionResult,
)
from models.timeline import (
    TemporalAction,
    TemporalActionPlan,
    TemporalActionType,
)
from pipeline.applier import GraphApplier
from pipeline.orchestrator import ChatPipeline

pytestmark = pytest.mark.skipif(
    not os.getenv("NEO4J_TEST_URI") or not os.getenv("NEO4J_TEST_PASSWORD"),
    reason="Use a dedicated disposable Neo4j with NEO4J_TEST_* credentials",
)

logger = logging.getLogger(__name__)


class StructuredScenarioClient:
    """Deterministic structured extractor for endpoint/graph integration tests."""

    async def extract(self, *, response_model, user="", **_kwargs):
        if response_model is TemporalActionPlan:
            message_match = re.search(
                r'## user message\s*\n"(?P<message>[^"\n]+)"',
                user,
                re.IGNORECASE,
            )
            message = message_match.group("message") if message_match else ""
            if message == "A and B are married, C is child of A.":
                # Exercise the production safeguard: an unrelated temporal
                # classification must not suppress authoritative family facts.
                return TemporalActionPlan(actions=[TemporalAction(
                    action_type=TemporalActionType.ORDINARY_CHAT,
                    text_span=message,
                    evidence="Deliberately misclassified for regression coverage.",
                )])
            return TemporalActionPlan(actions=[TemporalAction(
                action_type=TemporalActionType.ASSERT_FACT,
                text_span=message,
                evidence="The message asserts a story fact.",
            )])
        if response_model is FamilyExtractionResult:
            message_match = re.search(
                r'## user message\s*\n"(?P<message>[^"\n]+)"',
                user,
                re.IGNORECASE,
            )
            message = message_match.group("message") if message_match else ""
            if message == "A and B are married, C is child of A.":
                return FamilyExtractionResult(relationships=[
                    ExtractedFamilyRelation(
                        person1="A", person2="B",
                        relation=FamilyRelation.SPOUSE_OF,
                        generation_difference=0,
                        person1_reference_id="person_1",
                        person2_reference_id="person_2",
                    ),
                    ExtractedFamilyRelation(
                        person1="A", person2="C",
                        relation=FamilyRelation.PARENT_OF,
                        generation_difference=1,
                        person1_reference_id="person_1",
                        person2_reference_id="person_3",
                    ),
                ])
            if message.casefold().rstrip(".") == "they have three children":
                parents = (
                    ["Linda", "Jake"]
                    if re.search(
                        r"(?:Linda is spouse of Jake|Jake is spouse of Linda)",
                        user,
                        re.IGNORECASE,
                    )
                    else ["Kim", "Jim"]
                )
                return FamilyExtractionResult(child_counts=[ExtractedChildCount(
                    parents=parents,
                    count=3,
                    parent_reference_ids=["person_1", "person_2"],
                )])
            marriage = re.fullmatch(
                r"\s*(?P<first>[A-Za-z][\w'-]*)\s+and\s+"
                r"(?P<second>[A-Za-z][\w'-]*)\s+(?:are|is)\s+married[.!]?\s*",
                message,
                re.IGNORECASE,
            )
            if marriage:
                return FamilyExtractionResult(relationships=[
                    ExtractedFamilyRelation(
                        person1=marriage.group("first").title(),
                        person2=marriage.group("second").title(),
                        relation=FamilyRelation.SPOUSE_OF,
                        generation_difference=0,
                        person1_reference_id="person_1",
                        person2_reference_id="person_2",
                    )
                ])
            direct_patterns = [
                (
                    r"\s*(?P<first>[A-Za-z][\w'-]*)\s+is\s+"
                    r"(?P<second>[A-Za-z][\w'-]*)['’]s\s+grandmother[.!]?\s*",
                    FamilyRelation.GRANDPARENT_OF, 2,
                ),
                (
                    r"\s*(?P<first>[A-Za-z][\w'-]*)\s+and\s+"
                    r"(?P<second>[A-Za-z][\w'-]*)\s+are\s+brother\s+and\s+sister[.!]?\s*",
                    FamilyRelation.SIBLING_OF, 0,
                ),
                (
                    r"\s*(?P<first>[A-Za-z][\w'-]*)\s+is\s+"
                    r"(?P<second>[A-Za-z][\w'-]*)['’]s\s+aunt[.!]?\s*",
                    FamilyRelation.AUNT_OR_UNCLE_OF, 1,
                ),
                (
                    r"\s*(?P<first>[A-Za-z][\w'-]*)\s+and\s+"
                    r"(?P<second>[A-Za-z][\w'-]*)\s+are\s+cousins[.!]?\s*",
                    FamilyRelation.COUSIN_OF, 0,
                ),
            ]
            for pattern, relation, generation_difference in direct_patterns:
                direct = re.fullmatch(pattern, message, re.IGNORECASE)
                if direct:
                    return FamilyExtractionResult(relationships=[
                        ExtractedFamilyRelation(
                            person1=direct.group("first").title(),
                            person2=direct.group("second").title(),
                            relation=relation,
                            generation_difference=generation_difference,
                            person1_reference_id="person_1",
                            person2_reference_id="person_2",
                        )
                    ])
        return response_model()


class FixedResponseClient:
    async def stream_chat(self, **_kwargs):
        yield "Recorded."


class AuthenticationFailingExtractor:
    async def extract_family(self, **_kwargs):
        request = httpx.Request("POST", "https://api.openai.com/v1/responses")
        response = httpx.Response(401, request=request)
        raise AuthenticationError(
            "Incorrect API key provided: sk-test-secret",
            response=response,
            body={"code": "invalid_api_key"},
        )

    async def plan_temporal_actions(self, **_kwargs):
        request = httpx.Request("POST", "https://api.openai.com/v1/responses")
        response = httpx.Response(401, request=request)
        raise AuthenticationError(
            "Incorrect API key provided: sk-test-secret",
            response=response,
            body={"code": "invalid_api_key"},
        )


async def _safe_moderation(_client, _message):
    return ModerationResult(is_safe=True)


def test_http_sse_all_explicit_kinship_types_form_real_neo4j_components(
    monkeypatch,
):
    async def scenario():
        uri = os.environ["NEO4J_TEST_URI"]
        user = os.getenv("NEO4J_TEST_USER", "neo4j")
        password = os.environ["NEO4J_TEST_PASSWORD"]
        pipeline = ChatPipeline(
            openai_api_key="sk-test",
            neo4j_uri=uri,
            neo4j_user=user,
            neo4j_password=password,
        )
        pipeline._extractor = ExtractionService(StructuredScenarioClient())
        pipeline._llm = FixedResponseClient()
        pipeline._memory._summarizer._client = pipeline._llm
        pipeline._openai_client = object()
        await pipeline.start()
        monkeypatch.setattr(app_module, "pipeline", pipeline)
        monkeypatch.setattr(
            orchestrator_module, "check_content_safety", _safe_moderation
        )
        story_id = None
        examples = [
            ("Kim and Jim are married.", "spouse_of", {"Kim", "Jim"}),
            ("Nora is Jin's grandmother.", "grandparent_of", {"Nora", "Jin"}),
            ("Lily and Timmy are brother and sister.", "sibling_of", {"Lily", "Timmy"}),
            ("Alice is Bob's aunt.", "aunt_or_uncle_of", {"Alice", "Bob"}),
            ("Emma and Daniel are cousins.", "cousin_of", {"Emma", "Daniel"}),
        ]
        try:
            transport = httpx.ASGITransport(app=app_module.app)
            async with httpx.AsyncClient(
                transport=transport, base_url="http://test"
            ) as client:
                created = await client.post("/new-conversation")
                story_id = created.json()["story_id"]
                revisions = []
                for message, _relation, _names in examples:
                    response = await client.post(
                        "/chat-stream",
                        json={"message": message, "story_id": story_id},
                    )
                    assert response.status_code == 200
                    events = [
                        json.loads(line.removeprefix("data: "))
                        for line in response.text.splitlines()
                        if line.startswith("data: ")
                    ]
                    assert not [event for event in events if event["type"] == "error"]
                    changed = [
                        event for event in events if event["type"] == "state_changed"
                    ]
                    assert len(changed) == 1, events
                    revisions.append(changed[0]["state_revision"])

                map_response = await client.get(
                    "/character-map", params={"story_id": story_id}
                )
                assert map_response.status_code == 200
                snapshot = map_response.json()

            assert revisions == sorted(revisions)
            assert len(set(revisions)) == len(examples)
            assert len(snapshot["persons"]) == 10
            assert len({person["person_id"] for person in snapshot["persons"]}) == 10
            assert snapshot["standalone_person_ids"] == []
            assert len(snapshot["family_relationships"]) == len(examples)
            assert len(snapshot["family_components"]) == len(examples)
            people = {
                person["person_id"]: person["display_name"]
                for person in snapshot["persons"]
            }
            relations = {
                row["relation_type"]: {
                    people[row["source_id"]], people[row["target_id"]]
                }
                for row in snapshot["family_relationships"]
            }
            assert relations == {
                relation: names for _message, relation, names in examples
            }
            assert {
                frozenset(people[person_id] for person_id in component["person_ids"])
                for component in snapshot["family_components"]
            } == {
                frozenset(names) for _message, _relation, names in examples
            }
        finally:
            if story_id:
                await pipeline._store.clear(story_id)
            await pipeline.shutdown()

    import asyncio

    asyncio.run(scenario())


def test_one_message_persists_all_family_relationships_despite_temporal_label(
    monkeypatch,
):
    async def scenario():
        pipeline = ChatPipeline(
            openai_api_key="sk-test",
            neo4j_uri=os.environ["NEO4J_TEST_URI"],
            neo4j_user=os.getenv("NEO4J_TEST_USER", "neo4j"),
            neo4j_password=os.environ["NEO4J_TEST_PASSWORD"],
        )
        pipeline._extractor = ExtractionService(StructuredScenarioClient())
        pipeline._llm = FixedResponseClient()
        pipeline._memory._summarizer._client = pipeline._llm
        pipeline._openai_client = object()
        await pipeline.start()
        monkeypatch.setattr(app_module, "pipeline", pipeline)
        monkeypatch.setattr(
            orchestrator_module, "check_content_safety", _safe_moderation
        )
        story_id = None
        try:
            transport = httpx.ASGITransport(app=app_module.app)
            async with httpx.AsyncClient(
                transport=transport, base_url="http://test"
            ) as client:
                story_id = (await client.post("/new-conversation")).json()[
                    "story_id"
                ]
                response = await client.post(
                    "/chat-stream",
                    json={
                        "message": "A and B are married, C is child of A.",
                        "story_id": story_id,
                    },
                )
                events = [
                    json.loads(line.removeprefix("data: "))
                    for line in response.text.splitlines()
                    if line.startswith("data: ")
                ]
                snapshot = (await client.get(
                    "/character-map", params={"story_id": story_id}
                )).json()

            assert not [
                event for event in events
                if event["type"] in {"error", "rejected", "ambiguity"}
            ]
            assert "".join(
                event.get("content", "")
                for event in events if event["type"] == "token"
            ) == "Saved 2 family relationship updates."
            assert len(await pipeline._store.get_timeline_events(story_id)) == 1
            assert len(snapshot["persons"]) == 3
            assert len(snapshot["family_relationships"]) == 2
            names = {
                person["person_id"]: person["display_name"]
                for person in snapshot["persons"]
            }
            spouse = next(
                row for row in snapshot["family_relationships"]
                if row["relation_type"] == "spouse_of"
            )
            parent = next(
                row for row in snapshot["family_relationships"]
                if row["relation_type"] == "parent_of"
            )
            assert {
                names[spouse["source_id"]], names[spouse["target_id"]]
            } == {"A", "B"}
            assert (
                names[parent["source_id"]], names[parent["target_id"]]
            ) == ("A", "C")
            assert len(snapshot["family_components"]) == 1
            assert snapshot["standalone_person_ids"] == []
        finally:
            if story_id:
                await pipeline._store.clear(story_id)
            await pipeline.shutdown()

    import asyncio

    asyncio.run(scenario())


def test_grandparent_added_to_existing_family_is_visible_end_to_end(monkeypatch):
    async def scenario():
        pipeline = ChatPipeline(
            openai_api_key="sk-test",
            neo4j_uri=os.environ["NEO4J_TEST_URI"],
            neo4j_user=os.getenv("NEO4J_TEST_USER", "neo4j"),
            neo4j_password=os.environ["NEO4J_TEST_PASSWORD"],
        )
        extraction_client = StructuredScenarioClient()
        pipeline._extractor = ExtractionService(extraction_client)
        pipeline._llm = FixedResponseClient()
        pipeline._memory._summarizer._client = pipeline._llm
        pipeline._openai_client = object()
        await pipeline.start()
        monkeypatch.setattr(app_module, "pipeline", pipeline)
        monkeypatch.setattr(
            orchestrator_module, "check_content_safety", _safe_moderation
        )
        story_id = None
        try:
            transport = httpx.ASGITransport(app=app_module.app)
            async with httpx.AsyncClient(
                transport=transport, base_url="http://test"
            ) as client:
                story_id = (await client.post("/new-conversation")).json()[
                    "story_id"
                ]
                for message in (
                    "Kim and Jim are married.",
                    "they have three children",
                ):
                    response = await client.post(
                        "/chat-stream",
                        json={"message": message, "story_id": story_id},
                    )
                    assert response.status_code == 200

                before = (await client.get(
                    "/character-map", params={"story_id": story_id}
                )).json()
                response = await client.post(
                    "/chat-stream",
                    json={
                        "message": "Kim is Jin's grandmother.",
                        "story_id": story_id,
                    },
                )
                events = [
                    json.loads(line.removeprefix("data: "))
                    for line in response.text.splitlines()
                    if line.startswith("data: ")
                ]
                after = (await client.get(
                    "/character-map", params={"story_id": story_id}
                )).json()

            assert not [
                event for event in events
                if event["type"] in {"error", "rejected", "ambiguity"}
            ]
            changes = [
                event for event in events if event["type"] == "state_changed"
            ]
            assert len(changes) == 1
            assert changes[0]["state_revision"] == after["state_revision"]
            assert after["state_revision"] > before["state_revision"]

            before_people = {person["person_id"] for person in before["persons"]}
            after_people = {person["person_id"] for person in after["persons"]}
            assert before_people < after_people
            assert len(before_people) == 5
            assert len(after_people) == 6
            jin = [
                person for person in after["persons"]
                if person["display_name"].casefold() == "jin"
            ]
            assert len(jin) == 1
            kim_id = next(
                person["person_id"] for person in after["persons"]
                if person["display_name"].casefold() == "kim"
            )
            grandparent_edges = [
                relation for relation in after["family_relationships"]
                if relation["relation_type"] == "grandparent_of"
            ]
            assert len(grandparent_edges) == 1
            assert grandparent_edges[0]["source_id"] == kim_id
            assert grandparent_edges[0]["target_id"] == jin[0]["person_id"]
            assert len(after["family_components"]) == 1
            assert set(after["family_components"][0]["person_ids"]) == after_people
            assert after["standalone_person_ids"] == []
            assert len(after["family_relationships"]) == 8
            assert {
                relation["relationship_id"]
                for relation in before["family_relationships"]
            } < {
                relation["relationship_id"]
                for relation in after["family_relationships"]
            }
            visible_reply = "".join(
                event.get("content", "")
                for event in events if event["type"] == "token"
            )
            assert not re.search(
                r"[0-9a-f]{8}-[0-9a-f]{4}-[1-5][0-9a-f]{3}-[89ab]"
                r"[0-9a-f]{3}-[0-9a-f]{12}",
                visible_reply,
                re.IGNORECASE,
            )
        finally:
            if story_id:
                await pipeline._store.clear(story_id)
            await pipeline.shutdown()

    import asyncio

    asyncio.run(scenario())


def test_new_story_marriage_and_children_reach_its_character_map_with_real_neo4j(
    monkeypatch,
):
    async def scenario():
        uri = os.environ["NEO4J_TEST_URI"]
        user = os.getenv("NEO4J_TEST_USER", "neo4j")
        password = os.environ["NEO4J_TEST_PASSWORD"]

        cleaner = GraphStore(uri, user, password)
        await cleaner.connect()
        try:
            await cleaner.clear()
        finally:
            await cleaner.close()

        pipeline = ChatPipeline(
            openai_api_key="sk-test",
            neo4j_uri=uri,
            neo4j_user=user,
            neo4j_password=password,
        )
        pipeline._extractor = ExtractionService(StructuredScenarioClient())
        pipeline._llm = FixedResponseClient()
        pipeline._memory._summarizer._client = pipeline._llm
        pipeline._openai_client = object()
        await pipeline.start()
        monkeypatch.setattr(app_module, "pipeline", pipeline)
        monkeypatch.setattr(
            orchestrator_module, "check_content_safety", _safe_moderation
        )
        story_id = None
        try:
            transport = httpx.ASGITransport(app=app_module.app)
            async with httpx.AsyncClient(
                transport=transport, base_url="http://test"
            ) as client:
                default_before = (await client.get("/character-map")).json()
                created = await client.post("/new-conversation")
                assert created.status_code == 200
                story_id = created.json()["story_id"]
                assert story_id != "default"
                assert created.json()["state_changed"]["story_id"] == story_id

                empty_response = await client.get(
                    "/character-map", params={"story_id": story_id}
                )
                assert empty_response.status_code == 200
                empty_snapshot = empty_response.json()
                assert empty_snapshot["story_id"] == story_id
                assert empty_snapshot["state_revision"] == 0
                assert empty_snapshot["active_event_id"] is None
                assert empty_snapshot["persons"] == []
                assert empty_snapshot["family_relationships"] == []

                response = await client.post(
                    "/chat-stream",
                    json={
                        "message": "linda and jake is married",
                        "story_id": story_id,
                    },
                )
                assert response.status_code == 200
                events = [
                    json.loads(line.removeprefix("data: "))
                    for line in response.text.splitlines()
                    if line.startswith("data: ")
                ]
                assert not [event for event in events if event["type"] == "error"]
                changed = [
                    event for event in events if event["type"] == "state_changed"
                ]
                assert len(changed) == 1, events
                assert changed[0]["story_id"] == story_id
                assert changed[0]["active_event_id"] is not None
                assert "Saved 1 family relationship update." == "".join(
                    event.get("content", "")
                    for event in events
                    if event["type"] == "token"
                )

                map_response = await client.get(
                    "/character-map", params={"story_id": story_id}
                )
                assert map_response.status_code == 200
                snapshot = map_response.json()

                parent_ids = {
                    person["display_name"]: person["person_id"]
                    for person in snapshot["persons"]
                }
                first_revision = snapshot["state_revision"]
                first_event_id = snapshot["active_event_id"]

                children_response = await client.post(
                    "/chat-stream",
                    json={
                        "message": "they have three children",
                        "story_id": story_id,
                    },
                )
                children_events = [
                    json.loads(line.removeprefix("data: "))
                    for line in children_response.text.splitlines()
                    if line.startswith("data: ")
                ]
                assert not [
                    event for event in children_events
                    if event["type"] in {"error", "rejected", "ambiguity"}
                ]
                child_changes = [
                    event for event in children_events
                    if event["type"] == "state_changed"
                ]
                assert len(child_changes) == 1
                assert child_changes[0]["state_revision"] > first_revision
                assert child_changes[0]["active_event_id"] != first_event_id

                child_map_response = await client.get(
                    "/character-map", params={"story_id": story_id}
                )
                assert child_map_response.status_code == 200
                child_snapshot = child_map_response.json()

                repeated = await client.post(
                    "/chat-stream",
                    json={
                        "message": "they have three children",
                        "story_id": story_id,
                    },
                )
                repeated_events = [
                    json.loads(line.removeprefix("data: "))
                    for line in repeated.text.splitlines()
                    if line.startswith("data: ")
                ]
                assert not [
                    event for event in repeated_events
                    if event["type"] == "state_changed"
                ]
                repeated_snapshot = (
                    await client.get(
                        "/character-map", params={"story_id": story_id}
                    )
                ).json()
                default_after = (await client.get("/character-map")).json()

            assert snapshot["active_event_id"] == changed[0]["active_event_id"]
            assert {
                person["display_name"].casefold()
                for person in snapshot["persons"]
            } == {"linda", "jake"}
            assert len({person["person_id"] for person in snapshot["persons"]}) == 2
            assert len(snapshot["family_relationships"]) == 1
            spouse = snapshot["family_relationships"][0]
            assert spouse["relation_type"] == "spouse_of"
            assert spouse["valid_to_event_id"] is None
            assert snapshot["standalone_person_ids"] == []

            assert child_snapshot["state_revision"] == child_changes[0]["state_revision"]
            assert child_snapshot["active_event_id"] == child_changes[0]["active_event_id"]
            assert len(child_snapshot["persons"]) == 5
            assert {
                person["display_name"]: person["person_id"]
                for person in child_snapshot["persons"]
                if person["display_name"] in {"Linda", "Jake"}
            } == parent_ids
            unnamed = [
                person for person in child_snapshot["persons"]
                if person["is_placeholder"]
            ]
            assert len(unnamed) == 3
            assert len({person["person_id"] for person in unnamed}) == 3
            relations = child_snapshot["family_relationships"]
            assert len(relations) == 7
            assert child_snapshot["warnings"] == []
            assert sum(
                relation["relation_type"] == "parent_of"
                for relation in relations
            ) == 6
            child_ids = {person["person_id"] for person in unnamed}
            for parent_id in parent_ids.values():
                assert {
                    relation["target_id"]
                    for relation in relations
                    if relation["relation_type"] == "parent_of"
                    and relation["source_id"] == parent_id
                } == child_ids
            timeline_events = await pipeline._store.get_timeline_events(story_id)
            assert len(timeline_events) == 2
            assert repeated_snapshot == child_snapshot
            assert default_after == default_before
            assert {
                person["person_id"] for person in child_snapshot["persons"]
            }.isdisjoint({
                person["person_id"] for person in default_after["persons"]
            })
        finally:
            if story_id:
                await pipeline._store.clear(story_id)
            await pipeline._store.clear()
            await pipeline.shutdown()

    import asyncio

    asyncio.run(scenario())


def test_two_stories_keep_people_relationships_and_clear_operations_isolated():
    async def scenario():
        uri = os.environ["NEO4J_TEST_URI"]
        user = os.getenv("NEO4J_TEST_USER", "neo4j")
        password = os.environ["NEO4J_TEST_PASSWORD"]
        store = GraphStore(uri, user, password)
        story_a = f"isolation-a-{uuid4()}"
        story_b = f"isolation-b-{uuid4()}"
        await store.connect()
        try:
            await store.migrate_person_ids()
            # Production startup claims any pre-v2 null-story events for the
            # legacy default story before a new story can be activated.
            await store.migrate_timeline_events("default")
            snapshots = {}
            for story_id, spouse in ((story_a, "Jim"), (story_b, "Robin")):
                await store.ensure_story(story_id)
                timeline = TimelineManager(store, story_id)
                await timeline.load()
                applier = GraphApplier(store, timeline)
                result = await applier.apply_family(
                    FamilyExtractionResult(relationships=[ExtractedFamilyRelation(
                        person1="Kim",
                        person2=spouse,
                        relation=FamilyRelation.SPOUSE_OF,
                    )]),
                    message=f"Kim and {spouse} are married",
                    story_id=story_id,
                    temporal_order=timeline.next_append_fact_order(),
                )
                assert result.applied
                snapshots[story_id] = await store.get_character_map_snapshot(story_id)

            first, second = snapshots[story_a], snapshots[story_b]
            assert {person["display_name"] for person in first["persons"]} == {"Kim", "Jim"}
            assert {person["display_name"] for person in second["persons"]} == {"Kim", "Robin"}
            assert {
                person["person_id"] for person in first["persons"]
            }.isdisjoint({person["person_id"] for person in second["persons"]})
            assert len(first["family_relationships"]) == 1
            assert len(second["family_relationships"]) == 1

            preserved_revision = second["state_revision"]
            await store.clear(story_a)
            cleared = await store.get_character_map_snapshot(story_a)
            preserved = await store.get_character_map_snapshot(story_b)
            assert cleared["persons"] == []
            assert cleared["family_relationships"] == []
            assert preserved == second
            assert preserved["state_revision"] == preserved_revision
        finally:
            await store.clear(story_a)
            await store.clear(story_b)
            await store.close()

    import asyncio

    asyncio.run(scenario())


def test_two_couples_standalones_idempotence_divorce_and_ambiguity_real_neo4j():
    async def scenario():
        uri = os.environ["NEO4J_TEST_URI"]
        user = os.getenv("NEO4J_TEST_USER", "neo4j")
        password = os.environ["NEO4J_TEST_PASSWORD"]
        story_id = f"marriage-regression-{uuid4()}"
        store = GraphStore(uri, user, password)
        await store.connect()
        try:
            await store.ensure_story(story_id)
            timeline = TimelineManager(store, story_id)
            await timeline.load()
            applier = GraphApplier(store, timeline)

            first = await applier.apply_family(
                FamilyExtractionResult(relationships=[ExtractedFamilyRelation(
                    person1="Kim", person2="Jim",
                    relation=FamilyRelation.SPOUSE_OF,
                )]),
                message="Kim and Jim are married.",
                story_id=story_id,
                temporal_order=timeline.next_append_fact_order(),
            )
            assert first.timeline_event_created

            # Linda and Jake exist first as unrelated standalone Persons.
            await applier.apply_all(
                FamilyExtractionResult(),
                AttributeExtractionResult(attributes=[
                    ExtractedAttribute(
                        person="Linda", person_reference_id="linda",
                        key="occupation", value="engineer",
                    ),
                    ExtractedAttribute(
                        person="Jake", person_reference_id="jake",
                        key="occupation", value="teacher",
                    ),
                ]),
                SocialExtractionResult(),
                message="Linda is an engineer and Jake is a teacher.",
                story_id=story_id,
                temporal_order=timeline.next_append_fact_order(),
            )
            before = await store.get_character_map_snapshot(story_id)
            by_name_before = {
                person["display_name"]: person["person_id"]
                for person in before["persons"]
            }
            assert set(before["standalone_person_ids"]) == {
                by_name_before["Linda"], by_name_before["Jake"]
            }

            married = await applier.apply_all(
                FamilyExtractionResult(relationships=[ExtractedFamilyRelation(
                    person1="Linda", person2="Jake",
                    relation=FamilyRelation.SPOUSE_OF,
                    person1_reference_id="linda",
                    person2_reference_id="jake",
                    # Reproduce the unsupported flags from the live failure.
                    person1_is_distinct=True,
                    person2_is_distinct=True,
                )]),
                AttributeExtractionResult(attributes=[
                    ExtractedAttribute(
                        person="Linda", person_reference_id="linda",
                        key="marital_status", value="married",
                    ),
                    ExtractedAttribute(
                        person="Jake", person_reference_id="jake",
                        key="marital_status", value="married",
                    ),
                ]),
                SocialExtractionResult(),
                message="linda and jake is married",
                story_id=story_id,
                temporal_order=timeline.next_append_fact_order(),
            )
            assert married.timeline_event_created
            connected = await store.get_character_map_snapshot(story_id)
            by_name_connected = {
                person["display_name"]: person["person_id"]
                for person in connected["persons"]
            }
            assert by_name_connected == by_name_before
            assert connected["state_revision"] > before["state_revision"]
            assert connected["standalone_person_ids"] == []
            assert len(connected["family_relationships"]) == 2
            assert len(connected["family_components"]) == 2
            assert {
                frozenset(component["person_ids"])
                for component in connected["family_components"]
            } == {
                frozenset((by_name_connected["Kim"], by_name_connected["Jim"])),
                frozenset((by_name_connected["Linda"], by_name_connected["Jake"])),
            }

            repeated = await applier.apply_family(
                FamilyExtractionResult(relationships=[ExtractedFamilyRelation(
                    person1="Linda", person2="Jake",
                    relation=FamilyRelation.SPOUSE_OF,
                )]),
                message="Linda and Jake are married.",
                story_id=story_id,
                temporal_order=timeline.next_append_fact_order(),
            )
            assert not repeated.timeline_event_created
            assert await store.get_character_map_snapshot(story_id) == connected

            divorced = await applier.apply_family(
                FamilyExtractionResult(relationships=[ExtractedFamilyRelation(
                    person1="Linda", person2="Jake",
                    relation=FamilyRelation.SPOUSE_OF,
                    operation=RelationshipOperation.END,
                )]),
                message="Linda and Jake divorced.",
                story_id=story_id,
                temporal_order=timeline.next_append_fact_order(),
            )
            assert divorced.timeline_event_created
            after_divorce = await store.get_character_map_snapshot(story_id)
            assert len(after_divorce["family_relationships"]) == 1
            assert after_divorce["family_relationships"][0]["relation_type"] == "spouse_of"
            assert set(after_divorce["standalone_person_ids"]) == {
                by_name_connected["Linda"], by_name_connected["Jake"]
            }
            assert {
                person["display_name"] for person in after_divorce["persons"]
            } == {"Kim", "Jim", "Linda", "Jake"}

            # Two same-name candidates make an unqualified partner reference
            # ambiguous; no relationship or event may be fabricated.
            for _ in range(2):
                await store.add_character(
                    Character(person_id=uuid4(), name="Alex"),
                    story_id=story_id,
                )
            revision_before_ambiguity = (
                await store.get_character_map_snapshot(story_id)
            )["state_revision"]
            ambiguous = await applier.apply_family(
                FamilyExtractionResult(relationships=[ExtractedFamilyRelation(
                    person1="Linda", person2="Alex",
                    relation=FamilyRelation.SPOUSE_OF,
                )]),
                message="Linda is married to Alex.",
                story_id=story_id,
                temporal_order=timeline.next_append_fact_order(),
            )
            assert ambiguous.ambiguous
            assert not ambiguous.timeline_event_created
            final = await store.get_character_map_snapshot(story_id)
            assert final["state_revision"] == revision_before_ambiguity
            assert len(final["family_relationships"]) == 1
        finally:
            await store.clear(story_id)
            await store.close()

    import asyncio

    asyncio.run(scenario())


def test_failed_extraction_leaves_new_story_empty_and_existing_story_unchanged(
    monkeypatch,
):
    async def scenario():
        uri = os.environ["NEO4J_TEST_URI"]
        user = os.getenv("NEO4J_TEST_USER", "neo4j")
        password = os.environ["NEO4J_TEST_PASSWORD"]

        cleaner = GraphStore(uri, user, password)
        await cleaner.connect()
        try:
            await cleaner.clear()
        finally:
            await cleaner.close()

        pipeline = ChatPipeline(
            openai_api_key="sk-test",
            neo4j_uri=uri,
            neo4j_user=user,
            neo4j_password=password,
        )
        pipeline._extractor = ExtractionService(StructuredScenarioClient())
        pipeline._llm = FixedResponseClient()
        pipeline._memory._summarizer._client = pipeline._llm
        pipeline._openai_client = object()
        await pipeline.start()
        monkeypatch.setattr(app_module, "pipeline", pipeline)
        monkeypatch.setattr(
            orchestrator_module, "check_content_safety", _safe_moderation
        )
        story_a = story_b = None
        try:
            transport = httpx.ASGITransport(app=app_module.app)
            async with httpx.AsyncClient(
                transport=transport, base_url="http://test"
            ) as client:
                story_a = (await client.post("/new-conversation")).json()[
                    "story_id"
                ]
                seeded = await client.post(
                    "/chat-stream",
                    json={
                        "message": "Ava and Bo are married",
                        "story_id": story_a,
                    },
                )
                assert '"type": "error"' not in seeded.text
                existing_before = (
                    await client.get(
                        "/character-map", params={"story_id": story_a}
                    )
                ).json()
                assert len(existing_before["persons"]) == 2
                assert len(existing_before["family_relationships"]) == 1

                story_b = (await client.post("/new-conversation")).json()[
                    "story_id"
                ]
                pipeline._extractor = AuthenticationFailingExtractor()
                failed = await client.post(
                    "/chat-stream",
                    json={
                        "message": "dev and lil are married",
                        "story_id": story_b,
                    },
                )
                failed_events = [
                    json.loads(line.removeprefix("data: "))
                    for line in failed.text.splitlines()
                    if line.startswith("data: ")
                ]
                errors = [
                    event for event in failed_events if event["type"] == "error"
                ]
                assert len(errors) == 1
                assert "No story changes were made" in errors[0]["content"]
                assert "sk-test-secret" not in failed.text

                failed_story = (
                    await client.get(
                        "/character-map", params={"story_id": story_b}
                    )
                ).json()
                existing_after = (
                    await client.get(
                        "/character-map", params={"story_id": story_a}
                    )
                ).json()

            assert failed_story["persons"] == []
            assert failed_story["family_relationships"] == []
            assert failed_story["active_event_id"] is None
            assert failed_story["state_revision"] == 0
            assert existing_after == existing_before
        finally:
            if story_a:
                await pipeline._store.clear(story_a)
            if story_b:
                await pipeline._store.clear(story_b)
            await pipeline._store.clear()
            await pipeline.shutdown()

    import asyncio

    asyncio.run(scenario())


@pytest.mark.skipif(
    os.getenv("KGRAPH_LIVE_OPENAI_TESTS") != "1"
    or not os.getenv("OPENAI_API_KEY"),
    reason="Set KGRAPH_LIVE_OPENAI_TESTS=1 with a development API key",
)
def test_live_structured_extraction_reaches_sse_neo4j_and_character_map(
    monkeypatch,
):
    """Exercise the production extractor, HTTP/SSE, and a disposable Neo4j."""

    async def scenario():
        uri = os.environ["NEO4J_TEST_URI"]
        user = os.getenv("NEO4J_TEST_USER", "neo4j")
        password = os.environ["NEO4J_TEST_PASSWORD"]
        pipeline = ChatPipeline(
            openai_api_key=os.environ["OPENAI_API_KEY"],
            neo4j_uri=uri,
            neo4j_user=user,
            neo4j_password=password,
        )
        # Keep production structured extraction live while avoiding an extra
        # model call for the conversational acknowledgement.
        production_extractor = pipeline._extractor
        pipeline._llm = FixedResponseClient()
        pipeline._memory._summarizer._client = pipeline._llm
        pipeline._extractor = production_extractor
        await pipeline.start()
        monkeypatch.setattr(app_module, "pipeline", pipeline)
        monkeypatch.setattr(
            orchestrator_module, "check_content_safety", _safe_moderation
        )
        story_id = None
        try:
            transport = httpx.ASGITransport(app=app_module.app)
            async with httpx.AsyncClient(
                transport=transport, base_url="http://test", timeout=90
            ) as client:
                story_id = (await client.post("/new-conversation")).json()[
                    "story_id"
                ]
                response = await client.post(
                    "/chat-stream",
                    json={
                        "message": (
                            "A and B are married, C is child of A. "
                            "Kim is Jin's grandmother. "
                            "Lily and Timmy are brother and sister. "
                            "Alice is Bob's aunt. "
                            "Emma and Daniel are cousins."
                        ),
                        "story_id": story_id,
                    },
                )
                events = [
                    json.loads(line.removeprefix("data: "))
                    for line in response.text.splitlines()
                    if line.startswith("data: ")
                ]
                snapshot = (
                    await client.get(
                        "/character-map", params={"story_id": story_id}
                    )
                ).json()

            assert response.status_code == 200
            assert not [event for event in events if event["type"] == "error"]
            changed = [
                event for event in events if event["type"] == "state_changed"
            ]
            assert len(changed) == 1
            assert changed[0]["state_revision"] == snapshot["state_revision"]
            people = {
                person["display_name"].casefold(): person["person_id"]
                for person in snapshot["persons"]
            }
            assert set(people) == {
                "a", "b", "c", "kim", "jin", "lily", "timmy",
                "alice", "bob", "emma", "daniel",
            }
            assert len(people) == len(snapshot["persons"])
            assert len(snapshot["family_relationships"]) == 6
            relationships = {
                (
                    row["relation_type"],
                    row["source_id"],
                    row["target_id"],
                )
                for row in snapshot["family_relationships"]
            }
            assert ("parent_of", people["a"], people["c"]) in relationships
            assert (
                "grandparent_of", people["kim"], people["jin"]
            ) in relationships
            assert (
                "aunt_or_uncle_of", people["alice"], people["bob"]
            ) in relationships
            undirected = {
                (relation_type, frozenset((source_id, target_id)))
                for relation_type, source_id, target_id in relationships
            }
            assert ("spouse_of", frozenset((people["a"], people["b"]))) in undirected
            assert (
                "sibling_of", frozenset((people["lily"], people["timmy"]))
            ) in undirected
            assert (
                "cousin_of", frozenset((people["emma"], people["daniel"]))
            ) in undirected
            assert len(snapshot["family_components"]) == 5
            assert sorted(
                len(component["person_ids"])
                for component in snapshot["family_components"]
            ) == [2, 2, 2, 2, 3]
            assert snapshot["standalone_person_ids"] == []
            assert snapshot["warnings"] == []
            assert len(
                await pipeline._store.get_timeline_events(story_id)
            ) == 1
            context = await pipeline._store.build_context_string(
                pipeline._timeline.active_event_order,
                event_id=snapshot["active_event_id"],
                story_id=story_id,
            )
            assert "marital_status" not in context
            assert "marital status" not in context.casefold()
            visible_reply = "".join(
                event.get("content", "")
                for event in events
                if event["type"] == "token"
            )
            assert not re.search(
                r"[0-9a-f]{8}-[0-9a-f]{4}-[1-5][0-9a-f]{3}-[89ab]"
                r"[0-9a-f]{3}-[0-9a-f]{12}",
                visible_reply,
                re.IGNORECASE,
            )
        finally:
            if story_id:
                await pipeline._store.clear(story_id)
            await pipeline.shutdown()

    import asyncio

    asyncio.run(scenario())


@pytest.mark.skipif(
    os.getenv("KGRAPH_LIVE_OPENAI_TESTS") != "1"
    or not os.getenv("OPENAI_API_KEY"),
    reason="Set KGRAPH_LIVE_OPENAI_TESTS=1 with a development API key",
)
def test_live_semantic_identity_conflict_pauses_before_write_and_both_choices(
    monkeypatch,
):
    """Run GPT extraction through HTTP/SSE and a disposable Neo4j."""

    async def scenario():
        uri = os.environ["NEO4J_TEST_URI"]
        user = os.getenv("NEO4J_TEST_USER", "neo4j")
        password = os.environ["NEO4J_TEST_PASSWORD"]
        pipeline = ChatPipeline(
            openai_api_key=os.environ["OPENAI_API_KEY"],
            neo4j_uri=uri,
            neo4j_user=user,
            neo4j_password=password,
        )
        production_extractor = pipeline._extractor
        pipeline._llm = FixedResponseClient()
        pipeline._memory._summarizer._client = pipeline._llm
        pipeline._extractor = production_extractor
        await pipeline.start()
        monkeypatch.setattr(app_module, "pipeline", pipeline)
        monkeypatch.setattr(
            orchestrator_module, "check_content_safety", _safe_moderation
        )
        story_ids = []

        def events(response):
            return [
                json.loads(line.removeprefix("data: "))
                for line in response.text.splitlines()
                if line.startswith("data: ")
            ]

        async def snapshot(client, story_id):
            response = await client.get(
                "/character-map", params={"story_id": story_id}
            )
            assert response.status_code == 200
            return response.json()

        async def establish_conflict(client, story_id):
            first = await client.post("/chat-stream", json={
                "message": "Kim is Jim's wife.", "story_id": story_id,
            })
            assert first.status_code == 200
            first_events = events(first)
            assert not [
                item for item in first_events
                if item["type"] in {"error", "rejected", "ambiguity"}
            ]
            before = await snapshot(client, story_id)
            original = next(
                person for person in before["persons"]
                if person["display_name"] == "Kim"
            )
            assert original["sex"] == "female"

            second = await client.post("/chat-stream", json={
                "message": "Kim is Bob's son.", "story_id": story_id,
            })
            assert second.status_code == 200
            second_events = events(second)
            questions = [
                item for item in second_events if item["type"] == "ambiguity"
            ]
            assert len(questions) == 1, second_events
            assert "different person" in questions[0]["content"].casefold()
            assert not [
                item for item in second_events
                if item["type"] == "state_changed"
            ]
            assert await snapshot(client, story_id) == before
            logger.info(
                "live identity conflict decision story=%s before_revision=%s "
                "persons=%s relationships=%s ambiguity=%s",
                story_id,
                before["state_revision"],
                len(before["persons"]),
                len(before["family_relationships"]),
                questions[0]["content"],
            )
            return before, original["person_id"]

        try:
            transport = httpx.ASGITransport(app=app_module.app)
            async with httpx.AsyncClient(
                transport=transport, base_url="http://test", timeout=120
            ) as client:
                new_story = (
                    await client.post("/new-conversation")
                ).json()["story_id"]
                story_ids.append(new_story)
                before_new, original_new_id = await establish_conflict(
                    client, new_story
                )
                choose_new = await client.post("/chat-stream", json={
                    "message": "2", "story_id": new_story,
                })
                choose_new_events = events(choose_new)
                assert len([
                    item for item in choose_new_events
                    if item["type"] == "state_changed"
                ]) == 1
                after_new = await snapshot(client, new_story)
                assert after_new["state_revision"] > before_new["state_revision"]
                new_kims = [
                    person for person in after_new["persons"]
                    if person["display_name"] == "Kim"
                ]
                assert len(new_kims) == 2
                assert {person["sex"] for person in new_kims} == {
                    "female", "male"
                }
                assert original_new_id in {
                    person["person_id"] for person in new_kims
                    if person["sex"] == "female"
                }
                male_kim_id = next(
                    person["person_id"] for person in new_kims
                    if person["sex"] == "male"
                )
                bob_id = next(
                    person["person_id"] for person in after_new["persons"]
                    if person["display_name"] == "Bob"
                )
                assert any(
                    row["relation_type"] in {"parent_of", "child_of"}
                    and {row["source_id"], row["target_id"]}
                    == {male_kim_id, bob_id}
                    for row in after_new["family_relationships"]
                )

                existing_story = (
                    await client.post("/new-conversation")
                ).json()["story_id"]
                story_ids.append(existing_story)
                before_existing, existing_kim_id = await establish_conflict(
                    client, existing_story
                )
                choose_existing = await client.post("/chat-stream", json={
                    "message": "1", "story_id": existing_story,
                })
                choose_existing_events = events(choose_existing)
                assert len([
                    item for item in choose_existing_events
                    if item["type"] == "state_changed"
                ]) == 1
                after_existing = await snapshot(client, existing_story)
                assert (
                    after_existing["state_revision"]
                    > before_existing["state_revision"]
                )
                existing_kims = [
                    person for person in after_existing["persons"]
                    if person["display_name"] == "Kim"
                ]
                assert len(existing_kims) == 1
                assert existing_kims[0]["person_id"] == existing_kim_id
                assert existing_kims[0]["sex"] == "female"
                existing_bob_id = next(
                    person["person_id"] for person in after_existing["persons"]
                    if person["display_name"] == "Bob"
                )
                assert any(
                    row["relation_type"] in {"parent_of", "child_of"}
                    and {row["source_id"], row["target_id"]}
                    == {existing_kim_id, existing_bob_id}
                    for row in after_existing["family_relationships"]
                ), after_existing["family_relationships"]

                timeline = await pipeline._store.get_timeline_events(
                    existing_story
                )
                assert any(
                    event["trigger_utterance"].rstrip(".")
                    == "Kim is Bob's son"
                    for event in timeline
                )

                cancel_story = (
                    await client.post("/new-conversation")
                ).json()["story_id"]
                story_ids.append(cancel_story)
                before_cancel, _cancel_kim_id = await establish_conflict(
                    client, cancel_story
                )
                cancel = await client.post("/chat-stream", json={
                    "message": "cancel", "story_id": cancel_story,
                })
                cancel_events = events(cancel)
                assert not [
                    item for item in cancel_events
                    if item["type"] == "state_changed"
                ]
                assert "no graph changes" in "".join(
                    item.get("content", "") for item in cancel_events
                    if item["type"] == "token"
                ).casefold()
                assert await snapshot(client, cancel_story) == before_cancel
        finally:
            for story_id in story_ids:
                await pipeline._store.clear(story_id)
            await pipeline.shutdown()

    import asyncio

    asyncio.run(scenario())


@pytest.mark.skipif(
    os.getenv("KGRAPH_LIVE_OPENAI_TESTS") != "1"
    or not os.getenv("OPENAI_API_KEY"),
    reason="Set KGRAPH_LIVE_OPENAI_TESTS=1 with a development API key",
)
def test_live_semantic_continuity_and_multi_fact_family_messages(monkeypatch):
    """Natural-language compatible facts reuse identities without questions."""

    async def scenario():
        pipeline = ChatPipeline(
            openai_api_key=os.environ["OPENAI_API_KEY"],
            neo4j_uri=os.environ["NEO4J_TEST_URI"],
            neo4j_user=os.getenv("NEO4J_TEST_USER", "neo4j"),
            neo4j_password=os.environ["NEO4J_TEST_PASSWORD"],
        )
        production_extractor = pipeline._extractor
        pipeline._llm = FixedResponseClient()
        pipeline._memory._summarizer._client = pipeline._llm
        pipeline._extractor = production_extractor
        await pipeline.start()
        monkeypatch.setattr(app_module, "pipeline", pipeline)
        monkeypatch.setattr(
            orchestrator_module, "check_content_safety", _safe_moderation
        )
        story_ids = []

        def stream_events(response):
            return [
                json.loads(line.removeprefix("data: "))
                for line in response.text.splitlines()
                if line.startswith("data: ")
            ]

        async def send(client, story_id, message):
            response = await client.post("/chat-stream", json={
                "message": message, "story_id": story_id,
            })
            assert response.status_code == 200
            result = stream_events(response)
            assert not [
                event for event in result
                if event["type"] in {"error", "rejected", "ambiguity"}
            ], result
            return result

        async def snapshot(client, story_id):
            response = await client.get(
                "/character-map", params={"story_id": story_id}
            )
            assert response.status_code == 200
            return response.json()

        try:
            transport = httpx.ASGITransport(app=app_module.app)
            async with httpx.AsyncClient(
                transport=transport, base_url="http://test", timeout=120
            ) as client:
                continuity = (
                    await client.post("/new-conversation")
                ).json()["story_id"]
                story_ids.append(continuity)
                await send(client, continuity, "Kim is Jim's wife.")
                await send(client, continuity, "Kim works at Google.")
                await send(client, continuity, "Kim is Bob's child.")
                continuity_map = await snapshot(client, continuity)
                continuity_people = {
                    person["display_name"]: person
                    for person in continuity_map["persons"]
                }
                assert set(continuity_people) >= {"Kim", "Jim", "Bob"}
                assert continuity_people["Kim"]["sex"] == "female"
                assert len([
                    person for person in continuity_map["persons"]
                    if person["display_name"] == "Kim"
                ]) == 1

                siblings = (
                    await client.post("/new-conversation")
                ).json()["story_id"]
                story_ids.append(siblings)
                await send(client, siblings, "C has a sister named F.")
                first_sibling_map = await snapshot(client, siblings)
                first_f = next(
                    person for person in first_sibling_map["persons"]
                    if person["display_name"] == "F"
                )
                assert first_f["sex"] == "female"
                await send(client, siblings, "F is B's sister.")
                sibling_map = await snapshot(client, siblings)
                sibling_people = {
                    person["display_name"]: person
                    for person in sibling_map["persons"]
                }
                assert set(sibling_people) == {"B", "C", "F"}
                assert sibling_people["F"]["person_id"] == first_f["person_id"]
                assert sibling_people["F"]["sex"] == "female"
                assert len(sibling_map["family_relationships"]) == 2

                compound = (
                    await client.post("/new-conversation")
                ).json()["story_id"]
                story_ids.append(compound)
                await send(
                    client, compound,
                    "A and B are married. C is A's child.",
                )
                compound_map = await snapshot(client, compound)
                compound_people = {
                    person["display_name"]: person["person_id"]
                    for person in compound_map["persons"]
                }
                assert set(compound_people) == {"A", "B", "C"}
                compound_relations = compound_map["family_relationships"]
                assert {
                    row["relation_type"] for row in compound_relations
                } == {"spouse_of", "parent_of"}
                assert any(
                    row["relation_type"] == "parent_of"
                    and row["source_id"] == compound_people["A"]
                    and row["target_id"] == compound_people["C"]
                    for row in compound_relations
                )

                logger.info(
                    "live semantic continuity decisions=no_ambiguity "
                    "continuity=%s siblings=%s compound=%s",
                    {
                        "revision": continuity_map["state_revision"],
                        "persons": len(continuity_map["persons"]),
                        "relationships": len(
                            continuity_map["family_relationships"]
                        ),
                    },
                    {
                        "revision": sibling_map["state_revision"],
                        "f_id_reused": sibling_people["F"]["person_id"]
                        == first_f["person_id"],
                        "relationships": len(
                            sibling_map["family_relationships"]
                        ),
                    },
                    {
                        "revision": compound_map["state_revision"],
                        "relationships": len(
                            compound_map["family_relationships"]
                        ),
                    },
                )
        finally:
            for story_id in story_ids:
                await pipeline._store.clear(story_id)
            await pipeline.shutdown()

    import asyncio

    asyncio.run(scenario())
