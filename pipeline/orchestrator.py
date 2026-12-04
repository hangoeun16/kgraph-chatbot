"""Pipeline orchestrator: the central chat processing flow.

Replaces the old GirlyChatbot class. Coordinates all components:
moderation → time-shift detection → conflict check → extraction →
graph application → response streaming.

Each stage yields SSE events so the frontend can show natural
language status messages while the user waits.
"""

import asyncio
import logging
from dataclasses import dataclass
from uuid import uuid4
from collections.abc import AsyncGenerator

from openai import AsyncOpenAI

from extraction.client import LLMClient
from extraction.service import ExtractionService
from graph.store import GraphStore
from graph.temporal import TimelineManager, TimelineReferenceError
from memory.manager import MemoryManager
from models.events import StateChangeType, StreamEvent, StreamEventType
from models.character import name_key
from models.extraction import ConflictCheckResult, FamilyExtractionResult
from models.timeline import TemporalAction, TemporalActionType
from pipeline.applier import GraphApplier
from pipeline.clarification import ClarificationManager
from pipeline.error_handling import log_pipeline_exception, user_error_message
from pipeline.moderator import check_content_safety


logger = logging.getLogger(__name__)

# Chatbot personality prompt (neutral tone, no longer "girly")
_SYSTEM_PROMPT = """You are a helpful AI assistant that tracks characters \
and relationships in conversations.

IMPORTANT RULES:
- The person chatting with you is always "user" — never confuse them \
with character names mentioned in the story.
- ONLY use information listed in the story context provided.
- If the context says the knowledge graph is empty or doesn't mention \
someone, you know NOTHING about them.
- NEVER fabricate, assume, or hallucinate relationships or facts \
not in the context.
- Always accept new information the user tells you — do not question \
or correct them.
- Never expose internal identifiers, UUIDs, database terms, or extraction \
diagnostics in a response.
- Family relationships beyond what is directly stated (grandparent, \
uncle, cousin, etc.) are inferred automatically by the system. \
You may reference them if they appear in the context.

When responding:
- Be concise and helpful.
- Reference known character details naturally.
"""


@dataclass
class _MutationOutcome:
    events: list[StreamEvent]
    acknowledgement: str | None
    last_state: dict | None
    stopped: bool = False
    apply_result: object | None = None


@dataclass
class _StoryRuntime:
    timeline: TimelineManager
    applier: GraphApplier
    memory: MemoryManager
    clarifications: ClarificationManager


def _story_kwargs(story_id: str) -> dict[str, str]:
    return {} if story_id == "default" else {"story_id": story_id}


class ChatPipeline:
    """Async pipeline that processes a user message end-to-end.

    Usage:
        pipeline = ChatPipeline(
            openai_api_key="sk-...",
            neo4j_uri="bolt://localhost:7687",
            neo4j_user="neo4j",
            neo4j_password="password",
        )
        await pipeline.start()

        async for event in pipeline.handle_message("Kim married Jim"):
            # StreamEvent(type="status", content="Reviewing content...")
            # StreamEvent(type="token", content="Got")
            # StreamEvent(type="token", content=" it!")
            # StreamEvent(type="done", content="")
            ...

        await pipeline.shutdown()
    """

    def __init__(
        self,
        openai_api_key: str,
        neo4j_uri: str,
        neo4j_user: str,
        neo4j_password: str,
        model: str = "gpt-4o",
    ) -> None:
        self._openai_client = AsyncOpenAI(api_key=openai_api_key)
        self._llm = LLMClient(api_key=openai_api_key, model=model)
        self._extractor = ExtractionService(self._llm)
        self._store = GraphStore(neo4j_uri, neo4j_user, neo4j_password)
        self._timeline = TimelineManager(self._store)
        self._applier = GraphApplier(self._store, self._timeline)
        self._memory = MemoryManager(self._llm, window_size=20)
        self._clarifications = ClarificationManager(self._store, self._applier._resolver)
        self._story_lock = asyncio.Lock()
        self._story_runtimes: dict[str, _StoryRuntime] = {}
        self._active_story_id = "default"

    async def start(self) -> None:
        """Initialize connections and load state."""
        await self._store.connect()
        migration = await self._store.migrate_person_ids()
        if migration["assigned"]:
            print(
                f"Assigned permanent IDs to {migration['assigned']} legacy Persons."
            )
        await self._timeline.load()
        renamed = await self._store.canonicalize_person_names()
        if renamed:
            logger.info("Capitalized %s existing Person display names", renamed)
        self._story_runtimes["default"] = _StoryRuntime(
            self._timeline, self._applier, self._memory, self._clarifications
        )
        attribute_migration = await self._store.migrate_attribute_versions()
        if attribute_migration["unresolved"]:
            print(
                "AttributeVersion migration left unresolved legacy facts: "
                f"{attribute_migration['issues']}"
            )
        relationship_migration = await self._store.migrate_relationship_versions()
        if relationship_migration["unresolved"]:
            print(
                "RelationshipVersion migration left unresolved legacy facts: "
                f"{relationship_migration['issues']}"
            )

    async def shutdown(self) -> None:
        """Close connections."""
        await self._store.close()

    # ------------------------------------------------------------------
    # Main message handler
    # ------------------------------------------------------------------

    async def handle_message(
        self, message: str, story_id: str = "default"
    ) -> AsyncGenerator[StreamEvent, None]:
        """Serialize mutation work and activate isolated per-story state."""
        async with self._story_lock:
            await self._activate_story(story_id)
            async for event in self._handle_message_serialized(message, story_id):
                yield event

    async def _handle_message_serialized(
        self, message: str, story_id: str | None = None
    ) -> AsyncGenerator[StreamEvent, None]:
        """Process a user message through the full pipeline.

        Yields StreamEvent objects for the frontend:
        - STATUS events during pre-processing stages
        - TOKEN events during response streaming
        - DONE when complete
        - REJECTED if moderation or conflict blocks the message
        - ERROR on failure

        Args:
            message: The user's input text.

        Yields:
            StreamEvent instances.
        """
        story_id = story_id or getattr(self, "_active_story_id", "default")
        last_notified_state: dict | None = None
        stage = "moderation"
        try:
            # --- Stage 1: Content moderation ---
            yield _status("Reviewing content...")

            moderation = await check_content_safety(
                self._openai_client, message
            )
            if not moderation.is_safe:
                categories = ", ".join(moderation.flagged_categories)
                yield _rejected(f"Content flagged: {categories}")
                return

            stage = "state_read"
            last_notified_state = await self._read_character_map_state(story_id)

            # A pending same-name/partial-name question takes priority.
            take_identity = getattr(self._clarifications, "take_identity_answer", None)
            identity_answer = (
                await take_identity(message, **_story_kwargs(story_id))
                if take_identity is not None else None
            )
            if identity_answer is not None and identity_answer.consumed:
                if identity_answer.payload is None:
                    yield StreamEvent(type=StreamEventType.TOKEN,
                                      content=identity_answer.reply)
                    yield StreamEvent(type=StreamEventType.DONE)
                    return
                async for event in self._resume_identity_decision(
                    identity_answer, story_id, last_notified_state
                ):
                    yield event
                return

            # Handle an explicit answer to a previously offered identity decision.
            consumed, response, changes = await self._clarifications.respond(
                message, **_story_kwargs(story_id)
            )
            if consumed:
                if changes:
                    timeline_written = await self._record_applied_timeline(
                        changes, message
                    )
                    notification, last_notified_state = (
                        await self._state_changed_since(
                            last_notified_state,
                            self._change_type_for_result(
                                changes, timeline_written=timeline_written
                            ),
                        )
                    )
                    if notification:
                        yield notification
                yield StreamEvent(type=StreamEventType.TOKEN, content=response)
                yield StreamEvent(type=StreamEventType.DONE)
                return

            # --- Stage 2: Structured temporal action planning ---
            stage = "timeline_detection"
            yield _status("Checking the timeline...")

            context = await self._store.build_context_string(
                self._timeline.active_event_order,
                event_id=self._timeline.active_event_id,
                story_id=story_id,
            )
            timeline_summary = self._timeline.build_timeline_summary()

            # Family extraction is independent of temporal intent planning.
            # It runs for every message so a mistaken navigation/chat label can
            # never prevent an explicitly asserted relationship from reaching
            # the graph application path.
            stage = "family_extraction"
            yield _status("Understanding family relationships...")
            existing_people = await self._get_existing_people(story_id)
            identity_context = await self._store.build_extraction_context(
                **_story_kwargs(story_id)
            )
            relationship_context = (
                await self._store.build_relationship_reference_context(
                    self._timeline.active_event_id,
                    **_story_kwargs(story_id),
                )
            )
            family_context = (
                context
                + "\n\nInternal identity records (for extraction only):\n"
                + identity_context
                + "\n\nTemporal RelationshipVersion references (internal; copy "
                "exact IDs for CORRECT/END/CHANGE):\n"
                + relationship_context
            )
            family_result = await self._extractor.extract_family(
                message=message,
                context=family_context,
                existing_people=existing_people,
                timeline_summary=timeline_summary,
            )

            stage = "timeline_detection"
            temporal_plan = await self._extractor.plan_temporal_actions(
                message=message,
                context=context,
                timeline_summary=timeline_summary,
            )

            mutation_types = {
                TemporalActionType.ASSERT_FACT,
                TemporalActionType.INSERT_HISTORICAL_FACT,
                TemporalActionType.CORRECT_FACT,
            }
            if self._has_family_information(family_result) and not any(
                action.action_type in mutation_types
                for action in temporal_plan.actions
            ):
                # The structured family extractor is authoritative for family
                # assertions. Drop a competing navigation-only interpretation;
                # genuine navigation wording is instructed not to extract an
                # asserted family relationship in the first place.
                retained = [
                    action for action in temporal_plan.actions
                    if action.action_type not in {
                        TemporalActionType.NAVIGATE,
                        TemporalActionType.ORDINARY_CHAT,
                    }
                ]
                retained.append(TemporalAction(
                    action_type=TemporalActionType.ASSERT_FACT,
                    text_span=message,
                    evidence=(
                        "Structured family extraction found an explicit family "
                        "assertion that must reach graph application."
                    ),
                ))
                temporal_plan = temporal_plan.model_copy(update={
                    "actions": retained,
                })
            mutation_actions = [
                action for action in temporal_plan.actions
                if action.action_type in mutation_types
            ]
            navigation_actions = [
                action for action in temporal_plan.actions
                if action.action_type is TemporalActionType.NAVIGATE
            ]
            query_actions = [
                action for action in temporal_plan.actions
                if action.action_type is TemporalActionType.QUERY_HISTORY
            ]
            temporal_notes: list[str] = []

            # Resolve every navigation before committing any of them. This
            # prevents a multi-navigation request from partially moving the
            # cursor, while a malformed navigation can coexist with a valid
            # independent assertion.
            navigation_targets = []
            try:
                navigation_targets = [
                    self._timeline.resolve_action_event(action)
                    for action in navigation_actions
                ]
            except TimelineReferenceError as exc:
                navigation_targets = []
                temporal_notes.append(
                    "The requested navigation was unresolved, so the cursor "
                    "did not move."
                )
                if not mutation_actions and not query_actions:
                    logger.info(
                        "Timeline navigation rejected story_id=%s detail=%s",
                        story_id,
                        exc,
                    )
                    yield _rejected(
                        "The timeline reference is missing or ambiguous; "
                        "the story position was not changed."
                    )
                    return

            navigation_committed = False
            for action, target in zip(navigation_actions, navigation_targets):
                try:
                    await self._timeline.navigate_to_event(target.event_id)
                except TimelineReferenceError as exc:
                    # The target was prevalidated; this protects against a
                    # concurrent state change without blocking fact actions.
                    temporal_notes.append(
                        "The requested navigation could not be committed."
                    )
                    if not mutation_actions:
                        logger.info(
                            "Timeline navigation commit rejected story_id=%s detail=%s",
                            story_id,
                            exc,
                        )
                        yield _rejected(
                            "The timeline reference could not be applied; "
                            "the story position was not changed."
                        )
                        return
                    break
                navigation_committed = True
                notification, last_notified_state = await self._state_changed_since(
                    last_notified_state, StateChangeType.NAVIGATION
                )
                if notification:
                    # Navigation is already committed.  Notify before later
                    # extraction or mutation work can reject this message.
                    yield notification
                # Rebuild context at the new time point.
                context = await self._store.build_context_string(
                    self._timeline.active_event_order,
                    event_id=self._timeline.active_event_id,
                    story_id=story_id,
                )
                yield _status("Moving to the requested story event...")

            # Resolve historical mutations without moving the cursor. Multiple
            # clauses may share one exact anchor; incompatible anchors are
            # preserved as ambiguity instead of guessed into one event.
            historical_targets = []
            executable_actions = []
            for action in mutation_actions:
                if action.action_type is TemporalActionType.INSERT_HISTORICAL_FACT:
                    try:
                        target = self._timeline.resolve_action_event(action)
                    except TimelineReferenceError:
                        temporal_notes.append(
                            "A historical fact position was unresolved and was "
                            "not applied."
                        )
                        continue
                    historical_targets.append(target)
                elif (
                    action.action_type is TemporalActionType.CORRECT_FACT
                    and action.target_event_id is not None
                ):
                    try:
                        historical_targets.append(
                            self._timeline.resolve_action_event(action)
                        )
                    except TimelineReferenceError:
                        temporal_notes.append(
                            "A correction position was unresolved and was not applied."
                        )
                        continue
                executable_actions.append(action)

            target_ids = {str(target.event_id) for target in historical_targets}
            if len(target_ids) > 1:
                yield _rejected(
                    "The historical facts refer to different story events. "
                    "Please submit each event update separately."
                )
                return

            historical_target = historical_targets[0] if historical_targets else None
            historical_mutation = historical_target is not None or (
                navigation_committed and bool(executable_actions)
            )
            mutation_event_id = (
                str(historical_target.event_id)
                if historical_target is not None
                else self._timeline.active_event_id if historical_mutation else None
            )
            if historical_target is not None:
                mutation_context = await self._store.build_context_string(
                    self._timeline.get_event_query_order(historical_target.event_id),
                    event_id=str(historical_target.event_id),
                    story_id=story_id,
                )
            else:
                mutation_context = context

            family_acknowledgement = None
            if executable_actions:
                mutation_message = " ".join(
                    dict.fromkeys(action.text_span for action in executable_actions)
                )

                # --- Stage 3: Conflict detection ---
                stage = "conflict_detection"
                yield _status("Comparing with existing information...")
                conflict = await self._check_conflict_safe(
                    mutation_message, mutation_context
                )
                deferred_conflict = None
                if conflict and conflict.has_conflict:
                    known = {name_key(name) for name in existing_people}
                    if (
                        name_key(conflict.subject) in known
                        and self._has_family_information(family_result)
                    ):
                        deferred_conflict = conflict
                    else:
                        yield _rejected(self._conflict_rejection_text(conflict))
                        return

                # --- Stage 4: Information extraction ---
                stage = "extraction"
                yield _status("Understanding relationships...")
                family_result, attr_result, social_result = await self._extract_all(
                    message=mutation_message,
                    context=(
                        mutation_context
                        + "\n\nInternal identity records (for extraction only):\n"
                        + identity_context
                    ),
                    existing_people=existing_people,
                    timeline_summary=self._timeline.build_timeline_summary(),
                    reference_event_id=mutation_event_id,
                    family_result=family_result,
                )

                logger.debug(
                    "Extracted family operations story=%s count=%s relations=%s",
                    story_id, len(family_result.relationships),
                    [(relation.relation.value, relation.operation.value)
                     for relation in family_result.relationships],
                )

                if any(
                    action.action_type is TemporalActionType.CORRECT_FACT
                    for action in executable_actions
                ) and not self._has_unique_correction_target(
                    family_result, attr_result, social_result
                ):
                    yield _rejected(
                        "The correction did not identify one exact recorded fact. "
                        "No story changes were made."
                    )
                    return

                if historical_mutation and self._has_unsupported_historical_mutations(
                    family_result, attr_result, social_result
                ):
                    yield _rejected(
                        "This historical position supports AttributeVersion and "
                        "RelationshipVersion changes between existing endpoints, "
                        "but Person identity mutations remain read-only."
                    )
                    return

                # --- Stage 5: Apply to graph ---
                stage = "graph_update"
                payload = {
                    "message": message,
                    "mutation_message": mutation_message,
                    "family": family_result,
                    "attributes": attr_result,
                    "social": social_result,
                    "mutation_event_id": mutation_event_id,
                    "historical_mutation": historical_mutation,
                    "contradiction": deferred_conflict,
                    "overrides": {},
                    "notes": [],
                }
                question = await self._ask_identity_if_needed(payload, story_id)
                if question:
                    yield StreamEvent(
                        type=StreamEventType.AMBIGUITY, content=question
                    )
                    yield StreamEvent(type=StreamEventType.DONE)
                    return
                if self._unanswered_contradiction(payload):
                    yield _rejected(
                        self._conflict_rejection_text(deferred_conflict)
                    )
                    return
                yield _status("Updating the story graph...")
                outcome = await self._apply_mutation(
                    story_id=story_id,
                    family_result=family_result,
                    attr_result=attr_result,
                    social_result=social_result,
                    mutation_message=mutation_message,
                    mutation_event_id=mutation_event_id,
                    historical_mutation=historical_mutation,
                    identity_overrides=payload["overrides"],
                    last_notified_state=last_notified_state,
                )
                last_notified_state = outcome.last_state
                for event in outcome.events:
                    yield event
                if outcome.stopped:
                    return
                family_acknowledgement = outcome.acknowledgement

            # Resolver issues are diagnostic records, not automatically questions.
            # ClarificationManager is the single user-facing gate because it only
            # offers decisions that select a specific existing Person and can be
            # replayed safely.  A successful aggregate operation (for example,
            # creating/counting an unnamed child group) can legitimately coexist
            # with a diagnostic from another extraction pass.

            # --- Stage 6: Stream response ---
            stage = "response_generation"
            yield _status("")  # Clear status message

            # Record user turn in conversation memory
            self._memory.add_user_turn(
                message, self._timeline.active_event_order
            )

            if family_acknowledgement is not None:
                self._memory.add_assistant_turn(
                    family_acknowledgement, self._timeline.active_event_order
                )
                await self._memory.compress_if_needed()
                yield StreamEvent(
                    type=StreamEventType.TOKEN,
                    content=family_acknowledgement,
                )
                yield StreamEvent(type=StreamEventType.DONE)
                return

            # Build unified response context. Historical queries use a
            # temporary read position and never alter the persisted cursor.
            graph_context = None
            for action in query_actions:
                try:
                    query_target = self._timeline.resolve_action_event(action)
                except TimelineReferenceError:
                    temporal_notes.append(
                        "The historical query reference is unresolved; explain "
                        "that ambiguity without choosing an event."
                    )
                    continue
                graph_context = await self._store.build_context_string(
                    self._timeline.get_event_query_order(query_target.event_id),
                    event_id=str(query_target.event_id),
                    story_id=story_id,
                )
                break
            if graph_context is None:
                graph_context = await self._store.build_context_string(
                    self._timeline.active_event_order,
                    event_id=self._timeline.active_event_id,
                    story_id=story_id,
                )
            if query_actions:
                graph_context += (
                    "\n\nRecorded timeline for this historical question:\n"
                    + self._timeline.build_timeline_summary()
                )
            if temporal_notes:
                graph_context += "\n\nTemporal action notes:\n- " + "\n- ".join(
                    temporal_notes
                )
            full_context = await self._memory.build_context(graph_context)

            full_response = ""
            async for token in self._llm.stream_chat(
                system=_SYSTEM_PROMPT,
                context=full_context,
                user_message=message,
            ):
                full_response += token
                yield StreamEvent(type=StreamEventType.TOKEN, content=token)

            # Record assistant turn and compress if needed
            self._memory.add_assistant_turn(
                full_response, self._timeline.active_event_order
            )
            await self._memory.compress_if_needed()

            yield StreamEvent(type=StreamEventType.DONE)

        except Exception as exc:  # noqa: BLE001 - stream boundary reports failures
            log_pipeline_exception(
                logger,
                exc,
                stage=stage,
                story_id=story_id,
            )
            if last_notified_state is not None:
                try:
                    notification, last_notified_state = (
                        await self._state_changed_since(
                            last_notified_state, StateChangeType.RECOVERY
                        )
                    )
                    if notification:
                        yield notification
                except Exception as state_error:  # noqa: BLE001
                    log_pipeline_exception(
                        logger,
                        state_error,
                        stage="state_recovery",
                        story_id=story_id,
                    )
            yield StreamEvent(
                type=StreamEventType.ERROR,
                content=user_error_message(exc, stage=stage),
            )

    # ------------------------------------------------------------------
    # Memory management
    # ------------------------------------------------------------------

    async def clear_memory(self, story_id: str = "default") -> dict:
        """Explicitly delete one story while preserving every other story."""
        lock = getattr(self, "_story_lock", None)
        if lock is None:
            state = await self._store.clear(**_story_kwargs(story_id))
        else:
            async with lock:
                await self._activate_story(story_id)
                state = await self._store.clear(**_story_kwargs(story_id))
        self._timeline = TimelineManager(self._store, story_id)
        self._applier._timeline = self._timeline
        self._clarifications.clear()
        self._memory.clear()
        if hasattr(self, "_story_runtimes"):
            self._story_runtimes[story_id] = _StoryRuntime(
                self._timeline, self._applier, self._memory, self._clarifications
            )
        return {
            "message": "Memory cleared!",
            "state_changed": StreamEvent.state_changed(
                story_id=str(state.get("story_id") or story_id),
                active_event_id=state.get("active_event_id"),
                state_revision=int(state.get("state_revision") or 0),
                change_type=StateChangeType.CLEAR,
            ),
        }

    async def new_conversation(self) -> dict:
        """Create an empty isolated story without deleting prior stories."""
        story_id = str(uuid4())
        async with self._story_lock:
            await self._activate_story(story_id)
            state = await self._read_character_map_state(story_id)
        return {
            "story_id": story_id,
            "message": "New conversation started.",
            "state_changed": StreamEvent.state_changed(
                story_id=story_id,
                active_event_id=None,
                state_revision=state["state_revision"],
                change_type=StateChangeType.CLEAR,
            ),
        }

    async def get_graph_data(self, story_id: str = "default") -> dict:
        """Get graph data for frontend visualization."""
        return await self._store.get_graph_data(story_id)

    async def get_character_map(self, story_id: str = "default") -> dict:
        """Get the authoritative active-event Character Map snapshot."""
        return await self._store.get_character_map_snapshot(story_id)

    async def _activate_story(self, story_id: str) -> None:
        """Load and select one runtime while the pipeline mutation lock is held."""
        story_id = str(story_id).strip()
        if not story_id:
            raise ValueError("story_id cannot be blank")
        runtimes = getattr(self, "_story_runtimes", None)
        if runtimes is None:
            # Backward compatibility for focused tests constructed with __new__.
            self._active_story_id = story_id
            return
        runtime = runtimes.get(story_id)
        if runtime is None:
            await self._store.ensure_story(story_id)
            timeline = TimelineManager(self._store, story_id)
            await timeline.load()
            applier = GraphApplier(self._store, timeline)
            runtime = _StoryRuntime(
                timeline,
                applier,
                MemoryManager(self._llm, window_size=20),
                ClarificationManager(self._store, applier._resolver),
            )
            runtimes[story_id] = runtime
        self._timeline = runtime.timeline
        self._applier = runtime.applier
        self._memory = runtime.memory
        self._clarifications = runtime.clarifications
        self._active_story_id = story_id

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    async def _read_character_map_state(self, story_id: str = "default") -> dict:
        """Read the persisted revision used by snapshots and notifications."""
        state = dict(await self._store.get_timeline_state(story_id) or {})
        return {
            "story_id": str(state.get("story_id") or story_id),
            "active_event_id": state.get("active_event_id"),
            "state_revision": int(state.get("state_revision") or 0),
        }

    async def _state_changed_since(
        self,
        previous: dict,
        change_type: StateChangeType,
    ) -> tuple[StreamEvent | None, dict]:
        """Return a notification only when a committed revision advanced."""
        current = await self._read_character_map_state(previous["story_id"])
        if current["state_revision"] <= previous["state_revision"]:
            return None, previous
        return StreamEvent.state_changed(
            story_id=current["story_id"],
            active_event_id=current["active_event_id"],
            state_revision=current["state_revision"],
            change_type=change_type,
        ), current

    @staticmethod
    def _change_type_for_result(
        apply_result,
        *,
        timeline_written: bool,
    ) -> StateChangeType:
        kinds = {operation.kind for operation in apply_result.applied}
        if "confirmed_merge" in kinds:
            return StateChangeType.PERSON_MERGED
        if kinds & {"family_relationship", "child_group"}:
            return StateChangeType.FAMILY_RELATIONSHIP
        if kinds & {"child_naming", "rename", "person_enrichment"}:
            return StateChangeType.PERSON_IDENTITY
        if timeline_written or apply_result.timeline_event_created:
            return StateChangeType.TIMELINE_EVENT
        return StateChangeType.PERSON_CREATED

    async def _apply_mutation(
        self, *, story_id, family_result, attr_result, social_result,
        mutation_message, mutation_event_id, historical_mutation,
        identity_overrides, last_notified_state,
    ) -> _MutationOutcome:
        events: list[StreamEvent] = []
        mutation_order = (
            self._timeline.get_event_query_order(mutation_event_id)
            if historical_mutation and mutation_event_id is not None
            else self._timeline.next_append_fact_order()
        )
        applied = await self._applier.apply_all(
            family_result, attr_result, social_result,
            message=mutation_message,
            temporal_order=mutation_order,
            temporal_event_id=mutation_event_id,
            historical_attribute_only=historical_mutation,
            story_id=story_id,
            identity_overrides=identity_overrides,
        )
        if applied.ambiguous or applied.skipped:
            logger.warning(
                "Family mutation unresolved: story=%s requested=%s "
                "skipped=%s ambiguous=%s",
                story_id,
                [(r.relation.value, r.operation.value) for r in family_result.relationships],
                [(op.kind, op.reason) for op in applied.skipped],
                [(op.kind, op.reason) for op in applied.ambiguous],
            )
        if applied.merge_proposals:
            logger.info("Unresolved Person equivalence proposals: %s",
                        len(applied.merge_proposals))
        timeline_written = await self._record_applied_timeline(
            applied, mutation_message,
            expected_fact_order=None if historical_mutation else mutation_order,
        )
        notification, last_notified_state = await self._state_changed_since(
            last_notified_state,
            self._change_type_for_result(
                applied, timeline_written=timeline_written,
            ),
        )
        if notification:
            events.append(notification)
        clarification_question = await self._clarifications.propose(
            applied, **_story_kwargs(story_id)
        )
        if clarification_question:
            events.append(StreamEvent(
                type=StreamEventType.AMBIGUITY, content=clarification_question
            ))
            events.append(StreamEvent(type=StreamEventType.DONE))
            return _MutationOutcome(events, None, last_notified_state,
                                    stopped=True, apply_result=applied)

        requested = len(family_result.relationships)
        acknowledgement = None
        if requested:
            committed = sum(op.kind == "family_relationship" for op in applied.applied)
            existed = sum(op.kind == "family_relationship_existing" for op in applied.applied)
            accepted = committed + existed
            if accepted == requested:
                if committed:
                    label = "relationship update" if requested == 1 else "relationship updates"
                    acknowledgement = f"Saved {requested} family {label}."
                else:
                    acknowledgement = (
                        "That family relationship is already recorded." if requested == 1
                        else "Those family relationships are already recorded."
                    )
            elif accepted:
                acknowledgement = (
                    f"Saved {accepted} of {requested} family relationship updates. "
                    "The remaining relationship could not be saved safely."
                )
            else:
                acknowledgement = (
                    "I couldn't save the family relationship. No relationship "
                    "change was committed." if requested == 1
                    else "I couldn't save the family relationships. No "
                    "relationship change was committed."
                )
        return _MutationOutcome(events, acknowledgement, last_notified_state,
                                apply_result=applied)

    async def _ask_identity_if_needed(self, payload, story_id):
        preflight = getattr(self._applier, "preflight_identities", None)
        if preflight is None:
            return None
        question = await preflight(
            payload["family"], payload["attributes"], payload["social"],
            message=payload["mutation_message"], story_id=story_id,
            identity_overrides=payload["overrides"],
            contradiction=payload["contradiction"],
        )
        if question is None:
            return None
        return await self._clarifications.propose_identity(
            question, payload, **_story_kwargs(story_id)
        )

    @staticmethod
    def _unanswered_contradiction(payload: dict) -> bool:
        conflict = payload.get("contradiction")
        if conflict is None:
            return False
        return name_key(conflict.subject) not in {
            name_key(name) for name in payload.get("overrides") or {}
        }

    @staticmethod
    def _conflict_rejection_text(conflict: ConflictCheckResult) -> str:
        return f"Conflict: {conflict.subject} — {conflict.explanation}"

    async def _resume_identity_decision(
        self, answer, story_id: str, last_notified_state
    ) -> AsyncGenerator[StreamEvent, None]:
        if answer.payload is None:
            yield StreamEvent(type=StreamEventType.TOKEN, content=answer.reply)
            yield StreamEvent(type=StreamEventType.DONE)
            return
        payload = answer.payload
        # Multi-person message: ask the next pending question before any facts
        # from the original message are written.
        question = await self._ask_identity_if_needed(payload, story_id)
        if question:
            yield StreamEvent(type=StreamEventType.AMBIGUITY, content=question)
            yield StreamEvent(type=StreamEventType.DONE)
            return
        if self._unanswered_contradiction(payload):
            yield _rejected(self._conflict_rejection_text(payload["contradiction"]))
            return
        yield _status("Updating the story graph...")
        outcome = await self._apply_mutation(
            story_id=story_id,
            family_result=payload["family"],
            attr_result=payload["attributes"],
            social_result=payload["social"],
            mutation_message=payload["mutation_message"],
            mutation_event_id=payload["mutation_event_id"],
            historical_mutation=payload["historical_mutation"],
            identity_overrides=payload["overrides"],
            last_notified_state=last_notified_state,
        )
        for event in outcome.events:
            yield event
        if outcome.stopped:
            return
        notes = list(payload.get("notes") or [])
        if payload.get("post_commit_names"):
            # Naming only when original operations all applied or were existing;
            # never link a name in response to an entirely rejected update.
            original = len(payload["family"].relationships)
            completed = sum(
                op.kind in {"family_relationship", "family_relationship_existing"}
                for op in outcome.apply_result.applied
            )
            if (outcome.apply_result.applied and completed == original
                    and not outcome.apply_result.skipped
                    and not outcome.apply_result.ambiguous):
                for pid, name in payload["post_commit_names"]:
                    await self._clarifications.link_confirmed_name(pid, name, story_id)
                notification, _ = await self._state_changed_since(
                    outcome.last_state, StateChangeType.PERSON_IDENTITY
                )
                if notification:
                    yield notification
            else:
                notes.append("The requested name link was not applied because the mutation did not complete.")
        fallback = (
            "Saved." if outcome.apply_result.applied
            else "No new facts were saved."
        )
        reply = " ".join(
            item for item in (*notes, outcome.acknowledgement or fallback)
            if item
        )
        self._memory.add_user_turn(
            payload["message"], self._timeline.active_event_order
        )
        self._memory.add_assistant_turn(reply, self._timeline.active_event_order)
        await self._memory.compress_if_needed()
        yield StreamEvent(type=StreamEventType.TOKEN, content=reply)
        yield StreamEvent(type=StreamEventType.DONE)

    async def _check_conflict_safe(
        self, message: str, context: str
    ) -> ConflictCheckResult | None:
        """Run conflict detection, skipping if naming or no context."""
        if not context or "empty" in context.lower():
            return None

        # Check if user is naming placeholders → skip conflict check
        naming = await self._extractor.check_naming(
            message=message, context=context
        )
        if naming.is_naming_unnamed:
            return None

        return await self._extractor.check_conflict(
            message=message, context=context
        )

    async def _get_existing_people(self, story_id: str = "default") -> list[str]:
        """Get list of named characters from the graph."""
        records = await self._store.get_all_context(**_story_kwargs(story_id))
        return [r["name"] for r in records if r.get("name")]

    async def _extract_all(
        self,
        message: str,
        context: str,
        existing_people: list[str],
        timeline_summary: str,
        reference_event_id: str | None = None,
        family_result: FamilyExtractionResult | None = None,
    ):
        """Run all three extraction steps.

        Currently sequential. Could be parallelized with asyncio.gather
        if extraction steps are confirmed independent.
        """
        reference_event_id = (
            reference_event_id
            if reference_event_id is not None
            else self._timeline.active_event_id
        )
        relationship_fact_context = await self._store.build_relationship_reference_context(
            reference_event_id,
            **_story_kwargs(getattr(self, "_active_story_id", "default")),
        )
        context += (
            "\n\nTemporal RelationshipVersion references (internal; copy exact "
            "IDs for CORRECT/END/CHANGE):\n" + relationship_fact_context
        )
        if family_result is None:
            family_result = await self._extractor.extract_family(
                message=message,
                context=context,
                existing_people=existing_people,
                timeline_summary=timeline_summary,
            )

        family_reference_guide = self._message_reference_guide(family_result)
        attribute_context = self._with_reference_guide(
            context, family_reference_guide
        )
        attribute_fact_context = await self._store.build_attribute_reference_context(
            reference_event_id,
            **_story_kwargs(getattr(self, "_active_story_id", "default")),
        )
        attribute_context += (
            "\n\nTemporal AttributeVersion references (internal; copy exact IDs "
            "for CORRECT/END):\n" + attribute_fact_context
        )

        attr_result = await self._extractor.extract_attributes(
            message=message,
            context=attribute_context,
            existing_people=existing_people,
        )

        combined_reference_guide = family_reference_guide + self._message_reference_guide(
            attr_result
        )

        social_result = await self._extractor.extract_social(
            message=message,
            context=self._with_reference_guide(
                context, combined_reference_guide
            ),
            existing_people=existing_people,
        )

        return family_result, attr_result, social_result

    @staticmethod
    def _has_family_information(result: FamilyExtractionResult) -> bool:
        """Return whether structured extraction found a family mutation."""
        return any(
            getattr(result, field_name)
            for field_name in FamilyExtractionResult.model_fields
        )

    @staticmethod
    def _with_reference_guide(context: str, entries: list[tuple[str, str]]) -> str:
        if not entries:
            return context
        unique = list(dict.fromkeys(entries))
        guide = ", ".join(f"{reference}={label}" for reference, label in unique)
        return (
            context
            + "\n\nMessage-local references already assigned; reuse these exactly: "
            + guide
        )

    @staticmethod
    def _message_reference_guide(result) -> list[tuple[str, str]]:
        entries: list[tuple[str, str]] = []

        def add(reference, label):
            if reference and label:
                entries.append((reference, label))

        for relation in getattr(result, "relationships", []):
            if hasattr(relation, "person1_reference_id"):
                add(relation.person1_reference_id, relation.person1 or "unnamed person")
                add(relation.person2_reference_id, relation.person2 or "unnamed person")
            else:
                add(relation.person_reference_id, relation.person or "unnamed person")
                if getattr(relation, "target_is_person", False):
                    add(relation.target_reference_id, relation.target or "unnamed person")
        for attribute in getattr(result, "attributes", []):
            add(attribute.person_reference_id, attribute.person or "unnamed person")
        for enrichment in getattr(result, "person_enrichments", []):
            add(
                enrichment.subject_reference_id,
                enrichment.subject_name or enrichment.description or "unnamed person",
            )
            add(
                enrichment.relative_to_reference_id,
                enrichment.relative_to_name or "relative sibling",
            )
        for child_group in getattr(result, "child_counts", []):
            for reference, parent in zip(
                child_group.parent_reference_ids, child_group.parents
            ):
                add(reference, parent)
        for naming in getattr(result, "child_namings", []):
            add(naming.parent_reference_id, naming.parent)
        for rename in getattr(result, "renames", []):
            add(rename.existing_reference_id, rename.existing_name)
        return entries

    @staticmethod
    def _has_extracted_mutations(family, attributes, social) -> bool:
        return any((
            family.relationships,
            family.person_enrichments,
            family.child_counts,
            family.child_namings,
            family.renames,
            family.equivalences,
            attributes.attributes,
            social.relationships,
        ))

    @staticmethod
    def _has_unique_correction_target(family, attributes, social) -> bool:
        """Require every destructive correction to name one stored fact."""
        corrections = []
        for relation in family.relationships:
            if getattr(relation.operation, "value", relation.operation) == "correct":
                corrections.append(relation.target_relationship_id)
        for attribute in attributes.attributes:
            if getattr(attribute.operation, "value", attribute.operation) == "correct":
                corrections.append(attribute.target_fact_id)
        for relation in social.relationships:
            if getattr(relation.operation, "value", relation.operation) == "correct":
                corrections.append(relation.target_relationship_id)
        return bool(corrections) and all(corrections)

    @staticmethod
    def _has_unsupported_historical_mutations(family, attributes, social) -> bool:
        special_attribute = any(
            attribute.key.strip().lower()
            in {"sex", "gender", "nickname", "alias", "also called"}
            for attribute in attributes.attributes
        )
        new_family_identity = any(
            relation.person1 is None or relation.person2 is None
            or relation.person1_is_distinct or relation.person2_is_distinct
            for relation in family.relationships
        )
        new_social_identity = any(
            relation.person is None or (
                relation.target_is_person and relation.target is None
            ) or relation.person_is_distinct or relation.target_is_distinct
            for relation in social.relationships
        )
        return special_attribute or new_family_identity or new_social_identity or any((
            family.person_enrichments,
            family.child_counts,
            family.child_namings,
            family.renames,
            family.equivalences,
        ))

    async def _record_applied_timeline(
        self,
        apply_result,
        message: str,
        *,
        expected_fact_order: int | None = None,
    ) -> bool:
        """Append one event only for graph facts that were actually accepted."""
        fact_changes = [
            operation for operation in apply_result.applied
            if operation.kind not in {
                "confirmed_merge", "family_relationship_existing"
            }
        ]
        if apply_result.timeline_event_id:
            # AttributeVersion writes either reused the validated historical
            # event or created their append event atomically with the fact.
            if (
                apply_result.timeline_event_created
                and fact_changes
                and hasattr(self._timeline, "describe_event")
            ):
                await self._timeline.describe_event(
                    apply_result.timeline_event_id,
                    "; ".join(
                        operation.description for operation in fact_changes
                    ),
                    message,
                )
            return bool(apply_result.timeline_event_created)
        if fact_changes:
            description = "; ".join(
                operation.description for operation in fact_changes
            )
            if hasattr(self._timeline, "append_event"):
                await self._timeline.append_event(
                    description,
                    message,
                    expected_fact_order=expected_fact_order,
                )
            else:
                await self._timeline.record_event(description, message)
            return True
        return False

    @staticmethod
    def _summarize_family_event(result) -> str:
        """Create a brief description of extracted family changes."""
        parts = []
        for rel in result.relationships:
            parts.append(
                f"{rel.person1} is {rel.relation.value} {rel.person2}"
            )
        for cc in result.child_counts:
            parents = " & ".join(cc.parents)
            parts.append(f"{parents} have {cc.count} children")
        for cn in result.child_namings:
            parts.append(f"{cn.parent}'s child named {cn.child_name}")
        for rename in result.renames:
            parts.append(
                f"{rename.existing_name} is now called {rename.new_name}"
            )
        return "; ".join(parts) if parts else "Story updated"


# ------------------------------------------------------------------
# SSE event helpers
# ------------------------------------------------------------------


def _status(content: str) -> StreamEvent:
    return StreamEvent(type=StreamEventType.STATUS, content=content)


def _rejected(content: str) -> StreamEvent:
    return StreamEvent(type=StreamEventType.REJECTED, content=content)
