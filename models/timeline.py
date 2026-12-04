"""Timeline tracking and structured temporal-action models.

These models support the core temporal reasoning feature: detecting when
the user shifts the narrative to a different point in time (explicitly or
implicitly) and maintaining a structured event log so the graph can be
queried at any point in the story.
"""

from datetime import date
from enum import Enum
from uuid import UUID

from pydantic import BaseModel, Field


class TimelineEvent(BaseModel):
    """A single event recorded on the narrative timeline.

    ``event_id`` is immutable identity. ``order_key`` is the independently
    mutable chronological position. ``fact_order`` is the explicit Phase 2-A
    compatibility boundary for legacy integer graph validity properties.

    Attributes:
        event_id: Permanent backend-assigned event UUID.
        order_key: Fixed-width sortable story position.
        fact_order: Legacy integer fact boundary. Explicitly inserted events
            have no fact order; Phase 2-B AttributeVersion facts use event IDs
            directly while legacy Person/relationship mutations remain blocked.
        description: Brief description of what happened
            (e.g. "Kim and Jim got married").
        trigger_utterance: The user message that caused this event
            to be recorded.
    """

    event_id: UUID
    order_key: str
    description: str
    trigger_utterance: str = ""
    story_date: date | None = None
    fact_order: int | None = None

    @property
    def order(self) -> int:
        """Backward-compatible integer anchor for legacy callers."""
        return self.fact_order or 0


class TimelineState(BaseModel):
    """The full state of the narrative timeline.

    Tracks all recorded events and which point the conversation is
    currently focused on.

    Attributes:
        events: Ordered list of all recorded timeline events.
        active_event_id: UUID of the selected event. Navigation changes only
            this cursor and never creates or reorders an event.
    """

    events: list[TimelineEvent] = Field(default_factory=list)
    active_event_id: UUID | None = None
    story_id: str = "default"


class TemporalActionType(str, Enum):
    """A user operation identified before graph extraction."""

    ASSERT_FACT = "ASSERT_FACT"
    NAVIGATE = "NAVIGATE"
    QUERY_HISTORY = "QUERY_HISTORY"
    INSERT_HISTORICAL_FACT = "INSERT_HISTORICAL_FACT"
    CORRECT_FACT = "CORRECT_FACT"
    ORDINARY_CHAT = "ORDINARY_CHAT"


class TemporalAnchor(str, Enum):
    """How a historical action relates to a validated timeline event."""

    AT = "AT"
    BEFORE = "BEFORE"
    AFTER = "AFTER"


class TemporalAction(BaseModel):
    """One structured temporal operation proposed by the LLM.

    ``target_event_id`` is never trusted merely because it is schema-valid.
    ExtractionService restricts it to IDs present in the supplied timeline,
    and TimelineManager performs the authoritative story-scoped validation.
    ``target_event_reference`` preserves unresolved natural-language evidence
    so ambiguity is not silently converted into an invented event.
    """

    action_type: TemporalActionType
    text_span: str
    target_event_id: UUID | None = None
    target_event_reference: str | None = None
    anchor: TemporalAnchor | None = None
    evidence: str


class TemporalActionPlan(BaseModel):
    """Ordered actions for a user turn; several operations may coexist."""

    actions: list[TemporalAction] = Field(default_factory=list)
