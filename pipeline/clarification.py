"""Small, explicit confirmation workflow for unresolved Person identities.

Only unambiguous numeric selections and explicit merge consent are acted upon.
An ordinary chat message cancels the pending request and is processed normally.
"""

import json
from dataclasses import dataclass

from graph.resolver import NEW_PERSON
from models.character import canonical_name, name_key

from graph.store import GraphMutationError
from models.application import GraphApplyResult, GraphOperation, IdentityQuestion
from models.enums import RelativeOrder, Sex


def _story_kwargs(story_id: str) -> dict[str, str]:
    return {} if story_id == "default" else {"story_id": story_id}


def _fingerprint(person: dict) -> str:
    """Snapshot of identity and graph context used to reject stale decisions."""
    return json.dumps(person, sort_keys=True, default=str)


@dataclass
class PendingDecision:
    kind: str
    candidate_ids: tuple[str, ...]
    snapshots: tuple[str, ...]
    question: str
    operation: GraphOperation
    payload: dict | None = None


@dataclass
class IdentityAnswer:
    consumed: bool
    reply: str = ""
    payload: dict | None = None


class ClarificationManager:
    """One pending user decision per story; no implicit Person selection."""

    def __init__(self, store, resolver):
        self._store = store
        self._resolver = resolver
        self._pending: dict[str, PendingDecision] = {}

    def clear(self):
        self._pending.clear()

    @property
    def pending(self):
        return self._pending.get("default")

    async def propose(self, result: GraphApplyResult, story_id="default") -> str | None:
        """Offer only operations we can replay safely without LLM re-extraction."""
        self._pending.pop(story_id, None)
        proposals = [p for p in result.merge_proposals if p.kind == "person_equivalence" and len(p.person_ids) == 2]
        namings = [p for p in result.ambiguous if p.kind in {"child_naming", "rename"} and len(p.candidate_ids) > 1 and p.details]
        # Avoid choosing which of multiple independent unresolved operations to resolve.
        if len(proposals) + len(namings) != 1:
            # A resolver can report an auxiliary ambiguity even though another
            # extraction path already committed the same people (notably a child
            # group). Those diagnostics are useful in logs but not user actions.
            applied_people = {
                person_id
                for operation in result.applied
                for person_id in operation.person_ids
            }
            unresolved_selections = [
                operation for operation in result.ambiguous
                if operation.kind not in {"child_group", "child_naming", "rename"}
                and len(operation.candidate_ids) > 1
                and not set(operation.candidate_ids).issubset(applied_people)
            ]
            if unresolved_selections:
                reference = unresolved_selections[0].reference.strip()
                subject = (
                    f" matching '{reference}'"
                    if reference and reference != "unnamed person"
                    else ""
                )
                return (
                    f"I found more than one possible person{subject}. "
                    "Please add a distinguishing fact, such as a parent, spouse, "
                    "or other known relationship. No changes were made for that fact."
                )
            return None
        operation = (namings or proposals)[0]
        ids = tuple(dict.fromkeys(operation.candidate_ids if namings else operation.person_ids))
        people = [
            await self._store.get_person(pid, **_story_kwargs(story_id))
            for pid in ids
        ]
        if any(person is None for person in people):
            return None
        snapshots = tuple(_fingerprint(person) for person in people)
        if namings:
            labels = []
            for person in people:
                label = person.get("name") or "unnamed person"
                clues = [
                    f"birth order {person['birth_order']}" if person.get("birth_order") else None,
                    person.get("sibling_position"),
                    person.get("sex_position") and f"{person['sex_position']} in sex group",
                    person.get("sex") if person.get("sex") != "unknown" else None,
                ]
                labels.append(f"{label} ({', '.join(str(c) for c in clues if c)})")
            if len(set(labels)) != len(labels):
                # Distinguishing identical records by random UUID is NOT meaningful
                # to a user and would simply recreate arbitrary LIMIT 1 selection.
                return (
                    f"I can't tell which person should be called "
                    f"'{operation.details.get('new_name')}'. "
                    "Please describe them by birth order, parent, or another "
                    "distinguishing detail. No changes were made."
                )
            choices = [f"{i}. {label}" for i, label in enumerate(labels, 1)]
            question = (
                f"Which person should '{operation.details.get('new_name')}' refer to?\n"
                + "\n".join(choices)
                + "\nReply with the number, or 'cancel'."
            )
            kind = operation.kind
        else:
            a, b = people
            first = a.get("name") or "an unnamed person"
            second = b.get("name") or "an unnamed person"
            if first == second:
                subjects = f"the two people shown as {first}"
            else:
                subjects = f"{first} and {second}"
            question = (
                f"Should I treat {subjects} as the same person? "
                "Reply 'yes' to combine them, or 'cancel'."
            )
            kind = "merge"
        self._pending[story_id] = PendingDecision(kind, ids, snapshots, question, operation)
        return question

    async def respond(self, response: str, story_id="default") -> tuple[bool, str, GraphApplyResult | None]:
        """Return (consumed, response text, successfully applied operations)."""
        pending = self._pending.get(story_id)
        if not pending:
            return False, "", None
        if pending.kind == "identity":
            return False, "", None  # take_identity_answer handles this case.
        answer = response.strip().casefold()
        if answer in {"cancel", "no", "아니", "취소"}:
            self._pending.pop(story_id, None)
            return True, "Cancelled. No graph changes were made.", None
        choices = {str(i) for i in range(1, len(pending.candidate_ids) + 1)}
        if pending.kind == "merge":
            if answer not in {"yes", "confirm", "병합", "승인"}:
                if answer in {"yes?", "?"}:
                    return True, pending.question, None
                self._pending.pop(story_id, None)
                return False, "", None
        elif answer not in choices:
            # Do not interpret an unrelated user message as consent.
            self._pending.pop(story_id, None)
            return False, "", None

        self._pending.pop(story_id, None)  # one-shot; no replay
        async with self._resolver.session(story_id):
            current = [
                await self._store.get_person(pid, **_story_kwargs(story_id))
                for pid in pending.candidate_ids
            ]
            if any(person is None or _fingerprint(person) != old
                   for person, old in zip(current, pending.snapshots)):
                return True, "The candidates have changed. Please state your request again.", None
            try:
                if pending.kind == "merge":
                    keep, duplicate = pending.candidate_ids
                    await self._store.consolidate_persons(keep, duplicate)
                    op = GraphOperation(kind="confirmed_merge", description="Confirmed Person records consolidated", person_ids=[keep, duplicate])
                else:
                    person_id = pending.candidate_ids[int(answer) - 1]
                    details = pending.operation.details
                    if pending.kind == "child_naming":
                        parent_id = details["parent_id"]
                        person = current[int(answer) - 1]
                        if parent_id not in person.get("parent_ids", []):
                            return True, "The family relationship changed. Please restate the request.", None
                        if person.get("name"):
                            return True, "That person is already named. Please restate the request.", None
                        await self._store.assign_person_name_and_clues(
                            person_id, details["new_name"],
                            Sex(details.get("sex", "unknown")),
                            details.get("birth_order"),
                            RelativeOrder(details["sibling_position"]) if details.get("sibling_position") else None,
                            RelativeOrder(details["sex_position"]) if details.get("sex_position") else None,
                            **_story_kwargs(story_id),
                        )
                    else:
                        await self._store.rename_person(
                            person_id, details["new_name"],
                            **_story_kwargs(story_id)
                        )
                    op = GraphOperation(kind=pending.kind, description=pending.operation.description, person_ids=[person_id])
            except (GraphMutationError, ValueError) as exc:
                print(f"Clarification could not be applied: {exc}")
                return (
                    True,
                    "Nothing was changed because that choice is no longer "
                    "available. Please restate the request.",
                    None,
                )
        result = GraphApplyResult(applied=[op])
        return True, "Confirmed. The existing Person record was updated.", result


    async def propose_identity(
        self, question: IdentityQuestion, payload: dict, story_id="default"
    ) -> str | None:
        """Pause an entire message before any graph mutation is applied."""
        self._pending.pop(story_id, None)
        people = [
            await self._store.get_person(pid, **_story_kwargs(story_id))
            for pid in question.candidate_ids
        ]
        people = [person for person in people if person is not None]
        if not people:
            return None
        name = canonical_name(question.name)
        lines = []
        for index, person in enumerate(people, 1):
            label = person.get("name") or name
            description = await self._describe_person(person, story_id)
            suffix = f" ({description})" if description else ""
            if question.kind == "partial_name":
                lines.append(f"{index}. Yes — {label}{suffix}")
            elif question.kind == "family_contradiction":
                lines.append(f"{index}. The same {label}{suffix} — save the new fact too")
            else:
                lines.append(f"{index}. {label}{suffix}")
        if question.kind == "partial_name":
            header = f'Is "{name}" someone already in the story?'
            lines.append(f'{len(people) + 1}. No — "{name}" is a new person')
        else:
            lines.append(f"{len(people) + 1}. A different person, also named {name}")
            if question.kind == "family_contradiction":
                header = (
                    f"This differs from what is recorded for {name}.\n"
                    f"Recorded: {question.existing_statement}\n"
                    f"New: {question.new_statement}\n"
                    f"Who is this {name}?"
                )
            else:
                detail = f" ({question.new_details})" if question.new_details else ""
                header = (
                    f"{name} is already in the story, but this message "
                    f"describes {name} differently{detail}. Which {name}?"
                )
        text = header + "\n" + "\n".join(lines) + "\nReply with the number, or 'cancel'."
        ids = tuple(str(person["person_id"]) for person in people)
        get_state = getattr(self._store, "get_timeline_state", None)
        if get_state is not None:
            state = await get_state(story_id)
            payload = {**payload, "_state_revision": int(state.get("state_revision") or 0)}
        self._pending[story_id] = PendingDecision(
            kind="identity",
            candidate_ids=ids,
            snapshots=tuple(_fingerprint(person) for person in people),
            question=text,
            operation=GraphOperation(
                kind="identity_confirmation",
                description=f"Confirm who {name} refers to",
                reference=name,
                candidate_ids=list(ids),
            ),
            payload={**payload, "_question": question,
                     "_choices": (*ids, NEW_PERSON)},
        )
        return text

    async def take_identity_answer(
        self, response: str, story_id="default"
    ) -> IdentityAnswer:
        """Resolve the user's selection; delay all writes until graph application."""
        pending = self._pending.get(story_id)
        if pending is None or pending.kind != "identity":
            return IdentityAnswer(consumed=False)
        answer = response.strip().casefold()
        if answer in {"cancel", "no", "아니", "취소"}:
            self._pending.pop(story_id, None)
            return IdentityAnswer(True, "Cancelled. No graph changes were made.")
        choices = pending.payload["_choices"]
        if answer not in {str(i) for i in range(1, len(choices) + 1)}:
            # Normal unrelated message cancels the pending question.
            self._pending.pop(story_id, None)
            return IdentityAnswer(consumed=False)
        self._pending.pop(story_id, None)
        get_state = getattr(self._store, "get_timeline_state", None)
        if get_state is not None and "_state_revision" in pending.payload:
            state = await get_state(story_id)
            if int(state.get("state_revision") or 0) != pending.payload["_state_revision"]:
                return IdentityAnswer(
                    True, "The story has changed. Please restate the request."
                )
        payload = {
            key: value for key, value in pending.payload.items()
            if key not in {"_question", "_choices", "_state_revision"}
        }
        question: IdentityQuestion = pending.payload["_question"]
        choice = choices[int(answer) - 1]
        overrides = dict(payload.get("overrides") or {})
        if choice != NEW_PERSON:
            index = pending.candidate_ids.index(choice)
            current = await self._store.get_person(
                choice, **_story_kwargs(story_id)
            )
            if current is None or _fingerprint(current) != pending.snapshots[index]:
                return IdentityAnswer(
                    True, "The candidates have changed. Please state the request again."
                )
            if question.kind == "partial_name":
                # Do not modify a name until the extracted facts were committed.
                payload.setdefault("post_commit_names", []).append(
                    (choice, question.name)
                )
            if question.kind == "same_name_conflict":
                payload.setdefault("notes", []).append(
                    f"Linked to the existing {current.get('name') or question.name}; "
                    "their recorded details were kept."
                )
        overrides[question.name] = choice
        payload["overrides"] = overrides
        return IdentityAnswer(True, payload=payload)

    async def link_confirmed_name(
        self, person_id: str, mentioned: str, story_id: str = "default"
    ) -> None:
        """Apply confirmed full-name/alias link only after successful mutation."""
        person = await self._store.get_person(
            person_id, **_story_kwargs(story_id)
        )
        if not person:
            raise GraphMutationError("Confirmed Person is no longer available")
        current = person.get("name") or ""
        if len(mentioned.split()) > len(current.split()):
            await self._store.rename_person(
                person_id, mentioned, **_story_kwargs(story_id)
            )
        elif name_key(current) != name_key(mentioned):
            await self._store.add_person_alias(
                person_id, mentioned, **_story_kwargs(story_id)
            )

    async def _describe_person(self, person: dict, story_id: str) -> str:
        async def names(ids):
            found = []
            for pid in list(ids)[:3]:
                other = await self._store.get_person(
                    pid, **_story_kwargs(story_id)
                )
                if other and other.get("name"):
                    found.append(other["name"])
            return found
        parts = []
        sex = person.get("sex")
        if sex and sex != Sex.UNKNOWN.value:
            parts.append(sex)
        for key, label in (
            ("spouse_ids", "spouse of"),
            ("parent_ids", "child of"),
            ("child_ids", "parent of"),
            ("sibling_ids", "sibling of"),
        ):
            related = await names(person.get(key) or [])
            if related:
                parts.append(f"{label} {', '.join(related)}")
        if person.get("birth_order"):
            parts.append(f"birth order {person['birth_order']}")
        return "; ".join(parts)
