"""Prompt template for personal attribute extraction."""

SYSTEM = "Extract personal attributes from the user's message. Respond with the required structured format."

USER = """Analyze the following message and extract any personal attributes mentioned.

## Current story context
{context}

## Known characters
{existing_people}

## User message
"{message}"

## Instructions
Extract attributes such as: age, occupation, location, personality, hobby, education, sex/gender, nickname, appearance, or any other descriptive fact about a character.

Kinship is never a personal attribute. Do not emit keys such as parent,
child, spouse, sibling, grandparent, grandchild, aunt, uncle, niece, nephew,
cousin, or their ``*_of`` forms. Named person-to-person kinship belongs only
to family relationship extraction, even when phrased possessively (for
example, "Kim is Jin's grandmother").

When both partners are explicitly named in a marriage or divorce statement,
do not emit marital_status attributes for either person. Family relationship
extraction owns that named-partner fact. Emit marital_status only when the
partner is unspecified, and never infer a partner from marital_status alone.

Each attribute should specify which character it belongs to, the attribute name, and its value. Populate the structured sex field only when male or female is explicitly supported; otherwise use unknown. For sex/gender facts, use key "sex" so the backend can store it as a structured Person property.

Classify the temporal operation conservatively:
- ADD: a compatible additional fact (especially hobbies, languages, preferences),
  or the first known value.
- CHANGE: an explicit state transition for a single-valued attribute, such as
  "became an engineer" or "moved to Boston".
- END: an explicit ending such as "no longer likes chess". Copy the exact
  attribute fact UUID from context into target_fact_id whenever available.
- CORRECT: the user explicitly says a recorded fact or its boundaries were
  wrong. CORRECT must copy one exact target_fact_id; never guess. Boundary
  corrections must copy exact TimelineEvent UUIDs. Set clear_valid_to only
  when the user explicitly corrects the fact to remain valid indefinitely.

Do not classify a contradiction or vague restatement as CORRECT. If an exact
target is unavailable, leave target_fact_id null so the backend can reject the
ambiguous destructive operation without mutation. Never invent fact or event
UUIDs. The backend, not the model, decides SINGLE versus MULTI cardinality.

For nickname or "also called" facts use key "nickname". The backend stores this as an alias rather than replacing the display name. When an attribute belongs to an unnamed relative, set person to null and include parent_names plus any sex/order evidence.

Assign a short message-local reference ID to the person and reuse it for the
same person throughout the message. Never emit a UUID. Only set is_distinct
when the message explicitly distinguishes another person with the same name;
then copy the shortest verbatim proof (such as "another Alex") into
distinct_evidence. Sex alone is not proof of distinct identity.
If the context lists message-local references already assigned by family
extraction, reuse those exact IDs for the same people.

The context may include ref=person:<UUID>. Copy an applicable complete token into existing_person_ref; never invent or alter one.

If no personal attributes are found, return an empty list.
"""
