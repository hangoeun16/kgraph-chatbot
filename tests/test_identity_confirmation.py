"""Identity confirmation happens before writes, safely and by story."""

import asyncio
from uuid import UUID

from graph.resolver import NEW_PERSON, PersonResolver
from models.character import Character, canonical_name, names_partially_match
from models.enums import FamilyRelation, Sex
from models.extraction import ExtractedFamilyRelation, FamilyExtractionResult
from pipeline.applier import GraphApplier
from pipeline.clarification import ClarificationManager
from tests.fakes import FakeGraphStore, FakeTimeline


def _applier(store):
    counter = 0
    def new_uuid():
        nonlocal counter
        counter += 1
        return UUID(f"40000000-0000-4000-8000-{counter:012d}")
    return GraphApplier(store, FakeTimeline(), PersonResolver(store, new_uuid))


def _family(*relations):
    return FamilyExtractionResult(relationships=list(relations))


def _ids(store, name):
    return [pid for pid, person in store.people.items() if person["name"] == name]


def _linked(store, left, right):
    return any({a, b} == {left, right} for a, b, _ in store.family_edges)


async def _female_kim_married_to_jim(store, applier):
    result = await applier.apply_family(_family(ExtractedFamilyRelation(
        person1="Kim", person2="Jim", relation=FamilyRelation.SPOUSE_OF,
        person1_sex=Sex.FEMALE,
    )), message="Kim is Jim's wife")
    assert result.applied


KIM_IS_BOBS_SON = _family(ExtractedFamilyRelation(
    person1="Kim", person2="Bob", relation=FamilyRelation.CHILD_OF,
    person1_sex=Sex.MALE,
))


def test_canonical_name():
    assert canonical_name("kim") == "Kim"
    assert canonical_name("KIM LEE") == "Kim Lee"
    assert canonical_name("mary-jane o'neil") == "Mary-Jane O'Neil"
    assert canonical_name("McDonald") == "McDonald"
    assert canonical_name("  ") is None
    assert names_partially_match("Kim", "Kim Lee")
    assert not names_partially_match("Kim Lee", "Kim Park")


def test_capitalization_applies_to_new_people():
    async def scenario():
        store = FakeGraphStore()
        result = await _applier(store).apply_family(_family(ExtractedFamilyRelation(
            person1="kim", person2="jim", relation=FamilyRelation.SPOUSE_OF,
        )), message="kim and jim are married")
        assert result.applied
        assert sorted(p["name"] for p in store.people.values()) == ["Jim", "Kim"]
    asyncio.run(scenario())


def test_conflicting_same_name_preflights_without_writes():
    async def scenario():
        store = FakeGraphStore(); applier = _applier(store)
        await _female_kim_married_to_jim(store, applier)
        before = len(store.people)
        question = await applier.preflight_identities(
            KIM_IS_BOBS_SON, message="Kim is Bob's son"
        )
        assert question is not None and question.kind == "same_name_conflict"
        assert question.candidate_ids == tuple(_ids(store, "Kim"))
        assert len(store.people) == before
    asyncio.run(scenario())


def test_existing_uuid_reference_still_preflights_conflicting_clue():
    async def scenario():
        store = FakeGraphStore(); applier = _applier(store)
        await _female_kim_married_to_jim(store, applier)
        kim = _ids(store, "Kim")[0]
        family = _family(ExtractedFamilyRelation(
            person1="Kim", person2="Bob", relation=FamilyRelation.CHILD_OF,
            person1_sex=Sex.MALE, person1_existing_ref=f"person:{kim}",
        ))
        before_people = dict(store.people)
        before_edges = set(store.family_edges)

        question = await applier.preflight_identities(
            family, message="Kim is Bob's son"
        )

        assert question is not None and question.kind == "same_name_conflict"
        assert question.candidate_ids == (kim,)
        assert question.new_details == "male"
        assert store.people == before_people
        assert store.family_edges == before_edges
    asyncio.run(scenario())


def test_new_person_choice_overrides_extracted_existing_uuid():
    async def scenario():
        store = FakeGraphStore(); applier = _applier(store)
        await _female_kim_married_to_jim(store, applier)
        original = _ids(store, "Kim")[0]
        family = _family(ExtractedFamilyRelation(
            person1="Kim", person2="Bob", relation=FamilyRelation.CHILD_OF,
            person1_sex=Sex.MALE,
            person1_existing_ref=f"person:{original}",
        ))

        result = await applier.apply_family(
            family, message="Kim is Bob's son",
            identity_overrides={"Kim": NEW_PERSON},
        )

        assert result.applied and not result.skipped and not result.ambiguous
        kims = _ids(store, "Kim")
        assert len(kims) == 2
        assert store.people[original]["sex"] == Sex.FEMALE.value
        created = next(person_id for person_id in kims if person_id != original)
        assert store.people[created]["sex"] == Sex.MALE.value
        assert _linked(store, created, _ids(store, "Bob")[0])
    asyncio.run(scenario())


def test_explicit_new_person_creates_second_kim():
    async def scenario():
        store = FakeGraphStore(); applier = _applier(store)
        await _female_kim_married_to_jim(store, applier)
        result = await applier.apply_family(
            KIM_IS_BOBS_SON, message="Kim is Bob's son",
            identity_overrides={"Kim": NEW_PERSON}
        )
        assert result.applied and not result.skipped and not result.ambiguous
        kims = _ids(store, "Kim")
        assert len(kims) == 2
        male = next(pid for pid in kims if store.people[pid]["sex"] == Sex.MALE.value)
        assert _linked(store, male, _ids(store, "Bob")[0])
    asyncio.run(scenario())


def test_select_existing_keeps_recorded_sex():
    async def scenario():
        store = FakeGraphStore(); applier = _applier(store)
        await _female_kim_married_to_jim(store, applier)
        kim = _ids(store, "Kim")[0]
        result = await applier.apply_family(
            KIM_IS_BOBS_SON, message="Kim is Bob's son",
            identity_overrides={"Kim": kim}
        )
        assert result.applied and not result.skipped
        assert _ids(store, "Kim") == [kim]
        assert store.people[kim]["sex"] == Sex.FEMALE.value
        assert _linked(store, kim, _ids(store, "Bob")[0])
    asyncio.run(scenario())


def test_full_and_partial_names_trigger_questions():
    async def scenario():
        store = FakeGraphStore(); applier = _applier(store)
        await _female_kim_married_to_jim(store, applier)
        q = await applier.preflight_identities(_family(ExtractedFamilyRelation(
            person1="Kim Lee", person2="Ann", relation=FamilyRelation.PARENT_OF,
        )), message="Kim Lee is Ann's mother")
        assert q is not None and q.kind == "partial_name"
        assert q.name == "Kim Lee"
        assert q.candidate_ids == tuple(_ids(store, "Kim"))
    asyncio.run(scenario())


def test_confirmation_uses_existing_id_and_delays_rename_until_commit():
    async def scenario():
        store = FakeGraphStore(); applier = _applier(store)
        await _female_kim_married_to_jim(store, applier)
        kim = _ids(store, "Kim")[0]
        family = _family(ExtractedFamilyRelation(
            person1="Kim Lee", person2="Ann", relation=FamilyRelation.PARENT_OF
        ))
        question = await applier.preflight_identities(
            family, message="Kim Lee is Ann's mother"
        )
        manager = ClarificationManager(store, applier._resolver)
        payload = {
            "message": "Kim Lee is Ann's mother",
            "mutation_message": "Kim Lee is Ann's mother",
            "family": family,
            "attributes": None,
            "social": None,
            "mutation_event_id": None,
            "historical_mutation": False,
            "contradiction": None,
            "overrides": {}, "notes": [],
        }
        prompt = await manager.propose_identity(question, payload)
        assert prompt and "1. Yes" in prompt
        answer = await manager.take_identity_answer("1")
        assert answer.consumed and answer.payload
        assert store.people[kim]["name"] == "Kim" # no early write
        outcome = await applier.apply_family(
            family, message=payload["message"],
            identity_overrides=answer.payload["overrides"]
        )
        assert outcome.applied and not outcome.skipped
        await manager.link_confirmed_name(kim, "Kim Lee")
        assert store.people[kim]["name"] == "Kim Lee"
        assert "Kim" in store.people[kim]["aliases"]
        assert _linked(store, kim, _ids(store, "Ann")[0])
        assert await applier.preflight_identities(
            family, message=payload["message"]
        ) is None
    asyncio.run(scenario())


def test_non_numeric_answer_cancels_pending_without_mutation():
    async def scenario():
        store = FakeGraphStore(); applier = _applier(store)
        await _female_kim_married_to_jim(store, applier)
        manager = ClarificationManager(store, applier._resolver)
        question = await applier.preflight_identities(
            KIM_IS_BOBS_SON, message="Kim is Bob's son"
        )
        await manager.propose_identity(question, {
            "message": "", "mutation_message": "", "family": KIM_IS_BOBS_SON,
            "attributes": None, "social": None, "mutation_event_id": None,
            "historical_mutation": False, "contradiction": None,
            "overrides": {}, "notes": [],
        })
        answer = await manager.take_identity_answer("Let's skip ahead.")
        assert not answer.consumed
        assert manager.pending is None
        assert not _ids(store, "Bob")
    asyncio.run(scenario())


def test_known_single_attribute_conflict_triggers_family_identity_question():
    async def scenario():
        from models.enums import AttributeOperation
        from models.extraction import AttributeExtractionResult, ExtractedAttribute
        store = FakeGraphStore(); applier = _applier(store)
        await _female_kim_married_to_jim(store, applier)
        kim = _ids(store, "Kim")[0]
        store.attributes[kim]["age"] = "35"
        family = _family(ExtractedFamilyRelation(
            person1="Kim", person2="Ann", relation=FamilyRelation.PARENT_OF
        ))
        attrs = AttributeExtractionResult(attributes=[ExtractedAttribute(
            person="Kim", key="age", value="20", operation=AttributeOperation.ADD
        )])
        question = await applier.preflight_identities(
            family, attrs, message="Kim is Ann's mother and is 20 years old"
        )
        assert question is not None
        assert question.kind == "same_name_conflict"
        assert len(store.people) == 2
    asyncio.run(scenario())


def test_pending_identity_is_rejected_if_story_revision_changes():
    async def scenario():
        class RevisionStore(FakeGraphStore):
            state_revision = 7

            async def get_timeline_state(self, story_id="default"):
                return {"story_id": story_id, "state_revision": self.state_revision}

        store = RevisionStore(); applier = _applier(store)
        await _female_kim_married_to_jim(store, applier)
        manager = ClarificationManager(store, applier._resolver)
        question = await applier.preflight_identities(
            KIM_IS_BOBS_SON, message="Kim is Bob's son"
        )
        payload = {
            "family": KIM_IS_BOBS_SON, "attributes": None, "social": None,
            "mutation_event_id": None, "historical_mutation": False,
            "message": "Kim is Bob's son", "mutation_message": "Kim is Bob's son",
            "contradiction": None, "overrides": {}, "notes": [],
        }
        await manager.propose_identity(question, payload)
        store.state_revision = 8
        answer = await manager.take_identity_answer("1")
        assert answer.consumed and answer.payload is None
        assert "changed" in answer.reply.lower()
        assert _ids(store, "Bob") == []
    asyncio.run(scenario())
