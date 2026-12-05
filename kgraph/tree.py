"""Build the family tree at the story's current event."""

from collections import defaultdict, deque
from dataclasses import asdict

from . import relations
from .model import Story
from .timeline import visible_family, visible_people


def _path(fact):
    if fact.kind == "path":
        return fact.steps()
    return [fact.kind.removesuffix("_of")]


def _generations(people, facts):
    neighbors = defaultdict(list)
    for fact in facts:
        delta = relations.offset(_path(fact))
        neighbors[fact.a].append((fact.b, -delta))
        neighbors[fact.b].append((fact.a, delta))

    generation = {}
    component = {}
    number = 0
    for root in people:
        if root in generation:
            continue
        generation[root] = 0
        queue = deque([root])
        members = []
        while queue:
            person = queue.popleft()
            members.append(person)
            component[person] = number
            for other, delta in neighbors[person]:
                if other not in generation:
                    generation[other] = generation[person] + delta
                    queue.append(other)
        minimum = min(generation[p] for p in members)
        for p in members:
            generation[p] -= minimum
        number += 1
    return generation, component


def _junctions(people, generation, facts, spouses):
    parents = defaultdict(set)
    for f in facts:
        if f.kind == "parent_of":
            parents[f.b].add(f.a)
    families = defaultdict(list)
    for child, group in parents.items():
        families[tuple(sorted(group))].append(child)

    def child_order(p):
        person = people[p]
        return person.birth_order is None, person.birth_order or 0, person.name or "?"

    junctions = []
    for group, children in families.items():
        junctions.append(dict(id="j:" + "-".join(group), kind="parents",
                              generation=max(generation[p] for p in group),
                              parents=list(group), children=sorted(children, key=child_order)))
    for a, b in spouses:
        if not any(a in group and b in group for group in families):
            junctions.append(dict(id=f"couple:{a}-{b}", kind="couple",
                                  generation=max(generation[a], generation[b]),
                                  parents=[a, b], children=[]))

    siblings = defaultdict(list)
    for f in facts:
        if f.kind == "sibling_of" and not (parents[f.a] and parents[f.a] == parents[f.b]):
            siblings[f.a].append(f.b)
            siblings[f.b].append(f.a)
    visited = set()
    for root in siblings:
        if root in visited:
            continue
        group = []
        queue = deque([root])
        visited.add(root)
        while queue:
            p = queue.popleft()
            group.append(p)
            for other in siblings[p]:
                if other not in visited:
                    visited.add(other)
                    queue.append(other)
        junctions.append(dict(id="siblings:" + "-".join(sorted(group)), kind="siblings",
                              generation=min(generation[p] for p in group) - 1,
                              parents=[], children=sorted(group, key=child_order)))
    return junctions


def family_tree(story: Story) -> dict:
    people = {p.id: p for p in visible_people(story, story.cursor)}
    facts = [f for f in visible_family(story, story.cursor) if f.a in people and f.b in people]
    generation, component = _generations(people, facts)
    conflicts = []
    links = []
    spouses = {}
    for f in facts:
        path = _path(f)
        delta = generation[f.a] - generation[f.b]
        if delta != relations.offset(path):
            conflicts.append(dict(a=f.a, b=f.b, path=path))
        if f.kind == "path":
            older, younger = f.a, f.b
            if delta > 0:
                older, younger = younger, older
                path = relations.inverse(path)
            links.append({"from": older, "to": younger, "label": relations.kin_term(path),
                          "offset": abs(delta)})
        if f.kind == "spouse_of":
            spouses[tuple(sorted((f.a, f.b)))] = None

    nodes = [dict(id=p.id, label=p.name or "?", unnamed=not p.name, sex=p.sex,
                  birth_order=p.birth_order, generation=generation[p.id], component=component[p.id])
             for p in people.values()]
    return dict(nodes=nodes, junctions=_junctions(people, generation, facts, spouses),
                relation_links=links, spouses=[list(pair) for pair in spouses], conflicts=conflicts,
                cursor=story.cursor, events=[asdict(e) for e in story.events])
