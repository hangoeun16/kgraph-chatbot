"""Structured outcome of applying extracted facts to the graph."""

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

    def extend(self, other: "GraphApplyResult") -> None:
        self.applied.extend(other.applied)
        self.skipped.extend(other.skipped)
        self.ambiguous.extend(other.ambiguous)
        self.merge_proposals.extend(other.merge_proposals)
