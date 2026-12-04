"""Conservative, event-local family inference from *active* FAMILY facts.

This is a read-only projection. It does not persist inferred edges, invent
intermediate Persons, or infer biological parenthood from marriage. Callers
must supply RelationshipVersions already filtered for the chosen story/event.
"""

from collections import defaultdict
from itertools import combinations
from typing import Any, Iterable, Mapping


def infer_kinship_from_active_versions(
    versions: Iterable[Mapping[str, Any]],
) -> dict[str, list[dict[str, str]]]:
    """Infer supported relations without transitive sibling/cousin assumptions.

    Canonical/inverse direct facts provide premises. Output includes ONLY new
    derived relationships, not facts that were already explicitly stored.
    Child-of and other inverse spellings are normalized for reasoning.
    """
    parents: dict[str, set[str]] = defaultdict(set)  # child -> parents
    direct_siblings: set[tuple[str, str]] = set()
    direct_grandparents: set[tuple[str, str]] = set()
    direct_aunts: set[tuple[str, str]] = set()
    direct_cousins: set[tuple[str, str]] = set()

    for version in versions:
        if (version.get("relation_category") != "family"
                or version.get("target_kind", "person") != "person"):
            continue
        source = str(version.get("source_id") or "")
        target = str(version.get("target_ref") or version.get("target_id") or "")
        if not source or not target or source == target:
            continue
        relation = version.get("relation_type")
        if relation == "parent_of":
            parents[target].add(source)
        elif relation == "child_of":
            parents[source].add(target)
        elif relation == "sibling_of":
            direct_siblings.add(tuple(sorted((source, target))))
        elif relation == "grandparent_of":
            direct_grandparents.add((source, target))
        elif relation == "grandchild_of":
            direct_grandparents.add((target, source))
        elif relation == "aunt_or_uncle_of":
            direct_aunts.add((source, target))
        elif relation == "niece_or_nephew_of":
            direct_aunts.add((target, source))
        elif relation == "cousin_of":
            direct_cousins.add(tuple(sorted((source, target))))
        # spouse/related_to are deliberately NOT premises for a parent fact.

    # A parent cycle is contradictory. Do not derive additional family links
    # through a cycle (and never assert that anyone is their own ancestor).
    children_by_parent: dict[str, set[str]] = defaultdict(set)
    for child, parent_ids in parents.items():
        for parent in parent_ids:
            children_by_parent[parent].add(child)

    nodes = set(parents) | set(children_by_parent)
    index = 0
    path: list[str] = []
    indices: dict[str, int] = {}
    lowlinks: dict[str, int] = {}
    on_path: set[str] = set()
    cyclic: set[str] = set()

    def visit(node: str) -> None:
        nonlocal index
        indices[node] = lowlinks[node] = index
        index += 1
        path.append(node)
        on_path.add(node)
        for child in sorted(children_by_parent.get(node, ())):
            if child not in indices:
                visit(child)
                lowlinks[node] = min(lowlinks[node], lowlinks[child])
            elif child in on_path:
                lowlinks[node] = min(lowlinks[node], indices[child])
        if lowlinks[node] == indices[node]:
            component = []
            while True:
                current = path.pop()
                on_path.remove(current)
                component.append(current)
                if current == node:
                    break
            if len(component) > 1 or node in children_by_parent.get(node, ()):
                cyclic.update(component)

    for node in sorted(nodes):
        if node not in indices:
            visit(node)

    shared_parent_siblings = set()
    for parent, children in children_by_parent.items():
        if parent in cyclic:
            continue
        safe_children = sorted(child for child in children if child not in cyclic)
        shared_parent_siblings.update(combinations(safe_children, 2))
    siblings = direct_siblings | shared_parent_siblings

    grandchildren = set()
    for child, intermediate_parents in parents.items():
        if child in cyclic:
            continue
        for intermediate in intermediate_parents:
            if intermediate in cyclic:
                continue
            for grandparent in parents.get(intermediate, ()):
                if grandparent not in cyclic and grandparent != child:
                    grandchildren.add((grandparent, child))

    aunts = set()
    for child, direct_parents in parents.items():
        if child in cyclic:
            continue
        for parent in direct_parents:
            if parent in cyclic:
                continue
            for left, right in siblings:
                aunt = right if left == parent else left if right == parent else None
                if aunt and aunt != child and aunt not in cyclic:
                    aunts.add((aunt, child))

    cousins = set()
    for first, second in combinations(sorted(parents), 2):
        if first in cyclic or second in cyclic or (first, second) in siblings:
            continue
        first_parents = parents[first]
        second_parents = parents[second]
        if first_parents & second_parents:
            # Sharing a parent makes these siblings, not cousins.
            continue
        if any(
            tuple(sorted((left, right))) in siblings
            for left in first_parents if left not in cyclic
            for right in second_parents if right not in cyclic
            if left != right
        ):
            cousins.add((first, second))

    return {
        "siblings": [
            {"sibling1_id": left, "sibling2_id": right}
            for left, right in sorted(shared_parent_siblings - direct_siblings)
        ],
        "grandparents": [
            {"grandparent_id": left, "grandchild_id": right}
            for left, right in sorted(grandchildren - direct_grandparents)
        ],
        "uncles_aunts": [
            {"uncle_aunt_id": left, "niece_nephew_id": right}
            for left, right in sorted(aunts - direct_aunts)
        ],
        "cousins": [
            {"cousin1_id": left, "cousin2_id": right}
            for left, right in sorted(cousins - direct_cousins)
        ],
    }
