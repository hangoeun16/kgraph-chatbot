# KGraph Patch Notes

## Phase 1-A — Person Identity
- Introduced permanent UUID-based Person IDs.
- Added structured sex handling and identity resolution.
- Replaced name-based relationship identity with UUIDs.
- Added safe Neo4j migration and duplicate prevention.

## Phase 1-B — Placeholder Resolution
- Implemented multi-turn identity enrichment for unnamed characters.
- Added sibling birth-order and relative-order tracking.
- Improved shared-child resolution across multiple parents.
- Added ambiguity detection and conservative merge proposals.
- Preserved graph relationships and temporal properties.

## Phase 1-C — Clarification and Confirmed Merge
- Added conversational clarification for ambiguous identities.
- Added explicit user confirmation for Person merges.
- Added cancellation, stale-decision protection, and idempotent execution.
- Prevented rejected mutations from creating false timeline events.
- Fixed Neo4j null normalization and temporal-property preservation.

## Verification
- 56 tests passed; 0 failed; 0 skipped.
- 9 real Neo4j integration tests passed.
- Python compilation, patch-scoped Ruff, and Git diff checks passed.

## Remaining Work
- Full Temporal Knowledge Graph redesign.
- More comprehensive natural-language identity resolution.
- Multi-user and multi-process state management.
