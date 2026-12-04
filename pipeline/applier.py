"""Resolve extracted references to Person IDs, then mutate the graph."""

import re
import inspect
from itertools import permutations
from uuid import UUID, uuid4
from typing import NamedTuple

from graph.attribute_versions import (
    AttributeAmbiguityError, AttributeMutationError, cardinality_for_key
)
from graph.relationship_versions import (
    RelationshipAmbiguityError,
    RelationshipMutationError,
)
from graph.resolver import (
    PersonReference,
    PersonResolution,
    PersonResolver,
    ResolutionStatus,
)
from graph.store import GraphStore
from graph.temporal import TimelineManager
from models.application import GraphApplyResult, GraphOperation, IdentityQuestion
from models.character import CharacterAttribute, canonical_name, name_key
from models.enums import (
    AttributeOperation,
    FamilyRelation,
    PairwiseOrder,
    RelationshipOperation,
    RelativeOrder,
    Sex,
)
from models.extraction import (
    AttributeExtractionResult,
    ExtractedChildReference,
    ExtractedPersonEnrichment,
    FamilyExtractionResult,
    SocialExtractionResult,
    is_family_relationship_attribute_key,
)
from models.relationship import FamilyEdge, SocialEdge

def _story_kwargs(story_id: str, method=None) -> dict[str, str]:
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


class GraphApplier:
    """Apply extraction output after backend identity resolution."""

    def __init__(self, store: GraphStore, timeline: TimelineManager, resolver=None):
        self._store = store
        self._timeline = timeline
        self._resolver = resolver or PersonResolver(store)
        self._last_result = GraphApplyResult()

    @property
    def resolution_issues(self) -> list[dict]:
        """Backward-compatible view of skipped and ambiguous operations."""
        return [
            {**operation.model_dump(), "status": "ambiguous"}
            for operation in self._last_result.ambiguous
        ] + [
            {**operation.model_dump(), "status": "skipped"}
            for operation in self._last_result.skipped
        ]

    def _fact_mutation_order(self, temporal_order: int | None) -> int:
        """Choose a safe legacy fact boundary for a graph mutation.

        The orchestrator supplies the integer reserved for ordinary forward
        progression. Direct callers retain the old cursor-based behavior, but
        an explicitly inserted event remains read-only for these legacy
        Person/relationship writes and must not be silently mapped to its
        predecessor snapshot. AttributeVersion writes bypass this integer API.
        """
        if temporal_order is not None:
            return temporal_order
        require_supported = getattr(
            self._timeline, "require_active_fact_mutation_support", None
        )
        if require_supported is not None:
            return require_supported()
        return self._timeline.active_event_order

    async def apply_all(
        self,
        family: FamilyExtractionResult,
        attributes: AttributeExtractionResult,
        social: SocialExtractionResult,
        *,
        message: str = "",
        story_id: str = "default",
        temporal_order: int | None = None,
        temporal_event_id: str | None = None,
        historical_attribute_only: bool = False,
        identity_overrides: dict[str, str] | None = None,
    ) -> GraphApplyResult:
        result = GraphApplyResult()
        unsupported_version_store = (
            historical_attribute_only
            and (family.relationships or social.relationships)
            and not hasattr(self._store, "mutate_relationship_version")
        )
        if historical_attribute_only and (unsupported_version_store or any((
            family.person_enrichments,
            family.child_counts,
            family.child_namings,
            family.renames,
            family.equivalences,
        ))):
            result.skipped.append(GraphOperation(
                kind="historical_non_attribute",
                description="Unsupported historical graph mutation",
                reason=(
                    "Historical events support AttributeVersion and "
                    "RelationshipVersion writes, not Person identity mutations"
                ),
            ))
            self._last_result = result
            return result
        async with self._resolver.session(
            story_id, overrides=identity_overrides
        ) as session:
            await self._apply_family(
                family, session, result, message, temporal_order,
                story_id, temporal_event_id, historical_attribute_only,
            )
            await self._apply_attributes(
                _without_relationship_backed_marital_status(family, attributes),
                session, result, message, temporal_order,
                story_id, temporal_event_id, historical_attribute_only,
            )
            await self._apply_social(
                social, session, result, message, temporal_order,
                story_id, temporal_event_id, historical_attribute_only,
            )
        self._last_result = result
        return result

    async def apply_family(
        self, result: FamilyExtractionResult, *, message: str = "", story_id="default",
        temporal_order: int | None = None,
        identity_overrides: dict[str, str] | None = None,
    ) -> GraphApplyResult:
        applied = GraphApplyResult()
        async with self._resolver.session(
            story_id, overrides=identity_overrides
        ) as session:
            await self._apply_family(
                result, session, applied, message, temporal_order, story_id
            )
        self._last_result = applied
        return applied

    async def apply_attributes(
        self, result: AttributeExtractionResult, *, message: str = "", story_id="default",
        temporal_order: int | None = None,
        temporal_event_id: str | None = None,
        historical_attribute_only: bool = False,
        identity_overrides: dict[str, str] | None = None,
    ) -> GraphApplyResult:
        applied = GraphApplyResult()
        async with self._resolver.session(story_id) as session:
            await self._apply_attributes(
                result, session, applied, message, temporal_order,
                story_id, temporal_event_id, historical_attribute_only,
            )
        self._last_result = applied
        return applied

    async def apply_social(
        self, result: SocialExtractionResult, *, message: str = "", story_id="default",
        temporal_order: int | None = None,
    ) -> GraphApplyResult:
        applied = GraphApplyResult()
        async with self._resolver.session(story_id) as session:
            await self._apply_social(
                result, session, applied, message, temporal_order, story_id
            )
        self._last_result = applied
        return applied

    async def preflight_identities(
        self, family: FamilyExtractionResult,
        attributes: AttributeExtractionResult | None = None,
        social: SocialExtractionResult | None = None,
        *, message: str = "", story_id: str = "default",
        identity_overrides: dict[str, str] | None = None,
        contradiction=None,
    ) -> IdentityQuestion | None:
        """Read-only identity check; no Person or relationship writes yet."""
        attributes = attributes or AttributeExtractionResult()
        social = social or SocialExtractionResult()
        answered = {name_key(name) for name in (identity_overrides or {})}
        contradiction_key = (
            name_key(contradiction.subject)
            if contradiction is not None and contradiction.has_conflict else None
        )
        mentions_by_name: dict[str, list[_Mention]] = {}
        for mention in _identity_mentions(family, attributes, social):
            key = name_key(mention.name)
            if not key or key in answered:
                continue
            mentions_by_name.setdefault(key, []).append(mention)

        for key, mentions in mentions_by_name.items():
            name = canonical_name(mentions[0].name)
            if any(
                _confirmed_distinct(
                    m.is_distinct, m.reference_id, m.evidence, message, name
                ) for m in mentions
            ):
                continue
            method = self._store.find_person_candidates
            exact = await method(name, **_story_kwargs(story_id, method))
            referenced: dict[str, dict] = {}
            referenced_by_ref: dict[str, dict] = {}
            for mention in mentions:
                if not mention.existing_ref:
                    continue
                try:
                    person_id = _existing_person_id(mention.existing_ref)
                except (TypeError, ValueError):
                    continue
                if person_id in referenced:
                    continue
                get_person = self._store.get_person
                person = await get_person(
                    person_id, **_story_kwargs(story_id, get_person)
                )
                if person is not None:
                    referenced[person_id] = person
                    referenced_by_ref[mention.existing_ref] = person
            if referenced:
                by_id = {
                    candidate.get("person_id"): candidate for candidate in exact
                    if candidate.get("person_id")
                }
                by_id.update(referenced)
                exact = list(by_id.values())
            if exact:
                ids = tuple(
                    candidate["person_id"] for candidate in exact
                    if candidate.get("person_id")
                )
                if contradiction_key == key and any(m.family for m in mentions):
                    return IdentityQuestion(
                        kind="family_contradiction", name=name,
                        candidate_ids=ids,
                        existing_statement=contradiction.existing_statement,
                        new_statement=contradiction.new_statement,
                    )
                conflicting_mention = next((
                    mention for mention in mentions
                    if not any(
                        PersonResolver._clues_compatible(
                            candidate, mention.reference,
                            require_relationships=False,
                        )
                        for candidate in (
                            [referenced_by_ref[mention.existing_ref]]
                            if mention.existing_ref in referenced_by_ref
                            else exact
                        )
                    )
                ), None)
                if conflicting_mention is not None:
                    return IdentityQuestion(
                        kind="same_name_conflict", name=name,
                        candidate_ids=ids,
                        new_details=_describe_clues(conflicting_mention.reference),
                    )
                continue
            find_partial = getattr(self._store, "find_partial_name_candidates", None)
            if find_partial is not None:
                partial = await find_partial(
                    name, **_story_kwargs(story_id, find_partial)
                )
                ids = tuple(
                    candidate["person_id"] for candidate in partial
                    if candidate.get("person_id")
                )
                if ids:
                    return IdentityQuestion(
                        kind="partial_name", name=name, candidate_ids=ids
                    )
        return None

    async def _apply_family(
        self, extracted, session, result, message, temporal_order=None,
        story_id="default", temporal_event_id=None, historical_version_only=False,
    ):
        order = (
            self._timeline.active_event_order
            if historical_version_only and temporal_order is None
            else self._fact_mutation_order(temporal_order)
        )
        for rel in extracted.relationships:
            p1_parents: tuple[str, ...] = ()
            p2_parents: tuple[str, ...] = ()
            if rel.person1 is None or rel.person2 is None:
                p1, p2 = await self._resolve_family_with_unnamed(
                    rel, order, session, result, message
                )
            elif rel.relation is FamilyRelation.PARENT_OF:
                p1 = await self._resolve_named(
                    session, result, rel.person1, rel.person1_sex, order,
                    rel.person1_reference_id, rel.person1_is_distinct,
                    rel.person1_distinct_evidence, message,
                    birth_order=rel.person1_birth_order,
                    sibling_position=rel.person1_sibling_position,
                    sex_position=rel.person1_sex_position,
                    existing_ref=rel.person1_existing_ref,
                    allow_identity_mutation=not historical_version_only,
                )
                p2_parents = (p1.person_id,) if p1.resolved else ()
                p2 = await self._resolve_named(
                    session, result, rel.person2, rel.person2_sex, order,
                    rel.person2_reference_id, rel.person2_is_distinct,
                    rel.person2_distinct_evidence, message, p2_parents,
                    birth_order=rel.person2_birth_order,
                    sibling_position=rel.person2_sibling_position,
                    sex_position=rel.person2_sex_position,
                    existing_ref=rel.person2_existing_ref,
                    allow_identity_mutation=not historical_version_only,
                )
            elif rel.relation is FamilyRelation.CHILD_OF:
                p2 = await self._resolve_named(
                    session, result, rel.person2, rel.person2_sex, order,
                    rel.person2_reference_id, rel.person2_is_distinct,
                    rel.person2_distinct_evidence, message,
                    birth_order=rel.person2_birth_order,
                    sibling_position=rel.person2_sibling_position,
                    sex_position=rel.person2_sex_position,
                    existing_ref=rel.person2_existing_ref,
                    allow_identity_mutation=not historical_version_only,
                )
                p1_parents = (p2.person_id,) if p2.resolved else ()
                p1 = await self._resolve_named(
                    session, result, rel.person1, rel.person1_sex, order,
                    rel.person1_reference_id, rel.person1_is_distinct,
                    rel.person1_distinct_evidence, message, p1_parents,
                    birth_order=rel.person1_birth_order,
                    sibling_position=rel.person1_sibling_position,
                    sex_position=rel.person1_sex_position,
                    existing_ref=rel.person1_existing_ref,
                    allow_identity_mutation=not historical_version_only,
                )
            else:
                p1 = await self._resolve_named(
                    session, result, rel.person1, rel.person1_sex, order,
                    rel.person1_reference_id, rel.person1_is_distinct,
                    rel.person1_distinct_evidence, message,
                    birth_order=rel.person1_birth_order,
                    sibling_position=rel.person1_sibling_position,
                    sex_position=rel.person1_sex_position,
                    existing_ref=rel.person1_existing_ref,
                    allow_identity_mutation=not historical_version_only,
                )
                relational_clues = {}
                if p1.resolved and rel.relation is FamilyRelation.SPOUSE_OF:
                    relational_clues["spouse_ids"] = (p1.person_id,)
                elif p1.resolved and rel.relation is FamilyRelation.SIBLING_OF:
                    relational_clues["sibling_ids"] = (p1.person_id,)
                p2 = await self._resolve_named(
                    session, result, rel.person2, rel.person2_sex, order,
                    rel.person2_reference_id, rel.person2_is_distinct,
                    rel.person2_distinct_evidence, message,
                    birth_order=rel.person2_birth_order,
                    sibling_position=rel.person2_sibling_position,
                    sex_position=rel.person2_sex_position,
                    existing_ref=rel.person2_existing_ref,
                    allow_identity_mutation=not historical_version_only,
                    **relational_clues,
                )
            if not p1.resolved or not p2.resolved:
                continue
            mutation = None
            if hasattr(self._store, "mutate_relationship_version"):
                existing_event_id = temporal_event_id or result.timeline_event_id
                if existing_event_id is None and rel.operation is RelationshipOperation.CORRECT:
                    existing_event_id = getattr(self._timeline, "active_event_id", None)
                append_event_id = str(uuid4()) if existing_event_id is None else None
                try:
                    mutation = await self._store.mutate_relationship_version(
                        p1.person_id, story_id=story_id,
                        target_ref=p2.person_id, target_kind="person",
                        relation_type=rel.relation.value,
                        relation_category="family", operation=rel.operation,
                        event_id=existing_event_id, append_event_id=append_event_id,
                        event_description=(
                            f"{rel.person1 or 'Character'} {rel.operation.value} "
                            f"{rel.relation.value} {rel.person2 or 'character'}"
                        ),
                        trigger_utterance=message,
                        expected_fact_order=(order if append_event_id else None),
                        target_relationship_id=_strip_relationship_reference(
                            rel.target_relationship_id
                        ),
                        previous_relationship_id=_strip_relationship_reference(
                            rel.previous_relationship_id
                        ),
                        corrected_valid_from_event_id=_strip_event_reference(
                            rel.corrected_valid_from_event_id
                        ),
                        corrected_valid_to_event_id=_strip_event_reference(
                            rel.corrected_valid_to_event_id
                        ), clear_valid_to=rel.clear_valid_to,
                    )
                except RelationshipAmbiguityError as exc:
                    result.ambiguous.append(GraphOperation(
                        kind="relationship_correction", description="Ambiguous family relationship mutation",
                        reason=str(exc), person_ids=[p1.person_id, p2.person_id],
                    ))
                    continue
                except RelationshipMutationError as exc:
                    result.skipped.append(GraphOperation(
                        kind="relationship_version", description="Rejected family relationship mutation",
                        reason=str(exc), person_ids=[p1.person_id, p2.person_id],
                    ))
                    continue
                if mutation["idempotent"]:
                    result.applied.append(GraphOperation(
                        kind="family_relationship_existing",
                        description=(
                            f"{rel.person1 or 'An unnamed person'} is already "
                            f"{rel.relation.value} "
                            f"{rel.person2 or 'an unnamed person'}"
                        ),
                        person_ids=[p1.person_id, p2.person_id],
                        details={
                            "relationship_id": mutation["version"]["relationship_id"],
                            "operation": rel.operation.value,
                            "idempotent": True,
                            "generation_difference": rel.generation_difference,
                        },
                    ))
                    continue
                result.timeline_event_id = (
                    mutation["event"]["event_id"] if mutation["event_created"]
                    else existing_event_id
                )
                result.timeline_event_created |= mutation["event_created"]
                if mutation["event_created"] and hasattr(self._timeline, "reload_state"):
                    await self._timeline.reload_state()
            else:
                await self._store.add_family_edge(FamilyEdge(
                    source_id=p1.person_id, target_id=p2.person_id,
                    relation=rel.relation, valid_from=order,
                ), **_story_kwargs(story_id, self._store.add_family_edge))
            result.applied.append(GraphOperation(
                kind="family_relationship",
                description=(
                    f"{rel.person1 or 'An unnamed person'} is "
                    f"{rel.relation.value} {rel.person2 or 'an unnamed person'}"
                ),
                person_ids=[p1.person_id, p2.person_id],
                details=({"relationship_id": mutation["version"]["relationship_id"],
                          "operation": rel.operation.value,
                          "generation_difference": rel.generation_difference}
                         if mutation else {
                             "generation_difference": rel.generation_difference
                         }),
            ))

        for enrichment in extracted.person_enrichments:
            await self._apply_enrichment(
                enrichment, order, session, result, message, story_id
            )

        for group_index, group in enumerate(extracted.child_counts):
            parent_ids = []
            for index, parent_name in enumerate(group.parents):
                reference_id = (
                    group.parent_reference_ids[index]
                    if index < len(group.parent_reference_ids) else None
                )
                parent = await self._resolve_named(
                    session, result, parent_name, Sex.UNKNOWN, order,
                    reference_id, False, None, message,
                )
                if not parent.resolved:
                    parent_ids = []
                    break
                parent_ids.append(parent.person_id)
            if not parent_ids or group.count < 0:
                continue
            await self._reconcile_child_group(
                group, group_index, parent_ids, order, session, result,
                message=message, story_id=story_id,
            )

        for naming in extracted.child_namings:
            parent = await self._resolve_named(
                session, result, naming.parent, Sex.UNKNOWN, order,
                naming.parent_reference_id, False, None, message,
            )
            if not parent.resolved:
                continue
            try:
                existing_person_id = _existing_person_id(
                    naming.existing_person_ref
                )
            except ValueError as exc:
                invalid = PersonResolution(
                    status=ResolutionStatus.CONFLICT, reason=str(exc)
                )
                self._issue(result, naming.child_name, invalid, "child_naming")
                continue
            child_ref = PersonReference(
                name=naming.child_name, sex=naming.sex,
                parent_ids=(parent.person_id,), birth_order=naming.birth_order,
                sibling_position=naming.sibling_position,
                sex_position=naming.sex_position,
                person_id=existing_person_id,
                reference_key=(
                    f"child:{parent.person_id}:{naming.child_name.lower()}"
                ),
                defer_clue_update=True,
            )
            child = await session.resolve(child_ref, exists_from=order)
            if not child.resolved:
                self._issue(result, naming.child_name, child, "child_naming")
                if child.status is ResolutionStatus.AMBIGUOUS:
                    result.ambiguous[-1].details = {
                        "parent_id": parent.person_id,
                        "new_name": naming.child_name,
                        "sex": naming.sex.value,
                        "birth_order": naming.birth_order,
                        "sibling_position": naming.sibling_position.value if naming.sibling_position else None,
                        "sex_position": naming.sex_position.value if naming.sex_position else None,
                    }
                    result.ambiguous[-1].description = f"Name {naming.parent}'s child {naming.child_name}"
                continue
            if child.matched_placeholder:
                await self._store.assign_person_name_and_clues(
                    child.person_id, naming.child_name, naming.sex,
                    naming.birth_order, naming.sibling_position,
                    naming.sex_position,
                    **_story_kwargs(
                        story_id, self._store.assign_person_name_and_clues
                    ),
                )
            await self._store.add_family_edge(FamilyEdge(
                source_id=parent.person_id, target_id=child.person_id,
                relation=FamilyRelation.PARENT_OF, valid_from=order,
            ), **_story_kwargs(story_id, self._store.add_family_edge))
            result.applied.append(GraphOperation(
                kind="child_naming",
                description=f"{naming.parent}'s child named {naming.child_name}",
                person_ids=[parent.person_id, child.person_id],
            ))

        for rename in extracted.renames:
            person = await session.resolve(PersonReference(
                name=rename.existing_name, sex=rename.sex,
                reference_key=rename.existing_reference_id,
            ))
            if not person.resolved:
                self._issue(result, rename.existing_name, person, "rename")
                if person.status is ResolutionStatus.AMBIGUOUS:
                    result.ambiguous[-1].details = {"new_name": rename.new_name}
                    result.ambiguous[-1].description = (
                        f"Rename {rename.existing_name} to {rename.new_name}"
                    )
                continue
            await self._store.rename_person(
                person.person_id, rename.new_name,
                **_story_kwargs(story_id, self._store.rename_person)
            )
            result.applied.append(GraphOperation(
                kind="rename",
                description=f"{rename.existing_name} is now called {rename.new_name}",
                person_ids=[person.person_id],
            ))

        for equivalence in extracted.equivalences:
            first = await self._resolve_named(
                session, result, equivalence.person1, Sex.UNKNOWN, order,
                equivalence.person1_reference_id, False, None, message,
                existing_ref=equivalence.person1_existing_ref,
            )
            second = await self._resolve_named(
                session, result, equivalence.person2, Sex.UNKNOWN, order,
                equivalence.person2_reference_id, False, None, message,
                existing_ref=equivalence.person2_existing_ref,
            )
            if first.resolved and second.resolved and first.person_id != second.person_id:
                result.merge_proposals.append(GraphOperation(
                    kind="person_equivalence",
                    description="Two Person records may represent one individual",
                    person_ids=[first.person_id, second.person_id],
                    reason=equivalence.evidence,
                ))

    async def _reconcile_child_group(
        self, group, group_index, parent_ids, order, session, result, *,
        message="", story_id="default",
    ):
        existing = await self._store.find_child_candidates(
            parent_ids,
            **_story_kwargs(story_id, self._store.find_child_candidates)
        )
        if len(parent_ids) > 1:
            any_parent = await self._store.find_child_candidates_for_any_parent(
                parent_ids,
                **_story_kwargs(
                    story_id, self._store.find_child_candidates_for_any_parent
                )
            )
            extra = [
                person for person in any_parent
                if person["person_id"] not in {item["person_id"] for item in existing}
            ]
            if not existing and extra:
                groups = {
                    tuple(sorted(
                        parent_id for parent_id in person.get("parent_ids", [])
                        if parent_id in parent_ids
                    ))
                    for person in extra
                }
                nonempty_groups = {group_ids for group_ids in groups if group_ids}
                if len(nonempty_groups) == 1:
                    existing = extra
                else:
                    result.merge_proposals.append(GraphOperation(
                        kind="child_group_equivalence",
                        reference=" & ".join(group.parents),
                        description="Existing child groups may represent the same family",
                        candidate_ids=[person["person_id"] for person in extra],
                        reason=(
                            "Multiple parent-specific child groups require explicit "
                            "equivalence evidence before consolidation"
                        ),
                    ))
                    return
            elif existing and extra:
                result.ambiguous.append(GraphOperation(
                    kind="child_group", reference=" & ".join(group.parents),
                    description="Child group was not changed",
                    candidate_ids=[person["person_id"] for person in any_parent],
                    reason=(
                        "Shared and parent-specific child records coexist; "
                        "reconciliation is not uniquely determined"
                    ),
                ))
                return
        if len(group.children) > group.count or len(existing) > group.count:
            result.ambiguous.append(GraphOperation(
                kind="child_group", reference=" & ".join(group.parents),
                description="Child group was not changed",
                reason="Extracted count conflicts with existing or described children",
            ))
            return
        clues = list(group.children) + [
            ExtractedChildReference() for _ in range(group.count - len(group.children))
        ]
        outcomes: dict[tuple, tuple[tuple[int, ...], tuple[int, ...]]] = {}
        for assignment in permutations(range(group.count), len(existing)):
            if not all(_child_compatible(person, clues[index])
                       for person, index in zip(existing, assignment)):
                continue
            remaining = tuple(i for i in range(group.count) if i not in assignment)
            signature = (
                tuple(sorted((person["person_id"], _clue_signature(clues[index]))
                             for person, index in zip(existing, assignment))),
                tuple(sorted(_clue_signature(clues[index]) for index in remaining)),
            )
            outcomes.setdefault(signature, (assignment, remaining))
        if not outcomes:
            result.skipped.append(GraphOperation(
                kind="child_group", reference=" & ".join(group.parents),
                description="Child group was not changed",
                reason="No existing-child assignment is compatible with the descriptors",
            ))
            return
        if len(outcomes) > 1 and not _outcomes_only_exchange_indistinguishable(
            existing, outcomes
        ):
            result.ambiguous.append(GraphOperation(
                kind="child_group", reference=" & ".join(group.parents),
                description="Child group was not changed",
                reason="Multiple child-to-descriptor assignments remain possible",
                candidate_ids=[person["person_id"] for person in existing],
            ))
            return
        assignment, remaining = min(
            outcomes.values(), key=lambda outcome: outcome[0]
        )
        changed = False
        updates = []
        for person, clue_index in zip(existing, assignment):
            clue = clues[clue_index]
            old_sex = person.get("sex") or Sex.UNKNOWN.value
            old_order = person.get("birth_order")
            updates.append(_child_row(person["person_id"], clue))
            changed = changed or (
                old_sex == Sex.UNKNOWN.value and clue.sex is not Sex.UNKNOWN
            ) or (old_order is None and clue.birth_order is not None)
        new_ids = []
        creations = []
        for clue_index in remaining:
            clue = clues[clue_index]
            person_id = session.allocate_person_id()
            creations.append(_child_row(person_id, clue))
            new_ids.append(person_id)
        versioned_mutation = None
        if updates or creations:
            if (
                hasattr(self._store, "reconcile_child_group_versioned")
                and hasattr(self._timeline, "next_append_fact_order")
                and hasattr(self._timeline, "reload_state")
            ):
                versioned_mutation = await self._store.reconcile_child_group_versioned(
                    parent_ids,
                    updates,
                    creations,
                    order,
                    story_id=story_id,
                    append_event_id=str(uuid4()),
                    event_description=(
                        f"{' & '.join(group.parents)} have {group.count} children"
                    ),
                    trigger_utterance=message,
                    expected_fact_order=order,
                )
                if versioned_mutation["event_created"]:
                    result.timeline_event_id = versioned_mutation["event"]["event_id"]
                    result.timeline_event_created = True
                    if hasattr(self._timeline, "reload_state"):
                        await self._timeline.reload_state()
            else:
                await self._store.reconcile_child_group(
                    parent_ids, updates, creations, order,
                    **_story_kwargs(story_id, self._store.reconcile_child_group)
                )
        changed = changed or any(
            set(parent_ids) - set(person.get("parent_ids") or [])
            for person in existing
        )
        versioned_changed = bool(
            versioned_mutation and not versioned_mutation["idempotent"]
        )
        if changed or new_ids or versioned_changed:
            result.applied.append(GraphOperation(
                kind="child_group",
                description=f"{' & '.join(group.parents)} have {group.count} children",
                person_ids=parent_ids + [
                    person["person_id"] for person in existing
                ] + new_ids,
                details=(
                    {
                        "relationship_ids": versioned_mutation["relationship_ids"],
                        "operation": "add",
                    }
                    if versioned_mutation else {}
                ),
            ))

    async def _resolve_family_with_unnamed(
        self, rel, order, session, result, message
    ):
        sides = [rel.person1, rel.person2]
        refs = [rel.person1_existing_ref, rel.person2_existing_ref]
        sexes = [rel.person1_sex, rel.person2_sex]
        local_refs = [rel.person1_reference_id, rel.person2_reference_id]
        orders = [rel.person1_birth_order, rel.person2_birth_order]
        sibling_positions = [
            rel.person1_sibling_position, rel.person2_sibling_position
        ]
        sex_positions = [rel.person1_sex_position, rel.person2_sex_position]
        resolved = [None, None]

        # Resolve a named/directly-referenced anchor first.
        for index in (0, 1):
            if sides[index] is not None or refs[index] is not None:
                resolved[index] = await self._resolve_named(
                    session, result, sides[index], sexes[index], order,
                    local_refs[index], False, None, message,
                    birth_order=orders[index],
                    sibling_position=sibling_positions[index],
                    sex_position=sex_positions[index],
                    existing_ref=refs[index],
                )
                if resolved[index].resolved:
                    break
        anchor_index = next(
            (index for index, value in enumerate(resolved)
             if value is not None and value.resolved),
            None,
        )
        if anchor_index is None:
            unresolved = PersonResolution(
                status=ResolutionStatus.AMBIGUOUS,
                reason="An unnamed relationship needs one uniquely resolved anchor",
            )
            self._issue(result, "unnamed family member", unresolved, "family_relationship")
            return unresolved, unresolved

        other = 1 - anchor_index
        if resolved[other] is None:
            evidence = {}
            anchor_id = resolved[anchor_index].person_id
            if rel.relation in {FamilyRelation.SPOUSE_OF}:
                evidence["spouse_ids"] = (anchor_id,)
            elif rel.relation in {FamilyRelation.SIBLING_OF}:
                evidence["sibling_ids"] = (anchor_id,)
            elif rel.relation is FamilyRelation.PARENT_OF:
                if other == 1:
                    evidence["parent_ids"] = (anchor_id,)
                else:
                    evidence["child_ids"] = (anchor_id,)
            elif rel.relation is FamilyRelation.CHILD_OF:
                if other == 0:
                    evidence["parent_ids"] = (anchor_id,)
                else:
                    evidence["child_ids"] = (anchor_id,)
            try:
                existing_person_id = _existing_person_id(refs[other])
            except ValueError as exc:
                invalid = PersonResolution(
                    status=ResolutionStatus.CONFLICT, reason=str(exc)
                )
                self._issue(
                    result, sides[other] or "unnamed family member",
                    invalid, "family_relationship",
                )
                resolved[other] = invalid
                return resolved[0], resolved[1]
            reference = PersonReference(
                name=sides[other],
                person_id=existing_person_id,
                sex=sexes[other],
                birth_order=orders[other],
                sibling_position=sibling_positions[other],
                sex_position=sex_positions[other],
                is_placeholder=sides[other] is None,
                reference_key=local_refs[other],
                **evidence,
            )
            resolved[other] = await session.resolve(reference, exists_from=order)
            if resolved[other].status is ResolutionStatus.NO_MATCH:
                resolved[other] = await session.resolve(
                    reference, confirmed_new=True, exists_from=order
                )
            if not resolved[other].resolved:
                self._issue(
                    result, sides[other] or "unnamed family member",
                    resolved[other], "family_relationship",
                )
        return resolved[0], resolved[1]

    async def _apply_attributes(
        self, extracted, session, result, message, temporal_order=None,
        story_id="default", temporal_event_id=None,
        historical_attribute_only=False,
    ):
        order = (
            self._timeline.active_event_order
            if historical_attribute_only and temporal_order is None
            else self._fact_mutation_order(temporal_order)
        )
        for attr in extracted.attributes:
            normalized_key = attr.key.strip().lower()
            if historical_attribute_only and normalized_key in {
                "sex", "gender", "nickname", "alias", "also called"
            }:
                self._issue(result, attr.person, PersonResolution(
                    status=ResolutionStatus.CONFLICT,
                    reason=(
                        "Historical Person-property and alias mutations are "
                        "not supported in Phase 2-B"
                    ),
                ), "attribute")
                continue
            sex = attr.sex
            if sex is Sex.UNKNOWN and normalized_key in {"sex", "gender"}:
                sex = _parse_sex(attr.value)
            person = await self._resolve_named(
                session, result, attr.person, sex, order,
                attr.person_reference_id, attr.person_is_distinct,
                attr.person_distinct_evidence, message,
                birth_order=attr.birth_order,
                sibling_position=attr.sibling_position,
                sex_position=attr.sex_position,
                existing_ref=attr.existing_person_ref,
                parent_names=attr.parent_names,
                parent_reference_ids=attr.parent_reference_ids,
                allow_identity_mutation=not historical_attribute_only,
            )
            if not person.resolved:
                continue
            if normalized_key in {"nickname", "alias", "also called"}:
                await self._store.add_person_alias(
                    person.person_id, attr.value,
                    **_story_kwargs(story_id, self._store.add_person_alias)
                )
            elif normalized_key not in {"sex", "gender"}:
                if hasattr(self._store, "mutate_attribute_version"):
                    existing_event_id = (
                        temporal_event_id or result.timeline_event_id
                    )
                    if (
                        existing_event_id is None
                        and attr.operation is AttributeOperation.CORRECT
                    ):
                        existing_event_id = getattr(
                            self._timeline, "active_event_id", None
                        )
                    append_event_id = (
                        str(uuid4()) if existing_event_id is None else None
                    )
                    target_fact_id = _strip_fact_reference(attr.target_fact_id)
                    corrected_from = _strip_event_reference(
                        attr.corrected_valid_from_event_id
                    )
                    corrected_to = _strip_event_reference(
                        attr.corrected_valid_to_event_id
                    )
                    try:
                        mutation = await self._store.mutate_attribute_version(
                            person.person_id,
                            story_id=story_id,
                            key=attr.key,
                            value=attr.value,
                            operation=attr.operation,
                            event_id=existing_event_id,
                            append_event_id=append_event_id,
                            event_description=(
                                f"{attr.person or 'Character'}'s {attr.key} "
                                f"{attr.operation.value}: {attr.value}"
                            ),
                            trigger_utterance=message,
                            expected_fact_order=(
                                order if append_event_id is not None else None
                            ),
                            target_fact_id=target_fact_id,
                            corrected_valid_from_event_id=corrected_from,
                            corrected_valid_to_event_id=corrected_to,
                            clear_valid_to=attr.clear_valid_to,
                        )
                    except AttributeAmbiguityError as exc:
                        result.ambiguous.append(GraphOperation(
                            kind="attribute_correction",
                            reference=attr.person or "unnamed person",
                            description=f"Could not {attr.operation.value} {attr.key}",
                            reason=str(exc),
                            person_ids=[person.person_id],
                        ))
                        continue
                    except AttributeMutationError as exc:
                        result.skipped.append(GraphOperation(
                            kind="attribute_version",
                            reference=attr.person or "unnamed person",
                            description=f"Could not {attr.operation.value} {attr.key}",
                            reason=str(exc),
                            person_ids=[person.person_id],
                        ))
                        continue
                    if mutation["idempotent"]:
                        continue
                    used_event_id = (
                        mutation["event"]["event_id"]
                        if mutation["event_created"] else existing_event_id
                    )
                    result.timeline_event_id = used_event_id
                    result.timeline_event_created = (
                        result.timeline_event_created or mutation["event_created"]
                    )
                    if mutation["event_created"] and hasattr(
                        self._timeline, "reload_state"
                    ):
                        await self._timeline.reload_state()
                    result.applied.append(GraphOperation(
                        kind="attribute_version",
                        description=(
                            f"{attr.person}'s {attr.key} "
                            f"{attr.operation.value}: {attr.value}"
                        ),
                        person_ids=[person.person_id],
                        details={
                            "fact_id": mutation["version"]["fact_id"],
                            "operation": attr.operation.value,
                        },
                    ))
                    continue
                await self._store.set_attribute(
                    person.person_id,
                    CharacterAttribute(
                        key=attr.key, value=attr.value, valid_from=order
                    ),
                    **_story_kwargs(story_id, self._store.set_attribute),
                )
            result.applied.append(GraphOperation(
                kind="attribute", description=f"{attr.person}'s {attr.key} is {attr.value}",
                person_ids=[person.person_id],
            ))

    async def _apply_social(
        self, extracted, session, result, message, temporal_order=None,
        story_id="default", temporal_event_id=None, historical_version_only=False,
    ):
        order = (
            self._timeline.active_event_order
            if historical_version_only and temporal_order is None
            else self._fact_mutation_order(temporal_order)
        )
        for rel in extracted.relationships:
            if rel.person is None and rel.target_is_person and rel.target:
                target = await self._resolve_named(
                    session, result, rel.target, Sex.UNKNOWN, order,
                    rel.target_reference_id, rel.target_is_distinct,
                    rel.target_distinct_evidence, message,
                    existing_ref=rel.target_existing_ref,
                )
                if not target.resolved:
                    continue
                try:
                    source_person_id = _existing_person_id(
                        rel.person_existing_ref
                    )
                except ValueError as exc:
                    self._issue(result, "unnamed social source", PersonResolution(
                        status=ResolutionStatus.CONFLICT, reason=str(exc)
                    ), "social")
                    continue
                source = await session.resolve(PersonReference(
                    name=None,
                    person_id=source_person_id,
                    is_placeholder=True,
                    reference_key=rel.person_reference_id,
                ), exists_from=order)
                if source.status is ResolutionStatus.NO_MATCH:
                    source = await session.resolve(PersonReference(
                        name=None,
                        person_id=source_person_id,
                        is_placeholder=True,
                        reference_key=rel.person_reference_id,
                    ), confirmed_new=True, exists_from=order)
            else:
                source = await self._resolve_named(
                    session, result, rel.person, Sex.UNKNOWN, order,
                    rel.person_reference_id, rel.person_is_distinct,
                    rel.person_distinct_evidence, message,
                    existing_ref=rel.person_existing_ref,
                    allow_identity_mutation=not historical_version_only,
                )
            if not source.resolved:
                continue
            target_id = None
            if rel.target_is_person:
                if rel.target is None:
                    try:
                        target_person_id = _existing_person_id(
                            rel.target_existing_ref
                        )
                    except ValueError as exc:
                        self._issue(result, "unnamed social target", PersonResolution(
                            status=ResolutionStatus.CONFLICT, reason=str(exc)
                        ), "social")
                        continue
                    target_ref = PersonReference(
                        name=None,
                        person_id=target_person_id,
                        is_placeholder=True,
                        reference_key=rel.target_reference_id,
                    )
                    target = await session.resolve(target_ref, exists_from=order)
                    if target.status is ResolutionStatus.NO_MATCH:
                        target = await session.resolve(
                            target_ref, confirmed_new=True, exists_from=order
                        )
                elif not (rel.person is None and rel.target_is_person):
                    target = await self._resolve_named(
                        session, result, rel.target, Sex.UNKNOWN, order,
                        rel.target_reference_id, rel.target_is_distinct,
                        rel.target_distinct_evidence, message,
                        existing_ref=rel.target_existing_ref,
                        allow_identity_mutation=not historical_version_only,
                    )
                if not target.resolved:
                    continue
                target_id = target.person_id
            mutation = None
            if hasattr(self._store, "mutate_relationship_version"):
                existing_event_id = temporal_event_id or result.timeline_event_id
                if existing_event_id is None and rel.operation is RelationshipOperation.CORRECT:
                    existing_event_id = getattr(self._timeline, "active_event_id", None)
                append_event_id = str(uuid4()) if existing_event_id is None else None
                try:
                    mutation = await self._store.mutate_relationship_version(
                        source.person_id, story_id=story_id,
                        target_ref=target_id or rel.target,
                        target_kind="person" if rel.target_is_person else "concept",
                        relation_type=rel.relation.value, relation_category="social",
                        operation=rel.operation, event_id=existing_event_id,
                        append_event_id=append_event_id,
                        event_description=f"{rel.person} {rel.operation.value} {rel.relation.value} {rel.target}",
                        trigger_utterance=message,
                        expected_fact_order=(order if append_event_id else None),
                        target_relationship_id=_strip_relationship_reference(rel.target_relationship_id),
                        previous_relationship_id=_strip_relationship_reference(rel.previous_relationship_id),
                        corrected_valid_from_event_id=_strip_event_reference(rel.corrected_valid_from_event_id),
                        corrected_valid_to_event_id=_strip_event_reference(rel.corrected_valid_to_event_id),
                        clear_valid_to=rel.clear_valid_to,
                    )
                except RelationshipAmbiguityError as exc:
                    result.ambiguous.append(GraphOperation(
                        kind="relationship_correction", description="Ambiguous social relationship mutation",
                        reason=str(exc), person_ids=[source.person_id] + ([target_id] if target_id else []),
                    ))
                    continue
                except RelationshipMutationError as exc:
                    result.skipped.append(GraphOperation(
                        kind="relationship_version", description="Rejected social relationship mutation",
                        reason=str(exc), person_ids=[source.person_id] + ([target_id] if target_id else []),
                    ))
                    continue
                if mutation["idempotent"]:
                    continue
                result.timeline_event_id = (
                    mutation["event"]["event_id"] if mutation["event_created"] else existing_event_id
                )
                result.timeline_event_created |= mutation["event_created"]
                if mutation["event_created"] and hasattr(self._timeline, "reload_state"):
                    await self._timeline.reload_state()
            else:
                await self._store.add_social_edge(SocialEdge(
                    source_id=source.person_id, target=rel.target or "unnamed person",
                    target_id=target_id, relation=rel.relation,
                    target_is_person=rel.target_is_person, valid_from=order,
                ), **_story_kwargs(story_id, self._store.add_social_edge))
            ids = [source.person_id] + ([target_id] if target_id else [])
            result.applied.append(GraphOperation(
                kind="social", description=f"{rel.person} {rel.relation.value} {rel.target}",
                person_ids=ids,
                details=({"relationship_id": mutation["version"]["relationship_id"],
                          "operation": rel.operation.value} if mutation else {}),
            ))

    async def _resolve_named(
        self, session, result, name, sex, order, reference_id=None,
        is_distinct=False, evidence=None, message="", parent_ids=(),
        birth_order=None, sibling_position=None, sex_position=None,
        existing_ref=None, parent_names=(), parent_reference_ids=(),
        spouse_ids=(), sibling_ids=(), child_ids=(),
        allow_identity_mutation=True,
    ) -> PersonResolution:
        resolved_parent_ids = list(parent_ids)
        for index, parent_name in enumerate(parent_names):
            parent_reference = (
                parent_reference_ids[index]
                if index < len(parent_reference_ids) else None
            )
            parent = await self._resolve_named(
                session, result, parent_name, Sex.UNKNOWN, order,
                parent_reference, False, None, message,
                allow_identity_mutation=allow_identity_mutation,
            )
            if not parent.resolved:
                return parent
            resolved_parent_ids.append(parent.person_id)
        confirmed_new = _confirmed_distinct(
            is_distinct, reference_id, evidence, message, name
        )
        if confirmed_new and not allow_identity_mutation:
            resolution = PersonResolution(
                status=ResolutionStatus.CONFLICT,
                reason="Historical Attribute writes cannot create a Person",
            )
            self._issue(result, name, resolution, "person_resolution")
            return resolution
        # is_distinct is an LLM hint, not an instruction to reject an ordinary
        # Person reference. The model sometimes marks a newly mentioned sibling
        # as distinct even when the user never introduced a second person with
        # the same name. Only verified same-name novelty may force creation;
        # otherwise resolve the name and relationship clues normally.
        # The resolver still rejects conflicting or ambiguous identities.
        is_distinct = confirmed_new
        try:
            existing_person_id = _existing_person_id(existing_ref)
        except ValueError as exc:
            resolution = PersonResolution(
                status=ResolutionStatus.CONFLICT, reason=str(exc)
            )
            self._issue(result, name or "unnamed person", resolution,
                        "person_resolution")
            return resolution
        resolution = await session.resolve(PersonReference(
            name=name, person_id=existing_person_id, sex=sex,
            parent_ids=tuple(resolved_parent_ids), spouse_ids=tuple(spouse_ids),
            sibling_ids=tuple(sibling_ids), child_ids=tuple(child_ids),
            birth_order=birth_order, sibling_position=sibling_position,
            sex_position=sex_position,
            reference_key=reference_id,
            defer_clue_update=not allow_identity_mutation,
        ), allow_create=(
            allow_identity_mutation and bool(name) and not is_distinct
        ),
           confirmed_new=confirmed_new and allow_identity_mutation,
           exists_from=order)
        if (
            allow_identity_mutation
            and resolution.resolved
            and resolution.matched_placeholder
            and name
        ):
            await self._store.rename_person(
                resolution.person_id, name,
                **_story_kwargs(session.story_id, self._store.rename_person)
            )
        if not resolution.resolved:
            self._issue(result, name, resolution, "person_resolution")
        return resolution

    async def _apply_enrichment(
        self, enrichment: ExtractedPersonEnrichment, order, session, result,
        message, story_id="default"
    ) -> None:
        parent_ids = []
        for index, parent_name in enumerate(enrichment.parents):
            reference_id = (
                enrichment.parent_reference_ids[index]
                if index < len(enrichment.parent_reference_ids) else None
            )
            parent = await self._resolve_named(
                session, result, parent_name, Sex.UNKNOWN, order,
                reference_id, False, None, message,
            )
            if not parent.resolved:
                return
            parent_ids.append(parent.person_id)

        relative_person = None
        if enrichment.relative_order is not None:
            if (
                enrichment.relative_to_name is None
                and enrichment.relative_to_existing_ref is None
            ):
                invalid = PersonResolution(
                    status=ResolutionStatus.CONFLICT,
                    reason="Pairwise sibling order requires a resolved sibling anchor",
                )
                self._issue(result, "relative sibling", invalid, "person_enrichment")
                return
            relative_person = await self._resolve_named(
                session, result, enrichment.relative_to_name, Sex.UNKNOWN, order,
                enrichment.relative_to_reference_id, False, None, message,
                existing_ref=enrichment.relative_to_existing_ref,
            )
            if not relative_person.resolved:
                return

        birth_order = enrichment.birth_order
        if parent_ids and birth_order is None and enrichment.sibling_position:
            siblings = await self._store.find_child_candidates(
                parent_ids,
                **_story_kwargs(story_id, self._store.find_child_candidates)
            )
            birth_order = _infer_absolute_order(
                enrichment.sibling_position, len(siblings)
            )
        try:
            existing_person_id = _existing_person_id(
                enrichment.existing_person_ref
            )
        except ValueError as exc:
            invalid = PersonResolution(
                status=ResolutionStatus.CONFLICT, reason=str(exc)
            )
            self._issue(
                result, enrichment.description or "person enrichment",
                invalid, "person_enrichment",
            )
            return
        reference = PersonReference(
            name=enrichment.subject_name,
            person_id=existing_person_id,
            sex=enrichment.sex,
            parent_ids=tuple(parent_ids),
            birth_order=birth_order,
            sibling_position=enrichment.sibling_position,
            sex_position=enrichment.sex_position,
            sibling_ids=(
                (relative_person.person_id,)
                if relative_person is not None else ()
            ),
            younger_sibling_ids=(
                (relative_person.person_id,)
                if relative_person is not None
                and enrichment.relative_order is PairwiseOrder.OLDER
                else ()
            ),
            older_sibling_ids=(
                (relative_person.person_id,)
                if relative_person is not None
                and enrichment.relative_order is PairwiseOrder.YOUNGER
                else ()
            ),
            reference_key=enrichment.subject_reference_id,
            defer_clue_update=bool(enrichment.assigned_name),
        )
        resolution = await session.resolve(
            reference,
            allow_create=bool(enrichment.subject_name) and not parent_ids,
            exists_from=order,
        )
        if not resolution.resolved:
            self._issue(
                result,
                enrichment.description or enrichment.subject_name or "unnamed person",
                resolution,
                "person_enrichment",
            )
            return
        if enrichment.assigned_name:
            await self._store.assign_person_name_and_clues(
                resolution.person_id, enrichment.assigned_name,
                enrichment.sex, birth_order, enrichment.sibling_position,
                enrichment.sex_position,
                **_story_kwargs(
                    story_id, self._store.assign_person_name_and_clues
                ),
            )
        if enrichment.alias:
            await self._store.add_person_alias(
                resolution.person_id, enrichment.alias,
                **_story_kwargs(story_id, self._store.add_person_alias)
            )
        if relative_person is not None:
            older_id, younger_id = (
                (resolution.person_id, relative_person.person_id)
                if enrichment.relative_order is PairwiseOrder.OLDER
                else (relative_person.person_id, resolution.person_id)
            )
            await self._store.add_sibling_order(
                older_id, younger_id, valid_from=order,
                **_story_kwargs(story_id, self._store.add_sibling_order)
            )
        result.applied.append(GraphOperation(
            kind="person_enrichment",
            description=(
                enrichment.description
                or f"Enriched {enrichment.subject_name or 'an unnamed person'}"
            ),
            person_ids=[resolution.person_id],
        ))

    @staticmethod
    def _issue(result, reference, resolution, kind):
        operation = GraphOperation(
            kind=kind, reference=reference or "unnamed person",
            description=f"Could not resolve {reference}",
            candidate_ids=list(resolution.candidate_ids), reason=resolution.reason,
        )
        target = result.ambiguous if resolution.status is ResolutionStatus.AMBIGUOUS else result.skipped
        target.append(operation)



class _Mention(NamedTuple):
    name: str | None
    existing_ref: str | None
    is_distinct: bool
    evidence: str | None
    reference_id: str | None
    reference: PersonReference
    family: bool

def _plain_mention(name, existing_ref=None, family=True) -> _Mention:
    return _Mention(name, existing_ref, False, None, None,
                    PersonReference(name=name), family)

def _identity_mentions(family, attributes, social) -> list[_Mention]:
    mentions = []
    for rel in family.relationships:
        for side in ("person1", "person2"):
            name = getattr(rel, side)
            mentions.append(_Mention(
                name, getattr(rel, f"{side}_existing_ref"),
                getattr(rel, f"{side}_is_distinct"),
                getattr(rel, f"{side}_distinct_evidence"),
                getattr(rel, f"{side}_reference_id"),
                PersonReference(
                    name=name,
                    sex=getattr(rel, f"{side}_sex"),
                    birth_order=getattr(rel, f"{side}_birth_order"),
                    sibling_position=getattr(rel, f"{side}_sibling_position"),
                    sex_position=getattr(rel, f"{side}_sex_position"),
                ), True,
            ))
    for group in family.child_counts:
        mentions.extend(_plain_mention(parent) for parent in group.parents)
    for enrichment in family.person_enrichments:
        mentions.append(_Mention(
            enrichment.subject_name, enrichment.existing_person_ref,
            False, None, enrichment.subject_reference_id,
            PersonReference(
                name=enrichment.subject_name, sex=enrichment.sex,
                birth_order=enrichment.birth_order,
                sibling_position=enrichment.sibling_position,
                sex_position=enrichment.sex_position,
            ), True,
        ))
        mentions.append(_plain_mention(
            enrichment.relative_to_name, enrichment.relative_to_existing_ref
        ))
        mentions.extend(_plain_mention(parent) for parent in enrichment.parents)
    for attr in attributes.attributes:
        mentions.append(_Mention(
            attr.person, attr.existing_person_ref, attr.person_is_distinct,
            attr.person_distinct_evidence, attr.person_reference_id,
            PersonReference(name=attr.person, sex=attr.sex,
                            birth_order=attr.birth_order,
                            sibling_position=attr.sibling_position,
                            sex_position=attr.sex_position,
                            attributes=(
                                ((attr.key, attr.value),)
                                if attr.operation is AttributeOperation.ADD
                                and cardinality_for_key(attr.key).value == "single"
                                else ()
                            )), False,
        ))
    for rel in social.relationships:
        mentions.append(_Mention(
            rel.person, rel.person_existing_ref, rel.person_is_distinct,
            rel.person_distinct_evidence, rel.person_reference_id,
            PersonReference(name=rel.person), False,
        ))
        if rel.target_is_person:
            mentions.append(_Mention(
                rel.target, rel.target_existing_ref, rel.target_is_distinct,
                rel.target_distinct_evidence, rel.target_reference_id,
                PersonReference(name=rel.target), False,
            ))
    return mentions

def _describe_clues(reference: PersonReference) -> str:
    parts = []
    if reference.sex is not Sex.UNKNOWN:
        parts.append(reference.sex.value)
    if reference.birth_order is not None:
        parts.append(f"birth order {reference.birth_order}")
    if reference.sibling_position is not None:
        parts.append(f"{reference.sibling_position.value} child")
    if reference.sex_position is not None:
        parts.append(f"{reference.sex_position.value} of their sex")
    parts.extend(f"{key}={value}" for key, value in reference.attributes)
    return ", ".join(parts)

def _confirmed_distinct(is_distinct, reference_id, evidence, message, name=None):
    """Require an explicit *same-name* novelty phrase, not 'second child'."""
    if not is_distinct or not reference_id or not evidence or not message or not name:
        return False
    if evidence.casefold() not in message.casefold():
        return False
    escaped = re.escape(name)
    # Refuse generic terms ("two children", "both parents").
    pattern = rf"\b(?:another|different|distinct|second|third)\s+{escaped}\b|\b(?:two|both)\s+(?:people\s+)?(?:named\s+)?{escaped}\b"
    return bool(re.search(pattern, evidence, flags=re.IGNORECASE))



_MARITAL_STATUS_KEYS = {"marital status", "marriage status"}


def _without_relationship_backed_marital_status(family, attributes):
    """Keep all kinship facts canonical as RelationshipVersions.

    Attribute extraction runs independently and can redundantly describe both
    named partners as ``marital_status=married``. Suppress only attributes whose
    subject is an endpoint of an explicitly extracted spouse relationship.
    An unspecified-partner marital status remains an attribute and is never
    promoted into a relationship. Relationship-shaped keys such as
    ``grandparent_of`` are always discarded here: structured reconciliation
    must produce the actual FAMILY relationship, otherwise no mutation occurs.
    """
    spouse_names: set[str] = set()
    spouse_references: set[str] = set()
    sex_names: set[str] = set()
    sex_references: set[str] = set()
    for relation in family.relationships:
        for side in ("person1", "person2"):
            if getattr(relation, f"{side}_sex") is Sex.UNKNOWN:
                continue
            name = getattr(relation, side)
            if name:
                sex_names.add(name.casefold())
            sex_references.update(
                reference for reference in (
                    getattr(relation, f"{side}_reference_id"),
                    getattr(relation, f"{side}_existing_ref"),
                ) if reference
            )
        if relation.relation is not FamilyRelation.SPOUSE_OF:
            continue
        spouse_names.update(
            name.casefold()
            for name in (relation.person1, relation.person2)
            if name
        )
        spouse_references.update(
            reference
            for reference in (
                relation.person1_reference_id,
                relation.person2_reference_id,
            )
            if reference
        )
    kept = []
    for attribute in attributes.attributes:
        if is_family_relationship_attribute_key(attribute.key):
            continue
        normalized_key = re.sub(r"[_-]+", " ", attribute.key.strip().casefold())
        is_marital_status = normalized_key in _MARITAL_STATUS_KEYS
        subject_matches = (
            bool(attribute.person_reference_id)
            and attribute.person_reference_id in spouse_references
        ) or (
            bool(attribute.person)
            and attribute.person.casefold() in spouse_names
        )
        sex_subject_matches = (
            bool(attribute.person_reference_id)
            and attribute.person_reference_id in sex_references
        ) or (
            bool(attribute.existing_person_ref)
            and attribute.existing_person_ref in sex_references
        ) or (
            bool(attribute.person)
            and attribute.person.casefold() in sex_names
        )
        is_relationship_backed_sex = (
            normalized_key in {"sex", "gender"} and sex_subject_matches
        )
        if not (
            (is_marital_status and subject_matches)
            or is_relationship_backed_sex
        ):
            kept.append(attribute)
    return attributes.model_copy(update={"attributes": kept})


def _strip_fact_reference(value: str | None) -> str | None:
    if value is None:
        return None
    return value.removeprefix("attribute:").removeprefix("fact:")


def _strip_event_reference(value: str | None) -> str | None:
    if value is None:
        return None
    return value.removeprefix("event:")


def _strip_relationship_reference(value: str | None) -> str | None:
    if value is None:
        return None
    return value.removeprefix("relationship:").removeprefix("relation:")


def _clue_signature(clue):
    return (
        clue.sex.value,
        clue.birth_order,
        clue.sibling_position.value if clue.sibling_position else None,
        clue.sex_position.value if clue.sex_position else None,
    )


def _child_row(person_id, clue):
    return {
        "person_id": person_id,
        "sex": clue.sex.value,
        "birth_order": clue.birth_order,
        "sibling_position": (
            clue.sibling_position.value if clue.sibling_position else None
        ),
        "sex_position": clue.sex_position.value if clue.sex_position else None,
    }


def _child_compatible(person, clue):
    known_sex = person.get("sex") or Sex.UNKNOWN.value
    if clue.sex is not Sex.UNKNOWN and known_sex not in {Sex.UNKNOWN.value, clue.sex.value}:
        return False
    known_order = person.get("birth_order")
    if (
        clue.birth_order is not None
        and known_order is not None
        and known_order != clue.birth_order
    ):
        return False
    for key, expected in (
        ("sibling_position", clue.sibling_position),
        ("sex_position", clue.sex_position),
    ):
        known = person.get(key)
        if expected is not None and known is not None and known != expected.value:
            return False
    return True


def _existing_person_id(reference: str | None) -> str | None:
    if not reference:
        return None
    prefix = "person:"
    if not reference.startswith(prefix):
        raise ValueError("Existing Person references must use the person:<UUID> format")
    return str(UUID(reference[len(prefix):]))


def _infer_absolute_order(
    position: RelativeOrder, sibling_count: int
) -> int | None:
    if position in {RelativeOrder.ELDEST, RelativeOrder.ONLY}:
        return 1
    if sibling_count <= 0:
        return None
    if position is RelativeOrder.YOUNGEST:
        return sibling_count
    if position is RelativeOrder.MIDDLE and sibling_count % 2 == 1:
        return (sibling_count + 1) // 2
    return None


def _outcomes_only_exchange_indistinguishable(existing, outcomes) -> bool:
    signatures = {
        (
            person.get("name"), person.get("sex"), person.get("birth_order"),
            person.get("sibling_position"), person.get("sex_position"),
            tuple(sorted(person.get("parent_ids") or [])),
        )
        for person in existing
    }
    return len(signatures) == 1 and all(
        person.get("name") is None for person in existing
    )


def _parse_sex(value: str) -> Sex:
    normalized = value.strip().lower()
    if normalized in {"female", "woman", "girl", "daughter", "mother", "wife"}:
        return Sex.FEMALE
    if normalized in {"male", "man", "boy", "son", "father", "husband"}:
        return Sex.MALE
    return Sex.UNKNOWN
