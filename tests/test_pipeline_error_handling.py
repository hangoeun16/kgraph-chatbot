import asyncio
import logging
from types import SimpleNamespace

import httpx
from openai import AuthenticationError

import pipeline.orchestrator as orchestrator_module
from models.events import ModerationResult, StreamEventType
from pipeline.error_handling import safe_exception_detail
from pipeline.orchestrator import ChatPipeline


def _authentication_error(secret="sk-proj-super-secret-value"):
    request = httpx.Request("POST", "https://api.openai.com/v1/moderations")
    response = httpx.Response(401, request=request)
    return AuthenticationError(
        f"Incorrect API key provided: {secret}",
        response=response,
        body={"code": "invalid_api_key"},
    )


def test_authentication_failure_is_sanitized_and_returns_actionable_sse(
    monkeypatch,
    caplog,
):
    secret = "sk-proj-super-secret-value"

    async def reject_credentials(_client, _message):
        raise _authentication_error(secret)

    monkeypatch.setattr(
        orchestrator_module,
        "check_content_safety",
        reject_credentials,
    )
    pipeline = object.__new__(ChatPipeline)
    pipeline._openai_client = object()

    async def collect():
        return [
            event
            async for event in pipeline._handle_message_serialized(
                "dev and lil are married",
                "story-new",
            )
        ]

    with caplog.at_level(logging.ERROR):
        events = asyncio.run(collect())

    error = next(event for event in events if event.type is StreamEventType.ERROR)
    assert "rejected the server credentials" in error.content
    assert "no story changes were made" in error.content.lower()
    assert secret not in error.content
    assert secret not in caplog.text
    assert "sk-[redacted]" in caplog.text
    assert "stage=moderation" in caplog.text


def test_extraction_auth_failure_stops_before_graph_applier(monkeypatch):
    class ReadOnlyStore:
        async def get_timeline_state(self, story_id):
            return {
                "story_id": story_id,
                "active_event_id": None,
                "state_revision": 0,
            }

        async def build_context_string(self, *_args, **_kwargs):
            return "The knowledge graph is empty."

        async def get_all_context(self, story_id):
            return []

        async def build_extraction_context(self, story_id):
            return ""

        async def build_relationship_reference_context(self, _event_id, story_id):
            return ""

    class FailingExtractor:
        async def extract_family(self, **_kwargs):
            raise _authentication_error()

        async def plan_temporal_actions(self, **_kwargs):
            raise _authentication_error()

    class MustNotApply:
        async def apply_all(self, *_args, **_kwargs):
            raise AssertionError("graph mutation must not run after extraction failure")

    class NoPendingClarification:
        async def respond(self, *_args, **_kwargs):
            return False, "", None

    async def safe_moderation(_client, _message):
        return ModerationResult(is_safe=True)

    monkeypatch.setattr(
        orchestrator_module,
        "check_content_safety",
        safe_moderation,
    )
    pipeline = object.__new__(ChatPipeline)
    pipeline._openai_client = object()
    pipeline._store = ReadOnlyStore()
    pipeline._timeline = SimpleNamespace(
        active_event_order=0,
        active_event_id=None,
        build_timeline_summary=lambda: "",
    )
    pipeline._extractor = FailingExtractor()
    pipeline._applier = MustNotApply()
    pipeline._clarifications = NoPendingClarification()

    async def collect():
        return [
            event
            async for event in pipeline._handle_message_serialized(
                "dev and lil are married",
                "story-new",
            )
        ]

    events = asyncio.run(collect())
    error = next(event for event in events if event.type is StreamEventType.ERROR)
    assert "no story changes were made" in error.content.lower()


def test_safe_exception_detail_removes_openai_key():
    secret = "sk-proj-super-secret-value"
    detail = safe_exception_detail(_authentication_error(secret))
    assert secret not in detail
    assert "sk-[redacted]" in detail
