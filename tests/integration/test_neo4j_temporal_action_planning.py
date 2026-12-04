"""HTTP/SSE -> structured action plan -> Neo4j temporal integration."""

import asyncio
import json
import os
import re

import httpx
import pytest

import app as app_module
import pipeline.orchestrator as orchestrator_module
from extraction.service import ExtractionService
from models.enums import AttributeOperation, FamilyRelation
from models.events import ModerationResult
from models.extraction import (
    AttributeExtractionResult,
    ExtractedAttribute,
    ExtractedFamilyRelation,
    FamilyExtractionResult,
)
from models.timeline import (
    TemporalAction,
    TemporalActionPlan,
    TemporalActionType,
    TemporalAnchor,
)
from pipeline.orchestrator import ChatPipeline


pytestmark = pytest.mark.skipif(
    not os.getenv("NEO4J_TEST_URI") or not os.getenv("NEO4J_TEST_PASSWORD"),
    reason="Use a dedicated disposable Neo4j with NEO4J_TEST_* credentials",
)

_MESSAGE = re.compile(
    r'## user message\s*\n"(?P<message>[^"\n]+)"', re.IGNORECASE
)
_EVENT = re.compile(
    r"event_id=(?P<id>[0-9a-f-]{36}).*?: (?P<description>[^\n]+)",
    re.IGNORECASE,
)


def _message(prompt: str) -> str:
    match = _MESSAGE.search(prompt)
    return match.group("message") if match else ""


def _event_id(prompt: str, phrase: str, *, last: bool = False) -> str | None:
    matches = [
        match.group("id") for match in _EVENT.finditer(prompt)
        if phrase.casefold() in match.group("description").casefold()
    ]
    if not matches:
        return None
    return matches[-1] if last else matches[0]


class TemporalScenarioClient:
    """Deterministic structured outputs; production orchestration stays real."""

    async def extract(self, *, response_model, user="", **_kwargs):
        message = _message(user)
        lowered = message.casefold()
        if response_model is TemporalActionPlan:
            if lowered == "what happened before their wedding?":
                return TemporalActionPlan(actions=[TemporalAction(
                    action_type=TemporalActionType.QUERY_HISTORY,
                    text_span=message,
                    target_event_id=_event_id(user, "spouse_of"),
                    target_event_reference="their wedding",
                    anchor=TemporalAnchor.BEFORE,
                    evidence="This asks about history and does not request navigation.",
                )])
            if lowered == "go back to their wedding.":
                return TemporalActionPlan(actions=[TemporalAction(
                    action_type=TemporalActionType.NAVIGATE,
                    text_span=message,
                    target_event_id=_event_id(user, "spouse_of"),
                    target_event_reference="their wedding",
                    anchor=TemporalAnchor.AT,
                    evidence="The user explicitly requests persistent navigation.",
                )])
            if lowered == "go to when kim became an engineer.":
                return TemporalActionPlan(actions=[TemporalAction(
                    action_type=TemporalActionType.NAVIGATE,
                    text_span=message,
                    target_event_id=_event_id(user, "engineer", last=True),
                    target_event_reference="when Kim became an engineer",
                    anchor=TemporalAnchor.AT,
                    evidence="The user explicitly requests persistent navigation.",
                )])
            if lowered == "at their wedding, kim was a student.":
                return TemporalActionPlan(actions=[TemporalAction(
                    action_type=TemporalActionType.INSERT_HISTORICAL_FACT,
                    text_span=message,
                    target_event_id=_event_id(user, "spouse_of"),
                    target_event_reference="their wedding",
                    anchor=TemporalAnchor.AT,
                    evidence="The fact belongs at one exact earlier event.",
                )])
            if lowered == "actually, kim's education was university.":
                return TemporalActionPlan(actions=[TemporalAction(
                    action_type=TemporalActionType.CORRECT_FACT,
                    text_span=message,
                    target_event_id=_event_id(user, "spouse_of"),
                    target_event_reference="their wedding",
                    anchor=TemporalAnchor.AT,
                    evidence="Actually explicitly corrects an existing fact.",
                )])
            if lowered == "actually, kim studied somewhere else.":
                return TemporalActionPlan(actions=[TemporalAction(
                    action_type=TemporalActionType.CORRECT_FACT,
                    text_span=message,
                    evidence="A correction is requested but no exact target is named.",
                )])
            if lowered == "go back to their honeymoon.":
                return TemporalActionPlan(actions=[TemporalAction(
                    action_type=TemporalActionType.NAVIGATE,
                    text_span=message,
                    target_event_reference="their honeymoon",
                    evidence="The requested event is not recorded.",
                )])
            if lowered.startswith("go back to their honeymoon, and "):
                assertion = message.split(", and ", 1)[1]
                return TemporalActionPlan(actions=[
                    TemporalAction(
                        action_type=TemporalActionType.NAVIGATE,
                        text_span="Go back to their honeymoon",
                        target_event_reference="their honeymoon",
                        evidence="The requested event is not recorded.",
                    ),
                    TemporalAction(
                        action_type=TemporalActionType.ASSERT_FACT,
                        text_span=assertion,
                        evidence="This is an independent family assertion.",
                    ),
                ])
            if lowered == "thanks, that helps.":
                return TemporalActionPlan(actions=[TemporalAction(
                    action_type=TemporalActionType.ORDINARY_CHAT,
                    text_span=message,
                    evidence="No story or temporal operation is requested.",
                )])
            return TemporalActionPlan(actions=[TemporalAction(
                action_type=TemporalActionType.ASSERT_FACT,
                text_span=message,
                evidence="This asserts a fact at the active narrative position.",
            )])

        if response_model is FamilyExtractionResult:
            if re.fullmatch(r"Kim and Jim are married\.", message, re.I):
                return FamilyExtractionResult(relationships=[
                    ExtractedFamilyRelation(
                        person1="Kim",
                        person2="Jim",
                        relation=FamilyRelation.SPOUSE_OF,
                        person1_reference_id="person_1",
                        person2_reference_id="person_2",
                    )
                ])
            grandparent = re.search(
                r"Alice is Bob['’]s grandmother\.", message, re.I
            )
            if grandparent:
                return FamilyExtractionResult(relationships=[
                    ExtractedFamilyRelation(
                        person1="Alice",
                        person2="Bob",
                        relation=FamilyRelation.GRANDPARENT_OF,
                        person1_reference_id="person_1",
                        person2_reference_id="person_2",
                    )
                ])
            return FamilyExtractionResult()

        if response_model is AttributeExtractionResult:
            if lowered == "kim is a writer.":
                return AttributeExtractionResult(attributes=[ExtractedAttribute(
                    person="Kim", key="occupation", value="writer",
                    person_reference_id="person_1",
                )])
            if lowered == "kim is an engineer.":
                return AttributeExtractionResult(attributes=[ExtractedAttribute(
                    person="Kim", key="occupation", value="engineer",
                    operation=AttributeOperation.CHANGE,
                    person_reference_id="person_1",
                )])
            if lowered == "at their wedding, kim was a student.":
                return AttributeExtractionResult(attributes=[ExtractedAttribute(
                    person="Kim", key="education", value="student",
                    person_reference_id="person_1",
                )])
            if lowered == "actually, kim's education was university.":
                fact = re.search(
                    r"fact=(attribute:[0-9a-f-]{36});[^\n]*key=education",
                    user,
                    re.IGNORECASE,
                )
                return AttributeExtractionResult(attributes=[ExtractedAttribute(
                    person="Kim", key="education", value="university",
                    operation=AttributeOperation.CORRECT,
                    target_fact_id=fact.group(1) if fact else None,
                    person_reference_id="person_1",
                )])
            if lowered == "actually, kim studied somewhere else.":
                return AttributeExtractionResult(attributes=[ExtractedAttribute(
                    person="Kim", key="education", value="somewhere else",
                    operation=AttributeOperation.CORRECT,
                    person_reference_id="person_1",
                )])
        return response_model()


class FixedResponseClient:
    async def stream_chat(self, **_kwargs):
        yield "Recorded."


async def _safe_moderation(_client, _message):
    return ModerationResult(is_safe=True)


def _events(response: httpx.Response) -> list[dict]:
    return [
        json.loads(line.removeprefix("data: "))
        for line in response.text.splitlines()
        if line.startswith("data: ")
    ]


def test_http_sse_temporal_actions_preserve_cursor_history_and_atomicity(monkeypatch):
    async def scenario():
        pipeline = ChatPipeline(
            openai_api_key="sk-test",
            neo4j_uri=os.environ["NEO4J_TEST_URI"],
            neo4j_user=os.getenv("NEO4J_TEST_USER", "neo4j"),
            neo4j_password=os.environ["NEO4J_TEST_PASSWORD"],
        )
        pipeline._extractor = ExtractionService(TemporalScenarioClient())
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
                story_id = (await client.post("/new-conversation")).json()["story_id"]

                for assertion in (
                    "Kim is a writer.",
                    "Kim and Jim are married.",
                    "Kim is an engineer.",
                ):
                    response = await client.post(
                        "/chat-stream",
                        json={"message": assertion, "story_id": story_id},
                    )
                    assert not [
                        event for event in _events(response)
                        if event["type"] in {"error", "rejected", "ambiguity"}
                    ]

                timeline = await pipeline._store.get_timeline_events(story_id)
                assert len(timeline) == 3
                writer_event, wedding_event, engineer_event = timeline
                active_before_query = engineer_event["event_id"]

                history = await client.post(
                    "/chat-stream",
                    json={
                        "message": "What happened before their wedding?",
                        "story_id": story_id,
                    },
                )
                history_events = _events(history)
                assert not [e for e in history_events if e["type"] == "state_changed"]
                assert (await pipeline._store.get_timeline_state(story_id))[
                    "active_event_id"
                ] == active_before_query
                assert len(await pipeline._store.get_timeline_events(story_id)) == 3

                navigated = _events(await client.post(
                    "/chat-stream",
                    json={"message": "Go back to their wedding.", "story_id": story_id},
                ))
                change = next(e for e in navigated if e["type"] == "state_changed")
                assert change["change_type"] == "navigation"
                assert change["active_event_id"] == wedding_event["event_id"]
                assert len(await pipeline._store.get_timeline_events(story_id)) == 3

                await client.post(
                    "/chat-stream",
                    json={
                        "message": "Go to when Kim became an engineer.",
                        "story_id": story_id,
                    },
                )
                active_before_insert = (await pipeline._store.get_timeline_state(
                    story_id
                ))["active_event_id"]

                inserted = _events(await client.post(
                    "/chat-stream",
                    json={
                        "message": "At their wedding, Kim was a student.",
                        "story_id": story_id,
                    },
                ))
                assert not [
                    e for e in inserted if e["type"] in {"error", "rejected"}
                ]
                assert (await pipeline._store.get_timeline_state(story_id))[
                    "active_event_id"
                ] == active_before_insert
                assert len(await pipeline._store.get_timeline_events(story_id)) == 3

                snapshot = await pipeline._store.get_character_map_snapshot(story_id)
                kim_id = next(
                    person["person_id"] for person in snapshot["persons"]
                    if person["display_name"] == "Kim"
                )
                versions = await pipeline._store.get_attribute_versions(
                    kim_id, story_id=story_id
                )
                education = next(v for v in versions if v["key"] == "education")
                assert education["valid_from_event_id"] == wedding_event["event_id"]
                fact_id = education["fact_id"]

                corrected = _events(await client.post(
                    "/chat-stream",
                    json={
                        "message": "Actually, Kim's education was university.",
                        "story_id": story_id,
                    },
                ))
                assert not [
                    e for e in corrected if e["type"] in {"error", "rejected"}
                ]
                corrected_versions = await pipeline._store.get_attribute_versions(
                    kim_id, story_id=story_id
                )
                corrected_education = next(
                    v for v in corrected_versions if v["key"] == "education"
                )
                assert corrected_education["fact_id"] == fact_id
                assert corrected_education["value"] == "university"
                assert len(await pipeline._store.get_timeline_events(story_id)) == 3

                before_rejected = list(corrected_versions)
                rejected = _events(await client.post(
                    "/chat-stream",
                    json={
                        "message": "Actually, Kim studied somewhere else.",
                        "story_id": story_id,
                    },
                ))
                assert [e for e in rejected if e["type"] == "rejected"]
                assert await pipeline._store.get_attribute_versions(
                    kim_id, story_id=story_id
                ) == before_rejected
                assert len(await pipeline._store.get_timeline_events(story_id)) == 3

                combined = _events(await client.post(
                    "/chat-stream",
                    json={
                        "message": (
                            "Go back to their honeymoon, and "
                            "Alice is Bob's grandmother."
                        ),
                        "story_id": story_id,
                    },
                ))
                assert not [
                    e for e in combined if e["type"] in {"error", "rejected"}
                ]
                combined_snapshot = (
                    await client.get(
                        "/character-map", params={"story_id": story_id}
                    )
                ).json()
                assert {p["display_name"] for p in combined_snapshot["persons"]} >= {
                    "Alice", "Bob"
                }
                assert any(
                    rel["relation_type"] == "grandparent_of"
                    for rel in combined_snapshot["family_relationships"]
                )

                event_count = len(await pipeline._store.get_timeline_events(story_id))
                invalid = _events(await client.post(
                    "/chat-stream",
                    json={"message": "Go back to their honeymoon.", "story_id": story_id},
                ))
                invalid_payload = next(e for e in invalid if e["type"] == "rejected")
                assert not re.search(
                    r"[0-9a-f]{8}-[0-9a-f-]{27}", invalid_payload["content"], re.I
                )
                assert len(await pipeline._store.get_timeline_events(story_id)) == event_count

                ordinary = _events(await client.post(
                    "/chat-stream",
                    json={"message": "Thanks, that helps.", "story_id": story_id},
                ))
                assert not [e for e in ordinary if e["type"] == "state_changed"]
                assert len(await pipeline._store.get_timeline_events(story_id)) == event_count

                # The temporary historical query selected the predecessor to
                # the wedding, but never persisted that selection.
                assert writer_event["event_id"] != wedding_event["event_id"]
        finally:
            if story_id:
                await pipeline._store.clear(story_id)
            await pipeline.shutdown()

    asyncio.run(scenario())
