from collections import defaultdict

from graph.store import _canonical_family_edge
from models.enums import Sex
from models.character import names_partially_match


class FakeGraphStore:
    """Small in-memory test double for resolver/applier unit tests."""

    def __init__(self) -> None:
        self.people: dict[str, dict] = {}
        self.family_edges: set[tuple[str, str, str]] = set()
        self.social_edges: set[tuple[str, str, str]] = set()
        self.sibling_order_edges: set[tuple[str, str]] = set()
        self.attributes = defaultdict(dict)
        self.rename_calls: list[tuple[str, str]] = []

    async def add_character(self, character):
        if character.person_id is None:
            raise ValueError("person_id required")
        person_id = str(character.person_id)
        self.people.setdefault(
            person_id,
            {
                "person_id": person_id,
                "name": character.name,
                "name_lower": character.name.lower() if character.name else None,
                "aliases": [],
                "sex": character.sex.value,
                "placeholder": character.is_placeholder,
                "birth_order": character.birth_order,
                "sibling_position": (
                    character.sibling_position.value
                    if character.sibling_position else None
                ),
                "sex_position": (
                    character.sex_position.value if character.sex_position else None
                ),
                "exists_from": character.exists_from,
                "exists_until": character.exists_until,
            },
        )
        return person_id

    def _with_parents(self, person: dict) -> dict:
        result = dict(person)
        result["parent_ids"] = [
            source
            for source, target, relation in self.family_edges
            if target == person["person_id"] and relation == "parent_of"
        ]
        result["child_ids"] = [
            target for source, target, relation in self.family_edges
            if source == person["person_id"] and relation == "parent_of"
        ]
        result["spouse_ids"] = [
            target if source == person["person_id"] else source
            for source, target, relation in self.family_edges
            if relation == "spouse_of" and person["person_id"] in {source, target}
        ]
        result["sibling_ids"] = [
            target if source == person["person_id"] else source
            for source, target, relation in self.family_edges
            if relation == "sibling_of" and person["person_id"] in {source, target}
        ]
        result["younger_sibling_ids"] = [
            younger for older, younger in self.sibling_order_edges
            if older == person["person_id"]
        ]
        result["older_sibling_ids"] = [
            older for older, younger in self.sibling_order_edges
            if younger == person["person_id"]
        ]
        result["attributes"] = dict(self.attributes[person["person_id"]])
        return result

    async def get_person(self, person_id):
        person = self.people.get(str(person_id))
        return self._with_parents(person) if person else None

    async def find_person_candidates(self, name: str):
        lowered = name.lower()
        return [
            self._with_parents(person)
            for person in self.people.values()
            if person.get("name_lower") == lowered
            or lowered in {alias.lower() for alias in person.get("aliases", [])}
        ]

    async def find_partial_name_candidates(self, name: str):
        return [
            self._with_parents(person)
            for person in self.people.values()
            if any(
                names_partially_match(name, known)
                for known in (person.get("name"), *(person.get("aliases") or []))
                if known
            )
        ]

    async def find_unnamed_person_candidates(
        self, parent_ids=None, sex=Sex.UNKNOWN, birth_order=None,
        spouse_ids=None, sibling_ids=None, child_ids=None,
        sibling_position=None, sex_position=None,
        younger_sibling_ids=None, older_sibling_ids=None,
    ):
        required = set(parent_ids or [])
        results = []
        for person in self.people.values():
            if not (person.get("placeholder") or person.get("name") is None):
                continue
            candidate = self._with_parents(person)
            if not required.issubset(set(candidate["parent_ids"])):
                continue
            if not set(spouse_ids or []).issubset(set(candidate["spouse_ids"])):
                continue
            if not set(sibling_ids or []).issubset(set(candidate["sibling_ids"])):
                continue
            if not set(child_ids or []).issubset(set(candidate["child_ids"])):
                continue
            if not set(younger_sibling_ids or []).issubset(
                set(candidate["younger_sibling_ids"])
            ):
                continue
            if not set(older_sibling_ids or []).issubset(
                set(candidate["older_sibling_ids"])
            ):
                continue
            if sex is not Sex.UNKNOWN and candidate.get("sex") not in {
                Sex.UNKNOWN.value,
                sex.value,
            }:
                continue
            if (
                birth_order is not None
                and candidate.get("birth_order") is not None
                and candidate["birth_order"] != birth_order
            ):
                continue
            if (
                sibling_position is not None
                and candidate.get("sibling_position") is not None
                and candidate["sibling_position"] != sibling_position.value
            ):
                continue
            if (
                sex_position is not None
                and candidate.get("sex_position") is not None
                and candidate["sex_position"] != sex_position.value
            ):
                continue
            results.append(candidate)
        return sorted(results, key=lambda item: item["person_id"])

    async def find_child_candidates(self, parent_ids: list[str]):
        required = set(parent_ids)
        return sorted(
            [
                self._with_parents(person)
                for person in self.people.values()
                if required.issubset(
                    set(self._with_parents(person)["parent_ids"])
                )
            ],
            key=lambda item: item["person_id"],
        )

    async def find_child_candidates_for_any_parent(self, parent_ids: list[str]):
        requested = set(parent_ids)
        results = []
        for person in self.people.values():
            candidate = self._with_parents(person)
            matched = requested & set(candidate["parent_ids"])
            if matched:
                candidate["matched_parent_ids"] = sorted(matched)
                results.append(candidate)
        return sorted(results, key=lambda item: item["person_id"])

    async def update_person_clues(
        self, person_id: str, sex=Sex.UNKNOWN, birth_order=None,
        sibling_position=None, sex_position=None,
    ):
        person = self.people.get(str(person_id))
        if not person:
            return {
                "found": False,
                "sex_conflict": False,
                "birth_order_conflict": False,
                "sibling_position_conflict": False,
                "sex_position_conflict": False,
            }
        sex_conflict = (
            sex is not Sex.UNKNOWN
            and person["sex"] != Sex.UNKNOWN.value
            and person["sex"] != sex.value
        )
        order_conflict = (
            birth_order is not None
            and person.get("birth_order") is not None
            and person["birth_order"] != birth_order
        )
        if not sex_conflict and person["sex"] == Sex.UNKNOWN.value:
            person["sex"] = sex.value
        if not order_conflict and person.get("birth_order") is None:
            person["birth_order"] = birth_order
        sibling_conflict = (
            sibling_position is not None
            and person.get("sibling_position") is not None
            and person["sibling_position"] != sibling_position.value
        )
        sex_position_conflict = (
            sex_position is not None
            and person.get("sex_position") is not None
            and person["sex_position"] != sex_position.value
        )
        if not sibling_conflict and person.get("sibling_position") is None:
            person["sibling_position"] = (
                sibling_position.value if sibling_position else None
            )
        if not sex_position_conflict and person.get("sex_position") is None:
            person["sex_position"] = sex_position.value if sex_position else None
        return {
            "found": True,
            "sex_conflict": sex_conflict,
            "birth_order_conflict": order_conflict,
            "sibling_position_conflict": sibling_conflict,
            "sex_position_conflict": sex_position_conflict,
        }

    async def add_person_alias(self, person_id: str, alias: str):
        person = self.people[str(person_id)]
        if alias.lower() != (person.get("name") or "").lower() and alias.lower() not in {
            value.lower() for value in person["aliases"]
        }:
            person["aliases"].append(alias)

    async def rename_person(self, person_id: str, name: str):
        person = self.people[str(person_id)]
        if person.get("name") and person["name"].lower() != name.lower():
            person["aliases"].append(person["name"])
        person["name"] = name
        person["name_lower"] = name.lower()
        person["placeholder"] = False
        self.rename_calls.append((str(person_id), name))
        return True

    async def assign_person_name_and_clues(
        self, person_id, name, sex=Sex.UNKNOWN, birth_order=None,
        sibling_position=None, sex_position=None,
    ):
        update = await self.update_person_clues(
            str(person_id), sex, birth_order, sibling_position, sex_position
        )
        if any(update.get(key) for key in (
            "sex_conflict", "birth_order_conflict",
            "sibling_position_conflict", "sex_position_conflict",
        )):
            raise ValueError("conflicting clues")
        await self.rename_person(str(person_id), name)

    async def reconcile_child_group(
        self, parent_ids, updates, creations, valid_from
    ):
        for row in updates:
            await self.update_person_clues(
                row["person_id"], Sex(row["sex"]), row["birth_order"],
                _order(row["sibling_position"]), _order(row["sex_position"]),
            )
        for row in creations:
            from models.character import Character

            await self.add_character(Character(
                person_id=row["person_id"], name=None, sex=Sex(row["sex"]),
                is_placeholder=True, birth_order=row["birth_order"],
                sibling_position=_order(row["sibling_position"]),
                sex_position=_order(row["sex_position"]),
                exists_from=valid_from,
            ))
        for row in updates + creations:
            for parent_id in parent_ids:
                self.family_edges.add(
                    (str(parent_id), str(row["person_id"]), "parent_of")
                )

    async def add_family_edge(self, edge):
        source, target, relation = _canonical_family_edge(
            edge.source_id, edge.target_id, edge.relation
        )
        if relation.value in {
            "spouse_of", "sibling_of", "cousin_of", "related_to",
        }:
            existing = next(
                (
                    item for item in self.family_edges
                    if item[2] == relation.value
                    and {item[0], item[1]} == {source, target}
                ),
                None,
            )
            if existing:
                return
        self.family_edges.add((source, target, relation.value))

    async def add_social_edge(self, edge):
        target = str(edge.target_id) if edge.target_is_person else edge.target
        self.social_edges.add((str(edge.source_id), target, edge.relation.value))

    async def add_sibling_order(self, older_id, younger_id, valid_from=None):
        older_id = str(older_id)
        younger_id = str(younger_id)
        if older_id == younger_id or _has_order_path(
            self.sibling_order_edges, younger_id, older_id
        ):
            raise ValueError("sibling order cycle")
        source, target = sorted((older_id, younger_id))
        if not any(
            relation == "sibling_of" and {left, right} == {older_id, younger_id}
            for left, right, relation in self.family_edges
        ):
            self.family_edges.add((source, target, "sibling_of"))
        self.sibling_order_edges.add((older_id, younger_id))

    async def set_attribute(self, person_id, attr):
        self.attributes[str(person_id)][attr.key] = attr.value

    async def consolidate_persons(self, keep_id, duplicate_id):
        keep_id = str(keep_id)
        duplicate_id = str(duplicate_id)
        if duplicate_id not in self.people:
            if duplicate_id in self.people[keep_id].get("merged_person_ids", []):
                return keep_id
            raise KeyError(duplicate_id)
        keep = self.people[keep_id]
        duplicate = self.people[duplicate_id]
        if (
            keep["sex"] != Sex.UNKNOWN.value
            and duplicate["sex"] != Sex.UNKNOWN.value
            and keep["sex"] != duplicate["sex"]
        ):
            raise ValueError("conflicting sex")
        if keep["sex"] == Sex.UNKNOWN.value:
            keep["sex"] = duplicate["sex"]
        if not keep.get("name"):
            keep["name"] = duplicate.get("name")
            keep["name_lower"] = duplicate.get("name_lower")
        elif duplicate.get("name") and duplicate["name"].lower() != keep["name"].lower():
            keep["aliases"].append(duplicate["name"])
        keep["aliases"].extend(
            alias for alias in duplicate["aliases"] if alias not in keep["aliases"]
        )
        keep["exists_from"] = min(
            value for value in (keep.get("exists_from"), duplicate.get("exists_from"))
            if value is not None
        ) if any(value is not None for value in (
            keep.get("exists_from"), duplicate.get("exists_from")
        )) else None
        keep.setdefault("merged_person_ids", []).append(duplicate_id)
        moved = set()
        for source, target, relation in self.family_edges:
            source = keep_id if source == duplicate_id else source
            target = keep_id if target == duplicate_id else target
            if source != target:
                moved.add((source, target, relation))
        self.family_edges = moved
        moved_social = set()
        for source, target, relation in self.social_edges:
            source = keep_id if source == duplicate_id else source
            target = keep_id if target == duplicate_id else target
            if source != target:
                moved_social.add((source, target, relation))
        self.social_edges = moved_social
        self.sibling_order_edges = {
            (
                keep_id if older == duplicate_id else older,
                keep_id if younger == duplicate_id else younger,
            )
            for older, younger in self.sibling_order_edges
            if (keep_id if older == duplicate_id else older)
            != (keep_id if younger == duplicate_id else younger)
        }
        self.attributes[keep_id].update(self.attributes[duplicate_id])
        del self.people[duplicate_id]
        return keep_id


class FakeTimeline:
    def __init__(self, active_event_order: int = 1) -> None:
        self.active_event_order = active_event_order


def _order(value):
    if value is None:
        return None
    from models.enums import RelativeOrder

    return RelativeOrder(value)


def _has_order_path(edges, source, target):
    frontier = [source]
    seen = set()
    while frontier:
        current = frontier.pop()
        if current == target:
            return True
        if current in seen:
            continue
        seen.add(current)
        frontier.extend(younger for older, younger in edges if older == current)
    return False
