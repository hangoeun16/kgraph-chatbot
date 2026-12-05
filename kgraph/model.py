from __future__ import annotations

import json
import os
from copy import deepcopy
from dataclasses import asdict, dataclass, field
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Literal
from uuid import uuid4

from .relations import canonical


FamilyKind = Literal["parent_of", "spouse_of", "sibling_of", "path"]


def new_id() -> str:
    return uuid4().hex


@dataclass
class Event:
    id: int
    label: str


@dataclass
class Person:
    id: str = field(default_factory=new_id)
    name: str | None = None
    aliases: list[str] = field(default_factory=list)
    sex: Literal["female", "male", "unknown"] = "unknown"
    birth_order: int | None = None
    exists_from: int = 0


@dataclass
class FamilyFact:
    id: str
    kind: FamilyKind
    a: str
    b: str
    valid_from: int
    valid_to: int | None = None
    path: list[str] | None = None

    def steps(self) -> list[str]:
        return self.path if self.path is not None else [self.kind.removesuffix("_of")]


@dataclass
class AttrFact:
    id: str
    person: str
    key: str
    value: str
    valid_from: int
    valid_to: int | None = None


@dataclass
class Story:
    events: list[Event]
    cursor: int
    people: dict[str, Person]
    family: list[FamilyFact]
    attrs: list[AttrFact]
    turns: list[dict]

    @classmethod
    def new(cls) -> Story:
        return cls([Event(0, "Story start")], 0, {}, [], [], [])

    def copy(self) -> Story:
        return deepcopy(self)

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict) -> Story:
        return cls(
            events=[Event(**event) for event in d["events"]],
            cursor=d["cursor"],
            people={key: Person(**deepcopy(p)) for key, p in d["people"].items()},
            family=[FamilyFact(**deepcopy(fact)) for fact in d["family"]],
            attrs=[AttrFact(**fact) for fact in d["attrs"]],
            turns=deepcopy(d["turns"]),
        )

    def save(self, path: str | Path) -> None:
        path = Path(path)
        temp = NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False)
        try:
            with temp:
                json.dump(self.to_dict(), temp, ensure_ascii=False)
            os.replace(temp.name, path)
        except BaseException:
            Path(temp.name).unlink(missing_ok=True)
            raise

    @classmethod
    def load(cls, path: str | Path) -> Story:
        with Path(path).open(encoding="utf-8") as source:
            return cls.from_dict(json.load(source))

    def has_relation(self, a: str, b: str, path: list[str]) -> bool:
        key = canonical(a, b, path)
        return any(canonical(f.a, f.b, f.steps()) == key
                   for f in self.family if f.valid_to is None)

    def has_family(self, kind: FamilyKind, a: str, b: str) -> bool:
        pairs = {(a, b)}
        if kind in ("spouse_of", "sibling_of"):
            pairs.add((b, a))
        return any(
            fact.kind == kind and fact.valid_to is None and (fact.a, fact.b) in pairs
            for fact in self.family
        )
