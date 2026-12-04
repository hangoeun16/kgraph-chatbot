"""Structured outcome of applying extracted facts to the graph."""

from dataclasses import dataclass

from pydantic import BaseModel, Field


class GraphOperation(BaseModel):
    """One graph mutation that was applied or deliberately not applied."""

    kind: str
    description: str
    reference: str = ""
    person_ids: list[str] = Field(default_factory=list)
    candidate_ids: list[str] = Field(default_factory=list)
    reason: str = ""
    details: dict = Field(default_factory=dict)


class GraphApplyResult(BaseModel):
    """Complete, caller-visible result for an extraction application."""

    applied: list[GraphOperation] = Field(default_factory=list)
    skipped: list[GraphOperation] = Field(default_factory=list)
    ambiguous: list[GraphOperation] = Field(default_factory=list)
    merge_proposals: list[GraphOperation] = Field(default_factory=list)
    timeline_event_id: str | None = None
    timeline_event_created: bool = False

    def extend(self, other: "GraphApplyResult") -> None:
        self.applied.extend(other.applied)
        self.skipped.extend(other.skipped)
        self.ambiguous.extend(other.ambiguous)
        self.merge_proposals.extend(other.merge_proposals)
        self.timeline_event_id = self.timeline_event_id or other.timeline_event_id
        self.timeline_event_created = (
            self.timeline_event_created or other.timeline_event_created
        )


@dataclass(frozen=True)
class IdentityQuestion:
    """Pending identity choice before graph facts from this message are saved."""
    kind: str  # same_name_conflict | family_contradiction | partial_name
    name: str
    candidate_ids: tuple[str, ...]
    new_details: str = ""
    existing_statement: str = ""
    new_statement: str = ""
