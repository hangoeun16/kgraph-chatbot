"""Character (person) node models with temporal awareness.

Each character tracks when they exist in the narrative timeline,
allowing the system to filter out characters who haven't been born yet
or are otherwise absent at a given point in the story.
"""

from uuid import UUID

from pydantic import BaseModel

from models.enums import RelativeOrder, Sex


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


class CharacterAttribute(BaseModel):
    """A time-aware attribute attached to a character.

    Attributes can change across the timeline. For example, a character's
    occupation might differ between their youth and adulthood.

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
