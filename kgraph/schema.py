from typing import Literal

from pydantic import BaseModel, Field, model_validator

from .relations import Step


Sex = Literal["female", "male", "unknown"]


class TimeAction(BaseModel):
    kind: Literal["none", "go_to_event", "new_later_event"] = "none"
    event_id: int | None = None
    label: str | None = None


class FamilyItem(BaseModel):
    a: str
    b: str
    relation: Literal["parent_of", "child_of", "spouse_of", "sibling_of"] | None = None
    path: list[Step] | None = Field(default=None, max_length=6)
    a_sex: Sex = "unknown"
    b_sex: Sex = "unknown"

    @model_validator(mode="after")
    def check_relation_or_path(self):
        # Structured output fills every field; when both are present, path wins.
        if not self.path:
            self.path = None
        if self.path is None and self.relation is None:
            raise ValueError("Provide relation or path")
        return self


class ChildrenItem(BaseModel):
    parents: list[str]
    count: int = Field(ge=1)


class NamingItem(BaseModel):
    parents: list[str]
    name: str
    birth_order: int | None = None
    sex: Sex = "unknown"


class AttributeItem(BaseModel):
    person: str
    key: str
    value: str


class Extraction(BaseModel):
    time_action: TimeAction = Field(default_factory=TimeAction)
    event_label: str = ""
    family: list[FamilyItem] = Field(default_factory=list)
    children: list[ChildrenItem] = Field(default_factory=list)
    namings: list[NamingItem] = Field(default_factory=list)
    attributes: list[AttributeItem] = Field(default_factory=list)
