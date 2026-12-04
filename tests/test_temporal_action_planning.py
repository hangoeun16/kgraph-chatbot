"""Structured temporal planning and cursor-safety regressions."""

import asyncio
from uuid import uuid4

import pytest

from extraction.service import ExtractionService
from graph.temporal import TimelineManager, TimelineReferenceError
from models.timeline import (
    TemporalAction,
    TemporalActionPlan,
    TemporalActionType,
    TemporalAnchor,
)
from tests.test_timeline_phase2a import MemoryTimelineStore


class CapturingPlanClient:
    def __init__(self, plan):
        self.plan = plan
        self.user = ""

    async def extract(self, *, user, **_kwargs):
        self.user = user
        return self.plan


@pytest.mark.parametrize("message", [
    "Kim is Jin's grandmother.",
    "Lily and Timmy are brother and sister.",
    "Kim and Jim are married.",
    "They have three children.",
    "Alex is Sam's older brother.",
])
def test_family_and_age_language_reaches_assert_fact_planning(message):
    client = CapturingPlanClient(TemporalActionPlan(actions=[TemporalAction(
        action_type=TemporalActionType.ASSERT_FACT,
        text_span=message,
        evidence="The sentence asserts a family fact at the active event.",
    )]))
    plan = asyncio.run(ExtractionService(client).plan_temporal_actions(
        message=message,
        context="The graph is empty.",
        timeline_summary="No events recorded yet.",
    ))

    assert [action.action_type for action in plan.actions] == [
        TemporalActionType.ASSERT_FACT
    ]
    assert "Kinship generations are not time" in client.user
    assert "Age/order language inside a" in client.user


def test_invented_event_id_is_removed_but_unresolved_reference_is_preserved():
    invented = uuid4()
    plan = TemporalActionPlan(actions=[TemporalAction(
        action_type=TemporalActionType.NAVIGATE,
        text_span="revisit their honeymoon",
        target_event_id=invented,
        target_event_reference="their honeymoon",
        evidence="Explicit navigation request.",
    )])
    normalized = asyncio.run(
        ExtractionService(CapturingPlanClient(plan)).plan_temporal_actions(
            message="revisit their honeymoon",
            context="Kim is married to Jim.",
            timeline_summary="No events recorded yet.",
        )
    )

    assert normalized.actions[0].target_event_id is None
    assert normalized.actions[0].target_event_reference == "their honeymoon"


def test_action_anchor_resolution_does_not_move_cursor_until_navigation_executes():
    async def scenario():
        store = MemoryTimelineStore()
        timeline = TimelineManager(store)
        await timeline.load()
        first = await timeline.append_event("They met")
        wedding = await timeline.append_event("They married")
        later = await timeline.append_event("Later fact")
        before = timeline.active_event_id

        query = TemporalAction(
            action_type=TemporalActionType.QUERY_HISTORY,
            text_span="What happened before their wedding?",
            target_event_id=wedding.event_id,
            target_event_reference="their wedding",
            anchor=TemporalAnchor.BEFORE,
            evidence="Historical question, not navigation.",
        )
        resolved = timeline.resolve_action_event(query)
        assert resolved.event_id == first.event_id
        assert timeline.active_event_id == before == str(later.event_id)

        navigation = query.model_copy(update={
            "action_type": TemporalActionType.NAVIGATE,
            "text_span": "Go back to before their wedding.",
        })
        await timeline.apply_navigation(navigation)
        assert timeline.active_event_id == str(first.event_id)

    asyncio.run(scenario())


def test_ambiguous_navigation_never_changes_cursor_or_creates_an_event():
    async def scenario():
        store = MemoryTimelineStore()
        timeline = TimelineManager(store)
        await timeline.load()
        existing = await timeline.append_event("Only event")
        action = TemporalAction(
            action_type=TemporalActionType.NAVIGATE,
            text_span="Go back to their honeymoon.",
            target_event_reference="their honeymoon",
            evidence="The reference has no exact recorded anchor.",
        )
        with pytest.raises(TimelineReferenceError):
            await timeline.apply_navigation(action)
        assert timeline.active_event_id == str(existing.event_id)
        assert len(timeline.events) == 1

    asyncio.run(scenario())


def test_empty_plan_becomes_ordinary_chat_without_a_mutation_action():
    normalized = asyncio.run(
        ExtractionService(CapturingPlanClient(TemporalActionPlan())).plan_temporal_actions(
            message="Thanks, that helps.",
            context="Kim exists.",
            timeline_summary="No events recorded yet.",
        )
    )
    assert [action.action_type for action in normalized.actions] == [
        TemporalActionType.ORDINARY_CHAT
    ]
