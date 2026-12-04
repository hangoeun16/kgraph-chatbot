"""Event-identity timeline manager with legacy fact-order compatibility."""

import asyncio
from datetime import date
from uuid import UUID, uuid4

from graph.store import GraphMutationError, GraphStore
from models.timeline import (
    TemporalAction,
    TemporalActionType,
    TemporalAnchor,
    TimelineEvent,
    TimelineState,
)


class TimelineReferenceError(ValueError):
    """A timeline reference was missing, invalid, or ambiguous."""


class UnsupportedHistoricalMutation(GraphMutationError):
    """Phase 2-A cannot safely attach graph facts to an inserted event."""


class TimelineManager:
    """Manage immutable event IDs, chronological positions, and the cursor.

    Timeline events use UUID identity and fixed-width sortable order keys.
    ``fact_order`` remains an integer compatibility anchor for Person,
    Attribute, and relationship validity filtering. Explicitly inserted
    events intentionally have no fact order. Callers may read legacy graph
    facts through the predecessor snapshot; Phase 2-B AttributeVersion writes
    use event IDs directly, while other historical writes remain blocked.
    """

    def __init__(self, store: GraphStore, story_id: str = "default") -> None:
        self._store = store
        self._state = TimelineState(story_id=story_id)
        self._lock = asyncio.Lock()

    @property
    def active_event_id(self) -> str | None:
        """Permanent ID of the currently selected event."""
        return str(self._state.active_event_id) if self._state.active_event_id else None

    @property
    def active_event_order(self) -> int:
        """Legacy integer query boundary for existing temporal graph facts."""
        return self.get_fact_query_order()

    @property
    def events(self) -> list[TimelineEvent]:
        """Events in deterministic narrative order."""
        return list(self._state.events)

    async def load(self) -> None:
        """Migrate legacy events and load persisted events plus active cursor."""
        async with self._lock:
            await self._store.migrate_timeline_events(self._state.story_id)
            await self._reload()

    async def reload_state(self) -> None:
        """Reload events after another atomic graph transaction created one."""
        async with self._lock:
            await self._reload()

    async def describe_event(
        self, event_id: UUID | str, description: str, trigger_utterance: str
    ) -> None:
        """Update narrative text without changing event identity or position."""
        async with self._lock:
            event = self.validate_event_reference(event_id)
            await self._store.update_timeline_event_description(
                event.event_id,
                description,
                trigger_utterance,
                self._state.story_id,
            )
            await self._reload()

    async def _reload(self) -> None:
        records = await self._store.get_timeline_events(self._state.story_id)
        self._state.events = [self._event_from_record(record) for record in records]
        persisted = await self._store.get_timeline_state(self._state.story_id)
        active = persisted.get("active_event_id")
        event_ids = {str(event.event_id) for event in self._state.events}
        self._state.active_event_id = (
            UUID(active) if active and active in event_ids else None
        )
        if self._state.active_event_id is None and self._state.events:
            last = self._state.events[-1]
            await self._store.set_active_timeline_event(
                last.event_id, self._state.story_id
            )
            self._state.active_event_id = last.event_id

    @staticmethod
    def _event_from_record(record: dict) -> TimelineEvent:
        return TimelineEvent(
            event_id=record["event_id"],
            order_key=record["order_key"],
            description=record.get("description", ""),
            trigger_utterance=record.get("trigger_utterance", ""),
            story_date=record.get("story_date"),
            fact_order=record.get("fact_order", record.get("event_order")),
        )

    async def append_event(
        self,
        description: str,
        trigger_utterance: str = "",
        *,
        story_date: date | None = None,
        expected_fact_order: int | None = None,
    ) -> TimelineEvent:
        """Append after the chronological end, regardless of cursor position."""
        if not description.strip():
            raise ValueError("Timeline event description cannot be blank")
        async with self._lock:
            event_id = str(uuid4())
            record = await self._store.create_timeline_event(
                story_id=self._state.story_id,
                event_id=event_id,
                description=description.strip(),
                trigger_utterance=trigger_utterance,
                story_date=story_date.isoformat() if story_date else None,
                mode="append",
                expected_fact_order=expected_fact_order,
            )
            await self._reload()
            return self._event_from_record(record)

    async def insert_event(
        self,
        description: str,
        *,
        after_event_id: UUID | str | None = None,
        before_event_id: UUID | str | None = None,
        trigger_utterance: str = "",
        story_date: date | None = None,
    ) -> TimelineEvent:
        """Insert at an explicit adjacent boundary without changing other IDs.

        Inserted events have ``fact_order=None``. Phase 2-A can navigate to and
        display them. Phase 2-B AttributeVersion writes may use their event
        IDs; legacy Person and relationship writes remain rejected.
        """
        if not description.strip():
            raise ValueError("Timeline event description cannot be blank")
        after = (
            str(self.validate_event_reference(after_event_id).event_id)
            if after_event_id is not None else None
        )
        before = (
            str(self.validate_event_reference(before_event_id).event_id)
            if before_event_id is not None else None
        )
        async with self._lock:
            record = await self._store.create_timeline_event(
                story_id=self._state.story_id,
                event_id=str(uuid4()),
                description=description.strip(),
                trigger_utterance=trigger_utterance,
                story_date=story_date.isoformat() if story_date else None,
                mode="insert",
                after_event_id=after,
                before_event_id=before,
            )
            await self._reload()
            return self._event_from_record(record)

    async def navigate_to_event(
        self, reference: UUID | str | int
    ) -> TimelineEvent:
        """Validate and persist the cursor without creating an event."""
        event = self.validate_event_reference(reference)
        async with self._lock:
            await self._store.set_active_timeline_event(
                event.event_id, self._state.story_id
            )
            self._state.active_event_id = event.event_id
        return event

    def get_active_event(self) -> TimelineEvent | None:
        active = self.active_event_id
        return next(
            (event for event in self._state.events if str(event.event_id) == active),
            None,
        )

    def get_events_in_order(self) -> list[TimelineEvent]:
        return list(self._state.events)

    def validate_event_reference(
        self, reference: UUID | str | int | None
    ) -> TimelineEvent:
        """Resolve only exact UUIDs or unique legacy integer anchors."""
        if reference is None:
            raise TimelineReferenceError("No timeline event reference was supplied")
        if isinstance(reference, int):
            matches = [
                event for event in self._state.events
                if event.fact_order == reference
            ]
            if len(matches) != 1:
                qualifier = "ambiguous" if matches else "nonexistent"
                raise TimelineReferenceError(
                    f"Legacy event order {reference} is {qualifier}"
                )
            return matches[0]
        try:
            event_id = str(UUID(str(reference)))
        except ValueError as exc:
            raise TimelineReferenceError(
                f"Invalid timeline event UUID: {reference!r}"
            ) from exc
        matches = [
            event for event in self._state.events
            if str(event.event_id) == event_id
        ]
        if len(matches) != 1:
            raise TimelineReferenceError(
                f"Timeline event {event_id} does not exist in this story"
            )
        return matches[0]

    async def apply_navigation(self, action: TemporalAction) -> TimelineEvent:
        """Apply one validated NAVIGATE action and never create an event."""
        if action.action_type is not TemporalActionType.NAVIGATE:
            raise TimelineReferenceError("Only NAVIGATE actions can move the cursor")
        event = self.resolve_action_event(action)
        return await self.navigate_to_event(event.event_id)

    def resolve_action_event(self, action: TemporalAction) -> TimelineEvent:
        """Resolve an exact action anchor without changing persistent state."""
        event = self.validate_event_reference(action.target_event_id)
        anchor = action.anchor or TemporalAnchor.AT
        if anchor is TemporalAnchor.AT:
            return event
        index = self._state.events.index(event)
        adjacent_index = index - 1 if anchor is TemporalAnchor.BEFORE else index + 1
        if adjacent_index < 0 or adjacent_index >= len(self._state.events):
            raise TimelineReferenceError(
                f"No recorded event exists {anchor.value.lower()} the referenced event"
            )
        return self._state.events[adjacent_index]

    async def record_event(
        self, description: str, trigger_utterance: str = ""
    ) -> TimelineEvent:
        """Backward-compatible alias for chronological append."""
        return await self.append_event(description, trigger_utterance)

    def next_append_fact_order(self) -> int:
        return max(
            (event.fact_order or 0 for event in self._state.events),
            default=0,
        ) + 1

    def get_fact_query_order(self) -> int:
        """Map the active cursor to a safe legacy integer read boundary."""
        active = self.get_active_event()
        if active is None:
            return 0
        if active.fact_order is not None:
            return active.fact_order
        active_index = self._state.events.index(active)
        for event in reversed(self._state.events[:active_index]):
            if event.fact_order is not None:
                return event.fact_order
        return 0

    def get_event_query_order(self, reference: UUID | str | int) -> int:
        """Map any validated event to its safe legacy read boundary."""
        event = self.validate_event_reference(reference)
        if event.fact_order is not None:
            return event.fact_order
        event_index = self._state.events.index(event)
        for previous in reversed(self._state.events[:event_index]):
            if previous.fact_order is not None:
                return previous.fact_order
        return 0

    def require_active_fact_mutation_support(self) -> int:
        """Return a legacy fact order or reject a non-Attribute inserted write."""
        active = self.get_active_event()
        if active is None:
            return 0
        if active.fact_order is None:
            raise UnsupportedHistoricalMutation(
                "Inserted events support AttributeVersion writes only; this "
                "legacy temporal mutation remains read-only"
            )
        return active.fact_order

    def build_timeline_summary(self) -> str:
        if not self._state.events:
            return ""
        active = self.active_event_id or "none"
        lines = [f"Current timeline (active event_id: {active}):"]
        for index, event in enumerate(self._state.events, 1):
            marker = " <-- active" if str(event.event_id) == active else ""
            date_text = f", date={event.story_date.isoformat()}" if event.story_date else ""
            compatibility = (
                f", fact_order={event.fact_order}"
                if event.fact_order is not None
                else ", inserted/AttributeVersion-writable"
            )
            lines.append(
                f"  Event {index}: event_id={event.event_id}, "
                f"order_key={event.order_key}{date_text}{compatibility}: "
                f"{event.description}{marker}"
            )
        return "\n".join(lines)
