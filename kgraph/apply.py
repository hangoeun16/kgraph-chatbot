from dataclasses import dataclass, replace
from pathlib import Path
from typing import Literal

from . import identity, timeline
from .identity import Ask, Mention, canonical_name, name_key
from .model import AttrFact, FamilyFact, Person, Story, new_id
from .relations import kin_term, primitive
from .schema import Extraction, NamingItem


@dataclass
class Plan:
    story: Story
    summary: list[str]


@dataclass
class Question:
    kind: Literal["ambiguous", "same_name_conflict", "partial_name", "birth_order_conflict", "attr_conflict"]
    name: str
    candidate_ids: tuple[str, ...]
    extraction: Extraction
    overrides: dict
    attr_choices: dict
    person_id: str | None = None
    key: str | None = None
    old: str | None = None
    new: str | None = None
    naming: NamingItem | None = None
    existing_name: str | None = None
    parent_names: tuple[str, ...] = ()
    existing_sex: str = "unknown"
    sex_rank: int | None = None
    message: str = ""


def _mentions(extraction):
    for item in extraction.family:
        yield Mention(item.a, item.a_sex)
        yield Mention(item.b, item.b_sex)
    for item in (*extraction.children, *extraction.namings):
        for parent in item.parents:
            yield Mention(parent)
    for item in extraction.attributes:
        yield Mention(item.person)


def _resolve_people(s, extraction, overrides, attr_choices, summary):
    mentions = {}
    reorder_choices = ("REORDER", "REORDER_AFTER")
    identity_overrides = {k: v for k, v in overrides.items() if v not in reorder_choices}
    for mention in _mentions(extraction):
        key = name_key(mention.name)
        if key not in mentions or mentions[key].sex == "unknown":
            mentions[key] = mention

    ids = {}
    creations = {}
    view = replace(s, people=s.people.copy())

    def question(ask):
        return Question(ask.kind, ask.name, ask.candidate_ids, extraction, overrides, attr_choices)

    def new_person(key, mention):
        if key not in creations:
            creations[key] = Person(name=canonical_name(mention.name), sex=mention.sex,
                                    exists_from=s.cursor)
        return creations[key]

    for key, mention in mentions.items():
        decision = identity.resolve(s, mention, identity_overrides)
        if isinstance(decision, Ask):
            return question(decision)
        if isinstance(decision, identity.Create):
            ids[key] = new_person(key, mention).id
        else:
            ids[key] = decision.person_id

    for item in extraction.namings:
        key = name_key(item.name)
        parents = tuple(ids[name_key(parent)] for parent in item.parents)
        mention = Mention(item.name, item.sex, item.birth_order, parents)
        siblings = None
        choice = overrides.get(key)
        if choice in reorder_choices and parents and item.birth_order is not None:
            siblings = sorted((p for p in identity.shared_children(view, parents)
                               if p.birth_order is not None), key=lambda p: p.birth_order)
            child = next((p for p in siblings if p.name is None
                          and (item.sex == "unknown" or p.sex in ("unknown", item.sex))), None)
            if child is None:
                decision = identity.Create()
            else:
                siblings.remove(child)
                decision = identity.Match(child.id)
        else:
            decision = identity.resolve(view, mention, identity_overrides)
        if isinstance(decision, Ask):
            pending = question(decision)
            if decision.kind == "birth_order_conflict":
                pending.naming = item
                existing = view.people[decision.candidate_ids[0]]
                pending.existing_name = existing.name
                pending.existing_sex = existing.sex
                pending.parent_names = tuple((view.people.get(pid) or creations[name_key(raw)]).name
                                             for pid, raw in zip(parents, item.parents))
                if {existing.sex, item.sex} == {"male", "female"}:
                    pending.sex_rank = 1 + sum(
                        p.sex == existing.sex and p.birth_order is not None and p.birth_order < existing.birth_order
                        for p in identity.shared_children(view, parents)
                    )
            return pending
        if isinstance(decision, identity.Create):
            person = new_person(key, mention)
            person.birth_order = item.birth_order
            if item.sex != "unknown":
                person.sex = item.sex
            for parent in dict.fromkeys(parents):
                view.family.append(FamilyFact(new_id(), "parent_of", parent, person.id, s.cursor))
        else:
            person = view.people[decision.person_id]
            if key in creations and creations[key].id != person.id:
                del creations[key]
        if person.name is None or person is creations.get(key):
            person = replace(person, name=canonical_name(item.name),
                             sex=item.sex if person.sex == "unknown" else person.sex)
            summary.append(f"Named {person.name}")
            if key in creations:
                creations[key] = person
        ids[key] = person.id
        view.people[person.id] = person
        if siblings is not None:
            index = item.birth_order if choice == "REORDER_AFTER" else item.birth_order - 1
            siblings.insert(index, person)
            for order, sibling in enumerate(siblings, 1):
                sibling.birth_order = order

    s.people.update(view.people)
    s.people.update((person.id, person) for person in creations.values())
    for mention in (*mentions.values(), *extraction.namings):
        key = name_key(mention.name)
        person_id = overrides.get(key)
        if person_id not in s.people or ids[key] != person_id:
            continue
        person = s.people[person_id]
        if identity.names_partially_match(mention.name, person.name):
            incoming = canonical_name(mention.name)
            shorter, longer = sorted((person.name, incoming), key=lambda n: len(name_key(n)))
            person.name = longer
            if not any(name_key(alias) == name_key(shorter) for alias in person.aliases):
                person.aliases.append(shorter)
            summary.append(f"{longer} is also known as {shorter}")
    return ids


def plan(story: Story, extraction: Extraction, overrides=None, attr_choices=None) -> Plan | Question:
    s = story.copy()
    action = extraction.time_action
    if action.kind == "go_to_event":
        timeline.go_to(s, action.event_id)
    elif action.kind == "new_later_event":
        timeline.append_event(s, action.label or extraction.event_label or "update")

    if not any((extraction.family, extraction.children, extraction.namings, extraction.attributes)):
        return Plan(s, [])
    appended = False
    if action.kind != "new_later_event" and timeline.is_at_latest(s):
        timeline.append_event(s, extraction.event_label or "update")
        appended = True

    summary = []
    overrides = overrides or {}
    attr_choices = attr_choices or {}
    ids = _resolve_people(s, extraction, overrides, attr_choices, summary)
    if isinstance(ids, Question):
        return ids

    for item in extraction.family:
        a = s.people[ids[name_key(item.a)]]
        b = s.people[ids[name_key(item.b)]]
        if a.sex == "unknown":
            a.sex = item.a_sex
        if b.sex == "unknown":
            b.sex = item.b_sex
        path = item.path or [item.relation.removesuffix("_of")]
        if s.has_relation(a.id, b.id, path):
            continue
        edge = primitive(a.id, b.id, path)
        if edge:
            kind, x, y = edge
            s.family.append(FamilyFact(new_id(), kind, x, y, s.cursor))
            summary.append(f"{s.people[x].name} {kind} {s.people[y].name}")
        else:
            s.family.append(FamilyFact(new_id(), "path", a.id, b.id, s.cursor, path=list(path)))
            summary.append(f"{a.name} is {b.name}'s {kin_term(path)}")

    for item in extraction.children:
        parents = {ids[name_key(parent)] for parent in item.parents}
        parents_of = {}
        for f in timeline.visible_family(s, s.cursor):
            if f.kind == "parent_of":
                parents_of.setdefault(f.b, set()).add(f.a)
        shared = [child for child, known in parents_of.items() if parents <= known]
        missing = item.count - len(shared)
        if missing <= 0:
            continue
        highest = max((s.people[child].birth_order or 0 for child in shared), default=0)
        for order in range(highest + 1, highest + missing + 1):
            child = Person(birth_order=order, exists_from=s.cursor)
            s.people[child.id] = child
            for parent in sorted(parents):
                s.family.append(FamilyFact(new_id(), "parent_of", parent, child.id, s.cursor))
        summary.append(f"{', '.join(item.parents)} added {missing} children")
    for item in extraction.attributes:
        person = s.people[ids[name_key(item.person)]]
        key = item.key.strip().casefold()
        value = item.value.strip()
        history = [f for f in s.attrs if f.person == person.id and f.key == key]
        current = next((f for f in history if timeline.is_visible(f, s.cursor)), None)
        if current is None:
            end = min((f.valid_from for f in history if f.valid_from > s.cursor), default=None)
        else:
            if current.value == value:
                continue
            if action.kind != "new_later_event":
                choice = attr_choices.get((person.id, key))
                if choice == "correct":
                    current.value = value
                    summary.append(f"{person.name} {key} = {value}")
                    continue
                if choice != "changed":
                    return Question("attr_conflict", person.name, (), extraction, overrides,
                                    attr_choices, person_id=person.id, key=key,
                                    old=current.value, new=value)
            end = current.valid_to
            current.valid_to = s.cursor
        s.attrs.append(AttrFact(new_id(), person.id, key, value, s.cursor, end))
        summary.append(f"{person.name} {key} = {value}")
    if appended and not summary:
        s.events.pop()
        s.cursor = s.events[-1].id
    return Plan(s, summary)


def commit(store_path: str | Path, plan: Plan) -> Story:
    plan.story.save(store_path)
    return plan.story
