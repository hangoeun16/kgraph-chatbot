"""Enumerations for the knowledge graph domain."""

from enum import Enum


class Sex(str, Enum):
    """Biological sex, used for gendered relation inference (e.g. uncle vs aunt)."""

    MALE = "male"
    FEMALE = "female"
    UNKNOWN = "unknown"


class RelativeOrder(str, Enum):
    """A partial sibling-order fact when an exact ordinal is unavailable.

    ``sibling_position`` applies to every child in the sibling group while
    ``sex_position`` applies only within a sex subgroup (for example,
    "youngest daughter").  Keeping the scope on the field prevents the two
    meanings from being conflated.
    """

    ELDEST = "eldest"
    YOUNGEST = "youngest"
    MIDDLE = "middle"
    ONLY = "only"


class PairwiseOrder(str, Enum):
    """An order relation to one specifically identified sibling."""

    OLDER = "older"
    YOUNGER = "younger"


class FamilyRelation(str, Enum):
    """Supported explicit family relations stored as graph edges.

    Higher-order relations may also be inferred from a sufficiently complete
    graph, but an explicit statement is preserved directly when its
    intermediate relatives are unknown.
    """

    PARENT_OF = "parent_of"
    CHILD_OF = "child_of"
    SPOUSE_OF = "spouse_of"
    SIBLING_OF = "sibling_of"
    GRANDPARENT_OF = "grandparent_of"
    GRANDCHILD_OF = "grandchild_of"
    AUNT_OR_UNCLE_OF = "aunt_or_uncle_of"
    NIECE_OR_NEPHEW_OF = "niece_or_nephew_of"
    COUSIN_OF = "cousin_of"
    RELATED_TO = "related_to"


class SocialRelation(str, Enum):
    """Non-family relations between characters or between a character and a concept."""

    LIKES = "likes"
    LOVES = "loves"
    DISLIKES = "dislikes"
    KNOWS = "knows"
    FRIENDS_WITH = "friends_with"
    WORKS_WITH = "works_with"
    OWNS = "owns"
    WANTS = "wants"


class AttributeCardinality(str, Enum):
    """Whether values for one Person/key may coexist at a story position."""

    SINGLE = "single"
    MULTI = "multi"


class AttributeOperation(str, Enum):
    """Intent of an extracted temporal Attribute mutation."""

    ADD = "add"
    CHANGE = "change"
    CORRECT = "correct"
    END = "end"


class RelationshipCategory(str, Enum):
    """Stable category of a versioned relationship fact."""

    FAMILY = "family"
    SOCIAL = "social"


class RelationshipOperation(str, Enum):
    """Intent of an extracted temporal relationship mutation."""

    ADD = "add"
    CHANGE = "change"
    CORRECT = "correct"
    END = "end"
