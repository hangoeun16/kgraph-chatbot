from collections import Counter, defaultdict

from .apply import Question
from .identity import NEW
from .kinship import kinship_for_story
from .model import Story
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
        if fact.kind == "spouse_of":
            relation = "spouse"
        elif fact.kind == "parent_of":
            relation = "parent" if fact.a == person.id else "child"
        else:
            continue
        if names.get(other) and other not in relatives[relation]:
            relatives[relation].append(other)
    details = [person.sex] if person.sex != "unknown" else []
    for relation in ("spouse", "child", "parent"):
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
    relations = {"siblings": ("sibling1_id", "sibling2_id", "a sibling"),
                 "grandparents": ("grandparent_id", "grandchild_id", "a grandparent"),
                 "uncles_aunts": ("uncle_aunt_id", "niece_nephew_id", "an aunt or uncle"),
                 "cousins": ("cousin1_id", "cousin2_id", "a cousin")}
    derived = []
    for kind, pairs in kinship_for_story(story).items():
        left, right, role = relations[kind]
        for pair in pairs:
            a, b = pair[left], pair[right]
            if names.get(a) and names.get(b):
                derived.append(f"{names[a]} is {role} of {names[b]}.")
                mentioned.update((a, b))
    lines.extend(f"{name} is in the story." for i, name in names.items() if name and i not in mentioned)
    return "\n".join(lines + derived) if names else "\n".join([*lines, "The story graph is empty at this point."])
