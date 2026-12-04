"""Prompt template for family relationship extraction."""

SYSTEM = "Extract family relationships from the user's message. Respond with the required structured format."

USER = """Analyze the following message and extract any family relationships mentioned.

## Current story context
{context}

## Known characters
{existing_people}

## Current timeline
{timeline_summary}

## User message
"{message}"

## Instructions
Identify every explicit family relationship, including marriage, parent-child,
sibling, grandparent, aunt/uncle, niece/nephew, and cousin connections.
Return ALL relationships stated in the message, even when one sentence contains
several clauses. The structured family result is authoritative: do not reduce a
relationship to a personal attribute and do not omit one because another
extractor or temporal classifier might also interpret the message.
Treat both "Kim and Jim are married" and the informal grammatical variant
"Kim and Jim is married" as an explicit spouse_of relationship between Kim
and Jim.

For each relationship found, classify it as one of:
- parent_of: person1 is a parent of person2
- child_of: person1 is a child of person2
- spouse_of: person1 is married to person2
- sibling_of: person1 is a sibling of person2
- grandparent_of: person1 is a grandparent of person2
- grandchild_of: person1 is a grandchild of person2
- aunt_or_uncle_of: person1 is an aunt or uncle of person2
- niece_or_nephew_of: person1 is a niece or nephew of person2
- cousin_of: person1 and person2 are cousins
- related_to: the text explicitly says the two people are family/relatives but
  does not support a more specific relation

For every relationship, set generation_difference to person2's generation
minus person1's generation: spouse/sibling/cousin = 0, parent or aunt/uncle =
1, child or niece/nephew = -1, grandparent = 2, and grandchild = -2. Use null
for related_to because its generation is unspecified. Keep the relationship
direction and this signed difference consistent.

Normalize variations: "father/mother" → parent_of, "son/daughter" → child_of,
"husband/wife" → spouse_of, "brother/sister" → sibling_of,
"grandmother/grandfather" → grandparent_of, "granddaughter/grandson" →
grandchild_of, "aunt/uncle" → aunt_or_uncle_of, and "niece/nephew" →
niece_or_nephew_of. Extract both directly stated facts and properties that are
logically entailed by the asserted family wording. Populate person1_sex and
person2_sex when the semantic role of that exact endpoint entails male or
female; otherwise use unknown. Assign each property to the person who bears the
role, regardless of possessive form, word order, reversed syntax, conjunctions,
or whether that person is already identified by an existing_ref. For example:
- "Kim is Jim's wife" means Kim is female; it says nothing about Jim's sex.
- "Kim is Bob's son" means Kim is male; it says nothing about Bob's sex.
- "Jim is Kim's son" means Jim is male, not Kim.
- "Kim has a daughter named Ann" means Ann is female, not necessarily Kim.
- "Kim is Bob's mother" means Kim is female; it says nothing about Bob's sex.
- "C has a sister named F" means F is female, not necessarily C.
- "F is B's sister" means F is female, not B.
These are semantic entailments of the asserted relationship, not keyword facts
about the nearest name. Apply the same reasoning independently to every clause
in a compound sentence. Do not infer any endpoint property from a negated,
hypothetical, conditional, quoted-as-fictional, or interrogative relationship,
and do not invent properties that the relationship wording does not entail.
Preserve a direct
higher-order relationship exactly as stated. Do not fabricate intermediate
parents, spouses, children, or siblings merely to express it.

Extract asserted facts only. A question, hypothetical, negated statement, or
request to inspect history is not an asserted relationship. Temporal words in
kinship descriptions (such as grandmother, older brother, or three children)
do not turn a family assertion into narrative navigation.

Classify each temporal mutation explicitly: ADD for a newly established fact,
END for an explicit ending such as divorce, CHANGE only when the statement
explicitly replaces one endable relationship with another, and CORRECT only
when the user says an earlier record was wrong. Never infer that mentioning a
new spouse ends another spouse relationship. Parenthood and siblinghood do not
end because spouses divorce. For END/CORRECT copy the exact
relationship:<UUID> from context into target_relationship_id. CHANGE must also
copy the exact relationship being ended into previous_relationship_id. If the
exact destructive target is unavailable, still extract the operation but do
not guess an ID; the backend will request clarification. Corrected event
boundaries must use exact event IDs from context.

Assign a short message-local reference ID (for example "person_1") to every
person reference, and reuse exactly the same ID for repeated references to the
same person in this message. When the text explicitly distinguishes a new
person who shares an existing name, set is_distinct and copy the shortest
verbatim phrase proving distinctness into distinct_evidence (for example
"another Alex"). Never put a UUID in a reference ID and never infer
distinctness from sex alone.

The context may include internal records such as ref=person:<UUID>. When the
message clearly refers to that existing record, copy the complete ref exactly
into the matching existing_ref field. Never fabricate or alter one.

If the message mentions a count of children (e.g. "they have 3 kids"), record it as a SINGLE child count listing every parent who shares those children. Resolve pronouns like "they" to the couple in context (e.g. parents: ["Kim", "Jim"]). Do not emit a separate entry per parent, and do not split shared children across parents. Emit one children entry per child when sex or birth order is explicit. For example, "two daughters and one son" has three children entries with female, female, and male sex. Do not infer sex when it is unavailable. A stated count is the total number of children, including named children. Do not infer birth order from an unordered sex distribution.

If the message provides a name for a previously unnamed child, record it as a child naming action. Exact ordinals such as firstborn/second/third use birth_order. Use sibling_position for eldest/youngest/middle/only among all siblings. Use sex_position for eldest daughter/youngest son/only daughter because subgroup order is not absolute birth order. Do not convert "youngest daughter" into "youngest child."

For pairwise phrases such as "Alice's older brother" or "younger than Emma", use relative_order plus relative_to_name/reference. Do not turn pairwise older or younger into an exact birth_order or eldest/youngest position.

Emit person_enrichments when a message adds sex, order, a name, or an alias to an existing relative without introducing a new relationship. Anchor an unnamed child with every known parent. Use assigned_name to name an unnamed Person and alias for "also called" or nickname statements. If a description is not unique, still extract its evidence so the backend can report ambiguity.

Family relationship person names may be null for an explicitly described unnamed spouse, parent, sibling, or child, but only when another participant or an existing_ref anchors the identity.

When the text explicitly states that two earlier references are the same individual, emit an equivalence with the shortest verbatim evidence. Do not infer equivalence merely from a shared name, sex, or parent.

If the message explicitly renames an already named person (for example "Emma
is now called Sophia"), emit a rename from the existing name to the new name.
Do not express a rename as a new relationship.

If no family relationships are found, return empty lists.
"""
