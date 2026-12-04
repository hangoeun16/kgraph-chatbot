"""Presentation-oriented models for an active-event Character Map snapshot."""

from uuid import UUID

from pydantic import BaseModel, Field


class CharacterMapWarning(BaseModel):
    """A recoverable integrity or legacy-temporal limitation."""

    code: str
    message: str
    entity_ids: list[str] = Field(default_factory=list)


class CharacterMapPerson(BaseModel):
    """One Person rendered exactly once in the canonical Person collection."""

    person_id: UUID
    display_name: str
    name: str | None = None
    aliases: list[str] = Field(default_factory=list)
    sex: str = "unknown"
    birth_order: int | None = None
    sibling_position: str | None = None
    sex_position: str | None = None
    is_placeholder: bool = False


class CharacterMapRelationship(BaseModel):
    """One active FAMILY RelationshipVersion between visible Persons."""

    relationship_id: UUID
    relation_type: str
    source_id: UUID
    target_id: UUID
    symmetric: bool = False
    valid_from_event_id: UUID
    valid_to_event_id: UUID | None = None
    provenance_event_id: UUID | None = None


class SiblingOrderHint(BaseModel):
    """Explicit legacy ordering evidence; never an inferred sibling fact."""

    older_person_id: UUID
    younger_person_id: UUID


class CharacterMapFamilyComponent(BaseModel):
    """A component derived from the active FAMILY graph, not persisted identity."""

    component_id: str
    person_ids: list[UUID]
    relationship_ids: list[UUID]


class CharacterMapSnapshot(BaseModel):
    """Database-consistent Character Map state at the persisted narrative cursor."""

    schema_version: str = "character-map.v1"
    story_id: str
    active_event_id: UUID | None = None
    narrative_time_label: str
    state_revision: int = 0
    persons: list[CharacterMapPerson] = Field(default_factory=list)
    family_relationships: list[CharacterMapRelationship] = Field(
        default_factory=list
    )
    family_components: list[CharacterMapFamilyComponent] = Field(
        default_factory=list
    )
    standalone_person_ids: list[UUID] = Field(default_factory=list)
    sibling_order_hints: list[SiblingOrderHint] = Field(default_factory=list)
    warnings: list[CharacterMapWarning] = Field(default_factory=list)
