"""Structured output schemas for LLM extraction steps.

Each schema defines the expected response format when the LLM is asked
to extract information from user messages. These are passed directly to
OpenAI's structured output API so the response is guaranteed to conform.

Replaces the old approach of prompting for raw JSON and manually parsing
with string slicing (find('[') / find('{')).
"""

import re

from pydantic import BaseModel, Field, model_validator

from models.enums import (
    AttributeOperation,
    FamilyRelation,
    PairwiseOrder,
    RelationshipOperation,
    RelativeOrder,
    Sex,
    SocialRelation,
)


# These are relationship-shaped keys, not personal attributes.  Keeping the
# domain boundary here lets extraction reconciliation and graph application
# enforce the same rule even when an LLM pass misclassifies a kinship fact.
_FAMILY_RELATIONSHIP_ATTRIBUTE_KEYS = frozenset({
    "parent", "parent of", "mother", "mother of", "father", "father of",
    "child", "child of", "son", "son of", "daughter", "daughter of",
    "spouse", "spouse of", "husband", "husband of", "wife", "wife of",
    "sibling", "sibling of", "brother", "brother of", "sister", "sister of",
    "grandparent", "grandparent of", "grandmother", "grandmother of",
    "grandfather", "grandfather of", "grandchild", "grandchild of",
    "granddaughter", "granddaughter of", "grandson", "grandson of",
    "aunt", "aunt of", "uncle", "uncle of", "aunt or uncle of",
    "niece", "niece of", "nephew", "nephew of", "niece or nephew of",
    "cousin", "cousin of", "relative", "relative of", "related to",
})


def is_family_relationship_attribute_key(key: str) -> bool:
    """Return whether an attribute key actually names a FAMILY edge type."""
    normalized = re.sub(r"[\s_-]+", " ", key.strip().casefold())
    return normalized in _FAMILY_RELATIONSHIP_ATTRIBUTE_KEYS

# --- Family extraction ---


class ExtractedFamilyRelation(BaseModel):
    """A single family relationship extracted from user text.

    Attributes:
        person1: Name of the first person.
        person2: Name of the second person.
        relation: The family relation from person1's perspective
            (e.g. parent_of means person1 is parent of person2).
    """

    person1: str | None = None
    person2: str | None = None
    relation: FamilyRelation
    source_text: str | None = Field(
        default=None,
        description="Verbatim user-message span supporting the relationship and its entailed endpoint clues",
    )
    generation_difference: int | None = Field(default=None, ge=-2, le=2)
    person1_sex: Sex = Field(
        default=Sex.UNKNOWN,
        description="Sex explicitly stated or logically entailed for person1's semantic family role, never the nearest name",
    )
    person2_sex: Sex = Field(
        default=Sex.UNKNOWN,
        description="Sex explicitly stated or logically entailed for person2's semantic family role, never the nearest name",
    )
    person1_reference_id: str | None = None
    person2_reference_id: str | None = None
    person1_is_distinct: bool = False
    person2_is_distinct: bool = False
    person1_distinct_evidence: str | None = None
    person2_distinct_evidence: str | None = None
    person1_existing_ref: str | None = None
    person2_existing_ref: str | None = None
    person1_birth_order: int | None = None
    person2_birth_order: int | None = None
    person1_sibling_position: RelativeOrder | None = None
    person2_sibling_position: RelativeOrder | None = None
    person1_sex_position: RelativeOrder | None = None
    person2_sex_position: RelativeOrder | None = None
    operation: RelationshipOperation = RelationshipOperation.ADD
    target_relationship_id: str | None = None
    previous_relationship_id: str | None = None
    corrected_valid_from_event_id: str | None = None
    corrected_valid_to_event_id: str | None = None
    clear_valid_to: bool = False

    @model_validator(mode="after")
    def normalize_generation_difference(self):
        """The relationship enum, not an LLM integer, defines generation rank.

        Do not let a swapped/malformed generation_difference silently send a
        grandchild to the grandparent row of the family visualization.
        """
        offsets = {
            FamilyRelation.PARENT_OF: 1,
            FamilyRelation.CHILD_OF: -1,
            FamilyRelation.SPOUSE_OF: 0,
            FamilyRelation.SIBLING_OF: 0,
            FamilyRelation.GRANDPARENT_OF: 2,
            FamilyRelation.GRANDCHILD_OF: -2,
            FamilyRelation.AUNT_OR_UNCLE_OF: 1,
            FamilyRelation.NIECE_OR_NEPHEW_OF: -1,
            FamilyRelation.COUSIN_OF: 0,
            FamilyRelation.RELATED_TO: None,
        }
        self.generation_difference = offsets[self.relation]
        return self


class ExtractedChildReference(BaseModel):
    """Identity clues for one unnamed child in a counted group."""

    sex: Sex = Sex.UNKNOWN
    birth_order: int | None = None
    sibling_position: RelativeOrder | None = None
    sex_position: RelativeOrder | None = None
    existing_person_ref: str | None = None


class ExtractedChildCount(BaseModel):
    """A total child count shared by one or more co-parents.

    Used when the user says something like "they have 3 kids". Named and
    unnamed children both contribute to the total. One Person group is
    reconciled and linked to every listed parent, so a couple's children are shared
    rather than duplicated per parent.

    Attributes:
        parents: Names of every parent who shares these children. A single
            parent is just a list of length one.
        count: Total number of children in this family group.
    """

    parents: list[str]
    count: int = Field(ge=0)
    source_text: str | None = None  # Verbatim supporting user-message span
    children: list[ExtractedChildReference] = Field(default_factory=list)
    parent_reference_ids: list[str] = Field(default_factory=list)


class ExtractedChildNaming(BaseModel):
    """A name assignment for a previously unnamed placeholder child.

    Used when the user provides a name for an existing placeholder
    (e.g. "The oldest is called Rick").

    Attributes:
        parent: Name of the parent whose placeholder child is being named.
        child_name: The actual name to assign.
    """

    parent: str
    child_name: str
    sex: Sex = Sex.UNKNOWN
    birth_order: int | None = None
    sibling_position: RelativeOrder | None = None
    sex_position: RelativeOrder | None = None
    existing_person_ref: str | None = None
    parent_reference_id: str | None = None


class ExtractedPersonEnrichment(BaseModel):
    """New evidence about a Person whose identity may still be unnamed.

    Parent names anchor child/sibling descriptions such as "their youngest
    daughter".  ``assigned_name`` names an unnamed Person; ``alias`` adds a
    searchable nickname without changing the display name.
    """

    subject_name: str | None = None
    subject_reference_id: str | None = None
    existing_person_ref: str | None = None
    parents: list[str] = Field(default_factory=list)
    parent_reference_ids: list[str] = Field(default_factory=list)
    sex: Sex = Sex.UNKNOWN
    birth_order: int | None = None
    sibling_position: RelativeOrder | None = None
    sex_position: RelativeOrder | None = None
    relative_order: PairwiseOrder | None = None
    relative_to_name: str | None = None
    relative_to_reference_id: str | None = None
    relative_to_existing_ref: str | None = None
    assigned_name: str | None = None
    alias: str | None = None
    description: str = ""


class ExtractedEquivalence(BaseModel):
    """Explicit evidence that two previously created references may coincide."""

    person1: str | None = None
    person2: str | None = None
    person1_reference_id: str | None = None
    person2_reference_id: str | None = None
    person1_existing_ref: str | None = None
    person2_existing_ref: str | None = None
    evidence: str


class ExtractedRename(BaseModel):
    """An explicit rename of an already-existing named Person."""

    existing_name: str
    new_name: str
    existing_reference_id: str | None = None
    sex: Sex = Sex.UNKNOWN


class FamilyExtractionResult(BaseModel):
    """Combined output of the family extraction step.

    Attributes:
        relationships: Newly identified family relationships.
        child_counts: Parents with unnamed children counts.
        child_namings: Placeholder children being given real names.
    """

    relationships: list[ExtractedFamilyRelation] = Field(default_factory=list)
    child_counts: list[ExtractedChildCount] = Field(default_factory=list)
    child_namings: list[ExtractedChildNaming] = Field(default_factory=list)
    renames: list[ExtractedRename] = Field(default_factory=list)
    person_enrichments: list[ExtractedPersonEnrichment] = Field(default_factory=list)
    equivalences: list[ExtractedEquivalence] = Field(default_factory=list)


# --- Attribute extraction ---


class ExtractedAttribute(BaseModel):
    """A personal attribute extracted from user text.

    Attributes:
        person: Name of the person this attribute belongs to.
        key: Attribute name (e.g. "age", "occupation", "hobby").
        value: Attribute value (e.g. "30", "engineer", "painting").
    """

    person: str | None = None
    key: str
    value: str
    sex: Sex = Sex.UNKNOWN
    person_reference_id: str | None = None
    person_is_distinct: bool = False
    person_distinct_evidence: str | None = None
    existing_person_ref: str | None = None
    parent_names: list[str] = Field(default_factory=list)
    parent_reference_ids: list[str] = Field(default_factory=list)
    birth_order: int | None = None
    sibling_position: RelativeOrder | None = None
    sex_position: RelativeOrder | None = None
    operation: AttributeOperation = AttributeOperation.ADD
    target_fact_id: str | None = None
    corrected_valid_from_event_id: str | None = None
    corrected_valid_to_event_id: str | None = None
    clear_valid_to: bool = False


class AttributeExtractionResult(BaseModel):
    """Output of the attribute extraction step."""

    attributes: list[ExtractedAttribute] = Field(default_factory=list)


# --- Social relationship extraction ---


class ExtractedSocialRelation(BaseModel):
    """A non-family relationship extracted from user text.

    Attributes:
        person: Name of the source character.
        relation: The social relation type.
        target: Name of the target (person or concept).
        target_is_person: True if the target is a character, False if concept.
    """

    person: str | None = None
    relation: SocialRelation
    target: str | None = None
    target_is_person: bool = False
    person_reference_id: str | None = None
    target_reference_id: str | None = None
    person_is_distinct: bool = False
    target_is_distinct: bool = False
    person_distinct_evidence: str | None = None
    target_distinct_evidence: str | None = None
    person_existing_ref: str | None = None
    target_existing_ref: str | None = None
    operation: RelationshipOperation = RelationshipOperation.ADD
    target_relationship_id: str | None = None
    previous_relationship_id: str | None = None
    corrected_valid_from_event_id: str | None = None
    corrected_valid_to_event_id: str | None = None
    clear_valid_to: bool = False


class SocialExtractionResult(BaseModel):
    """Output of the social relationship extraction step."""

    relationships: list[ExtractedSocialRelation] = Field(default_factory=list)


# --- Conflict detection ---


class ConflictCheckResult(BaseModel):
    """Output of the conflict detection step.

    A conflict is a direct factual contradiction (e.g. two different ages
    for the same person). Adding new information is not a conflict.

    Attributes:
        has_conflict: Whether a genuine conflict was found.
        subject: Who the conflict is about.
        existing_statement: The previously stored fact.
        new_statement: The contradicting new statement.
        explanation: Why this is a conflict.
    """

    has_conflict: bool = False
    subject: str = ""
    existing_statement: str = ""
    new_statement: str = ""
    explanation: str = ""


# --- Placeholder naming detection ---


class NamingDetectionResult(BaseModel):
    """Output of the placeholder naming detection step.

    Determines whether the user is providing names for previously
    unnamed placeholder characters, so that conflict detection
    can be skipped for those statements.

    Attributes:
        is_naming_unnamed: True if the message is naming placeholders.
    """

    is_naming_unnamed: bool = False
