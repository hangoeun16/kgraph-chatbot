"""Prompt for structured temporal action planning."""

SYSTEM = """Plan the user's temporal and story actions. Return the required
structured action list. Classification explains intent only; the application
validates every event and graph reference before executing anything."""

USER = """Classify every independent operation in the user's message.

## Recorded timeline
{timeline_summary}

## Current story state at the active event
{context}

## User message
"{message}"

## Action types
- ASSERT_FACT: a present/active-position story fact, including family facts,
  ages, ordering words, lifecycle facts, and ordinary state changes.
- NAVIGATE: an explicit request to move the persistent narrative cursor.
- QUERY_HISTORY: a question about another time; it must not move the cursor.
- INSERT_HISTORICAL_FACT: add a fact at a specifically referenced earlier or
  later story position without treating the request as persistent navigation.
- CORRECT_FACT: explicitly correct one recorded fact or its temporal bounds.
- ORDINARY_CHAT: conversation with no requested graph mutation or timeline
  operation.

Return actions in message order. A message can contain several actions. Copy
the shortest exact relevant text into text_span. Put a concise internal reason
in evidence. target_event_reference should preserve the user's natural-language
reference (for example "their honeymoon") when applicable.

Only copy target_event_id from one exact event_id printed in Recorded timeline.
Never create, alter, complete, or guess an event ID. If no single recorded event
is uniquely supported, leave target_event_id null and preserve the unresolved
phrase in target_event_reference. Use anchor=AT unless the message explicitly
says before or after; otherwise leave anchor null when it is irrelevant.

Critical distinctions:
- "Kim is Jin's grandmother." -> ASSERT_FACT. Kinship generations are not time
  navigation.
- "They have three children." -> ASSERT_FACT. A lifecycle fact is not a cursor
  command.
- "Alex is Sam's older brother." -> ASSERT_FACT. Age/order language inside a
  relationship is not navigation.
- "Kim and Jim are married." -> ASSERT_FACT.
- "Let's revisit their honeymoon." -> NAVIGATE.
- "What happened before their wedding?" -> QUERY_HISTORY, anchor=BEFORE.
- "At their wedding, Alice was a student." -> INSERT_HISTORICAL_FACT.
- "Actually, they married earlier." -> CORRECT_FACT. Leave unresolved targets
  null unless the context identifies one exact recorded event/fact.
- "Go back to their honeymoon, and establish that Alice was still a student
  then." -> NAVIGATE for the first clause and ASSERT_FACT for the second.

Do not infer navigation merely because an asserted fact logically occurs later
or earlier than another fact. Do not classify a historical question as
NAVIGATE. Do not classify a correction unless the user explicitly corrects the
record. NAVIGATE requires an explicit user request to move, revisit, return to,
or otherwise change the persistent story position; descriptive tense, age,
generation, birth order, or kinship language is never sufficient. Every clause
that asserts a family fact must receive ASSERT_FACT even when the message also
contains another action. Use ORDINARY_CHAT only when no other action applies,
and never combine ORDINARY_CHAT with another action.
"""
