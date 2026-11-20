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
Identify family relationships such as marriage, parent-child, and sibling connections.

For each relationship found, classify it as one of:
- parent_of: person1 is a parent of person2
- child_of: person1 is a child of person2
- spouse_of: person1 is married to person2
- sibling_of: person1 is a sibling of person2

Normalize variations: "father/mother" → parent_of, "son/daughter" → child_of, "husband/wife" → spouse_of, "brother/sister" → sibling_of. Populate person1_sex and person2_sex only when the wording explicitly supports male or female; otherwise use unknown.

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
