"""Small, explicit confirmation workflow for unresolved Person identities.

Only unambiguous numeric selections and explicit merge consent are acted upon.
An ordinary chat message cancels the pending request and is processed normally.
"""

import json
from dataclasses import dataclass

from graph.store import GraphMutationError
from models.application import GraphApplyResult, GraphOperation
from models.enums import RelativeOrder, Sex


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
            return None
        operation = (namings or proposals)[0]
        ids = tuple(dict.fromkeys(operation.candidate_ids if namings else operation.person_ids))
        people = [await self._store.get_person(pid) for pid in ids]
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
            question = (
                "Confirm these two records are the SAME person? "
                f"{a.get('name') or 'unnamed'} (…{ids[0][-6:]}) and "
                f"{b.get('name') or 'unnamed'} (…{ids[1][-6:]}). "
                "The first record will be kept. Reply 'yes' to merge, or 'cancel'."
            )
            kind = "merge"
        self._pending[story_id] = PendingDecision(kind, ids, snapshots, question, operation)
        return question

    async def respond(self, response: str, story_id="default") -> tuple[bool, str, GraphApplyResult | None]:
        """Return (consumed, response text, successfully applied operations)."""
        pending = self._pending.get(story_id)
        if not pending:
            return False, "", None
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
            current = [await self._store.get_person(pid) for pid in pending.candidate_ids]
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
                        )
                    else:
                        await self._store.rename_person(person_id, details["new_name"])
                    op = GraphOperation(kind=pending.kind, description=pending.operation.description, person_ids=[person_id])
            except (GraphMutationError, ValueError) as exc:
                return True, f"Nothing was changed: {exc}", None
        result = GraphApplyResult(applied=[op])
        return True, "Confirmed. The existing Person record was updated.", result
