"""Small deterministic cleanup for GPT's message-level family extraction.

GPT decides what the complete user message means.  This module does not parse
family words or invent facts; it only removes duplicate inverse/symmetric
records and makes message-local Person references consistent for the resolver.
"""

from __future__ import annotations

from models.enums import FamilyRelation
from models.extraction import FamilyExtractionResult

_INVERSE = {
    FamilyRelation.CHILD_OF: FamilyRelation.PARENT_OF,
    FamilyRelation.GRANDCHILD_OF: FamilyRelation.GRANDPARENT_OF,
    FamilyRelation.NIECE_OR_NEPHEW_OF: FamilyRelation.AUNT_OR_UNCLE_OF,
}
_SYMMETRIC = {
    FamilyRelation.SPOUSE_OF,
    FamilyRelation.SIBLING_OF,
    FamilyRelation.COUSIN_OF,
    FamilyRelation.RELATED_TO,
}


def _normalized(value: str | None) -> str:
    return " ".join((value or "").casefold().split())


def _person_key(name, existing_ref, reference_id, distinct, evidence):
    if existing_ref:
        return ("existing", existing_ref)
    if name:
        if distinct:
            return (
                "distinct", _normalized(name),
                _normalized(evidence) if evidence else reference_id,
            )
        return ("named", _normalized(name))
    return ("unnamed", reference_id)


def _semantic_person_key(name, existing_ref, reference_id, distinct, evidence):
    # Across duplicate records one model branch may copy the UUID while another
    # gives only the same name.  Name is sufficient for duplicate detection;
    # explicit same-name distinctness is still preserved.
    if name:
        if distinct:
            return (
                "distinct", _normalized(name),
                _normalized(evidence) if evidence else reference_id,
            )
        return ("named", _normalized(name))
    if existing_ref:
        return ("existing", existing_ref)
    return ("unnamed", reference_id)


def _relation_key(relation):
    first = _semantic_person_key(
        relation.person1, relation.person1_existing_ref,
        relation.person1_reference_id, relation.person1_is_distinct,
        relation.person1_distinct_evidence,
    )
    second = _semantic_person_key(
        relation.person2, relation.person2_existing_ref,
        relation.person2_reference_id, relation.person2_is_distinct,
        relation.person2_distinct_evidence,
    )
    relation_type = relation.relation
    if relation_type in _INVERSE:
        first, second = second, first
        relation_type = _INVERSE[relation_type]
    if relation_type in _SYMMETRIC:
        first, second = sorted((first, second), key=repr)
    return (
        relation_type.value, first, second, relation.operation.value,
        relation.target_relationship_id, relation.previous_relationship_id,
    )


def _assign_consistent_message_refs(result: FamilyExtractionResult) -> None:
    keys: dict[tuple, str] = {}
    taken: set[str] = set()
    next_id = 1

    def allocate():
        nonlocal next_id
        while f"family_person_{next_id}" in taken:
            next_id += 1
        value = f"family_person_{next_id}"
        next_id += 1
        return value

    def bind(name, existing, reference, distinct=False, evidence=None):
        key = _person_key(name, existing, reference, distinct, evidence)
        if key in keys:
            return keys[key]
        assigned = reference if reference and reference not in taken else allocate()
        taken.add(assigned)
        keys[key] = assigned
        return assigned

    for relation in result.relationships:
        relation.person1_reference_id = bind(
            relation.person1, relation.person1_existing_ref,
            relation.person1_reference_id, relation.person1_is_distinct,
            relation.person1_distinct_evidence,
        )
        relation.person2_reference_id = bind(
            relation.person2, relation.person2_existing_ref,
            relation.person2_reference_id, relation.person2_is_distinct,
            relation.person2_distinct_evidence,
        )

    for group in result.child_counts:
        group.parent_reference_ids = [
            bind(
                name, None,
                group.parent_reference_ids[index]
                if index < len(group.parent_reference_ids) else None,
            )
            for index, name in enumerate(group.parents)
        ]
    for naming in result.child_namings:
        naming.parent_reference_id = bind(
            naming.parent, None, naming.parent_reference_id
        )
    for enrichment in result.person_enrichments:
        if enrichment.subject_name:
            enrichment.subject_reference_id = bind(
                enrichment.subject_name, enrichment.existing_person_ref,
                enrichment.subject_reference_id,
            )
        if enrichment.relative_to_name:
            enrichment.relative_to_reference_id = bind(
                enrichment.relative_to_name,
                enrichment.relative_to_existing_ref,
                enrichment.relative_to_reference_id,
            )
        enrichment.parent_reference_ids = [
            bind(
                name, None,
                enrichment.parent_reference_ids[index]
                if index < len(enrichment.parent_reference_ids) else None,
            )
            for index, name in enumerate(enrichment.parents)
        ]
    for rename in result.renames:
        rename.existing_reference_id = bind(
            rename.existing_name, None, rename.existing_reference_id
        )
    for equivalence in result.equivalences:
        equivalence.person1_reference_id = bind(
            equivalence.person1, equivalence.person1_existing_ref,
            equivalence.person1_reference_id,
        )
        equivalence.person2_reference_id = bind(
            equivalence.person2, equivalence.person2_existing_ref,
            equivalence.person2_reference_id,
        )


def normalize_family_extraction(
    extracted: FamilyExtractionResult,
) -> FamilyExtractionResult:
    """Return one normalized, message-level semantic extraction result."""
    result = extracted.model_copy(deep=True)
    relationships = []
    seen = set()
    for relation in result.relationships:
        key = _relation_key(relation)
        if key in seen:
            continue
        seen.add(key)
        relationships.append(relation)
    result.relationships = relationships
    _assign_consistent_message_refs(result)
    return result
