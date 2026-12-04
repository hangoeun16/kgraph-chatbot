"""Backend-owned Person identity resolution.

The LLM extracts human references and optional clues. This module alone
decides whether they map to an existing Person or whether a new backend UUID
may be created.
"""

import asyncio
import inspect
from collections.abc import Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass, field, replace
from enum import Enum
from uuid import UUID, uuid4

from graph.store import GraphStore
from models.character import Character, canonical_name, name_key
from models.enums import RelativeOrder, Sex


def _story_kwargs(story_id: str, method=None) -> dict[str, str]:
    """Keep legacy test doubles compatible while scoping non-default stories."""
    if story_id == "default":
        return {}
    if method is not None:
        parameters = inspect.signature(method).parameters.values()
        if not any(
            parameter.name == "story_id"
            or parameter.kind is inspect.Parameter.VAR_KEYWORD
            for parameter in parameters
        ):
            return {}
    return {"story_id": story_id}


NEW_PERSON = "__new_person__"  # Explicit user choice, never an LLM-generated ID.


def _without_conflicting_clues(candidate: dict, reference: "PersonReference") -> "PersonReference":
    """Respect a user's identity selection without overwriting existing clues."""
    updates = {}
    known_sex = candidate.get("sex") or Sex.UNKNOWN.value
    if reference.sex is not Sex.UNKNOWN and known_sex not in {
        Sex.UNKNOWN.value, reference.sex.value,
    }:
        updates["sex"] = Sex.UNKNOWN
    if (reference.birth_order is not None and candidate.get("birth_order") is not None
            and candidate["birth_order"] != reference.birth_order):
        updates["birth_order"] = None
    for key in ("sibling_position", "sex_position"):
        expected, existing = getattr(reference, key), candidate.get(key)
        if expected is not None and existing is not None and existing != expected.value:
            updates[key] = None
    attributes = candidate.get("attributes") or {}
    kept = tuple(
        (key, value) for key, value in reference.attributes
        if attributes.get(key) in (None, value)
    )
    if kept != reference.attributes:
        updates["attributes"] = kept
    return replace(reference, **updates) if updates else reference


class ResolutionStatus(str, Enum):
    MATCHED = "matched"
    CREATED = "created"
    NO_MATCH = "no_match"
    AMBIGUOUS = "ambiguous"
    CONFLICT = "conflict"


@dataclass(frozen=True)
class PersonReference:
    """An extracted Person reference plus non-unique identity clues."""

    name: str | None = None
    person_id: str | None = None
    sex: Sex = Sex.UNKNOWN
    parent_ids: tuple[str, ...] = ()
    spouse_ids: tuple[str, ...] = ()
    sibling_ids: tuple[str, ...] = ()
    child_ids: tuple[str, ...] = ()
    younger_sibling_ids: tuple[str, ...] = ()
    older_sibling_ids: tuple[str, ...] = ()
    birth_order: int | None = None
    sibling_position: RelativeOrder | None = None
    sex_position: RelativeOrder | None = None
    attributes: tuple[tuple[str, str], ...] = ()
    is_placeholder: bool = False
    reference_key: str | None = None
    defer_clue_update: bool = False


@dataclass(frozen=True)
class PersonResolution:
    status: ResolutionStatus
    person_id: str | None = None
    candidate_ids: tuple[str, ...] = field(default_factory=tuple)
    matched_placeholder: bool = False
    reason: str = ""

    @property
    def resolved(self) -> bool:
        return self.status in {
            ResolutionStatus.MATCHED,
            ResolutionStatus.CREATED,
        }


class PersonResolver:
    """Resolve extracted references without using names as graph identity."""

    def __init__(
        self,
        store: GraphStore,
        uuid_factory: Callable[[], UUID] = uuid4,
    ) -> None:
        self._store = store
        self._uuid_factory = uuid_factory
        self._story_locks: dict[str, asyncio.Lock] = {}

    @asynccontextmanager
    async def session(
        self, story_id: str = "default", overrides: dict[str, str] | None = None
    ):
        """Create request-local identity state under a story-scoped lock.

        Serializing candidate-search/create sequences prevents two concurrent
        requests from observing the same absence and creating duplicate
        Persons.  The key is explicit so a future story model can replace the
        current single-story default without redesigning resolution.
        """
        lock = self._story_locks.setdefault(story_id, asyncio.Lock())
        async with lock:
            yield PersonResolverSession(self, story_id, overrides)

    async def _resolve(
        self,
        cache: dict[tuple, PersonResolution],
        references: dict[str, tuple[str | None, PersonResolution]],
        reference: PersonReference,
        *,
        allow_create: bool = False,
        confirmed_new: bool = False,
        exists_from: int | None = None,
        story_id: str = "default",
        overrides: dict[str, str] | None = None,
    ) -> PersonResolution:
        normalized_name = self._normalize_name(reference.name)
        if reference.reference_key and reference.reference_key in references:
            bound_name, existing = references[reference.reference_key]
            if bound_name != self._reference_name(normalized_name):
                return PersonResolution(
                    status=ResolutionStatus.CONFLICT,
                    candidate_ids=(existing.person_id,) if existing.person_id else (),
                    reason="Message-local reference ID was assigned to different names",
                )
            if existing.resolved and not reference.defer_clue_update:
                update = await self._store.update_person_clues(
                    existing.person_id, reference.sex, reference.birth_order,
                    reference.sibling_position, reference.sex_position,
                    **_story_kwargs(story_id, self._store.update_person_clues),
                )
                if update.get("sex_conflict") or update.get("birth_order_conflict"):
                    return PersonResolution(
                        status=ResolutionStatus.CONFLICT,
                        candidate_ids=(existing.person_id,),
                        reason="Message-local reference has conflicting identity clues",
                    )
            return existing

        override_key = name_key(normalized_name)
        # A confirmed user choice is authoritative even when extraction copied
        # an existing Person UUID from context. The UUID identified the conflict
        # candidate; it must not override "different person" after clarification.
        if (overrides is not None and override_key in overrides
                and not reference.defer_clue_update):
            selected = overrides[override_key]
            if selected == NEW_PERSON:
                result = await self._create(
                    reference, normalized_name, exists_from, story_id
                )
                if result.resolved:
                    # Repeated references in this message reuse the one new Person.
                    overrides[override_key] = result.person_id
            else:
                candidate = await self._store.get_person(
                    selected, **_story_kwargs(story_id, self._store.get_person)
                )
                if candidate is None:
                    result = PersonResolution(
                        status=ResolutionStatus.NO_MATCH,
                        reason="Selected Person no longer exists",
                    )
                else:
                    result = await self._match(
                        candidate, _without_conflicting_clues(candidate, reference),
                        story_id,
                    )
            if reference.reference_key and result.resolved:
                references[reference.reference_key] = (
                    self._reference_name(normalized_name), result,
                )
            return result

        cache_key = (
            reference.reference_key or "",
            reference.person_id,
            normalized_name.lower() if normalized_name else None,
            reference.sex.value,
            tuple(sorted(reference.parent_ids)),
            tuple(sorted(reference.spouse_ids)),
            tuple(sorted(reference.sibling_ids)),
            tuple(sorted(reference.child_ids)),
            tuple(sorted(reference.younger_sibling_ids)),
            tuple(sorted(reference.older_sibling_ids)),
            reference.birth_order,
            reference.sibling_position,
            reference.sex_position,
            tuple(sorted(reference.attributes)),
            reference.is_placeholder,
            reference.defer_clue_update,
            confirmed_new,
        )
        cached = cache.get(cache_key)
        if cached:
            return cached

        if reference.person_id:
            candidate = await self._store.get_person(
                reference.person_id,
                **_story_kwargs(story_id, self._store.get_person)
            )
            if candidate is None:
                result = PersonResolution(
                    status=ResolutionStatus.NO_MATCH,
                    reason="The supplied existing Person reference no longer exists",
                )
            elif not self._clues_compatible(
                candidate, reference, require_relationships=False
            ):
                result = PersonResolution(
                    status=ResolutionStatus.CONFLICT,
                    candidate_ids=(reference.person_id,),
                    reason="Existing Person reference conflicts with known identity clues",
                )
            else:
                result = await self._match(candidate, reference, story_id)
            cache[cache_key] = result
            if reference.reference_key and result.resolved:
                references[reference.reference_key] = (
                    self._reference_name(normalized_name), result
                )
            return result

        if confirmed_new:
            result = await self._create(
                reference, normalized_name, exists_from, story_id
            )
            cache[cache_key] = result
            if reference.reference_key:
                references[reference.reference_key] = (
                    self._reference_name(normalized_name), result
                )
            return result

        named_candidates: list[dict] = []
        if normalized_name:
            named_candidates = await self._store.find_person_candidates(
                normalized_name,
                **_story_kwargs(story_id, self._store.find_person_candidates)
            )
            compatible = [
                candidate
                for candidate in named_candidates
                if self._clues_compatible(
                    candidate, reference, require_relationships=False
                )
            ]
            if len(compatible) > 1 and reference.parent_ids:
                parent_matches = [
                    candidate
                    for candidate in compatible
                    if set(reference.parent_ids).issubset(
                        set(candidate.get("parent_ids") or [])
                    )
                ]
                if parent_matches:
                    compatible = parent_matches
            if len(compatible) == 1:
                result = await self._match(compatible[0], reference, story_id)
                cache[cache_key] = result
                if reference.reference_key:
                    references[reference.reference_key] = (
                        self._reference_name(normalized_name), result
                    )
                return result
            if len(compatible) > 1:
                result = self._ambiguous(
                    compatible, "Multiple Persons match this name and its clues"
                )
                cache[cache_key] = result
                return result

        unnamed_candidates: list[dict] = []
        if any((
            reference.parent_ids,
            reference.spouse_ids,
            reference.sibling_ids,
            reference.child_ids,
            reference.younger_sibling_ids,
            reference.older_sibling_ids,
        )):
            unnamed_candidates = await self._store.find_unnamed_person_candidates(
                list(reference.parent_ids), reference.sex, reference.birth_order,
                list(reference.spouse_ids), list(reference.sibling_ids),
                list(reference.child_ids), reference.sibling_position,
                reference.sex_position, [], [],
                **_story_kwargs(
                    story_id, self._store.find_unnamed_person_candidates
                ),
            )
            unnamed_candidates = [
                candidate for candidate in unnamed_candidates
                if self._clues_compatible(candidate, reference)
                and self._pairwise_compatible(candidate, reference)
            ]
            unnamed_candidates = self._prefer_pairwise_order(
                unnamed_candidates, reference
            )
            unnamed_candidates = self._prefer_order_evidence(
                unnamed_candidates, reference
            )
            if len(unnamed_candidates) == 1:
                result = await self._match(
                    unnamed_candidates[0], reference, story_id
                )
                cache[cache_key] = result
                if reference.reference_key:
                    references[reference.reference_key] = (
                        self._reference_name(normalized_name), result
                    )
                return result
            if len(unnamed_candidates) > 1:
                # A new clue can distinguish one member of a completely
                # evidence-identical unnamed group. Naming is excluded: "one
                # daughter is Emma" still needs clarification when daughters
                # cannot otherwise be told apart.
                if normalized_name is None and self._may_allocate_new_clue(
                    unnamed_candidates, reference
                ):
                    # These nodes are evidence-isomorphic: no known fact can
                    # distinguish their UUIDs yet. Choose a stable backend key
                    # explicitly so resolution never depends on query order.
                    selected = min(
                        unnamed_candidates,
                        key=lambda candidate: candidate["person_id"],
                    )
                    result = await self._match(selected, reference, story_id)
                else:
                    result = self._ambiguous(
                        unnamed_candidates,
                        "Multiple unnamed Persons match the supplied family clues",
                    )
                cache[cache_key] = result
                return result

        if named_candidates:
            result = PersonResolution(
                status=ResolutionStatus.CONFLICT,
                candidate_ids=self._candidate_ids(named_candidates),
                reason="Named candidates exist but conflict with known identity clues",
            )
        elif allow_create:
            result = await self._create(
                reference, normalized_name, exists_from, story_id
            )
        else:
            result = PersonResolution(
                status=ResolutionStatus.NO_MATCH,
                reason="No matching candidate; creation was not confirmed",
            )

        cache[cache_key] = result
        if reference.reference_key and result.resolved:
            references[reference.reference_key] = (
                self._reference_name(normalized_name), result
            )
        return result

    async def _create(
        self,
        reference: PersonReference,
        normalized_name: str | None,
        exists_from: int | None,
        story_id: str,
    ) -> PersonResolution:
        person_id = str(self._uuid_factory())
        await self._store.add_character(
            Character(
                person_id=person_id,
                name=normalized_name,
                sex=reference.sex,
                is_placeholder=reference.is_placeholder or normalized_name is None,
                birth_order=reference.birth_order,
                sibling_position=reference.sibling_position,
                sex_position=reference.sex_position,
                exists_from=exists_from,
            ),
            **_story_kwargs(story_id, self._store.add_character),
        )
        return PersonResolution(
            status=ResolutionStatus.CREATED,
            person_id=person_id,
            matched_placeholder=reference.is_placeholder or normalized_name is None,
        )

    async def _match(
        self, candidate: dict, reference: PersonReference, story_id: str
    ) -> PersonResolution:
        person_id = candidate.get("person_id")
        if not person_id:
            return PersonResolution(
                status=ResolutionStatus.CONFLICT,
                reason="Candidate has no person_id; run the Person ID migration",
            )
        if not reference.defer_clue_update:
            update = await self._store.update_person_clues(
                person_id, reference.sex, reference.birth_order,
                reference.sibling_position, reference.sex_position,
                **_story_kwargs(story_id, self._store.update_person_clues),
            )
            if any(update.get(key) for key in (
                "sex_conflict", "birth_order_conflict",
                "sibling_position_conflict", "sex_position_conflict",
            )):
                return PersonResolution(
                    status=ResolutionStatus.CONFLICT,
                    candidate_ids=(person_id,),
                    reason="Known identity clues conflict and were not overwritten",
                )
        return PersonResolution(
            status=ResolutionStatus.MATCHED,
            person_id=person_id,
            candidate_ids=(person_id,),
            matched_placeholder=bool(candidate.get("placeholder"))
            or candidate.get("name") is None,
        )

    @classmethod
    def _may_allocate_new_clue(
        cls, candidates: list[dict], reference: PersonReference
    ) -> bool:
        has_new_clue = any((
            reference.sex is not Sex.UNKNOWN,
            reference.birth_order is not None,
            reference.sibling_position is not None,
            reference.sex_position is not None,
            bool(reference.younger_sibling_ids),
            bool(reference.older_sibling_ids),
        ))
        if not has_new_clue:
            return False
        evidence_keys = (
            "name", "sex", "birth_order", "sibling_position", "sex_position",
            "parent_ids", "spouse_ids", "sibling_ids", "child_ids", "attributes",
            "younger_sibling_ids", "older_sibling_ids",
        )
        signatures = {
            tuple(cls._stable_value(candidate.get(key)) for key in evidence_keys)
            for candidate in candidates
        }
        return len(signatures) == 1

    @staticmethod
    def _prefer_order_evidence(
        candidates: list[dict], reference: PersonReference
    ) -> list[dict]:
        """Narrow with positive order evidence without treating null as proof."""
        for clue_field, expected in (
            ("sibling_position", reference.sibling_position),
            ("sex_position", reference.sex_position),
        ):
            if expected is None:
                continue
            exact = [
                candidate for candidate in candidates
                if candidate.get(clue_field) == expected.value
            ]
            if exact:
                candidates = exact
        if (
            reference.sex_position
            in {RelativeOrder.ELDEST, RelativeOrder.YOUNGEST, RelativeOrder.ONLY}
            and reference.sex is not Sex.UNKNOWN
        ):
            aligned = [
                candidate for candidate in candidates
                if candidate.get("sibling_position")
                == reference.sex_position.value
                and candidate.get("sex") == reference.sex.value
            ]
            if aligned:
                candidates = aligned
        requested_position = reference.sex_position or reference.sibling_position
        known_orders = [
            candidate.get("birth_order") for candidate in candidates
        ]
        if (
            requested_position in {RelativeOrder.ELDEST, RelativeOrder.YOUNGEST}
            and known_orders
            and all(order is not None for order in known_orders)
        ):
            selected_order = (
                min(known_orders)
                if requested_position is RelativeOrder.ELDEST
                else max(known_orders)
            )
            candidates = [
                candidate for candidate in candidates
                if candidate.get("birth_order") == selected_order
            ]
        return candidates

    @staticmethod
    def _pairwise_compatible(candidate: dict, reference: PersonReference) -> bool:
        return not (
            set(reference.younger_sibling_ids)
            & set(candidate.get("older_sibling_ids") or [])
            or set(reference.older_sibling_ids)
            & set(candidate.get("younger_sibling_ids") or [])
        )

    @staticmethod
    def _prefer_pairwise_order(
        candidates: list[dict], reference: PersonReference
    ) -> list[dict]:
        exact = [
            candidate for candidate in candidates
            if set(reference.younger_sibling_ids).issubset(
                set(candidate.get("younger_sibling_ids") or [])
            )
            and set(reference.older_sibling_ids).issubset(
                set(candidate.get("older_sibling_ids") or [])
            )
        ]
        return exact or candidates

    @staticmethod
    def _stable_value(value):
        if isinstance(value, dict):
            return tuple(sorted(value.items()))
        if isinstance(value, list):
            return tuple(sorted(str(item) for item in value))
        return value

    @staticmethod
    def _normalize_name(name: str | None) -> str | None:
        return canonical_name(name)

    @staticmethod
    def _reference_name(name: str | None) -> str | None:
        return name.casefold() if name is not None else None

    @staticmethod
    def _candidate_ids(candidates: list[dict]) -> tuple[str, ...]:
        return tuple(
            candidate["person_id"]
            for candidate in candidates
            if candidate.get("person_id")
        )

    @classmethod
    def _ambiguous(
        cls, candidates: list[dict], reason: str
    ) -> PersonResolution:
        return PersonResolution(
            status=ResolutionStatus.AMBIGUOUS,
            candidate_ids=cls._candidate_ids(candidates),
            reason=reason,
        )

    @staticmethod
    def _clues_compatible(
        candidate: dict,
        reference: PersonReference,
        *,
        require_relationships: bool = True,
    ) -> bool:
        try:
            candidate_sex = Sex(candidate.get("sex") or Sex.UNKNOWN.value)
        except ValueError:
            # Legacy/non-enum values are not trusted as resolver evidence. The
            # ID-based update query will still report them as a conflict rather
            # than silently replacing them.
            candidate_sex = Sex.UNKNOWN
        if (
            reference.sex is not Sex.UNKNOWN
            and candidate_sex is not Sex.UNKNOWN
            and candidate_sex is not reference.sex
        ):
            return False

        candidate_order = candidate.get("birth_order")
        if (
            reference.birth_order is not None
            and candidate_order is not None
            and candidate_order != reference.birth_order
        ):
            return False

        for clue_field, expected in (
            ("sibling_position", reference.sibling_position),
            ("sex_position", reference.sex_position),
        ):
            known = candidate.get(clue_field)
            if expected is not None and known is not None and known != expected.value:
                return False

        if require_relationships:
            for field, expected in (
                ("parent_ids", reference.parent_ids),
                ("spouse_ids", reference.spouse_ids),
                ("sibling_ids", reference.sibling_ids),
                ("child_ids", reference.child_ids),
            ):
                if expected and not set(expected).issubset(
                    set(candidate.get(field) or [])
                ):
                    return False

        attributes = candidate.get("attributes") or {}
        return not any(
            attributes.get(key) not in {None, value}
            for key, value in reference.attributes
        )


class PersonResolverSession:
    """Per-request cache and message-local reference map."""

    def __init__(
        self, resolver: PersonResolver, story_id: str = "default",
        overrides: dict[str, str] | None = None,
    ) -> None:
        self._resolver = resolver
        self.story_id = story_id
        self._cache: dict[tuple, PersonResolution] = {}
        self._references: dict[
            str, tuple[str | None, PersonResolution]
        ] = {}
        self.overrides = {
            name_key(name): value
            for name, value in (overrides or {}).items()
            if name_key(name)
        }

    async def resolve(
        self,
        reference: PersonReference,
        *,
        allow_create: bool = False,
        confirmed_new: bool = False,
        exists_from: int | None = None,
    ) -> PersonResolution:
        return await self._resolver._resolve(
            self._cache,
            self._references,
            reference,
            allow_create=allow_create,
            confirmed_new=confirmed_new,
            exists_from=exists_from,
            story_id=self.story_id,
            overrides=self.overrides,
        )

    def allocate_person_id(self) -> str:
        """Allocate a backend UUID for an atomic batch creation."""
        return str(self._resolver._uuid_factory())
