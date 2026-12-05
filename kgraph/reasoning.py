from collections import defaultdict

from .model import Story
from .relations import canonical, inverse, kin_term, offset
from .timeline import visible_family, visible_people


_REWRITES = {
    ("parent", "child"): ["sibling"],
    ("sibling", "parent"): ["parent"],
    ("sibling", "sibling"): ["sibling"],
    ("spouse", "spouse"): [],
}


def simplify(path) -> list:
    result = []
    for step in path:
        result.append(step)
        while len(result) >= 2 and (pair := tuple(result[-2:])) in _REWRITES:
            result[-2:] = _REWRITES[pair]
    return result


def _reduced(path):
    # A rewrite on the reciprocal relationship also describes the original pair.
    path = simplify(path)
    while len(shorter := inverse(simplify(inverse(path)))) < len(path):
        path = simplify(shorter)
    return path


def _edges(story):
    edges = defaultdict(list)
    for fact in visible_family(story, story.cursor):
        a, b, steps = canonical(fact.a, fact.b, fact.steps())
        edges[b].append((a, steps))
        edges[a].append((b, tuple(inverse(steps))))
    return edges


def _walk(story, edges, x, max_facts):
    frontier = {(x, ()): []}
    seen = {x}
    result = {}
    for _ in range(max_facts):
        following = {}
        for (person, path), via in frontier.items():
            for other, steps in edges[person]:
                if other in seen:
                    continue
                route = path + steps
                key = (other, route)
                if key in following:
                    continue
                names = via + [story.people[person].name or "an unnamed person"] if person != x else []
                following[key] = names
                candidate = _reduced(route)
                if other not in result or len(candidate) < len(result[other]["path"]):
                    result[other] = dict(path=candidate, term=kin_term(candidate), via=names)
        if not following:
            break
        seen.update(person for person, _ in following)
        frontier = following
    return {person: entry for person, entry in result.items() if entry["path"]}


def relationships_from(story: Story, x, max_facts=6) -> dict:
    return _walk(story, _edges(story), x, max_facts)


def relationship(story: Story, x, y):
    return relationships_from(story, x).get(y)


def describe_pair(source, target, entry, include_via=False):
    path, via = entry["path"], entry["via"]
    generation = offset(path)
    if generation > 0 or (generation == 0 and source.name < target.name):
        source, target = target, source
        path, via = inverse(path), via[::-1]
    detail = f" (via {', '.join(via)})" if include_via and via else ""
    return f"{target.name} is {source.name}'s {kin_term(path)}{detail}."


def inferred_lines(story: Story, max_steps=3, *, mentioned=None) -> list[str]:
    people = [p for p in visible_people(story, story.cursor) if p.name]
    edges = _edges(story)
    lines = set()
    for i, source in enumerate(people[:-1]):
        direct = {pid for pid, _ in edges[source.id]}
        entries = _walk(story, edges, source.id, len(story.people))
        for target in people[i + 1:]:
            entry = entries.get(target.id)
            if target.id in direct or not entry or len(entry["path"]) > max_steps:
                continue
            lines.add(describe_pair(source, target, entry))
            if mentioned is not None:
                mentioned.update((source.id, target.id))
    return sorted(lines)
