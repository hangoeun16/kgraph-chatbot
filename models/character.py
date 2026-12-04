"""Character (person) node models with temporal awareness.

Each character tracks when they exist in the narrative timeline,
allowing the system to filter out characters who haven't been born yet
or are otherwise absent at a given point in the story.
"""

import re
from uuid import UUID

from pydantic import BaseModel, Field, field_validator

from models.enums import AttributeCardinality, RelativeOrder, Sex


_NAME_SEPARATORS = re.compile(r"([\s\-'’]+)")


def canonical_name(name: str | None) -> str | None:
    """Normalize display capitalization without erasing internal capitals."""
    if name is None:
        return None
    collapsed = " ".join(name.split())
    if not collapsed:
        return None
    chunks = []
    for piece in _NAME_SEPARATORS.split(collapsed):
        if not piece or _NAME_SEPARATORS.fullmatch(piece):
            chunks.append(piece)
        elif piece.islower() or piece.isupper():
            chunks.append(piece[:1].upper() + piece[1:].lower())
        else:
            chunks.append(piece[:1].upper() + piece[1:])
    return "".join(chunks)


def name_key(name: str | None) -> str | None:
    normalized = canonical_name(name)
    return normalized.casefold() if normalized else None


def names_partially_match(first: str | None, second: str | None) -> bool:
    """Exact word-prefix only: Kim / Kim Lee, not Kim Lee / Kim Park."""
    a = (name_key(first) or "").split()
    b = (name_key(second) or "").split()
    if not a or not b or a == b:
        return False
    short, long = sorted((a, b), key=len)
    return long[:len(short)] == short


class Character(BaseModel):
    """A person node in the knowledge graph.

    Attributes:
        person_id: Permanent backend-assigned identifier. It is optional on the
            model for backwards-compatible parsing, but graph writes require it.
        name: Display name of the character, or None for an unnamed person.
        sex: Biological sex, used for gendered relation inference.
        is_placeholder: True while this normal Person is unnamed and awaiting
            further identity evidence. It is never used as an identity key.
        birth_order: Optional ordinal identity clue among siblings.
        sibling_position: Partial order among all siblings.
        sex_position: Partial order within a known sex subgroup.
        exists_from: The event order at which this character first appears
            in the narrative. None means they exist from the very beginning.
        exists_until: The event order at which this character exits the
            narrative (e.g. death). None means they persist indefinitely.
    """

    person_id: UUID | None = None
    name: str | None = None
    sex: Sex = Sex.UNKNOWN
    is_placeholder: bool = False
    birth_order: int | None = None
    sibling_position: RelativeOrder | None = None
    sex_position: RelativeOrder | None = None
    exists_from: int | None = None
    exists_until: int | None = None

    @field_validator("name")
    @classmethod
    def _capitalize_name(cls, value: str | None) -> str | None:
        return canonical_name(value)


class CharacterAttribute(BaseModel):
    """Legacy integer-bounded attribute retained for migration compatibility.

    New production writes use :class:`AttributeVersion`. This model remains
    available so Phase 1 callers and legacy migration fixtures are not broken.

    Attributes:
        key: Attribute name (e.g. "age", "occupation", "personality").
        value: Attribute value as a string.
        valid_from: Event order from which this attribute holds.
        valid_until: Event order at which this attribute no longer holds.
    """

    key: str
    value: str
    valid_from: int | None = None
    valid_until: int | None = None


class AttributeVersion(BaseModel):
    """One immutable-identity, event-bounded version of a Person attribute.

    Validity is half-open: ``[valid_from_event_id, valid_to_event_id)``.
    Event order is resolved through TimelineEvent nodes at query time, so an
    order-key rebalance never changes the interval's identity or meaning.
    """

    fact_id: UUID
    person_id: UUID
    key: str
    value: str
    valid_from_event_id: UUID
    valid_to_event_id: UUID | None = None
    cardinality: AttributeCardinality
    provenance_event_id: UUID | None = None
    source_utterance: str = ""
    last_corrected_at_event_id: UUID | None = None
    correction_utterances: list[str] = Field(default_factory=list)
