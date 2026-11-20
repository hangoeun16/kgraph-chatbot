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

Each attribute should specify which character it belongs to, the attribute name, and its value. Populate the structured sex field only when male or female is explicitly supported; otherwise use unknown. For sex/gender facts, use key "sex" so the backend can store it as a structured Person property.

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
