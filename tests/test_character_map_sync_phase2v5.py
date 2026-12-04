import asyncio
import json
from types import SimpleNamespace

import app as app_module
import pipeline.orchestrator as orchestrator_module
from models.application import GraphApplyResult, GraphOperation
from models.events import (
    ModerationResult,
    StateChangeType,
    StreamEvent,
    StreamEventType,
)
from models.extraction import ConflictCheckResult, FamilyExtractionResult
from models.timeline import (
    TemporalAction,
    TemporalActionPlan,
    TemporalActionType,
)
from pipeline.orchestrator import ChatPipeline


class SequenceStateStore:
    def __init__(self, *states):
        self.states = list(states)

    async def get_timeline_state(self, story_id="default"):
        state = self.states.pop(0)
        return {"story_id": story_id, **state}


def pipeline_with_states(*states):
    pipeline = object.__new__(ChatPipeline)
    pipeline._store = SequenceStateStore(*states)
    return pipeline


def test_committed_navigation_emits_structured_authoritative_state():
    async def scenario():
        pipeline = pipeline_with_states({
            "active_event_id": "event-b", "state_revision": 12
        })
        return await pipeline._state_changed_since(
            {"story_id": "default", "active_event_id": "event-a", "state_revision": 11},
            StateChangeType.NAVIGATION,
        )

    event, state = asyncio.run(scenario())

    assert event == StreamEvent.state_changed(
        story_id="default",
        active_event_id="event-b",
        state_revision=12,
        change_type=StateChangeType.NAVIGATION,
    )
    assert state["state_revision"] == 12


def test_same_event_or_rejected_noop_emits_nothing():
    prior = {
        "story_id": "default", "active_event_id": "event-a", "state_revision": 11
    }
    pipeline = pipeline_with_states({
        "active_event_id": "event-a", "state_revision": 11
    })

    event, state = asyncio.run(pipeline._state_changed_since(
        prior, StateChangeType.NAVIGATION
    ))

    assert event is None
    assert state == prior


def test_cursor_commit_is_not_lost_when_later_mutation_is_rejected():
    async def scenario():
        pipeline = pipeline_with_states(
            {"active_event_id": "event-b", "state_revision": 12},
            {"active_event_id": "event-b", "state_revision": 12},
        )
        prior = {
            "story_id": "default", "active_event_id": "event-a", "state_revision": 11
        }
        navigation, committed = await pipeline._state_changed_since(
            prior, StateChangeType.NAVIGATION
        )
        rejected_mutation, unchanged = await pipeline._state_changed_since(
            committed, StateChangeType.FAMILY_RELATIONSHIP
        )
        return navigation, committed, rejected_mutation, unchanged

    navigation, committed, rejected_mutation, unchanged = asyncio.run(scenario())

    assert navigation is not None
    assert navigation.active_event_id == "event-b"
    assert rejected_mutation is None
    assert unchanged == committed


def test_pipeline_yields_cursor_change_before_later_conflict_rejection(monkeypatch):
    class Store(SequenceStateStore):
        async def build_context_string(self, *_args, **_kwargs):
            return "Alice exists"

        async def get_all_context(self):
            return [{"name": "Alice"}]

        async def build_extraction_context(self):
            return "Alice"

        async def build_relationship_reference_context(self, _event_id):
            return ""

    class Timeline:
        active_event_order = 1
        active_event_id = "event-a"

        def build_timeline_summary(self):
            return "Event A; Event B"

        def resolve_action_event(self, _action):
            return SimpleNamespace(
                event_id="bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb"
            )

        async def navigate_to_event(self, event_id):
            self.active_event_id = str(event_id)

    class Extractor:
        async def extract_family(self, **_kwargs):
            return FamilyExtractionResult()

        async def plan_temporal_actions(self, **_kwargs):
            return TemporalActionPlan(actions=[
                TemporalAction(
                    action_type=TemporalActionType.NAVIGATE,
                    text_span="go back",
                    target_event_id="bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb",
                    evidence="Explicit navigation.",
                ),
                TemporalAction(
                    action_type=TemporalActionType.ASSERT_FACT,
                    text_span="Alice changed",
                    evidence="Independent assertion.",
                ),
            ])

    async def safe_moderation(_client, _message):
        return ModerationResult(is_safe=True)

    async def conflict(_message, _context):
        return ConflictCheckResult(
            has_conflict=True, subject="Alice", explanation="rejected update"
        )

    pipeline = object.__new__(ChatPipeline)
    pipeline._openai_client = object()
    pipeline._store = Store(
        {"active_event_id": "event-a", "state_revision": 1},
        {"active_event_id": "event-b", "state_revision": 2},
    )
    pipeline._timeline = Timeline()
    pipeline._extractor = Extractor()
    pipeline._clarifications = SimpleNamespace(
        respond=lambda _message: _async_value((False, "", None))
    )
    pipeline._check_conflict_safe = conflict
    monkeypatch.setattr(orchestrator_module, "check_content_safety", safe_moderation)

    async def collect():
        return [
            event async for event in pipeline._handle_message_serialized(
                "go back and Alice changed"
            )
        ]

    events = asyncio.run(collect())
    state_index = next(
        index for index, event in enumerate(events)
        if event.type is StreamEventType.STATE_CHANGED
    )
    rejected_index = next(
        index for index, event in enumerate(events)
        if event.type is StreamEventType.REJECTED
    )
    assert state_index < rejected_index
    assert events[state_index].active_event_id == "event-b"


async def _async_value(value):
    return value


def test_map_change_types_preserve_family_identity_and_merge_meaning():
    family = GraphApplyResult(applied=[GraphOperation(
        kind="family_relationship", description="Alice married Bob"
    )])
    merge = GraphApplyResult(applied=[GraphOperation(
        kind="confirmed_merge", description="Merged duplicate Person"
    )])
    naming = GraphApplyResult(applied=[GraphOperation(
        kind="child_naming", description="Named the child"
    )])

    assert ChatPipeline._change_type_for_result(
        family, timeline_written=False
    ) is StateChangeType.FAMILY_RELATIONSHIP
    assert ChatPipeline._change_type_for_result(
        merge, timeline_written=False
    ) is StateChangeType.PERSON_MERGED
    assert ChatPipeline._change_type_for_result(
        naming, timeline_written=False
    ) is StateChangeType.PERSON_IDENTITY


def test_committed_three_child_group_does_not_stream_internal_ambiguity(monkeypatch):
    """Protect the chat boundary, not only ClarificationManager filtering."""
    class Store:
        def __init__(self):
            self.states = [
                {"active_event_id": "marriage", "state_revision": 4},
                {"active_event_id": "children", "state_revision": 5},
            ]

        async def get_timeline_state(self, story_id="default"):
            return {"story_id": story_id, **self.states.pop(0)}

        async def build_context_string(self, *_args, **_kwargs):
            return "Kim and Jim are married and have three children."

        async def build_extraction_context(self):
            return "Kim and Jim"

        async def build_relationship_reference_context(self, _event_id):
            return ""

        async def build_attribute_reference_context(self, _event_id):
            return ""

        async def get_all_context(self):
            return [{"name": "Kim"}, {"name": "Jim"}]

    class Clarifications:
        async def respond(self, _message):
            return False, "", None

        async def propose(self, _result):
            return None

    class Memory:
        def add_user_turn(self, *_args):
            pass

        def add_assistant_turn(self, *_args):
            pass

        async def build_context(self, context):
            return context

        async def compress_if_needed(self):
            pass

    class Llm:
        async def stream_chat(self, **_kwargs):
            yield "Recorded."

    async def safe_moderation(_client, _message):
        return ModerationResult(is_safe=True)

    async def no_conflict(_message, _context):
        return None

    async def extraction(**_kwargs):
        return FamilyExtractionResult(), SimpleNamespace(), SimpleNamespace()

    result = GraphApplyResult(
        applied=[GraphOperation(
            kind="child_group",
            description="Kim & Jim have 3 children",
            person_ids=["kim", "jim", "child-a", "child-b", "child-c"],
        )],
        ambiguous=[GraphOperation(
            kind="person_resolution",
            description="Auxiliary extraction could not select one child",
            candidate_ids=["child-a", "child-b", "child-c"],
            reason="Multiple unnamed Persons match the supplied family clues",
        )],
    )

    pipeline = object.__new__(ChatPipeline)
    pipeline._openai_client = object()
    pipeline._store = Store()
    pipeline._timeline = SimpleNamespace(
        active_event_order=2,
        active_event_id="children",
        build_timeline_summary=lambda: "Marriage; children",
        next_append_fact_order=lambda: 3,
    )
    pipeline._extractor = SimpleNamespace(
        extract_family=lambda **_kwargs: _async_value(
            FamilyExtractionResult()
        ),
        plan_temporal_actions=lambda **_kwargs: _async_value(
            TemporalActionPlan(actions=[TemporalAction(
                action_type=TemporalActionType.ASSERT_FACT,
                text_span="They have three children.",
                evidence="Family assertion.",
            )])
        ),
    )
    pipeline._applier = SimpleNamespace(
        apply_all=lambda *_args, **_kwargs: _async_value(result)
    )
    pipeline._clarifications = Clarifications()
    pipeline._memory = Memory()
    pipeline._llm = Llm()
    pipeline._check_conflict_safe = no_conflict
    pipeline._extract_all = extraction
    pipeline._record_applied_timeline = lambda *_args, **_kwargs: _async_value(True)
    monkeypatch.setattr(orchestrator_module, "check_content_safety", safe_moderation)

    async def collect():
        return [
            event async for event in pipeline._handle_message_serialized(
                "They have three children."
            )
        ]

    events = asyncio.run(collect())
    assert not [event for event in events if event.type is StreamEventType.AMBIGUITY]
    assert len([event for event in events if event.type is StreamEventType.STATE_CHANGED]) == 1
    assert any(event.type is StreamEventType.TOKEN for event in events)


def test_sse_serializes_state_changed_as_structured_top_level_fields(monkeypatch):
    class FakePipeline:
        async def handle_message(self, _message):
            yield StreamEvent.state_changed(
                story_id="default",
                active_event_id="event-b",
                state_revision=12,
                change_type=StateChangeType.NAVIGATION,
            )
            yield StreamEvent(type=StreamEventType.DONE)

    monkeypatch.setattr(app_module, "pipeline", FakePipeline())
    async def collect():
        return [chunk async for chunk in app_module.event_stream("go back")]

    chunks = asyncio.run(collect())
    payload = json.loads(chunks[0].removeprefix("data: ").strip())

    assert payload == {
        "type": "state_changed",
        "content": "",
        "story_id": "default",
        "active_event_id": "event-b",
        "state_revision": 12,
        "change_type": "navigation",
    }
    assert json.loads(chunks[1].removeprefix("data: ").strip())["type"] == "done"


def test_clear_returns_the_same_structured_change_contract():
    class ClearStore:
        async def clear(self):
            return {
                "story_id": "default",
                "active_event_id": None,
                "state_revision": 22,
            }

    pipeline = object.__new__(ChatPipeline)
    pipeline._store = ClearStore()
    pipeline._timeline = SimpleNamespace()
    pipeline._applier = SimpleNamespace(_timeline=None)
    pipeline._clarifications = SimpleNamespace(clear=lambda: None)
    pipeline._memory = SimpleNamespace(clear=lambda: None)

    result = asyncio.run(pipeline.clear_memory())

    assert result["message"] == "Memory cleared!"
    assert result["state_changed"].change_type is StateChangeType.CLEAR
    assert result["state_changed"].state_revision == 22
    assert result["state_changed"].active_event_id is None
