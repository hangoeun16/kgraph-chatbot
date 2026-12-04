"""Relationship edge models with temporal validity.

Every relationship in the graph carries a time range indicating when
it is active in the narrative. This allows queries like "who was Kim
married to during the honeymoon?" to correctly exclude relationships
that hadn't formed yet or had already ended.
"""

from uuid import UUID

from pydantic import AliasChoices, BaseModel, Field, field_validator

from models.enums import FamilyRelation, RelationshipCategory, SocialRelation


class FamilyEdge(BaseModel):
    """A family relationship edge between two characters.

    Attributes:
        source_id: Permanent ID of the source character.
        target_id: Permanent ID of the target character.
        relation: The family relation type (parent_of, child_of, etc.).
        valid_from: Event order at which this relationship begins.
        valid_until: Event order at which this relationship ends
            (e.g. divorce for spouse_of). None means it persists.
    """

    source_id: UUID | str = Field(
        validation_alias=AliasChoices("source_id", "source")
    )
    target_id: UUID | str = Field(
        validation_alias=AliasChoices("target_id", "target")
    )
    relation: FamilyRelation
    valid_from: int | None = None
    valid_until: int | None = None

    @field_validator("source_id", "target_id", mode="before")
    @classmethod
    def require_person_id(cls, value):
        try:
            return UUID(str(value))
        except (TypeError, ValueError) as exc:
            raise ValueError("relationship Person endpoints must be UUIDs") from exc

    @property
    def source(self) -> UUID | str:
        """Backwards-compatible accessor; the value is now a Person ID."""
        return self.source_id

    @property
    def target(self) -> UUID | str:
        """Backwards-compatible accessor; the value is now a Person ID."""
        return self.target_id


class SocialEdge(BaseModel):
    """A non-family relationship edge between a character and a target.

    The target can be another character or a concept (e.g. "pizza", "music").

    Attributes:
        source_id: Permanent ID of the source character.
        target: Name of the target (character or concept).
        relation: The social relation type (likes, knows, etc.).
        target_is_person: True if the target is another character, False if
            it is a concept node.
        valid_from: Event order at which this relationship begins.
        valid_until: Event order at which this relationship ends.
    """

    source_id: UUID | str = Field(
        validation_alias=AliasChoices("source_id", "source")
    )
    target: str
    target_id: UUID | str | None = None
    relation: SocialRelation
    target_is_person: bool = False
    valid_from: int | None = None
    valid_until: int | None = None

    @field_validator("source_id", mode="before")
    @classmethod
    def require_source_person_id(cls, value):
        try:
            return UUID(str(value))
        except (TypeError, ValueError) as exc:
            raise ValueError("relationship Person endpoints must be UUIDs") from exc

    @field_validator("target_id", mode="before")
    @classmethod
    def require_target_person_id(cls, value):
        if value is None:
            return None
        try:
            return UUID(str(value))
        except (TypeError, ValueError) as exc:
            raise ValueError("relationship Person endpoints must be UUIDs") from exc

    @property
    def source(self) -> UUID | str:
        """Backwards-compatible accessor; the value is now a Person ID."""
        return self.source_id


class RelationshipVersion(BaseModel):
    """One immutable-identity, event-bounded relationship fact.

    Validity is half-open: ``[valid_from_event_id, valid_to_event_id)``.
    Event IDs are stable foreign keys; order keys are resolved only while
    validating or querying an interval.
    """

    relationship_id: UUID
    story_id: str
    source_id: UUID
    target_id: UUID | None = None
    target_ref: str | None = None
    target_kind: str = "person"
    relation_type: str
    relation_category: RelationshipCategory
    valid_from_event_id: UUID
    valid_to_event_id: UUID | None = None
    source_utterance: str | None = None
    provenance_event_id: UUID | None = None
    last_corrected_at_event_id: UUID | None = None
    legacy_relationship_type: str | None = None
    legacy_element_id: str | None = None

    @field_validator("target_kind")
    @classmethod
    def validate_target_kind(cls, value: str) -> str:
        normalized = value.strip().lower()
        if normalized not in {"person", "concept"}:
            raise ValueError("target_kind must be person or concept")
        return normalized

    @field_validator("target_ref")
    @classmethod
    def normalize_target_ref(cls, value: str | None) -> str | None:
        if value is None:
            return None
        normalized = value.strip()
        if not normalized:
            raise ValueError("target_ref cannot be blank")
        return normalized
