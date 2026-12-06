import re
from collections import Counter, defaultdict

from .apply import Question
from .identity import NEW, name_key
from .reasoning import describe_pair, inferred_lines, relationships_from
from .model import Story
from .relations import inverse, kin_term
from .timeline import visible_attrs, visible_family, visible_people


def _names(names):
    if len(names) < 3:
        return " and ".join(names)
    return ", ".join(names[:-1]) + ", and " + names[-1]


def _candidate(person, facts, names):
    relatives = defaultdict(list)
    for fact in facts:
        if person.id not in (fact.a, fact.b):
            continue
        other = fact.b if fact.a == person.id else fact.a
        if fact.kind == "path":
            relation = kin_term(fact.path if fact.a == person.id else inverse(fact.path))
        elif fact.kind == "spouse_of":
            relation = "spouse"
        elif fact.kind == "parent_of":
            relation = "parent" if fact.a == person.id else "child"
        else:
            continue
        if names.get(other) and other not in relatives[relation]:
            relatives[relation].append(other)
    details = [person.sex] if person.sex != "unknown" else []
    for relation in dict.fromkeys(("spouse", "child", "parent", *relatives)):
        if ids := relatives.get(relation):
            details.append(f"{relation} of " + _names([names[i] for i in ids[:3]]))
    if person.birth_order is not None:
        details.append(f"birth order {person.birth_order}")
    name = person.name or "Unnamed person"
    return f"{name} ({', '.join(details)})" if details else name


def question_text(story: Story, q: Question) -> tuple[str, list[str]]:
    if q.kind == "attr_conflict":
        prompt = (f"{q.name}'s {q.key} is recorded as {q.old}. "
                  f"Is {q.new} a correction, or has it changed since then?")
        labels = [f"Correction (it was always {q.new})", "It changed from now on"]
        choices = ["correct", "changed"]
    elif q.kind == "birth_order_conflict":
        item = q.naming or next(n for n in q.extraction.namings if name_key(n.name) == name_key(q.name))
        existing = q.existing_name or story.people[q.candidate_ids[0]].name
        k = item.birth_order
        def ordinal(n):
            return {1: "first", 2: "second", 3: "third", 4: "fourth", 5: "fifth"}.get(n, f"{n}th")

        current, following = ordinal(k), ordinal(k + 1)
        prompt = (f"{existing} is recorded as {_names(q.parent_names)}'s {current} child. "
                  f"Is {q.name} their {current} child?")
        description = f"the {following} child"
        if q.sex_rank is not None:
            relation = "daughter" if q.existing_sex == "female" else "son"
            description = f"the {ordinal(q.sex_rank)} {relation}, not the {current} child"
        labels = [f"Yes — {q.name} is the {current} child, and {existing} is {description}",
                  f"No, my mistake — {existing} is the {current} child, and {q.name} is the {following} child"]
        choices = ["REORDER", "REORDER_AFTER"]
    else:
        partial = q.kind == "partial_name"
        prompt = f"Which {q.name} do you mean?"
        if partial:
            prompt = f'Is "{q.name}" someone already in the story?'
        elif q.kind == "same_name_conflict":
            prompt = (f"{q.name} is already in the story, but this message describes "
                      f"{q.name} differently. {prompt}")
        facts = visible_family(story, story.cursor)
        names = {p.id: p.name for p in visible_people(story, story.cursor)}
        prefix = "Yes — " if partial else ""
        labels = [prefix + _candidate(story.people[i], facts, names) for i in q.candidate_ids]
        labels.append(("No — " if partial else "") + f'"{q.name}" is a new person')
        choices = [*q.candidate_ids, NEW]
    numbered = [f"{n}. {label}" for n, label in enumerate(labels, 1)]
    return "\n".join([prompt, *numbered, "Reply with the number, or 'cancel'."]), choices


def story_context(story: Story) -> str:
    event = next(e for e in story.events if e.id == story.cursor)
    lines = [f"Current point in the story: {event.label}"]
    names = {p.id: p.name for p in visible_people(story, story.cursor)}
    mentioned = set()
    for attr in visible_attrs(story, story.cursor):
        if name := names.get(attr.person):
            lines.append(f"{name}'s {attr.key} is {attr.value}.")
            mentioned.add(attr.person)
    parents = defaultdict(set)
    verbs = {"parent_of": "is a parent of", "spouse_of": "is married to", "sibling_of": "is a sibling of"}
    for fact in visible_family(story, story.cursor):
        a, b = fact.a, fact.b
        if names.get(a) and names.get(b):
            if fact.kind == "path":
                lines.append(f"{names[a]} is {names[b]}'s {kin_term(fact.path)}.")
            else:
                lines.append(f"{names[a]} {verbs[fact.kind]} {names[b]}.")
            mentioned.update((a, b))
        elif fact.kind == "parent_of" and names.get(a) and b in names and not names[b]:
            parents[b].add(a)
    for group, count in Counter(map(frozenset, parents.values())).items():
        subject = _names([name for pid, name in names.items() if pid in group])
        verb = "has" if len(group) == 1 else "have"
        noun = "child" if count == 1 else "children"
        lines.append(f"{subject} {verb} {count} unnamed {noun}.")
        mentioned.update(group)
    derived = inferred_lines(story, mentioned=mentioned)
    lines.extend(f"{name} is in the story." for i, name in names.items() if name and i not in mentioned)
    return "\n".join(lines + derived) if names else "\n".join([*lines, "The story graph is empty at this point."])


def relationship_lines(story: Story, message: str) -> list[str]:
    people = []
    for person in visible_people(story, story.cursor):
        if person.name and any(
            re.search(rf"(?<!\w){re.escape(name)}(?!\w)", message, re.IGNORECASE)
            for name in [person.name, *person.aliases] if name
        ):
            people.append(person)
            if len(people) == 4:
                break
    lines = []
    for i, source in enumerate(people[:-1]):
        entries = relationships_from(story, source.id, max_facts=len(story.people))
        for target in people[i + 1:]:
            if entry := entries.get(target.id):
                text = describe_pair(source, target, entry, include_via=True)
            else:
                text = f"{source.name} and {target.name} are not connected in the story so far."
            lines.append(f"Relationship: {text}")
    return lines
