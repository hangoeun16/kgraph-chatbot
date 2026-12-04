"""Prompt template for non-family relationship extraction."""

SYSTEM = "Extract social relationships from the user's message. Respond with the required structured format."

USER = """Analyze the following message and extract any non-family relationships.

## Current story context
{context}

## Known characters
{existing_people}

## User message
"{message}"

## Instructions
Look for social connections such as: likes, loves, dislikes, knows, friends_with, works_with, owns, wants.

For each relationship, identify:
- The source character
- The type of relation
- The target (can be another character or a concept like "pizza", "music")
- Whether the target is a person or a concept

Classify the temporal operation as ADD, CHANGE, END, or CORRECT. END and
CORRECT must copy an exact relationship:<UUID> from context into
target_relationship_id. CHANGE must identify the exact prior relationship in
previous_relationship_id. Do not guess destructive targets, and do not assume
that every social relation is exclusive. A later ADD does not end an earlier
relationship unless the message explicitly says so.

Assign short message-local reference IDs to Person sources and Person targets,
reusing one ID for each person throughout the message. Never emit UUIDs. Only
set an is_distinct field when the message explicitly distinguishes a new
same-name person, and include a shortest verbatim distinct_evidence phrase.
If the context lists message-local references already assigned by earlier
extractors, reuse those exact IDs for the same people.

Person names may be null when the message explicitly introduces an unnamed friend or other identifiable person. The context may contain ref=person:<UUID>; copy a relevant complete token into the matching existing_ref field and never invent one.

If no social relationships are found, return an empty list.
"""
