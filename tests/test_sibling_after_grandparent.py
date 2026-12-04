"""Regression: an explicitly named sibling remains valid after prior grandparent data."""
import asyncio
from uuid import UUID

from graph.resolver import PersonResolver
from models.enums import FamilyRelation, Sex
from models.extraction import ExtractedFamilyRelation, FamilyExtractionResult
from pipeline.applier import GraphApplier
from tests.fakes import FakeGraphStore, FakeTimeline


def test_named_sister_after_grandson_assertion():
    async def scenario():
        store = FakeGraphStore()
        counter = 0

        def new_uuid():
            nonlocal counter
            counter += 1
            return UUID(f"30000000-0000-4000-8000-{counter:012d}")

        applier = GraphApplier(store, FakeTimeline(), PersonResolver(store, new_uuid))
        first = await applier.apply_family(
            FamilyExtractionResult(relationships=[
                ExtractedFamilyRelation(person1="A", person2="B", relation=FamilyRelation.SPOUSE_OF),
                ExtractedFamilyRelation(person1="B", person2="C", relation=FamilyRelation.GRANDPARENT_OF, person2_sex=Sex.MALE),
            ]),
            message="A and B are married. C is B's grandson",
        )
        assert len(first.applied) == 2
        c_id = next(k for k, v in store.people.items() if v["name"] == "C")
        second = await applier.apply_family(
            FamilyExtractionResult(relationships=[
                ExtractedFamilyRelation(person1="C", person2="F", relation=FamilyRelation.SIBLING_OF, person2_sex=Sex.FEMALE),
            ]),
            message="C has sister F",
        )
        assert not second.skipped, [op.reason for op in second.skipped]
        assert not second.ambiguous, [op.reason for op in second.ambiguous]
        assert len(second.applied) == 1
        assert next(k for k, v in store.people.items() if v["name"] == "C") == c_id
        f_id = next(k for k, v in store.people.items() if v["name"] == "F")
        assert store.people[f_id]["sex"] == Sex.FEMALE.value
        assert any(rel == "sibling_of" and {left, right} == {c_id, f_id} for left, right, rel in store.family_edges)
        assert len(store.people) == 4

    asyncio.run(scenario())


def test_unverified_distinct_clues_do_not_block_named_siblings():
    """Reproduce the live rejection caused by LLM novelty flags without evidence."""
    async def scenario():
        store = FakeGraphStore()
        counter = 0

        def new_uuid():
            nonlocal counter
            counter += 1
            return UUID(f"30000000-0000-4000-8000-{counter:012d}")

        applier = GraphApplier(store, FakeTimeline(), PersonResolver(store, new_uuid))
        first = await applier.apply_family(
            FamilyExtractionResult(relationships=[
                ExtractedFamilyRelation(
                    person1="A", person2="B", relation=FamilyRelation.SPOUSE_OF
                ),
                ExtractedFamilyRelation(
                    person1="B", person2="C", relation=FamilyRelation.GRANDPARENT_OF
                ),
            ]), message="A and B are married. C is B's grandchild."
        )
        assert len(first.applied) == 2
        c_id = next(pid for pid, p in store.people.items() if p["name"] == "C")

        result = await applier.apply_family(
            FamilyExtractionResult(relationships=[ExtractedFamilyRelation(
                person1="C", person2="F", relation=FamilyRelation.SIBLING_OF,
                person1_reference_id="person_1", person2_reference_id="person_2",
                person1_is_distinct=True, person2_is_distinct=True,
                person1_distinct_evidence="C has sister F",
                person2_distinct_evidence="another F",  # Hallucinated by extraction
                person2_sex=Sex.FEMALE,
            )]), message="C has sister F"
        )
        assert len(result.applied) == 1, result.model_dump()
        assert not result.skipped and not result.ambiguous
        assert next(pid for pid, p in store.people.items() if p["name"] == "C") == c_id
        f_ids = [pid for pid, p in store.people.items() if p["name"] == "F"]
        assert len(f_ids) == 1
        assert any(rel == "sibling_of" and {a,b} == {c_id, f_ids[0]}
                   for a,b,rel in store.family_edges)

    asyncio.run(scenario())


def test_distinct_evidence_about_group_is_not_same_name_novelty():
    """'both' or 'two' in a quoted phrase may not create a duplicate identity."""
    async def scenario():
        store = FakeGraphStore()
        applier = GraphApplier(store, FakeTimeline())
        first = await applier.apply_family(
            FamilyExtractionResult(relationships=[ExtractedFamilyRelation(
                person1="C", person2="F", relation=FamilyRelation.SIBLING_OF,
                person1_reference_id="person_1", person2_reference_id="person_2"
            )]), message="C and F are siblings."
        )
        assert first.applied
        ids = {p["name"]: pid for pid,p in store.people.items()}
        second = await applier.apply_family(
            FamilyExtractionResult(relationships=[ExtractedFamilyRelation(
                person1="C", person2="F", relation=FamilyRelation.SIBLING_OF,
                person1_reference_id="person_1", person2_reference_id="person_2",
                person1_is_distinct=True, person2_is_distinct=True,
                person1_distinct_evidence="both siblings",
                person2_distinct_evidence="both siblings",
            )]), message="They are both siblings."
        )
        assert not second.skipped, second.model_dump()
        assert len(store.people) == 2
        assert {p["name"]: pid for pid,p in store.people.items()} == ids

    asyncio.run(scenario())


def test_new_named_sibling_first_in_sentence_with_false_novelty_flag():
    """'F is B's sister' creates F without altering the existing B."""
    async def scenario():
        store = FakeGraphStore()
        applier = GraphApplier(store, FakeTimeline())
        initial = await applier.apply_family(
            FamilyExtractionResult(relationships=[ExtractedFamilyRelation(
                person1="A", person2="B", relation=FamilyRelation.SPOUSE_OF
            )]), message="A and B are married."
        )
        assert initial.applied
        b_id = next(pid for pid, person in store.people.items() if person["name"] == "B")
        result = await applier.apply_family(
            FamilyExtractionResult(relationships=[ExtractedFamilyRelation(
                person1="F", person2="B", relation=FamilyRelation.SIBLING_OF,
                person1_reference_id="f_ref", person2_reference_id="b_ref",
                person1_is_distinct=True, person2_is_distinct=True,
                person1_distinct_evidence="F is B's sister",
                person2_distinct_evidence="different B",  # Not in user's input
                person1_sex=Sex.FEMALE,
            )]), message="F is B's sister"
        )
        assert result.applied and not result.skipped and not result.ambiguous
        assert next(pid for pid, person in store.people.items() if person["name"] == "B") == b_id
        f_ids = [pid for pid, person in store.people.items() if person["name"] == "F"]
        assert len(f_ids) == 1
        assert any(relation == "sibling_of" and {left, right} == {b_id, f_ids[0]}
                   for left, right, relation in store.family_edges)

    asyncio.run(scenario())
