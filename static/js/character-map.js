import * as d3 from "d3";
import ELK from "elkjs/lib/elk.bundled.js";

const SVG_NS = "http://www.w3.org/2000/svg";
const CARD_WIDTH = 156;
const CARD_HEIGHT = 46;
const CARD_GAP = 18;
const RANK_GAP = 52;
const COMPONENT_PADDING = 18;
const COMPONENT_HEADER = 30;
const COMPONENT_GAP = 18;
const STANDALONE_GAP = 12;
const FAMILY_RELATIONS = new Set([
    "parent_of",
    "child_of",
    "spouse_of",
    "sibling_of",
    "grandparent_of",
    "grandchild_of",
    "aunt_or_uncle_of",
    "niece_or_nephew_of",
    "cousin_of",
    "related_to",
]);
const SYMMETRIC_FAMILY_RELATIONS = new Set([
    "spouse_of",
    "sibling_of",
    "cousin_of",
    "related_to",
]);

export const ZOOM_EXTENT = Object.freeze([0.04, 2.4]);

function compareText(left, right) {
    return String(left).localeCompare(String(right), undefined, {
        sensitivity: "base",
        numeric: true,
    });
}

function warning(code, message, entityIds = []) {
    return {
        code,
        message,
        entity_ids: [...new Set(entityIds.filter(Boolean).map(String))].sort(compareText),
    };
}

function personSort(left, right) {
    return compareText(left.display_name, right.display_name)
        || compareText(left.person_id, right.person_id);
}

function normalizePerson(raw) {
    return {
        person_id: String(raw.person_id),
        display_name: String(raw.name || raw.display_name || "Unnamed person"),
        name: raw.name == null ? null : String(raw.name),
        aliases: Array.isArray(raw.aliases) ? raw.aliases.map(String).sort(compareText) : [],
        sex: String(raw.sex || "unknown").toLowerCase(),
        birth_order: Number.isInteger(raw.birth_order) ? raw.birth_order : null,
        sibling_position: raw.sibling_position == null ? null : String(raw.sibling_position),
        sex_position: raw.sex_position == null ? null : String(raw.sex_position),
        is_placeholder: Boolean(raw.is_placeholder),
    };
}

function neutralLetter(index) {
    let value = index + 1;
    let label = "";
    while (value > 0) {
        value -= 1;
        label = String.fromCharCode(65 + (value % 26)) + label;
        value = Math.floor(value / 26);
    }
    return label;
}

/** Assign concise UI-only labels without changing or exposing Person identity. */
function assignPresentationLabels(peopleById, relationships) {
    const children = new Set(
        relationships
            .filter((relationship) => relationship.type === "parent_of")
            .map((relationship) => relationship.target_id),
    );
    const unnamedGroups = new Map();
    for (const person of peopleById.values()) {
        const name = person.name?.trim();
        if (name) {
            person.display_name = name;
            continue;
        }
        const isChild = children.has(person.person_id);
        const noun = isChild
            ? ({ female: "daughter", male: "son" }[person.sex] || "child")
            : ({ female: "woman", male: "man" }[person.sex] || "person");
        const base = `Unnamed ${noun}`;
        if (!unnamedGroups.has(base)) unnamedGroups.set(base, []);
        unnamedGroups.get(base).push(person);
    }
    for (const [base, people] of unnamedGroups) {
        people.sort((left, right) => compareText(left.person_id, right.person_id));
        people.forEach((person, index) => {
            // Letters distinguish otherwise identical cards without suggesting
            // age or birth order. The UUID remains the actual identity key.
            person.display_name = people.length > 1
                ? `${base} ${neutralLetter(index)}`
                : base;
        });
    }
}

function normalizeRelationship(raw, peopleById, warnings, seenIds) {
    const id = raw.relationship_id == null ? "" : String(raw.relationship_id);
    const rawType = String(raw.relation_type || "").toLowerCase();
    if (raw.relation_category && String(raw.relation_category).toLowerCase() !== "family") {
        warnings.push(warning(
            "non_family_relationship_ignored",
            "A non-FAMILY relationship was excluded from the Character Map.",
            [id],
        ));
        return null;
    }
    if (!FAMILY_RELATIONS.has(rawType)) {
        warnings.push(warning(
            "unsupported_family_relationship",
            `The family relation “${rawType || "unknown"}” cannot be placed without inventing semantics.`,
            [id],
        ));
        return null;
    }
    if (!id || seenIds.has(id)) {
        warnings.push(warning(
            "duplicate_relationship_id",
            "A duplicate or missing relationship UUID was excluded from the rendered edge set.",
            [id],
        ));
        return null;
    }

    let sourceId = String(raw.source_id || "");
    let targetId = String(raw.target_id || "");
    let type = rawType;
    if (type === "child_of") {
        [sourceId, targetId] = [targetId, sourceId];
        type = "parent_of";
    } else if (type === "grandchild_of") {
        [sourceId, targetId] = [targetId, sourceId];
        type = "grandparent_of";
    } else if (type === "niece_or_nephew_of") {
        [sourceId, targetId] = [targetId, sourceId];
        type = "aunt_or_uncle_of";
    }
    const missing = [sourceId, targetId].filter((value) => !peopleById.has(value));
    if (missing.length) {
        warnings.push(warning(
            "relationship_endpoint_missing",
            "A relationship whose endpoint is absent from this snapshot was excluded.",
            [id, ...missing],
        ));
        return null;
    }
    if (sourceId === targetId) {
        warnings.push(warning(
            "self_family_relationship",
            "A self-referential family relationship was excluded.",
            [id, sourceId],
        ));
        return null;
    }
    seenIds.add(id);
    return {
        relationship_id: id,
        type,
        source_id: sourceId,
        target_id: targetId,
        symmetric: SYMMETRIC_FAMILY_RELATIONS.has(type),
        valid_from_event_id: raw.valid_from_event_id == null
            ? null
            : String(raw.valid_from_event_id),
        valid_to_event_id: raw.valid_to_event_id == null
            ? null
            : String(raw.valid_to_event_id),
        provenance_event_id: raw.provenance_event_id == null
            ? null
            : String(raw.provenance_event_id),
    };
}

/**
 * Validate and normalize the V-3 presentation contract without deriving new facts.
 * Backend components remain authoritative; validation gaps are surfaced as warnings.
 */
export function buildCharacterMapModel(snapshot) {
    if (!snapshot || typeof snapshot !== "object") {
        throw new TypeError("Character Map response must be an object.");
    }

    const warnings = Array.isArray(snapshot.warnings)
        ? snapshot.warnings.map((item) => warning(
            String(item.code || "backend_warning"),
            String(item.message || "The backend reported a Character Map warning."),
            item.entity_ids || [],
        ))
        : [];
    const peopleById = new Map();
    for (const raw of Array.isArray(snapshot.persons) ? snapshot.persons : []) {
        const id = raw?.person_id == null ? "" : String(raw.person_id);
        if (!id || peopleById.has(id)) {
            warnings.push(warning(
                "duplicate_person_id",
                "A duplicate or missing Person UUID was excluded so each Person renders once.",
                [id],
            ));
            continue;
        }
        peopleById.set(id, normalizePerson(raw));
    }

    const seenRelationshipIds = new Set();
    const relationships = [];
    for (const raw of Array.isArray(snapshot.family_relationships)
        ? snapshot.family_relationships
        : []) {
        const relationship = normalizeRelationship(
            raw,
            peopleById,
            warnings,
            seenRelationshipIds,
        );
        if (relationship) relationships.push(relationship);
    }
    relationships.sort((left, right) => compareText(left.type, right.type)
        || compareText(left.source_id, right.source_id)
        || compareText(left.target_id, right.target_id)
        || compareText(left.relationship_id, right.relationship_id));
    assignPresentationLabels(peopleById, relationships);

    const relationshipById = new Map(
        relationships.map((relationship) => [relationship.relationship_id, relationship]),
    );
    const assignedPeople = new Set();
    const components = [];
    for (const rawComponent of Array.isArray(snapshot.family_components)
        ? snapshot.family_components
        : []) {
        const componentId = String(rawComponent.component_id || `family:${components.length + 1}`);
        const personIds = [];
        for (const rawId of Array.isArray(rawComponent.person_ids)
            ? rawComponent.person_ids
            : []) {
            const id = String(rawId);
            if (!peopleById.has(id)) {
                warnings.push(warning(
                    "component_person_missing",
                    "A family component referenced a Person absent from the snapshot.",
                    [componentId, id],
                ));
            } else if (assignedPeople.has(id)) {
                warnings.push(warning(
                    "person_in_multiple_components",
                    "A Person appeared in multiple family components and was rendered only in the first.",
                    [componentId, id],
                ));
            } else {
                assignedPeople.add(id);
                personIds.push(id);
            }
        }
        personIds.sort((left, right) => personSort(peopleById.get(left), peopleById.get(right)));
        if (!personIds.length) continue;
        const memberSet = new Set(personIds);
        const requestedIds = new Set(
            (Array.isArray(rawComponent.relationship_ids)
                ? rawComponent.relationship_ids
                : []).map(String),
        );
        const componentRelationships = relationships.filter((relationship) =>
            memberSet.has(relationship.source_id)
            && memberSet.has(relationship.target_id)
            && requestedIds.has(relationship.relationship_id));
        for (const relationshipId of requestedIds) {
            if (!relationshipById.has(relationshipId)) {
                warnings.push(warning(
                    "component_relationship_missing",
                    "A family component referenced a relationship absent from the active edge set.",
                    [componentId, relationshipId],
                ));
            }
        }
        components.push({
            component_id: componentId,
            person_ids: personIds,
            relationships: componentRelationships,
        });
    }
    components.sort((left, right) => compareText(left.person_ids[0], right.person_ids[0])
        || compareText(left.component_id, right.component_id));
    const placedRelationshipIds = new Set(
        components.flatMap((item) => item.relationships.map((relationship) =>
            relationship.relationship_id)),
    );
    for (const relationship of relationships) {
        if (!placedRelationshipIds.has(relationship.relationship_id)) {
            warnings.push(warning(
                "unpartitioned_family_relationship",
                "An active family relationship was not present in its backend component and was not drawn.",
                [relationship.relationship_id, relationship.source_id, relationship.target_id],
            ));
        }
    }

    const requestedStandalone = new Set(
        (Array.isArray(snapshot.standalone_person_ids)
            ? snapshot.standalone_person_ids
            : []).map(String),
    );
    const standaloneIds = [];
    for (const id of requestedStandalone) {
        if (!peopleById.has(id)) {
            warnings.push(warning(
                "standalone_person_missing",
                "The standalone collection referenced a Person absent from the snapshot.",
                [id],
            ));
        } else if (assignedPeople.has(id)) {
            warnings.push(warning(
                "standalone_component_overlap",
                "A Person was listed as both standalone and in a family; the family placement was retained.",
                [id],
            ));
        } else {
            assignedPeople.add(id);
            standaloneIds.push(id);
        }
    }
    for (const id of peopleById.keys()) {
        if (!assignedPeople.has(id)) {
            assignedPeople.add(id);
            standaloneIds.push(id);
            warnings.push(warning(
                "unpartitioned_person",
                "A Person missing from the backend partition was kept visible as standalone.",
                [id],
            ));
        }
    }
    standaloneIds.sort((left, right) => personSort(peopleById.get(left), peopleById.get(right)));

    const siblingOrderHints = (Array.isArray(snapshot.sibling_order_hints)
        ? snapshot.sibling_order_hints
        : [])
        .map((hint) => ({
            older_person_id: String(hint.older_person_id || ""),
            younger_person_id: String(hint.younger_person_id || ""),
        }))
        .filter((hint) => peopleById.has(hint.older_person_id)
            && peopleById.has(hint.younger_person_id))
        .sort((left, right) => compareText(left.older_person_id, right.older_person_id)
            || compareText(left.younger_person_id, right.younger_person_id));

    const visiblePersonCount = components.reduce(
        (count, component) => count + component.person_ids.length,
        standaloneIds.length,
    );
    if (visiblePersonCount !== peopleById.size) {
        warnings.push(warning(
            "person_partition_mismatch",
            "The Character Map partition was repaired to keep every Person visible exactly once.",
        ));
    }

    warnings.sort((left, right) => compareText(left.code, right.code)
        || compareText(left.entity_ids.join("\0"), right.entity_ids.join("\0")));
    return {
        schema_version: String(snapshot.schema_version || "character-map.v1"),
        story_id: String(snapshot.story_id || ""),
        active_event_id: snapshot.active_event_id == null
            ? null
            : String(snapshot.active_event_id),
        narrative_time_label: String(snapshot.narrative_time_label || "Current narrative event"),
        state_revision: Number(snapshot.state_revision || 0),
        peopleById,
        relationships,
        components,
        standaloneIds,
        siblingOrderHints,
        warnings,
    };
}

/** Stable signature for facts that require hierarchy recalculation. */
export function characterMapLayoutSignature(model) {
    return JSON.stringify({
        people: [...model.peopleById.keys()].sort(compareText),
        components: model.components.map((component) => ({
            id: component.component_id,
            people: component.person_ids,
            relationships: component.relationships.map((relationship) => [
                relationship.relationship_id,
                relationship.type,
                relationship.source_id,
                relationship.target_id,
            ]),
        })),
        standalone: model.standaloneIds,
        siblingOrder: model.siblingOrderHints,
    });
}

class DisjointSet {
    constructor(ids) {
        this.parent = new Map(ids.map((id) => [id, id]));
    }

    find(id) {
        const parent = this.parent.get(id);
        if (parent !== id) this.parent.set(id, this.find(parent));
        return this.parent.get(id);
    }

    union(left, right) {
        const leftRoot = this.find(left);
        const rightRoot = this.find(right);
        if (leftRoot === rightRoot) return;
        if (compareText(leftRoot, rightRoot) <= 0) this.parent.set(rightRoot, leftRoot);
        else this.parent.set(leftRoot, rightRoot);
    }
}

/**
 * A difference-constraint union/find. The stored offset for a node is its
 * generation minus its parent's generation. No intermediate Person is created.
 */
class GenerationConstraints {
    constructor(ids) {
        this.parent = new Map(ids.map((id) => [id, id]));
        this.offset = new Map(ids.map((id) => [id, 0]));
    }

    find(id) {
        const parent = this.parent.get(id);
        if (parent === id) return { root: id, offset: 0 };
        const result = this.find(parent);
        const offset = this.offset.get(id) + result.offset;
        this.parent.set(id, result.root);
        this.offset.set(id, offset);
        return { root: result.root, offset };
    }

    /** Require rank(target) - rank(source) === distance. */
    constrain(source, target, distance) {
        const left = this.find(source);
        const right = this.find(target);
        if (left.root === right.root) {
            return right.offset - left.offset === distance;
        }
        // Deterministic roots keep results independent of relation orientation.
        if (compareText(left.root, right.root) <= 0) {
            this.parent.set(right.root, left.root);
            this.offset.set(right.root, distance + left.offset - right.offset);
        } else {
            this.parent.set(left.root, right.root);
            this.offset.set(left.root, right.offset - left.offset - distance);
        }
        return true;
    }
}

const GENERATION_DISTANCE = Object.freeze({
    spouse_of: 0,
    sibling_of: 0,
    cousin_of: 0,
    parent_of: 1,
    aunt_or_uncle_of: 1,
    grandparent_of: 2,
});

/**
 * Explicit kinship constrains generation vertically. Equal-generation groups
 * also keep spouses, siblings and known co-parents together horizontally.
 * Generic relatives have no implied generational distance.
 */
export function computeGenerationRanks(component) {
    const ids = [...component.person_ids].sort(compareText);
    const dsu = new DisjointSet(ids);
    const constraints = new GenerationConstraints(ids);
    const warnings = [];
    const parentSets = new Map();
    for (const relationship of component.relationships) {
        if (relationship.type !== "parent_of") continue;
        if (!parentSets.has(relationship.target_id)) {
            parentSets.set(relationship.target_id, new Set());
        }
        parentSets.get(relationship.target_id).add(relationship.source_id);
    }

    // Equality constraints must precede any generation-distance constraints.
    // Same-generation co-parents are only a layout assumption, not a spouse fact.
    const equalPairs = component.relationships
        .filter((item) => ["spouse_of", "sibling_of", "cousin_of"].includes(item.type))
        .map((item) => ({
            source_id: item.source_id,
            target_id: item.target_id,
            relationship_id: item.relationship_id,
            type: item.type,
        }));
    for (const parentIds of parentSets.values()) {
        const parents = [...parentIds].sort(compareText);
        for (let i = 1; i < parents.length; i += 1) {
            equalPairs.push({
                source_id: parents[0], target_id: parents[i],
                relationship_id: null, type: "co_parent_layout",
            });
        }
    }
    equalPairs.sort((a, b) => compareText(a.type, b.type)
        || compareText(a.source_id, b.source_id)
        || compareText(a.target_id, b.target_id));
    for (const item of equalPairs) {
        if (constraints.constrain(item.source_id, item.target_id, 0)) {
            dsu.union(item.source_id, item.target_id);
        } else {
            warnings.push(warning(
                "contradictory_generation_constraint",
                "Conflicting family facts cannot all occupy the requested generation; the original edges remain visible.",
                [item.relationship_id, item.source_id, item.target_id],
            ));
        }
    }

    const priority = { parent_of: 0, grandparent_of: 1, aunt_or_uncle_of: 2 };
    const directional = component.relationships
        .filter((item) => Object.hasOwn(priority, item.type))
        .sort((a, b) => priority[a.type] - priority[b.type]
            || compareText(a.relationship_id, b.relationship_id));
    for (const item of directional) {
        if (!constraints.constrain(
            item.source_id, item.target_id, GENERATION_DISTANCE[item.type],
        )) {
            warnings.push(warning(
                "contradictory_generation_constraint",
                `The ${item.type} relationship conflicts with established generation distances; it was not used to position people.`,
                [item.relationship_id, item.source_id, item.target_id],
            ));
        }
    }

    const groups = new Map();
    for (const id of ids) {
        const root = dsu.find(id);
        if (!groups.has(root)) groups.set(root, []);
        groups.get(root).push(id);
    }
    const raw = new Map(ids.map((id) => [id, constraints.find(id)]));
    const minByRoot = new Map();
    for (const { root, offset } of raw.values()) {
        minByRoot.set(root, Math.min(minByRoot.get(root) ?? Infinity, offset));
    }
    const ranks = new Map(ids.map((id) => {
        const { root, offset } = raw.get(id);
        return [id, offset - minByRoot.get(root)];
    }));
    return { ranks, groups, groupForPerson: dsu, warnings };
}

function presentationOrder(ids, peopleById, hints, previousPositions = new Map()) {
    const memberIds = new Set(ids);
    const outgoing = new Map(ids.map((id) => [id, new Set()]));
    const indegree = new Map(ids.map((id) => [id, 0]));
    for (const hint of hints) {
        const older = hint.older_person_id;
        const younger = hint.younger_person_id;
        if (!memberIds.has(older) || !memberIds.has(younger)
            || outgoing.get(older).has(younger)) continue;
        outgoing.get(older).add(younger);
        indegree.set(younger, indegree.get(younger) + 1);
    }
    const fallback = (left, right) => {
        const leftPrevious = previousPositions.get(left)?.x;
        const rightPrevious = previousPositions.get(right)?.x;
        if (Number.isFinite(leftPrevious) && Number.isFinite(rightPrevious)
            && leftPrevious !== rightPrevious) return leftPrevious - rightPrevious;
        const leftPerson = peopleById.get(left);
        const rightPerson = peopleById.get(right);
        if (leftPerson.birth_order != null && rightPerson.birth_order != null
            && leftPerson.birth_order !== rightPerson.birth_order) {
            return leftPerson.birth_order - rightPerson.birth_order;
        }
        return personSort(leftPerson, rightPerson);
    };
    const queue = ids.filter((id) => indegree.get(id) === 0).sort(fallback);
    const ordered = [];
    while (queue.length) {
        const id = queue.shift();
        ordered.push(id);
        for (const target of [...outgoing.get(id)].sort(fallback)) {
            indegree.set(target, indegree.get(target) - 1);
            if (indegree.get(target) === 0) {
                queue.push(target);
                queue.sort(fallback);
            }
        }
    }
    if (ordered.length !== ids.length) return [...ids].sort(fallback);
    return ordered;
}

/** Keep active spouse groups contiguous without fabricating an order within them. */
function keepSpousesAdjacent(ordered, relationships, hints) {
    if (ordered.length < 3) return ordered;
    const members = new Set(ordered);
    const spouseRelations = relationships.filter((relationship) =>
        relationship.type === "spouse_of"
        && members.has(relationship.source_id)
        && members.has(relationship.target_id));
    if (!spouseRelations.length) return ordered;

    const groups = new DisjointSet(ordered);
    for (const relationship of spouseRelations) {
        groups.union(relationship.source_id, relationship.target_id);
    }
    const clusters = new Map();
    for (const id of ordered) {
        const root = groups.find(id);
        if (!clusters.has(root)) clusters.set(root, []);
        clusters.get(root).push(id);
    }
    if ([...clusters.values()].every((cluster) => cluster.length === 1)) return ordered;

    const index = new Map(ordered.map((id, position) => [id, position]));
    const roots = [...clusters.keys()];
    const outgoing = new Map(roots.map((root) => [root, new Set()]));
    const indegree = new Map(roots.map((root) => [root, 0]));
    for (const hint of hints) {
        if (!members.has(hint.older_person_id) || !members.has(hint.younger_person_id)) continue;
        const olderRoot = groups.find(hint.older_person_id);
        const youngerRoot = groups.find(hint.younger_person_id);
        if (olderRoot === youngerRoot || outgoing.get(olderRoot).has(youngerRoot)) continue;
        outgoing.get(olderRoot).add(youngerRoot);
        indegree.set(youngerRoot, indegree.get(youngerRoot) + 1);
    }
    const clusterOrder = (left, right) => Math.min(...clusters.get(left).map((id) => index.get(id)))
        - Math.min(...clusters.get(right).map((id) => index.get(id)));
    const queue = roots.filter((root) => indegree.get(root) === 0).sort(clusterOrder);
    const orderedRoots = [];
    while (queue.length) {
        const root = queue.shift();
        orderedRoots.push(root);
        for (const target of [...outgoing.get(root)].sort(clusterOrder)) {
            indegree.set(target, indegree.get(target) - 1);
            if (indegree.get(target) === 0) {
                queue.push(target);
                queue.sort(clusterOrder);
            }
        }
    }
    // Conflicting explicit order hints take priority over visual adjacency.
    if (orderedRoots.length !== roots.length) return ordered;
    return orderedRoots.flatMap((root) => clusters.get(root));
}

function parentGroups(component) {
    const parentsByChild = new Map();
    for (const relationship of component.relationships) {
        if (relationship.type !== "parent_of") continue;
        if (!parentsByChild.has(relationship.target_id)) {
            parentsByChild.set(relationship.target_id, new Set());
        }
        parentsByChild.get(relationship.target_id).add(relationship.source_id);
    }
    const groups = new Map();
    for (const [childId, parents] of parentsByChild) {
        const parentIds = [...parents].sort(compareText);
        const key = parentIds.join("+");
        if (!groups.has(key)) groups.set(key, { key, parentIds, childIds: [] });
        groups.get(key).childIds.push(childId);
    }
    for (const group of groups.values()) group.childIds.sort(compareText);
    return { groups, parentsByChild };
}

function elkGraphForComponent(component) {
    const { groups } = parentGroups(component);
    const children = component.person_ids.map((id) => ({
        id: `person:${id}`,
        width: CARD_WIDTH,
        height: CARD_HEIGHT,
    }));
    const edges = [];
    for (const group of groups.values()) {
        const junctionId = `junction:${group.key}`;
        children.push({ id: junctionId, width: 10, height: 10 });
        for (const parentId of group.parentIds) {
            edges.push({
                id: `layout:${parentId}:${junctionId}`,
                sources: [`person:${parentId}`],
                targets: [junctionId],
            });
        }
        for (const childId of group.childIds) {
            edges.push({
                id: `layout:${junctionId}:${childId}`,
                sources: [junctionId],
                targets: [`person:${childId}`],
            });
        }
    }
    return {
        id: `elk:${component.component_id}`,
        layoutOptions: {
            "elk.algorithm": "layered",
            "elk.direction": "DOWN",
            "elk.edgeRouting": "ORTHOGONAL",
            "elk.spacing.nodeNode": String(CARD_GAP),
            "elk.layered.spacing.nodeNodeBetweenLayers": String(RANK_GAP),
            "elk.layered.considerModelOrder.strategy": "NODES_AND_EDGES",
            "elk.layered.crossingMinimization.strategy": "LAYER_SWEEP",
        },
        children,
        edges,
    };
}

/** Layout one family component while keeping explicit generations authoritative. */
export async function layoutFamilyComponent(
    component,
    peopleById,
    siblingOrderHints,
    elk = new ELK(),
    previousPositions = new Map(),
) {
    const generation = computeGenerationRanks(component);
    const elkResult = await elk.layout(elkGraphForComponent(component));
    const elkX = new Map(
        (elkResult.children || [])
            .filter((node) => node.id.startsWith("person:"))
            .map((node) => [node.id.slice(7), Number(node.x || 0)]),
    );
    const rankMembers = new Map();
    for (const personId of component.person_ids) {
        const rank = generation.ranks.get(personId) || 0;
        if (!rankMembers.has(rank)) rankMembers.set(rank, []);
        rankMembers.get(rank).push(personId);
    }

    const positions = new Map();
    let contentWidth = 0;
    for (const [rank, ids] of [...rankMembers.entries()].sort((left, right) => left[0] - right[0])) {
        const groupBuckets = new Map();
        for (const id of ids) {
            const root = generation.groupForPerson.find(id);
            if (!groupBuckets.has(root)) groupBuckets.set(root, []);
            groupBuckets.get(root).push(id);
        }
        const groups = [...groupBuckets.values()].map((groupIds) =>
            keepSpousesAdjacent(
                presentationOrder(
                    groupIds,
                    peopleById,
                    siblingOrderHints,
                    previousPositions,
                ),
                component.relationships,
                siblingOrderHints,
            ));
        groups.sort((left, right) => {
            const leftPrevious = Math.min(...left.map((id) => previousPositions.get(id)?.x ?? Infinity));
            const rightPrevious = Math.min(...right.map((id) => previousPositions.get(id)?.x ?? Infinity));
            if (Number.isFinite(leftPrevious) && Number.isFinite(rightPrevious)
                && leftPrevious !== rightPrevious) return leftPrevious - rightPrevious;
            const leftElk = Math.min(...left.map((id) => elkX.get(id) ?? Infinity));
            const rightElk = Math.min(...right.map((id) => elkX.get(id) ?? Infinity));
            if (leftElk !== rightElk) return leftElk - rightElk;
            return compareText(left[0], right[0]);
        });
        const ordered = groups.flat();
        const rowWidth = ordered.length * CARD_WIDTH
            + Math.max(0, ordered.length - 1) * CARD_GAP;
        contentWidth = Math.max(contentWidth, rowWidth);
        ordered.forEach((id, index) => {
            positions.set(id, {
                x: COMPONENT_PADDING + index * (CARD_WIDTH + CARD_GAP),
                y: COMPONENT_HEADER + COMPONENT_PADDING
                    + rank * (CARD_HEIGHT + RANK_GAP),
                width: CARD_WIDTH,
                height: CARD_HEIGHT,
                rank,
            });
        });
    }
    for (const position of positions.values()) {
        const rowCount = [...positions.values()].filter((item) => item.rank === position.rank).length;
        const rowWidth = rowCount * CARD_WIDTH + Math.max(0, rowCount - 1) * CARD_GAP;
        position.x += (contentWidth - rowWidth) / 2;
    }

    const { groups, parentsByChild } = parentGroups(component);
    const junctions = new Map();
    for (const group of groups.values()) {
        const parentPositions = group.parentIds.map((id) => positions.get(id)).filter(Boolean);
        const childPositions = group.childIds.map((id) => positions.get(id)).filter(Boolean);
        if (!parentPositions.length || !childPositions.length) continue;
        const xValues = [
            ...parentPositions.map((item) => item.x + item.width / 2),
            ...childPositions.map((item) => item.x + item.width / 2),
        ];
        const parentBottom = Math.max(...parentPositions.map((item) => item.y + item.height));
        const childTop = Math.min(...childPositions.map((item) => item.y));
        junctions.set(group.key, {
            x: xValues.reduce((sum, value) => sum + value, 0) / xValues.length,
            y: parentBottom + Math.max(16, (childTop - parentBottom) * 0.48),
            parentIds: group.parentIds,
            childIds: group.childIds,
        });
    }

    const maxRank = Math.max(0, ...positions.values().map((position) => position.rank));
    return {
        component_id: component.component_id,
        positions,
        junctions,
        parentsByChild,
        relationships: component.relationships,
        width: Math.max(210, contentWidth + COMPONENT_PADDING * 2),
        height: COMPONENT_HEADER + COMPONENT_PADDING * 2
            + (maxRank + 1) * CARD_HEIGHT + maxRank * RANK_GAP,
        warnings: generation.warnings,
    };
}

/** Deterministic responsive shelf packing for independent family components. */
export function packComponents(componentLayouts, availableWidth) {
    const width = Math.max(360, Number(availableWidth) || 960);
    const placements = [];
    let x = COMPONENT_GAP;
    let y = COMPONENT_GAP;
    let rowHeight = 0;
    let usedWidth = 0;
    for (const layout of componentLayouts) {
        if (x > COMPONENT_GAP && x + layout.width + COMPONENT_GAP > width) {
            x = COMPONENT_GAP;
            y += rowHeight + COMPONENT_GAP;
            rowHeight = 0;
        }
        placements.push({ ...layout, x, y });
        x += layout.width + COMPONENT_GAP;
        rowHeight = Math.max(rowHeight, layout.height);
        usedWidth = Math.max(usedWidth, x);
    }
    return {
        placements,
        width: Math.max(width, usedWidth),
        height: placements.length ? y + rowHeight + COMPONENT_GAP : COMPONENT_GAP,
    };
}

export async function layoutCharacterMap(
    model,
    availableWidth = 960,
    elk = new ELK(),
    previousPositions = new Map(),
) {
    const familyLayouts = [];
    for (const component of model.components) {
        familyLayouts.push(await layoutFamilyComponent(
            component,
            model.peopleById,
            model.siblingOrderHints,
            elk,
            previousPositions,
        ));
    }
    const packed = packComponents(familyLayouts, availableWidth);
    const positions = new Map();
    const components = packed.placements.map((component, index) => {
        for (const [personId, position] of component.positions) {
            positions.set(personId, {
                ...position,
                x: component.x + position.x,
                y: component.y + position.y,
            });
        }
        return { ...component, ordinal: index + 1 };
    });

    let cursorY = packed.height;
    const standalonePositions = new Map();
    if (model.standaloneIds.length) {
        cursorY += 30;
        const usable = Math.max(360, availableWidth) - COMPONENT_GAP * 2;
        const columns = Math.max(1, Math.floor((usable + STANDALONE_GAP) / (CARD_WIDTH + STANDALONE_GAP)));
        model.standaloneIds.forEach((personId, index) => {
            const column = index % columns;
            const row = Math.floor(index / columns);
            const position = {
                x: COMPONENT_GAP + column * (CARD_WIDTH + STANDALONE_GAP),
                y: cursorY + 24 + row * (CARD_HEIGHT + STANDALONE_GAP),
                width: CARD_WIDTH,
                height: CARD_HEIGHT,
                rank: null,
            };
            standalonePositions.set(personId, position);
            positions.set(personId, position);
        });
        cursorY += 24 + Math.ceil(model.standaloneIds.length / columns)
            * (CARD_HEIGHT + STANDALONE_GAP);
    }
    return {
        width: Math.max(360, availableWidth, packed.width),
        height: Math.max(260, cursorY + COMPONENT_GAP),
        components,
        standalonePositions,
        positions,
        warnings: components.flatMap((component) => component.warnings),
    };
}

export function fitTransform(viewportWidth, viewportHeight, bounds, padding = 42) {
    if (!bounds || bounds.width <= 0 || bounds.height <= 0) return { x: 0, y: 0, k: 1 };
    const scale = Math.max(
        ZOOM_EXTENT[0],
        Math.min(
            ZOOM_EXTENT[1],
            (viewportWidth - padding * 2) / bounds.width,
            (viewportHeight - padding * 2) / bounds.height,
        ),
    );
    return {
        x: (viewportWidth - bounds.width * scale) / 2 - bounds.x * scale,
        y: (viewportHeight - bounds.height * scale) / 2 - bounds.y * scale,
        k: scale,
    };
}

/** Bounds of rendered panels/cards, excluding unused packing shelf space. */
export function characterMapContentBounds(layout) {
    if (!layout) return null;
    const boxes = [
        ...(layout.components || []).map((component) => ({
            x: component.x,
            y: component.y,
            width: component.width,
            height: component.height,
        })),
        ...[...(layout.standalonePositions || new Map()).values()],
    ].filter((box) => Number.isFinite(box.x)
        && Number.isFinite(box.y)
        && Number.isFinite(box.width)
        && Number.isFinite(box.height)
        && box.width > 0
        && box.height > 0);
    if (!boxes.length) return null;
    const left = Math.min(...boxes.map((box) => box.x));
    const top = Math.min(...boxes.map((box) => box.y));
    const right = Math.max(...boxes.map((box) => box.x + box.width));
    const bottom = Math.max(...boxes.map((box) => box.y + box.height));
    return { x: left, y: top, width: right - left, height: bottom - top };
}

export function transformedRect(rect, transform) {
    return {
        x: transform.x + rect.x * transform.k,
        y: transform.y + rect.y * transform.k,
        width: rect.width * transform.k,
        height: rect.height * transform.k,
    };
}

export function isActivationKey(event) {
    return event?.key === "Enter" || event?.key === " ";
}

export function characterMapRequestHeaders(etag) {
    return etag ? { "If-None-Match": etag } : {};
}

export function buildPersonDetail(model, personId) {
    const person = model.peopleById.get(personId);
    if (!person) return null;
    const relationships = model.relationships
        .filter((relationship) => relationship.source_id === personId
            || relationship.target_id === personId)
        .map((relationship) => {
            const otherId = relationship.source_id === personId
                ? relationship.target_id
                : relationship.source_id;
            return {
                relationship_id: relationship.relationship_id,
                type: relationship.type,
                other_person_id: otherId,
                other_display_name: model.peopleById.get(otherId)?.display_name || otherId,
            };
        })
        .sort((left, right) => compareText(left.type, right.type)
            || compareText(left.other_display_name, right.other_display_name));
    return { ...person, relationships };
}

function svgElement(name, attributes = {}) {
    const element = document.createElementNS(SVG_NS, name);
    for (const [key, value] of Object.entries(attributes)) {
        element.setAttribute(key, String(value));
    }
    return element;
}

function appendTitle(element, text) {
    const title = svgElement("title");
    title.textContent = text;
    element.appendChild(title);
}

function truncate(text, length = 22) {
    const value = String(text);
    return value.length <= length ? value : `${value.slice(0, length - 1)}…`;
}

function relationLabel(type) {
    return {
        parent_of: "Parent / child",
        spouse_of: "Spouse",
        sibling_of: "Sibling",
        grandparent_of: "Grandparent / grandchild",
        aunt_or_uncle_of: "Aunt or uncle / niece or nephew",
        cousin_of: "Cousin",
        related_to: "Family relative",
    }[type] || type.replaceAll("_", " ");
}

function appendRelationshipLabel(layer, relationship, x, y) {
    const label = svgElement("text", {
        class: "relationship-label",
        x,
        y: y - 6,
        "text-anchor": "middle",
        "data-relation-type": relationship.type,
    });
    label.textContent = relationLabel(relationship.type);
    layer.appendChild(label);
}

function renderPersonNode(layer, person, position, onSelect) {
    const group = svgElement("g", {
        class: `character-node character-node--${person.sex}${person.is_placeholder ? " character-node--placeholder" : ""}`,
        transform: `translate(${position.x} ${position.y})`,
        role: "button",
        tabindex: "0",
        "data-person-id": person.person_id,
        "aria-label": `Open details for ${person.display_name}`,
    });
    const card = svgElement("rect", {
        class: "character-node__card",
        width: position.width,
        height: position.height,
        rx: 6,
    });
    const marker = svgElement("circle", {
        class: "character-node__marker",
        cx: 17,
        cy: position.height / 2,
        r: 9,
    });
    const initial = svgElement("text", {
        class: "character-node__initial",
        x: 17,
        y: position.height / 2 + 4,
        "text-anchor": "middle",
    });
    initial.textContent = person.is_placeholder
        ? "?"
        : (person.display_name.trim().charAt(0).toUpperCase() || "?");
    const name = svgElement("text", {
        class: "character-node__name",
        x: 32,
        y: position.height / 2 + 4,
    });
    name.textContent = truncate(person.display_name);
    group.append(card, marker, initial, name);
    appendTitle(group, person.display_name);
    group.addEventListener("click", () => onSelect(person.person_id));
    group.addEventListener("keydown", (event) => {
        if (!isActivationKey(event)) return;
        event.preventDefault();
        onSelect(person.person_id);
    });
    layer.appendChild(group);
}

function pathElement(className, d, label) {
    const path = svgElement("path", { class: className, d });
    appendTitle(path, label);
    return path;
}

/** Pure edge geometry for a direct, directional kinship assertion. */
export function kinshipEdgeGeometry(relationship, source, target) {
    const sourceCenterX = source.x + source.width / 2;
    const targetCenterX = target.x + target.width / 2;
    const startY = source.y + source.height;
    const endY = target.y;
    const middleY = (startY + endY) / 2;
    // A contradictory hierarchy is warned about by rank computation; avoid
    // drawing a falsely downward edge if the target is not actually below.
    const d = endY > startY
        ? `M ${sourceCenterX} ${startY} V ${middleY} H ${targetCenterX} V ${endY}`
        : `M ${sourceCenterX} ${startY} H ${targetCenterX} V ${endY}`;
    return {
        d,
        labelX: (sourceCenterX + targetCenterX) / 2,
        labelY: middleY,
        sourceId: relationship.source_id,
        targetId: relationship.target_id,
    };
}

function renderComponent(layer, component, model) {
    const group = svgElement("g", {
        class: "family-component",
        transform: `translate(${component.x} ${component.y})`,
        "data-component-id": component.component_id,
    });
    const panel = svgElement("rect", {
        class: "family-component__panel",
        width: component.width,
        height: component.height,
        rx: 13,
    });
    const label = svgElement("text", {
        class: "family-component__label",
        x: COMPONENT_PADDING,
        y: 28,
    });
    label.textContent = `Family ${component.ordinal} · ${component.positions.size} ${component.positions.size === 1 ? "person" : "people"}`;
    group.append(panel, label);

    const edgeLayer = svgElement("g", { class: "relationship-layer", "aria-hidden": "true" });
    const renderedParentBranches = new Set();
    for (const relationship of component.relationships) {
        const source = component.positions.get(relationship.source_id);
        const target = component.positions.get(relationship.target_id);
        if (!source || !target) continue;
        if (relationship.type === "parent_of") {
            const parentIds = component.parentsByChild.get(relationship.target_id);
            const key = parentIds ? [...parentIds].sort(compareText).join("+") : relationship.source_id;
            const junction = component.junctions.get(key);
            if (!junction) continue;
            const sourceX = source.x + source.width / 2;
            const sourceY = source.y + source.height;
            edgeLayer.appendChild(pathElement(
                "relationship relationship--parent",
                `M ${sourceX} ${sourceY} V ${junction.y} H ${junction.x}`,
                `${model.peopleById.get(relationship.source_id).display_name} is parent of ${model.peopleById.get(relationship.target_id).display_name}`,
            ));
            const branchKey = `${key}:${relationship.target_id}`;
            if (!renderedParentBranches.has(branchKey)) {
                renderedParentBranches.add(branchKey);
                const targetX = target.x + target.width / 2;
                edgeLayer.appendChild(pathElement(
                    "relationship relationship--parent",
                    `M ${junction.x} ${junction.y} H ${targetX} V ${target.y}`,
                    `Parent-child connector to ${model.peopleById.get(relationship.target_id).display_name}`,
                ));
            }
        } else {
            const sourceCenter = {
                x: source.x + source.width / 2,
                y: source.y + source.height / 2,
            };
            const targetCenter = {
                x: target.x + target.width / 2,
                y: target.y + target.height / 2,
            };
            const isDirectedGeneration = ["grandparent_of", "aunt_or_uncle_of"].includes(relationship.type);
            const directedGeometry = isDirectedGeneration
                ? kinshipEdgeGeometry(relationship, source, target) : null;
            const leftToRight = sourceCenter.x <= targetCenter.x;
            const startX = isDirectedGeneration
                ? sourceCenter.x
                : (leftToRight ? source.x + source.width : source.x);
            const endX = isDirectedGeneration
                ? targetCenter.x
                : (leftToRight ? target.x : target.x + target.width);
            const startY = isDirectedGeneration ? source.y + source.height : sourceCenter.y;
            const endY = isDirectedGeneration ? target.y : targetCenter.y;
            const midX = (startX + endX) / 2;
            const className = {
                spouse_of: "relationship relationship--spouse",
                sibling_of: "relationship relationship--sibling",
            }[relationship.type] || "relationship relationship--kinship";
            // Directional ancestor edges leave the actual ancestor's bottom
            // and enter the actual descendant's top. They cannot be confused
            // with a neighboring spouse endpoint.
            const midY = (startY + endY) / 2;
            const d = directedGeometry
                ? directedGeometry.d
                : Math.abs(startY - endY) < 8
                    ? `M ${startX} ${startY} H ${endX}`
                    : `M ${startX} ${startY} H ${midX} V ${endY} H ${endX}`;
            edgeLayer.appendChild(pathElement(
                className,
                d,
                `${relationLabel(relationship.type)}: ${model.peopleById.get(relationship.source_id).display_name} and ${model.peopleById.get(relationship.target_id).display_name}`,
            ));
            if (!["spouse_of", "sibling_of"].includes(relationship.type)) {
                appendRelationshipLabel(
                    edgeLayer,
                    relationship,
                    directedGeometry ? directedGeometry.labelX : midX,
                    directedGeometry ? directedGeometry.labelY : (startY + endY) / 2,
                );
            }
        }
    }
    for (const junction of component.junctions.values()) {
        edgeLayer.appendChild(svgElement("circle", {
            class: "relationship-junction",
            cx: junction.x,
            cy: junction.y,
            r: 3,
        }));
    }
    group.appendChild(edgeLayer);
    layer.appendChild(group);
    return group;
}

function appendTextRow(container, label, value) {
    const row = document.createElement("div");
    row.className = "character-detail__row";
    const term = document.createElement("dt");
    term.textContent = label;
    const description = document.createElement("dd");
    description.textContent = value;
    row.append(term, description);
    container.appendChild(row);
}

export class CharacterMapController {
    constructor({ fetchImpl = globalThis.fetch?.bind(globalThis), elk = new ELK() } = {}) {
        this.fetchImpl = fetchImpl;
        this.elk = elk;
        this.etag = null;
        this.snapshot = null;
        this.model = null;
        this.layout = null;
        this.previousPositions = new Map();
        this.requestSerial = 0;
        this.renderSerial = 0;
        this.abortController = null;
        this.elements = null;
        this.zoom = null;
        this.lastFocusedNode = null;
        this.selectedPersonId = null;
        this.resizeFrame = null;
        this.latestNotification = null;
        this.appliedRevision = -1;
        this.layoutSignature = null;
        this.lastFitTransform = null;
        this.dirty = true;
        this.isOpen = false;
        this.storyId = "default";
    }

    mount(root = document) {
        this.elements = {
            modal: root.getElementById("graph-modal"),
            stage: root.getElementById("character-map-stage"),
            svg: root.getElementById("character-map-svg"),
            viewport: root.getElementById("character-map-viewport"),
            loading: root.getElementById("character-map-loading"),
            empty: root.getElementById("character-map-empty"),
            error: root.getElementById("character-map-error"),
            errorMessage: root.getElementById("character-map-error-message"),
            warningPanel: root.getElementById("character-map-warnings"),
            warningList: root.getElementById("character-map-warning-list"),
            timeLabel: root.getElementById("character-map-time"),
            revisionLabel: root.getElementById("character-map-revision"),
            detail: root.getElementById("character-detail"),
            detailBody: root.getElementById("character-detail-body"),
            detailClose: root.getElementById("btn-close-detail"),
            refresh: root.getElementById("btn-map-refresh"),
            retry: root.getElementById("btn-map-retry"),
            zoomIn: root.getElementById("btn-map-zoom-in"),
            zoomOut: root.getElementById("btn-map-zoom-out"),
            fit: root.getElementById("btn-map-fit"),
            announcer: root.getElementById("character-map-announcer"),
        };
        if (!this.elements.stage || !this.elements.svg || !this.elements.viewport) {
            throw new Error("Character Map markup is incomplete.");
        }
        const selection = d3.select(this.elements.svg);
        this.zoom = d3.zoom()
            .scaleExtent(ZOOM_EXTENT)
            .on("zoom", (event) => {
                d3.select(this.elements.viewport).attr("transform", event.transform);
            });
        selection.call(this.zoom).on("dblclick.zoom", null);
        this.elements.refresh?.addEventListener("click", () => this.refresh());
        this.elements.retry?.addEventListener("click", () => this.refresh());
        this.elements.zoomIn?.addEventListener("click", () => this.zoomBy(1.25));
        this.elements.zoomOut?.addEventListener("click", () => this.zoomBy(0.8));
        this.elements.fit?.addEventListener("click", () => this.fitToView());
        this.elements.detailClose?.addEventListener("click", () => this.closeDetail());
        this.elements.detail?.addEventListener("keydown", (event) => {
            if (event.key === "Escape") this.closeDetail();
        });
        if (globalThis.ResizeObserver) {
            this.resizeObserver = new ResizeObserver(() => {
                if (!this.model || this.elements.modal?.open === false) return;
                cancelAnimationFrame(this.resizeFrame);
                this.resizeFrame = requestAnimationFrame(() => this.renderModel(false));
            });
            this.resizeObserver.observe(this.elements.stage);
        }
        return this;
    }

    invalidate() {
        this.abortController?.abort();
        this.requestSerial += 1;
        this.etag = null;
        this.snapshot = null;
        this.model = null;
        this.layout = null;
        this.previousPositions.clear();
        this.appliedRevision = -1;
        this.layoutSignature = null;
        this.latestNotification = null;
        this.selectedPersonId = null;
        if (this.elements) this.closeDetail({ restoreFocus: false });
        this.dirty = true;
        if (this.elements) this.showState("empty");
    }

    async setStory(storyId, { refresh = true } = {}) {
        const next = String(storyId || "default");
        if (next === this.storyId && this.snapshot) return false;
        this.storyId = next;
        this.invalidate();
        if (refresh && this.isOpen) await this.refresh({ force: true });
        return true;
    }

    async open() {
        this.isOpen = true;
        return this.refresh({ expected: this.latestNotification });
    }

    close() {
        this.isOpen = false;
        this.abortController?.abort();
        this.requestSerial += 1;
    }

    async handleStateChanged(change) {
        if (!change || change.type !== "state_changed") return false;
        const revision = Number(change.state_revision);
        if (!Number.isSafeInteger(revision) || revision < 0) return false;
        if (String(change.story_id) !== this.storyId) {
            return false;
        }
        const newestKnown = Math.max(
            this.appliedRevision,
            this.latestNotification?.state_revision ?? -1,
        );
        if (revision <= newestKnown) return false;
        this.latestNotification = {
            story_id: String(change.story_id),
            active_event_id: change.active_event_id == null
                ? null
                : String(change.active_event_id),
            state_revision: revision,
            change_type: String(change.change_type || "recovery"),
        };
        this.dirty = true;
        if (!this.isOpen) {
            this.abortController?.abort();
            this.requestSerial += 1;
            return true;
        }
        await this.refresh({ expected: this.latestNotification });
        return true;
    }

    async recover() {
        // Reconcile with the database after an interrupted SSE response.
        this.dirty = true;
        if (!this.isOpen) return false;
        await this.refresh({ expected: this.latestNotification, force: true });
        return true;
    }

    announce(message) {
        if (!this.elements?.announcer) return;
        this.elements.announcer.textContent = "";
        requestAnimationFrame(() => {
            this.elements.announcer.textContent = message;
        });
    }

    showState(state, message = "") {
        const { loading, empty, error, errorMessage, svg } = this.elements;
        loading.hidden = state !== "loading";
        empty.hidden = state !== "empty";
        error.hidden = state !== "error";
        // SVGElement does not consistently reflect the HTML `hidden`
        // attribute through a `.hidden` IDL property. Toggle the attribute
        // itself so the CSS [hidden] selector tracks the render state.
        const ready = state === "ready";
        svg.toggleAttribute("hidden", !ready);
        // Restore the SVG rendering box explicitly in the ready state. Clear
        // it in every other state so [hidden] remains the sole hiding rule.
        svg.style.display = ready ? "block" : "";
        if (errorMessage) errorMessage.textContent = message;
    }

    async refresh({ expected = this.latestNotification, force = false, retry = 0 } = {}) {
        if (!this.fetchImpl) throw new Error("Fetch is unavailable.");
        const requestId = ++this.requestSerial;
        this.abortController?.abort();
        this.abortController = new AbortController();
        this.elements.refresh.disabled = true;
        if (!this.snapshot) this.showState("loading");
        try {
            const storyQuery = this.storyId === "default"
                ? ""
                : `?story_id=${encodeURIComponent(this.storyId)}`;
            const response = await this.fetchImpl(`/character-map${storyQuery}`, {
                headers: characterMapRequestHeaders(force ? null : this.etag),
                signal: this.abortController.signal,
            });
            if (requestId !== this.requestSerial) return;
            if (response.status === 304) {
                if (!this._snapshotSatisfies(this.snapshot, this.latestNotification || expected)) {
                    return this._retryAuthoritative(expected, retry);
                }
                if (this.snapshot) this.showState("ready");
                this.dirty = false;
                this.announce("Character Map is already up to date.");
                return;
            }
            if (!response.ok) throw new Error(`Character Map request failed (${response.status}).`);
            const snapshot = await response.json();
            if (requestId !== this.requestSerial) return;
            if (!this._snapshotSatisfies(snapshot, this.latestNotification || expected)) {
                return this._retryAuthoritative(expected, retry);
            }
            const priorSignature = this.layoutSignature;
            const hadLayout = Boolean(this.layout);
            this.etag = response.headers.get("ETag") || null;
            this.snapshot = snapshot;
            this.model = buildCharacterMapModel(snapshot);
            this.appliedRevision = this.model.state_revision;
            this.dirty = false;
            this.layoutSignature = characterMapLayoutSignature(this.model);
            if (hadLayout && priorSignature === this.layoutSignature) {
                this.redrawExistingLayout();
            } else {
                await this.renderModel(!hadLayout);
            }
            this.announce(`Character Map updated to revision ${this.model.state_revision}.`);
        } catch (error) {
            if (error.name === "AbortError") return;
            console.error("Character Map error:", error);
            this.showState("error", "The Character Map could not be loaded. Your conversation is unaffected.");
            this.announce("Character Map failed to load.");
        } finally {
            if (requestId === this.requestSerial) this.elements.refresh.disabled = false;
        }
    }

    _snapshotSatisfies(snapshot, expected) {
        if (!snapshot) return false;
        if (String(snapshot.story_id) !== this.storyId) return false;
        const revision = Number(snapshot.state_revision);
        if (!Number.isSafeInteger(revision) || revision < this.appliedRevision) return false;
        if (!expected) return true;
        if (String(snapshot.story_id) !== expected.story_id) return false;
        if (revision < expected.state_revision) return false;
        return revision !== expected.state_revision
            || (snapshot.active_event_id == null ? null : String(snapshot.active_event_id))
                === expected.active_event_id;
    }

    async _retryAuthoritative(expected, retry) {
        if (retry >= 2) {
            throw new Error("Character Map snapshot did not reach the committed revision.");
        }
        await new Promise((resolve) => setTimeout(resolve, 20 * (retry + 1)));
        return this.refresh({ expected, force: true, retry: retry + 1 });
    }

    redrawExistingLayout() {
        this.elements.timeLabel.textContent = this.model.narrative_time_label;
        this.elements.revisionLabel.textContent = `Revision ${this.model.state_revision}`;
        this.renderWarnings([...this.model.warnings, ...(this.layout?.warnings || [])]);
        if (!this.model.peopleById.size) {
            this.elements.viewport.replaceChildren();
            this.showState("empty");
            return;
        }
        this.drawLayout();
        this.showState("ready");
        if (this.selectedPersonId && this.model.peopleById.has(this.selectedPersonId)) {
            this.openDetail(this.selectedPersonId, { preserveFocus: true });
        } else if (this.selectedPersonId) {
            this.closeDetail({ restoreFocus: false });
        }
    }

    async renderModel(fitAfterRender = false) {
        const renderId = ++this.renderSerial;
        const width = Math.max(360, this.elements.stage.clientWidth || 960);
        const layout = await layoutCharacterMap(
            this.model,
            width,
            this.elk,
            this.previousPositions,
        );
        if (renderId !== this.renderSerial) return;
        this.layout = layout;
        this.previousPositions = new Map(layout.positions);
        this.elements.timeLabel.textContent = this.model.narrative_time_label;
        this.elements.revisionLabel.textContent = `Revision ${this.model.state_revision}`;
        this.renderWarnings([...this.model.warnings, ...layout.warnings]);
        if (!this.model.peopleById.size) {
            this.elements.viewport.replaceChildren();
            this.showState("empty");
            return;
        }
        this.drawLayout();
        this.showState("ready");
        if (this.selectedPersonId && this.model.peopleById.has(this.selectedPersonId)) {
            this.openDetail(this.selectedPersonId, { preserveFocus: true });
        }
        // Initial placement is part of rendering, not a fire-and-forget task.
        // This keeps viewport failures inside refresh()'s error boundary and
        // guarantees that a successful ready state has visible content.
        if (fitAfterRender) this.fitToView();
    }

    renderWarnings(warnings) {
        this.elements.warningList.replaceChildren();
        this.elements.warningPanel.hidden = warnings.length === 0;
        for (const item of warnings) {
            const li = document.createElement("li");
            li.textContent = item.message;
            this.elements.warningList.appendChild(li);
        }
    }

    drawLayout() {
        const layer = this.elements.viewport;
        layer.replaceChildren();
        // D3 transforms use viewport pixels. Keep the SVG coordinate system in
        // those same units so fit-to-view does not double-scale large layouts.
        const viewportWidth = Math.max(360, this.elements.stage.clientWidth || 960);
        const viewportHeight = Math.max(260, this.elements.stage.clientHeight || 560);
        this.elements.svg.setAttribute("viewBox", `0 0 ${viewportWidth} ${viewportHeight}`);
        this.elements.svg.setAttribute("role", "group");
        this.elements.svg.setAttribute("aria-roledescription", "family relationship diagram");
        this.elements.svg.setAttribute("aria-label", `${this.model.peopleById.size} characters at ${this.model.narrative_time_label}`);

        for (const component of this.layout.components) renderComponent(layer, component, this.model);
        if (this.model.standaloneIds.length) {
            const labelY = Math.min(...this.layout.standalonePositions.values().map((item) => item.y)) - 16;
            const label = svgElement("text", {
                class: "standalone-label",
                x: COMPONENT_GAP,
                y: labelY,
            });
            label.textContent = "Standalone characters";
            layer.appendChild(label);
        }
        for (const [personId, position] of this.layout.positions) {
            renderPersonNode(
                layer,
                this.model.peopleById.get(personId),
                position,
                (selectedId) => this.openDetail(selectedId),
            );
        }
    }

    openDetail(personId, { preserveFocus = false } = {}) {
        const detail = buildPersonDetail(this.model, personId);
        if (!detail) return;
        this.selectedPersonId = personId;
        if (!preserveFocus) this.lastFocusedNode = document.activeElement;
        const body = this.elements.detailBody;
        body.replaceChildren();
        const heading = document.createElement("h3");
        heading.id = "character-detail-name";
        heading.textContent = detail.display_name;
        body.appendChild(heading);
        const description = document.createElement("dl");
        description.className = "character-detail__facts";
        appendTextRow(description, "Sex", detail.sex === "unknown" ? "Unknown" : detail.sex);
        if (detail.birth_order != null) appendTextRow(description, "Birth order", String(detail.birth_order));
        if (detail.sibling_position) appendTextRow(description, "Sibling position", detail.sibling_position);
        if (detail.sex_position) appendTextRow(description, "Sex-specific order", detail.sex_position);
        if (detail.aliases.length) appendTextRow(description, "Aliases", detail.aliases.join(", "));
        body.appendChild(description);
        const relationHeading = document.createElement("h4");
        relationHeading.textContent = "Family at this narrative event";
        body.appendChild(relationHeading);
        if (!detail.relationships.length) {
            const none = document.createElement("p");
            none.className = "character-detail__muted";
            none.textContent = "No active family relationships.";
            body.appendChild(none);
        } else {
            const list = document.createElement("ul");
            list.className = "character-detail__relations";
            for (const relationship of detail.relationships) {
                const item = document.createElement("li");
                item.textContent = `${relationLabel(relationship.type)} · ${relationship.other_display_name}`;
                list.appendChild(item);
            }
            body.appendChild(list);
        }
        this.elements.detail.hidden = false;
        if (!preserveFocus) this.elements.detailClose.focus();
    }

    closeDetail({ restoreFocus = true } = {}) {
        this.elements.detail.hidden = true;
        this.selectedPersonId = null;
        if (restoreFocus && (this.lastFocusedNode instanceof HTMLElement || this.lastFocusedNode instanceof SVGElement)) {
            this.lastFocusedNode.focus();
        }
    }

    zoomBy(factor) {
        d3.select(this.elements.svg).call(this.zoom.scaleBy, factor);
    }

    fitToView() {
        if (!this.layout || !this.model?.peopleById.size) return;
        const width = this.elements.stage.clientWidth || 960;
        const height = this.elements.stage.clientHeight || 560;
        const bounds = characterMapContentBounds(this.layout);
        const transform = fitTransform(width, height, bounds);
        if (![transform.x, transform.y, transform.k].every(Number.isFinite)) {
            throw new Error("Character Map fit-to-view produced a non-finite transform.");
        }
        // Avoid D3's implicit SVG extent lookup. The rendered SVG viewBox and
        // zoom extent now use the exact same viewport coordinate system.
        this.zoom.extent([[0, 0], [width, height]]);
        d3.select(this.elements.svg).call(
            this.zoom.transform,
            d3.zoomIdentity.translate(transform.x, transform.y).scale(transform.k),
        );
        this.lastFitTransform = transform;
        return transform;
    }
}

export function mountCharacterMap(options = {}) {
    return new CharacterMapController(options).mount(document);
}
