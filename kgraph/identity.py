from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Literal

from .model import Person, Story
from .timeline import visible_family, visible_people


NEW = "NEW"


def canonical_name(name: str | None) -> str | None:
    normalized = " ".join((name or "").split())
    if not normalized:
        return None
    parts = re.split(r"([ '\-’])", normalized)
    for i in range(0, len(parts), 2):
        part = parts[i]
        if part.islower() or part.isupper():
            parts[i] = part.capitalize()
        else:
            parts[i] = part[:1].upper() + part[1:]
    return "".join(parts)


def name_key(name: str | None) -> str | None:
    canonical = canonical_name(name)
    return canonical.casefold() if canonical else None


def names_partially_match(x: str | None, y: str | None) -> bool:
    left = (name_key(x) or "").split()
    right = (name_key(y) or "").split()
    if len(left) > len(right):
        left, right = right, left
    return 0 < len(left) < len(right) and left == right[:len(left)]


@dataclass(frozen=True)
class Mention:
    name: str | None
    sex: str = "unknown"
    birth_order: int | None = None
    parent_ids: tuple[str, ...] = ()


@dataclass(frozen=True)
class Match:
    person_id: str


@dataclass(frozen=True)
class Create:
    pass


@dataclass(frozen=True)
class Ask:
    kind: Literal["ambiguous", "same_name_conflict", "partial_name", "birth_order_conflict"]
    name: str
    candidate_ids: tuple[str, ...]


def _compatible(person: Person, mention: Mention) -> bool:
    return (
        (person.sex == "unknown" or mention.sex == "unknown" or person.sex == mention.sex)
        and (person.birth_order is None or mention.birth_order is None
             or person.birth_order == mention.birth_order)
    )


def _select(name: str, ids: tuple[str, ...]) -> Match | Ask:
    if len(ids) == 1:
        return Match(ids[0])
    return Ask("ambiguous", name, ids)


def shared_children(story: Story, parent_ids: tuple[str, ...]) -> list[Person]:
    parents: dict[str, set[str]] = {}
    for fact in visible_family(story, story.cursor):
        if fact.kind == "parent_of":
            parents.setdefault(fact.b, set()).add(fact.a)
    required = set(parent_ids)
    return [p for p in visible_people(story, story.cursor)
            if p.id in parents and required and required <= parents[p.id]]


def resolve(story: Story, mention: Mention, overrides: dict[str, str]) -> Match | Create | Ask:
    key = name_key(mention.name)
    if key is not None and key in overrides:
        value = overrides[key]
        return Create() if value == NEW else Match(value)

    name = canonical_name(mention.name) or ""
    everyone = list(story.people.values())
    if key is not None:
        exact = [
            person for person in everyone
            if any(name_key(n) == key for n in (person.name, *person.aliases))
        ]
        if exact:
            ids = tuple(p.id for p in exact if _compatible(p, mention))
            if ids:
                return _select(name, ids)
            return Ask("same_name_conflict", name, tuple(p.id for p in exact))

        partial = tuple(
            person.id for person in everyone
            if any(names_partially_match(name, n) for n in (person.name, *person.aliases))
        )
        if partial:
            return Ask("partial_name", name, partial)

    if mention.parent_ids:
        children = shared_children(story, mention.parent_ids)
        if mention.birth_order is not None:
            for child in children:
                if (child.name and child.birth_order == mention.birth_order
                        and name_key(child.name) != key):
                    return Ask("birth_order_conflict", name, (child.id,))
        ids = tuple(p.id for p in children if p.name is None and _compatible(p, mention))
        if ids:
            return _select(name, ids)
    return Create()
