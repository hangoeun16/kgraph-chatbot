"""Pydantic models for the KGraph chatbot.

Organized by domain:
- enums: Relation types, sex
- character: Person nodes with temporal existence
- relationship: Family and social edges with temporal validity
- timeline: Event log and time-shift detection
- extraction: LLM structured output schemas
- events: SSE stream events and moderation
"""

from models.application import GraphApplyResult, GraphOperation
from models.character import Character, CharacterAttribute
from models.enums import (
    FamilyRelation,
    PairwiseOrder,
    RelativeOrder,
    Sex,
    SocialRelation,
)
from models.events import ModerationResult, StreamEvent, StreamEventType
from models.extraction import (
    AttributeExtractionResult,
    ConflictCheckResult,
    ExtractedAttribute,
    ExtractedChildCount,
    ExtractedChildNaming,
    ExtractedChildReference,
    ExtractedEquivalence,
    ExtractedFamilyRelation,
    ExtractedPersonEnrichment,
    ExtractedRename,
    ExtractedSocialRelation,
    FamilyExtractionResult,
    NamingDetectionResult,
    SocialExtractionResult,
)
from models.relationship import FamilyEdge, SocialEdge
from models.timeline import TimelineEvent, TimelineState, TimeShiftDetection

__all__ = [
    "AttributeExtractionResult",
    "Character",
    "CharacterAttribute",
    "ConflictCheckResult",
    "ExtractedAttribute",
    "ExtractedChildCount",
    "ExtractedChildNaming",
    "ExtractedChildReference",
    "ExtractedEquivalence",
    "ExtractedFamilyRelation",
    "ExtractedPersonEnrichment",
    "ExtractedRename",
    "ExtractedSocialRelation",
    "FamilyEdge",
    "FamilyExtractionResult",
    "FamilyRelation",
    "GraphApplyResult",
    "GraphOperation",
    "ModerationResult",
    "NamingDetectionResult",
    "PairwiseOrder",
    "RelativeOrder",
    "Sex",
    "SocialEdge",
    "SocialExtractionResult",
    "SocialRelation",
    "StreamEvent",
    "StreamEventType",
    "TimeShiftDetection",
    "TimelineEvent",
    "TimelineState",
]
