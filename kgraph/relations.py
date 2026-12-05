"""Family paths are read from b to a in the statement "a is b's ..."."""

from collections.abc import Sequence
from typing import Literal

Step = Literal["parent", "child", "spouse", "sibling"]
Path = Sequence[str]


def inverse(path: Path) -> list[str]:
    opposite = {"parent": "child", "child": "parent"}
    return [opposite.get(step, step) for step in reversed(path)]


def offset(path: Path) -> int:
    return path.count("child") - path.count("parent")


def canonical(a: str, b: str, path: Path) -> tuple[str, str, tuple[str, ...]]:
    return min((a, b, tuple(path)), (b, a, tuple(inverse(path))))


def primitive(a: str, b: str, path: Path) -> tuple[str, str, str] | None:
    match path:
        case ["child"]:
            return "parent_of", b, a
        case [("parent" | "spouse" | "sibling") as step]:
            return step + "_of", a, b
    return None


def kin_term(path: Path) -> str:
    if len(path) == 1:
        return path[0]
    parents = path.count("parent")
    children = path.count("child")
    if path and len(path) in (parents, children):
        return "great-" * (len(path) - 2) + "grand" + path[0]
    if list(path) != ["parent"] * parents + ["sibling"] + ["child"] * children:
        return "'s ".join(path)

    if not parents or not children:
        prefix = "great-" * (max(parents, children) - 1)
        terms = ("aunt", "uncle") if parents else ("niece", "nephew")
        return " or ".join(prefix + term for term in terms)

    degree = min(parents, children)
    ordinal = {1: "first", 2: "second", 3: "third"}.get(degree, f"{degree}th")
    term = f"{ordinal} cousin"
    removed = abs(parents - children)
    if removed:
        times = {1: "once", 2: "twice"}.get(removed, f"{removed} times")
        term += f" {times} removed"
    return term
