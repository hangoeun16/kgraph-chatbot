"""Phase 1-C: explicit clarification, cancellation, and safe confirmed merge."""

import asyncio
from uuid import UUID

from graph.resolver import PersonResolver
from models.application import GraphApplyResult, GraphOperation
from models.character import Character
from models.enums import FamilyRelation, Sex
from models.relationship import FamilyEdge
from pipeline.clarification import ClarificationManager
from tests.fakes import FakeGraphStore


def pid(n):
    return str(UUID(f"90000000-0000-0000-0000-{n:012d}"))


async def seed(store, name=None, sex=Sex.UNKNOWN, n=1):
    await store.add_character(Character(person_id=UUID(pid(n)), name=name, sex=sex,
                                        is_placeholder=name is None))
    return pid(n)


async def setup_child_naming():
    store = FakeGraphStore()
    parent = await seed(store, "Alice", n=1)
    a = await seed(store, n=2)
    b = await seed(store, n=3)
    store.people[a]["birth_order"] = 1
    store.people[b]["birth_order"] = 2
    for child in (a, b):
        await store.add_family_edge(FamilyEdge(source_id=parent, target_id=child,
                                              relation=FamilyRelation.PARENT_OF))
    manager = ClarificationManager(store, PersonResolver(store))
    operation = GraphOperation(
        kind="child_naming", reference="Emma", description="Name Alice's child Emma",
        candidate_ids=[a, b],
        details={"parent_id": parent, "new_name": "Emma", "sex": "unknown"},
    )
    return store, manager, GraphApplyResult(ambiguous=[operation]), (a, b)


def test_ambiguous_naming_requires_explicit_number_then_updates_once():
    async def run():
        store, manager, result, (a, b) = await setup_child_naming()
        question = await manager.propose(result)
        assert "1." in question and "2." in question
        assert store.people[a]["name"] is None and store.people[b]["name"] is None
        consumed, _text, applied = await manager.respond("2")
        assert consumed and applied and applied.applied[0].person_ids == [b]
        assert store.people[a]["name"] is None and store.people[b]["name"] == "Emma"
        assert (await manager.respond("2"))[0] is False
        assert len(store.rename_calls) == 1
    asyncio.run(run())


def test_cancel_does_not_mutate():
    async def run():
        store, manager, result, (a, b) = await setup_child_naming()
        await manager.propose(result)
        consumed, _, applied = await manager.respond("cancel")
        assert consumed and applied is None
        assert not store.rename_calls
        assert store.people[a]["name"] is None and store.people[b]["name"] is None
    asyncio.run(run())


def test_stale_candidate_does_not_mutate():
    async def run():
        store, manager, result, (_a, b) = await setup_child_naming()
        await manager.propose(result)
        store.people[b]["sex"] = "female"
        consumed, message, applied = await manager.respond("2")
        assert consumed and "changed" in message and applied is None
        assert store.people[b]["name"] is None
    asyncio.run(run())


def test_unrelated_message_does_not_select_a_candidate():
    async def run():
        store, manager, result, _ = await setup_child_naming()
        await manager.propose(result)
        assert (await manager.respond("Let's start a new scene"))[0] is False
        assert not store.rename_calls
        assert manager.pending is None
    asyncio.run(run())


def test_merge_requires_explicit_consent_and_is_one_shot():
    async def run():
        store = FakeGraphStore()
        a = await seed(store, "Emma", n=1)
        b = await seed(store, "Emmy", n=2)
        manager = ClarificationManager(store, PersonResolver(store))
        proposal = GraphApplyResult(merge_proposals=[GraphOperation(
            kind="person_equivalence", description="Possibly the same person",
            person_ids=[a, b], reason="User stated identity equivalence",
        )])
        question = await manager.propose(proposal)
        assert "same person" in question and b in store.people
        assert a not in question and b not in question
        consumed, _response, applied = await manager.respond("yes")
        assert consumed and applied and applied.applied[0].kind == "confirmed_merge"
        assert a in store.people and b not in store.people
        assert b in store.people[a]["merged_person_ids"]
        assert (await manager.respond("yes"))[0] is False
    asyncio.run(run())


def test_rejected_merge_and_changed_proposal_leave_both_people():
    async def run():
        store = FakeGraphStore()
        a = await seed(store, "Emma", n=1)
        b = await seed(store, "Emmy", n=2)
        manager = ClarificationManager(store, PersonResolver(store))
        proposal = GraphApplyResult(merge_proposals=[GraphOperation(
            kind="person_equivalence", description="Equivalent", person_ids=[a, b]
        )])
        await manager.propose(proposal)
        assert (await manager.respond("no"))[0] is True
        assert set(store.people) == {a, b}
        await manager.propose(proposal)
        store.people[b]["sex"] = "female"
        consumed, message, applied = await manager.respond("yes")
        assert consumed and "changed" in message and applied is None
        assert set(store.people) == {a, b}
    asyncio.run(run())


def test_multiple_independent_ambiguities_do_not_pick_one():
    async def run():
        _store, manager, result, _ = await setup_child_naming()
        result.ambiguous.append(result.ambiguous[0].model_copy())
        assert await manager.propose(result) is None
        assert manager.pending is None
    asyncio.run(run())


def test_successful_three_child_group_does_not_surface_resolver_diagnostic():
    """Aggregate creation never requires selecting one of its unnamed children."""
    async def run():
        store = FakeGraphStore()
        manager = ClarificationManager(store, PersonResolver(store))
        result = GraphApplyResult(
            applied=[GraphOperation(
                kind="child_group",
                description="Kim & Jim have 3 children",
                person_ids=[pid(index) for index in range(1, 6)],
            )],
            ambiguous=[GraphOperation(
                kind="person_resolution",
                description="An auxiliary extraction could not select one child",
                candidate_ids=[pid(index) for index in range(3, 6)],
                reason="Multiple unnamed Persons match the supplied family clues",
            )],
        )

        assert await manager.propose(result) is None
        assert manager.pending is None

    asyncio.run(run())


def test_genuine_specific_person_ambiguity_still_requests_safe_clarification():
    async def run():
        store = FakeGraphStore()
        manager = ClarificationManager(store, PersonResolver(store))
        result = GraphApplyResult(ambiguous=[GraphOperation(
            kind="person_resolution",
            reference="Alex",
            description="Could not resolve Alex",
            candidate_ids=[pid(1), pid(2)],
            reason="internal resolver detail that must not be shown",
        )])

        question = await manager.propose(result)
        assert "more than one possible person" in question
        assert "Alex" in question
        assert "internal resolver" not in question
        assert pid(1) not in question and pid(2) not in question
        assert manager.pending is None

    asyncio.run(run())


def test_indistinguishable_slots_require_real_evidence_not_uuid_choice():
    async def run():
        store, manager, result, (a, b) = await setup_child_naming()
        store.people[a]["birth_order"] = None
        store.people[b]["birth_order"] = None
        question = await manager.propose(result)
        assert "birth order" in question and "No changes" in question
        assert manager.pending is None
        assert store.people[a]["name"] is None
        assert store.people[b]["name"] is None
    asyncio.run(run())


def test_applier_ambiguity_contract_produces_replayable_naming_details():
    from models.extraction import ExtractedChildNaming, FamilyExtractionResult
    from pipeline.applier import GraphApplier
    from tests.fakes import FakeTimeline

    async def run():
        store, manager, _, (a, b) = await setup_child_naming()
        applier = GraphApplier(store, FakeTimeline(), manager._resolver)
        result = await applier.apply_family(FamilyExtractionResult(child_namings=[
            ExtractedChildNaming(parent="Alice", child_name="Emma")
        ]))
        issue = next(item for item in result.ambiguous if item.kind == "child_naming")
        assert set(issue.candidate_ids) == {a, b}
        assert issue.details["new_name"] == "Emma"
        assert "parent_id" in issue.details
        question = await manager.propose(result)
        assert "1." in question and "2." in question
        assert not store.rename_calls
        consumed, _, changes = await manager.respond("1")
        assert consumed and changes and store.people[a]["name"] == "Emma"
        assert store.people[b]["name"] is None
    asyncio.run(run())


def test_applier_rename_ambiguity_preserves_existing_names_until_selection():
    from models.extraction import ExtractedRename, FamilyExtractionResult
    from pipeline.applier import GraphApplier
    from tests.fakes import FakeTimeline

    async def run():
        store = FakeGraphStore()
        a = await seed(store, "Alex", n=1)
        b = await seed(store, "Alex", n=2)
        store.people[a]["sex"] = "male"
        store.people[b]["sex"] = "female"
        resolver = PersonResolver(store)
        applier = GraphApplier(store, FakeTimeline(), resolver)
        result = await applier.apply_family(FamilyExtractionResult(renames=[
            ExtractedRename(existing_name="Alex", new_name="Jordan")
        ]))
        issue = next(item for item in result.ambiguous if item.kind == "rename")
        assert set(issue.candidate_ids) == {a, b}
        assert issue.details == {"new_name": "Jordan"}
        manager = ClarificationManager(store, resolver)
        assert await manager.propose(result)
        assert store.people[a]["name"] == store.people[b]["name"] == "Alex"
        consumed, _, changes = await manager.respond("2")
        assert consumed and changes
        assert store.people[a]["name"] == "Alex"
        assert store.people[b]["name"] == "Jordan"
    asyncio.run(run())
