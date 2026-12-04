"""Phase 2-A timeline identity, ordering, cursor, and compatibility tests."""

import asyncio
from uuid import UUID

import pytest

from graph.order_keys import (
    append_order_key,
    midpoint_order_key,
    rebalanced_order_keys,
)
from graph.temporal import (
    TimelineManager,
    TimelineReferenceError,
    UnsupportedHistoricalMutation,
)
from models.application import GraphApplyResult
from pipeline.applier import GraphApplier
from pipeline.orchestrator import ChatPipeline


class MemoryTimelineStore:
    """Transaction-like in-memory timeline persistence for manager tests."""

    def __init__(self, legacy_events=None):
        self.events = list(legacy_events or [])
        self.active_event_id = None
        self.lock = asyncio.Lock()
        self.migration_runs = 0

    async def migrate_timeline_events(self, story_id="default"):
        async with self.lock:
            self.migration_runs += 1
            missing = [event for event in self.events if not event.get("order_key")]
            ordered = sorted(
                self.events,
                key=lambda event: event.get("fact_order", event.get("event_order", 0)),
            )
            keys = rebalanced_order_keys(len(ordered))
            assigned_ids = 0
            from uuid import uuid4

            for event, key in zip(ordered, keys):
                if not event.get("event_id"):
                    event["event_id"] = str(uuid4())
                    assigned_ids += 1
                event.setdefault("story_id", story_id)
                event.setdefault("order_key", key)
                event.setdefault("fact_order", event.get("event_order"))
            self.events = ordered
            if self.events and self.active_event_id is None:
                self.active_event_id = self.events[-1]["event_id"]
            return {
                "assigned_ids": assigned_ids,
                "assigned_keys": len(missing),
                "event_count": len(self.events),
            }

    async def get_timeline_events(self, story_id="default"):
        return [dict(event) for event in sorted(
            self.events, key=lambda event: (event["order_key"], event["event_id"])
        )]

    async def get_timeline_state(self, story_id="default"):
        return {"story_id": story_id, "active_event_id": self.active_event_id}

    async def set_active_timeline_event(self, event_id, story_id="default"):
        event_id = str(event_id)
        event = next(
            (event for event in self.events if event["event_id"] == event_id),
            None,
        )
        if event is None:
            raise ValueError("missing event")
        self.active_event_id = event_id
        return dict(event)

    async def create_timeline_event(
        self, *, story_id, event_id, description, trigger_utterance="",
        story_date=None, mode="append", after_event_id=None,
        before_event_id=None, expected_fact_order=None,
    ):
        async with self.lock:
            ordered = sorted(
                self.events, key=lambda event: (event["order_key"], event["event_id"])
            )
            if mode == "append":
                key = append_order_key(ordered[-1]["order_key"] if ordered else None)
                if key is None:
                    for event, new_key in zip(
                        ordered, rebalanced_order_keys(len(ordered))
                    ):
                        event["order_key"] = new_key
                    key = append_order_key(ordered[-1]["order_key"])
                fact_order = max(
                    (event.get("fact_order") or 0 for event in ordered), default=0
                ) + 1
                if expected_fact_order not in {None, fact_order}:
                    raise ValueError("stale fact order")
            else:
                ids = [event["event_id"] for event in ordered]
                if after_event_id is not None:
                    after_index = ids.index(after_event_id)
                else:
                    after_index = ids.index(before_event_id) - 1
                if before_event_id is not None:
                    before_index = ids.index(before_event_id)
                else:
                    before_index = after_index + 1
                lower = ordered[after_index]["order_key"] if after_index >= 0 else None
                upper = (
                    ordered[before_index]["order_key"]
                    if before_index < len(ordered) else None
                )
                key = midpoint_order_key(lower, upper)
                if key is None:
                    for event, new_key in zip(
                        ordered, rebalanced_order_keys(len(ordered))
                    ):
                        event["order_key"] = new_key
                    lower = (
                        ordered[after_index]["order_key"] if after_index >= 0 else None
                    )
                    upper = (
                        ordered[before_index]["order_key"]
                        if before_index < len(ordered) else None
                    )
                    key = midpoint_order_key(lower, upper)
                fact_order = None
            event = {
                "story_id": story_id,
                "event_id": event_id,
                "order_key": key,
                "fact_order": fact_order,
                "description": description,
                "trigger_utterance": trigger_utterance,
                "story_date": story_date,
            }
            self.events.append(event)
            self.active_event_id = event_id
            return dict(event)


def test_unique_event_ids_and_backward_navigation_preserve_history():
    async def scenario():
        store = MemoryTimelineStore()
        timeline = TimelineManager(store)
        await timeline.load()
        events = [await timeline.append_event(f"Event {i}") for i in range(1, 11)]
        original_ids = [event.event_id for event in events]
        assert len(set(original_ids)) == 10

        await timeline.navigate_to_event(events[2].event_id)
        assert timeline.active_event_id == str(events[2].event_id)
        assert [event.event_id for event in timeline.events] == original_ids

        appended = await timeline.append_event("Event 11")
        assert appended.fact_order == 11
        assert [event.event_id for event in timeline.events[:10]] == original_ids
        assert timeline.events[-1].event_id == appended.event_id

    asyncio.run(scenario())


def test_invalid_navigation_is_rejected_without_moving_cursor_or_creating_event():
    async def scenario():
        store = MemoryTimelineStore()
        timeline = TimelineManager(store)
        await timeline.load()
        event = await timeline.append_event("Only event")
        before = timeline.active_event_id
        count = len(timeline.events)
        with pytest.raises(TimelineReferenceError):
            await timeline.navigate_to_event("00000000-0000-0000-0000-000000000999")
        with pytest.raises(TimelineReferenceError):
            await timeline.navigate_to_event("not-a-uuid")
        assert timeline.active_event_id == before == str(event.event_id)
        assert len(timeline.events) == count

    asyncio.run(scenario())


def test_insert_preserves_neighbor_ids_and_repeated_insertions_never_collide():
    async def scenario():
        store = MemoryTimelineStore()
        timeline = TimelineManager(store)
        await timeline.load()
        first = await timeline.append_event("First")
        second = await timeline.append_event("Second")
        original_ids = {first.event_id, second.event_id}

        inserted = await timeline.insert_event(
            "Between", after_event_id=first.event_id,
            before_event_id=second.event_id,
        )
        assert inserted.fact_order is None
        assert [event.event_id for event in timeline.events[:3]] == [
            first.event_id, inserted.event_id, second.event_id
        ]
        assert original_ids.issubset({event.event_id for event in timeline.events})

        for index in range(140):
            await timeline.insert_event(
                f"Repeated {index}", after_event_id=first.event_id
            )
        keys = [event.order_key for event in timeline.events]
        assert keys == sorted(keys)
        assert len(keys) == len(set(keys))
        assert original_ids.issubset({event.event_id for event in timeline.events})

    asyncio.run(scenario())


def test_concurrent_appends_cannot_overwrite_and_reload_preserves_cursor_order():
    async def scenario():
        store = MemoryTimelineStore()
        timeline = TimelineManager(store)
        await timeline.load()
        created = await asyncio.gather(*(
            timeline.append_event(f"Concurrent {index}") for index in range(20)
        ))
        assert len({event.event_id for event in created}) == 20
        assert len({event.order_key for event in timeline.events}) == 20
        assert [event.fact_order for event in timeline.events] == list(range(1, 21))

        target = timeline.events[4]
        await timeline.navigate_to_event(target.event_id)
        reloaded = TimelineManager(store)
        await reloaded.load()
        assert reloaded.active_event_id == str(target.event_id)
        assert [event.event_id for event in reloaded.events] == [
            event.event_id for event in timeline.events
        ]

    asyncio.run(scenario())


def test_migration_is_idempotent_and_inserted_fact_reads_use_predecessor_boundary():
    async def scenario():
        store = MemoryTimelineStore([
            {"event_order": 1, "description": "Legacy one", "trigger_utterance": "a"},
            {"event_order": 2, "description": "Legacy two", "trigger_utterance": "b"},
        ])
        timeline = TimelineManager(store)
        await timeline.load()
        first_snapshot = [
            (event.event_id, event.order_key, event.fact_order)
            for event in timeline.events
        ]
        await timeline.load()
        assert [
            (event.event_id, event.order_key, event.fact_order)
            for event in timeline.events
        ] == first_snapshot

        inserted = await timeline.insert_event(
            "Inserted", after_event_id=timeline.events[0].event_id,
            before_event_id=timeline.events[1].event_id,
        )
        assert timeline.active_event_id == str(inserted.event_id)
        assert timeline.active_event_order == 1
        assert timeline.next_append_fact_order() == 3
        assert [event.fact_order for event in timeline.events] == [1, None, 2]
        with pytest.raises(UnsupportedHistoricalMutation):
            GraphApplier(store, timeline)._fact_mutation_order(None)

    asyncio.run(scenario())


def test_rejected_application_still_creates_no_timeline_event():
    class Timeline:
        def __init__(self):
            self.calls = []

        async def append_event(self, *args, **kwargs):
            self.calls.append((args, kwargs))

    async def scenario():
        pipeline = ChatPipeline.__new__(ChatPipeline)
        pipeline._timeline = Timeline()
        await pipeline._record_applied_timeline(
            GraphApplyResult(), "rejected", expected_fact_order=7
        )
        assert pipeline._timeline.calls == []

    asyncio.run(scenario())


def test_event_ids_are_valid_uuids():
    async def scenario():
        store = MemoryTimelineStore()
        timeline = TimelineManager(store)
        await timeline.load()
        event = await timeline.append_event("UUID")
        assert str(UUID(str(event.event_id))) == str(event.event_id)

    asyncio.run(scenario())
