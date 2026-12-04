"""Server-Sent Event and moderation models.

These models define the data structures flowing between the backend
and the frontend over the SSE connection.
"""

from enum import Enum

from pydantic import BaseModel


class StreamEventType(str, Enum):
    """Types of events sent to the frontend via SSE."""

    TOKEN = "token"
    STATUS = "status"
    DONE = "done"
    REJECTED = "rejected"
    ERROR = "error"
    AMBIGUITY = "ambiguity"
    STATE_CHANGED = "state_changed"


class StateChangeType(str, Enum):
    """Committed changes that can alter the Character Map snapshot."""

    NAVIGATION = "navigation"
    TIMELINE_EVENT = "timeline_event"
    FAMILY_RELATIONSHIP = "family_relationship"
    PERSON_CREATED = "person_created"
    PERSON_IDENTITY = "person_identity"
    PERSON_MERGED = "person_merged"
    CLEAR = "clear"
    RECOVERY = "recovery"


class StreamEvent(BaseModel):
    """A single SSE event sent to the frontend.

    Attributes:
        type: The event type (token, status, done, rejected, error).
        content: The payload. For TOKEN events this is a text chunk;
            for STATUS events it is a natural language progress message;
            for REJECTED/ERROR it is an explanation.
    """

    type: StreamEventType
    content: str = ""
    story_id: str | None = None
    active_event_id: str | None = None
    state_revision: int | None = None
    change_type: StateChangeType | None = None

    @classmethod
    def state_changed(
        cls,
        *,
        story_id: str,
        active_event_id: str | None,
        state_revision: int,
        change_type: StateChangeType,
    ) -> "StreamEvent":
        """Build a structured notification from committed database state."""
        return cls(
            type=StreamEventType.STATE_CHANGED,
            story_id=story_id,
            active_event_id=active_event_id,
            state_revision=state_revision,
            change_type=change_type,
        )


class ModerationResult(BaseModel):
    """Output of the content safety check.

    Attributes:
        is_safe: True if the content passes moderation.
        flagged_categories: List of violated category names
            (e.g. "sexual content", "hate speech").
    """

    is_safe: bool = True
    flagged_categories: list[str] = []
