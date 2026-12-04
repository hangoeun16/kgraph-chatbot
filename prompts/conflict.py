"""Prompt templates for conflict detection and placeholder naming detection."""

# ---------------------------------------------------------------------------
# Conflict detection
# ---------------------------------------------------------------------------

CONFLICT_SYSTEM = "Detect factual contradictions between new and existing information. Respond with the required structured format."

CONFLICT_USER = """Check whether the new statement directly contradicts any existing information.

## Existing story information
{context}

## New statement
"{message}"

## What counts as a conflict
A conflict is ONLY a direct factual contradiction:
- Same character has TWO DIFFERENT values for the same attribute (e.g. "Jim is 45" then "Jim is 30")
- Same character has TWO DIFFERENT spouses (e.g. "Jim married Mary" then "Jim married Sue")
- A stated fact is directly negated
- A family-role expression logically entails an incompatible identity fact for
  the same character. Interpret the complete sentence semantically: wife,
  mother, daughter, and sister entail female for the person bearing that role;
  husband, father, son, and brother entail male. Possessive word order does not
  move the entailed fact to the possessor. For example, if Kim is recorded as
  female, "Kim is Bob's son" conflicts for Kim, while "Jim is Kim's son" says
  Jim is male and does not conflict with Kim's sex.

## What is NOT a conflict
- Adding new characters or relationships
- Providing more details about existing characters
- Naming previously unnamed characters
- Explicitly renaming an existing character (for example, "Emma is now called Sophia")
- An explicit temporal transition ("became an engineer", "moved to Boston")
- An explicit ending ("no longer likes chess")
- An explicit correction of a previously recorded fact
- Expanding the story with new information
- A new parent, child, sibling, job, or other compatible fact about the same
  character

Evaluate only asserted present facts. Do not report a contradiction for a
question, hypothetical, negated family expression, uncertain possibility, or
an explicitly historical transition merely because its words differ from the
current context.

Default to no conflict if uncertain.
"""

# ---------------------------------------------------------------------------
# Placeholder naming detection
# ---------------------------------------------------------------------------

NAMING_SYSTEM = "Determine if the user is naming previously unnamed characters. Respond with the required structured format."

NAMING_USER = """Is the user providing names for previously unnamed characters?

## Existing story information
{context}

## New statement
"{message}"

## Instructions
Return true only if the message appears to be giving a real name to a character that currently exists as an unnamed placeholder (e.g. "the oldest is called Rick" when there are unnamed children).
"""
