import test from "node:test";
import assert from "node:assert/strict";

import {
    ZOOM_EXTENT,
    buildCharacterMapModel,
    buildPersonDetail,
    characterMapRequestHeaders,
    computeGenerationRanks,
    fitTransform,
    kinshipEdgeGeometry,
    isActivationKey,
    layoutCharacterMap,
    packComponents,
} from "../../static/js/character-map.js";

function person(id, options = {}) {
    return {
        person_id: id,
        display_name: options.name || id,
        name: options.name || id,
        aliases: options.aliases || [],
        sex: options.sex || "unknown",
        birth_order: options.birth_order ?? null,
        sibling_position: options.sibling_position ?? null,
        sex_position: null,
        is_placeholder: Boolean(options.placeholder),
    };
}

function relationship(id, type, source, target, extra = {}) {
    return {
        relationship_id: id,
        relation_type: type,
        source_id: source,
        target_id: target,
        valid_from_event_id: "event-a",
        valid_to_event_id: null,
        ...extra,
    };
}

function snapshot({
    people,
    relationships = [],
    components = [],
    standalone = [],
    hints = [],
    warnings = [],
} = {}) {
    return {
        schema_version: "character-map.v1",
        story_id: "default",
        active_event_id: "event-a",
        narrative_time_label: "At the selected story moment",
        state_revision: 17,
        persons: people,
        family_relationships: relationships,
        family_components: components,
        standalone_person_ids: standalone,
        sibling_order_hints: hints,
        warnings,
    };
}

function component(id, people, relationships) {
    return {
        component_id: id,
        person_ids: people,
        relationship_ids: relationships,
    };
}

test("one family with multiple children remains one component", () => {
    const relationships = [
        relationship("r1", "spouse_of", "alice", "bob"),
        relationship("r2", "parent_of", "alice", "child-1"),
        relationship("r3", "parent_of", "bob", "child-1"),
        relationship("r4", "parent_of", "alice", "child-2"),
        relationship("r5", "parent_of", "bob", "child-2"),
    ];
    const model = buildCharacterMapModel(snapshot({
        people: [person("alice"), person("bob"), person("child-1"), person("child-2")],
        relationships,
        components: [component("family-1", ["alice", "bob", "child-1", "child-2"], relationships.map((item) => item.relationship_id))],
    }));
    assert.equal(model.components.length, 1);
    assert.equal(model.components[0].person_ids.length, 4);
    assert.equal(model.components[0].relationships.length, 5);
});

test("two independent family components remain separate", async () => {
    const relationships = [
        relationship("r1", "spouse_of", "a", "b"),
        relationship("r2", "sibling_of", "c", "d"),
    ];
    const model = buildCharacterMapModel(snapshot({
        people: ["a", "b", "c", "d"].map((id) => person(id)),
        relationships,
        components: [
            component("first", ["a", "b"], ["r1"]),
            component("second", ["c", "d"], ["r2"]),
        ],
    }));
    const layout = await layoutCharacterMap(model, 1100);
    assert.equal(layout.components.length, 2);
    assert.notEqual(layout.components[0].component_id, layout.components[1].component_id);
});

test("standalone Persons remain visible outside family components", async () => {
    const model = buildCharacterMapModel(snapshot({
        people: [person("solo"), person("other")],
        standalone: ["solo", "other"],
    }));
    const layout = await layoutCharacterMap(model, 700);
    assert.deepEqual(model.standaloneIds, ["other", "solo"]);
    assert.equal(layout.standalonePositions.size, 2);
    assert.equal(layout.positions.size, 2);
});

test("parents are assigned a rank above children", async () => {
    const rel = relationship("r1", "parent_of", "parent", "child");
    const model = buildCharacterMapModel(snapshot({
        people: [person("parent"), person("child")],
        relationships: [rel],
        components: [component("family", ["parent", "child"], ["r1"])],
    }));
    const layout = await layoutCharacterMap(model, 800);
    assert.ok(layout.positions.get("parent").y < layout.positions.get("child").y);
    assert.equal(layout.positions.get("parent").rank, 0);
    assert.equal(layout.positions.get("child").rank, 1);
});

test("siblings share a generation rank", () => {
    const rel = relationship("r1", "sibling_of", "one", "two");
    const model = buildCharacterMapModel(snapshot({
        people: [person("one"), person("two")],
        relationships: [rel],
        components: [component("family", ["one", "two"], ["r1"])],
    }));
    const ranks = computeGenerationRanks(model.components[0]).ranks;
    assert.equal(ranks.get("one"), ranks.get("two"));
});

test("a Person listed twice is rendered exactly once and warned", async () => {
    const relationships = [
        relationship("r1", "spouse_of", "a", "b"),
        relationship("r2", "sibling_of", "a", "c"),
    ];
    const model = buildCharacterMapModel(snapshot({
        people: [person("a"), person("b"), person("c")],
        relationships,
        components: [
            component("one", ["a", "b"], ["r1"]),
            component("two", ["a", "c"], ["r2"]),
        ],
    }));
    const layout = await layoutCharacterMap(model, 900);
    assert.equal(layout.positions.size, 3);
    assert.equal([...layout.positions.keys()].filter((id) => id === "a").length, 1);
    assert.ok(model.warnings.some((item) => item.code === "person_in_multiple_components"));
});

test("one shared child with multiple parents gets one node and one junction", async () => {
    const relationships = [
        relationship("r1", "parent_of", "a", "child"),
        relationship("r2", "parent_of", "b", "child"),
    ];
    const model = buildCharacterMapModel(snapshot({
        people: [person("a"), person("b"), person("child")],
        relationships,
        components: [component("family", ["a", "b", "child"], ["r1", "r2"])],
    }));
    const layout = await layoutCharacterMap(model, 900);
    assert.equal(layout.positions.has("child"), true);
    assert.equal(layout.components[0].junctions.size, 1);
});

test("a post-divorce snapshot has no spouse edge while retaining parent edges", () => {
    const relationships = [
        relationship("r2", "parent_of", "a", "child"),
        relationship("r3", "parent_of", "b", "child"),
    ];
    const model = buildCharacterMapModel(snapshot({
        people: [person("a"), person("b"), person("child")],
        relationships,
        components: [component("family", ["a", "b", "child"], ["r2", "r3"])],
    }));
    assert.deepEqual(new Set(model.relationships.map((item) => item.type)), new Set(["parent_of"]));
    assert.equal(model.components.length, 1);
});

test("remarriage and half-siblings retain each UUID once", async () => {
    const relationships = [
        relationship("r1", "spouse_of", "a", "b"),
        relationship("r2", "spouse_of", "a", "c"),
        relationship("r3", "parent_of", "a", "child-1"),
        relationship("r4", "parent_of", "b", "child-1"),
        relationship("r5", "parent_of", "a", "child-2"),
        relationship("r6", "parent_of", "c", "child-2"),
    ];
    const ids = ["a", "b", "c", "child-1", "child-2"];
    const model = buildCharacterMapModel(snapshot({
        people: ids.map((id) => person(id)),
        relationships,
        components: [component("family", ids, relationships.map((item) => item.relationship_id))],
    }));
    const layout = await layoutCharacterMap(model, 1100);
    assert.deepEqual(new Set(layout.positions.keys()), new Set(ids));
    assert.equal(layout.positions.get("child-1").rank, layout.positions.get("child-2").rank);
});

test("spouses remain adjacent within a same-generation sibling group", async () => {
    const relationships = [
        relationship("r1", "sibling_of", "amy", "beth"),
        relationship("r2", "sibling_of", "beth", "cara"),
        relationship("r3", "spouse_of", "amy", "zoe"),
    ];
    const ids = ["amy", "beth", "cara", "zoe"];
    const model = buildCharacterMapModel(snapshot({
        people: ids.map((id) => person(id)),
        relationships,
        components: [component("family", ids, relationships.map((item) => item.relationship_id))],
    }));
    const layout = await layoutCharacterMap(model, 1100);
    const ordered = [...ids].sort((left, right) =>
        layout.positions.get(left).x - layout.positions.get(right).x);
    assert.equal(Math.abs(ordered.indexOf("amy") - ordered.indexOf("zoe")), 1);
});

test("three generations receive strictly increasing ranks", () => {
    const relationships = [
        relationship("r1", "parent_of", "grand", "parent"),
        relationship("r2", "parent_of", "parent", "child"),
    ];
    const model = buildCharacterMapModel(snapshot({
        people: [person("grand"), person("parent"), person("child")],
        relationships,
        components: [component("family", ["grand", "parent", "child"], ["r1", "r2"])],
    }));
    const ranks = computeGenerationRanks(model.components[0]).ranks;
    assert.deepEqual([ranks.get("grand"), ranks.get("parent"), ranks.get("child")], [0, 1, 2]);
});

test("explicit siblings without parents remain on one rank", async () => {
    const rel = relationship("r1", "sibling_of", "older", "younger");
    const model = buildCharacterMapModel(snapshot({
        people: [person("older"), person("younger")],
        relationships: [rel],
        components: [component("family", ["older", "younger"], ["r1"])],
        hints: [{ older_person_id: "older", younger_person_id: "younger" }],
    }));
    const layout = await layoutCharacterMap(model, 700);
    assert.equal(layout.positions.get("older").rank, layout.positions.get("younger").rank);
    assert.ok(layout.positions.get("older").x < layout.positions.get("younger").x);
});

for (const [description, type] of [
    ["married couple", "spouse_of"],
    ["grandmother and grandchild", "grandparent_of"],
    ["two siblings", "sibling_of"],
    ["aunt and niece", "aunt_or_uncle_of"],
    ["two cousins", "cousin_of"],
]) {
    test(`${description} is one family component and not standalone`, async () => {
        const rel = relationship("relation", type, "first", "second");
        const model = buildCharacterMapModel(snapshot({
            people: [person("first"), person("second")],
            relationships: [rel],
            components: [component("family", ["first", "second"], ["relation"])],
        }));
        const layout = await layoutCharacterMap(model, 700);

        assert.equal(model.components.length, 1);
        assert.deepEqual(model.standaloneIds, []);
        assert.deepEqual(new Set(layout.positions.keys()), new Set(["first", "second"]));
        assert.equal(model.warnings.length, 0);
    });
}

test("inverse higher-order relations normalize without adding people", () => {
    const relationships = [
        relationship("grandchild", "grandchild_of", "child", "grand"),
        relationship("nephew", "niece_or_nephew_of", "niece", "aunt"),
    ];
    const model = buildCharacterMapModel(snapshot({
        people: ["child", "grand", "niece", "aunt"].map((id) => person(id)),
        relationships,
        components: [
            component("grand-family", ["child", "grand"], ["grandchild"]),
            component("aunt-family", ["niece", "aunt"], ["nephew"]),
        ],
    }));

    assert.deepEqual(
        model.relationships.map(({ type, source_id, target_id }) => ({
            type, source_id, target_id,
        })),
        [
            { type: "aunt_or_uncle_of", source_id: "aunt", target_id: "niece" },
            { type: "grandparent_of", source_id: "grand", target_id: "child" },
        ],
    );
    assert.equal(model.peopleById.size, 4);
});

test("unknown birth order stays unknown and gains no fabricated ordinal", () => {
    const model = buildCharacterMapModel(snapshot({
        people: [person("zeta"), person("alpha")],
        standalone: ["zeta", "alpha"],
    }));
    assert.equal(model.peopleById.get("zeta").birth_order, null);
    assert.equal(model.peopleById.get("alpha").birth_order, null);
});

test("placeholder labels preserve UUID identity without displaying it", () => {
    const model = buildCharacterMapModel(snapshot({
        people: [{
            person_id: "uuid-123",
            display_name: "Unnamed woman · uuid-123",
            name: null,
            aliases: [],
            sex: "female",
            birth_order: null,
            sibling_position: null,
            sex_position: null,
            is_placeholder: true,
        }],
        standalone: ["uuid-123"],
    }));
    const value = model.peopleById.get("uuid-123");
    assert.equal(value.person_id, "uuid-123");
    assert.equal(value.is_placeholder, true);
    assert.equal(value.display_name, "Unnamed woman");
    assert.doesNotMatch(value.display_name, /uuid-123/);
});

test("unnamed siblings receive concise UI-only labels that do not imply birth order", () => {
    const people = [
        person("kim", { name: "Kim" }),
        person("jim", { name: "Jim" }),
        ...["child-c", "child-a", "child-b"].map((id) => ({
            person_id: id,
            display_name: `Unnamed person · ${id}`,
            name: null,
            aliases: [],
            sex: "unknown",
            birth_order: null,
            sibling_position: null,
            sex_position: null,
            is_placeholder: true,
        })),
    ];
    const relationships = ["child-a", "child-b", "child-c"].flatMap((child, index) => [
        relationship(`kim-${index}`, "parent_of", "kim", child),
        relationship(`jim-${index}`, "parent_of", "jim", child),
    ]);
    const model = buildCharacterMapModel(snapshot({
        people,
        relationships,
        components: [component(
            "family",
            people.map((item) => item.person_id),
            relationships.map((item) => item.relationship_id),
        )],
    }));
    const labels = ["child-a", "child-b", "child-c"]
        .map((id) => model.peopleById.get(id).display_name);

    assert.deepEqual(labels, ["Unnamed child A", "Unnamed child B", "Unnamed child C"]);
    assert.ok(labels.every((label) => !label.includes("child-")));
    assert.ok(labels.every((label) => !/first|second|third|oldest|youngest/i.test(label)));
});

test("family component merging and splitting follows each supplied snapshot", () => {
    const people = ["a", "b", "c", "d"].map((id) => person(id));
    const base = [
        relationship("r1", "sibling_of", "a", "b"),
        relationship("r2", "sibling_of", "c", "d"),
    ];
    const split = buildCharacterMapModel(snapshot({
        people,
        relationships: base,
        components: [component("one", ["a", "b"], ["r1"]), component("two", ["c", "d"], ["r2"])],
    }));
    const bridge = relationship("r3", "spouse_of", "b", "c");
    const merged = buildCharacterMapModel(snapshot({
        people,
        relationships: [...base, bridge],
        components: [component("merged", ["a", "b", "c", "d"], ["r1", "r2", "r3"])],
    }));
    assert.equal(split.components.length, 2);
    assert.equal(merged.components.length, 1);
});

test("Social and Concept relations never enter the visible edge model", () => {
    const relationships = [
        relationship("r1", "friends_with", "a", "b", { relation_category: "social" }),
        relationship("r2", "likes", "a", "concept:music", { relation_category: "social" }),
    ];
    const model = buildCharacterMapModel(snapshot({
        people: [person("a"), person("b")],
        relationships,
        standalone: ["a", "b"],
    }));
    assert.equal(model.relationships.length, 0);
    assert.deepEqual(model.standaloneIds, ["a", "b"]);
});

test("Person detail data includes identity and active family ties", () => {
    const rel = relationship("r1", "spouse_of", "a", "b");
    const model = buildCharacterMapModel(snapshot({
        people: [person("a", { name: "Alice", aliases: ["Al"] }), person("b", { name: "Bob" })],
        relationships: [rel],
        components: [component("family", ["a", "b"], ["r1"])],
    }));
    const detail = buildPersonDetail(model, "a");
    assert.equal(detail.person_id, "a");
    assert.deepEqual(detail.aliases, ["Al"]);
    assert.deepEqual(detail.relationships.map((item) => item.other_display_name), ["Bob"]);
});

test("zoom limits and fit-to-view produce a centered bounded transform", () => {
    const transform = fitTransform(800, 600, { x: 0, y: 0, width: 1200, height: 700 });
    assert.ok(transform.k >= ZOOM_EXTENT[0] && transform.k <= ZOOM_EXTENT[1]);
    assert.ok(Number.isFinite(transform.x));
    assert.ok(Number.isFinite(transform.y));
});

test("fit-to-view can contain a wide 100-Person generation without clipping", () => {
    const width = 100 * 156 + 99 * 18 + 36;
    const transform = fitTransform(1200, 760, { x: 0, y: 0, width, height: 260 });
    assert.ok(transform.k >= ZOOM_EXTENT[0]);
    assert.ok(transform.x >= 0);
    assert.ok(transform.x + width * transform.k <= 1200);
});

test("10, 30, and 100 Person family layouts contain every card without overlap", async () => {
    for (const count of [10, 30, 100]) {
        const ids = Array.from({ length: count }, (_value, index) => `person-${index}`);
        const relationships = ids.slice(1).map((id, index) =>
            relationship(`parent-${index}`, "parent_of", ids[Math.floor(index / 2)], id));
        const model = buildCharacterMapModel(snapshot({
            people: ids.map((id) => person(id)),
            relationships,
            components: [component(
                `family-${count}`,
                ids,
                relationships.map((item) => item.relationship_id),
            )],
        }));
        const layout = await layoutCharacterMap(model, 1200);
        assert.equal(layout.positions.size, count);
        for (const position of layout.positions.values()) {
            assert.ok(position.x >= 0 && position.y >= 0);
            assert.ok(position.x + position.width <= layout.width);
            assert.ok(position.y + position.height <= layout.height);
        }
        const positions = [...layout.positions.entries()];
        for (let leftIndex = 0; leftIndex < positions.length; leftIndex += 1) {
            const [leftId, left] = positions[leftIndex];
            for (let rightIndex = leftIndex + 1; rightIndex < positions.length; rightIndex += 1) {
                const [rightId, right] = positions[rightIndex];
                const overlaps = left.x < right.x + right.width
                    && left.x + left.width > right.x
                    && left.y < right.y + right.height
                    && left.y + left.height > right.y;
                assert.equal(overlaps, false, `${leftId} overlaps ${rightId} at size ${count}`);
            }
        }
    }
});

test("keyboard activation and narrow responsive packing are supported", () => {
    assert.equal(isActivationKey({ key: "Enter" }), true);
    assert.equal(isActivationKey({ key: " " }), true);
    assert.equal(isActivationKey({ key: "Tab" }), false);
    const packed = packComponents([
        { component_id: "one", width: 300, height: 200 },
        { component_id: "two", width: 300, height: 160 },
    ], 420);
    assert.ok(packed.placements[1].y > packed.placements[0].y);
    const wide = packComponents([
        { component_id: "wide", width: 700, height: 200 },
    ], 420);
    assert.ok(wide.width >= 736);
});

test("ETag request headers support conditional 304 refreshes", () => {
    assert.deepEqual(characterMapRequestHeaders(null), {});
    assert.deepEqual(
        characterMapRequestHeaders('"character-map:default:17"'),
        { "If-None-Match": '"character-map:default:17"' },
    );
});

test("empty and warning snapshots remain explicit UI states", async () => {
    const model = buildCharacterMapModel(snapshot({
        people: [],
        warnings: [{
            code: "legacy_temporal_limit",
            message: "A legacy boundary could not be resolved.",
            entity_ids: ["legacy-1"],
        }],
    }));
    const layout = await layoutCharacterMap(model, 600);
    assert.equal(model.peopleById.size, 0);
    assert.equal(layout.positions.size, 0);
    assert.equal(model.warnings[0].code, "legacy_temporal_limit");
});


test("grandmother Kim is two generations above Jin in an existing family", async () => {
    const ids = ["kim", "jim", "jin", "child-a", "child-b", "child-c"];
    const relations = [
        relationship("spouse", "spouse_of", "kim", "jim"),
        ...["child-a", "child-b", "child-c"].flatMap((child, i) => [
            relationship(`kim-parent-${i}`, "parent_of", "kim", child),
            relationship(`jim-parent-${i}`, "parent_of", "jim", child),
        ]),
        relationship("grandmother", "grandparent_of", "kim", "jin"),
    ];
    const model = buildCharacterMapModel(snapshot({
        people: ids.map((id) => person(id)),
        relationships: relations,
        components: [component("family", ids, relations.map((r) => r.relationship_id))],
    }));
    const layout = await layoutCharacterMap(model, 900);
    const kim = layout.positions.get("kim");
    const jim = layout.positions.get("jim");
    const jin = layout.positions.get("jin");
    assert.equal(kim.rank, jim.rank);
    assert.equal(jin.rank - kim.rank, 2);
    assert.ok(jin.y > kim.y);
    for (const id of ["child-a", "child-b", "child-c"]) {
        assert.equal(layout.positions.get(id).rank - kim.rank, 1);
    }
    assert.equal(layout.positions.size, ids.length);
    const edge = kinshipEdgeGeometry(
        model.relationships.find((r) => r.type === "grandparent_of"), kim, jin,
    );
    assert.equal(edge.sourceId, "kim");
    assert.equal(edge.targetId, "jin");
    assert.ok(edge.d.startsWith(`M ${kim.x + kim.width / 2} ${kim.y + kim.height}`));
    assert.ok(edge.d.endsWith(`V ${jin.y}`));
});

test("multi-fact marriage and child assertion positions spouses together above child", async () => {
    const relations = [
        relationship("marriage", "spouse_of", "a", "b"),
        relationship("parent", "parent_of", "a", "c"),
    ];
    const model = buildCharacterMapModel(snapshot({
        people: ["a", "b", "c"].map((id) => person(id)),
        relationships: relations,
        components: [component("family", ["a", "b", "c"], ["marriage", "parent"])],
    }));
    const layout = await layoutCharacterMap(model, 600);

    assert.equal(layout.positions.get("a").rank, layout.positions.get("b").rank);
    assert.equal(
        layout.positions.get("c").rank - layout.positions.get("a").rank,
        1,
    );
    assert.ok(layout.positions.get("c").y > layout.positions.get("a").y);
});

test("explicit aunt, cousin, and grandparent facts impose genealogical levels", () => {
    const relations = [
        relationship("aunt", "aunt_or_uncle_of", "aunt", "niece"),
        relationship("cousins", "cousin_of", "niece", "cousin"),
        relationship("grand", "grandparent_of", "grandma", "niece"),
    ];
    const ids = ["aunt", "niece", "cousin", "grandma"];
    const model = buildCharacterMapModel(snapshot({
        people: ids.map((id) => person(id)),
        relationships: relations,
        components: [component("family", ids, relations.map((r) => r.relationship_id))],
    }));
    const ranks = computeGenerationRanks(model.components[0]);
    assert.equal(ranks.ranks.get("niece") - ranks.ranks.get("aunt"), 1);
    assert.equal(ranks.ranks.get("niece") - ranks.ranks.get("grandma"), 2);
    assert.equal(ranks.ranks.get("niece"), ranks.ranks.get("cousin"));
    assert.equal(ranks.warnings.length, 0);
});

test("unknown intermediate parent is never fabricated for an explicit grandparent", async () => {
    const rel = relationship("grand", "grandparent_of", "older", "younger");
    const model = buildCharacterMapModel(snapshot({
        people: [person("older"), person("younger")],
        relationships: [rel],
        components: [component("family", ["older", "younger"], ["grand"])],
    }));
    const layout = await layoutCharacterMap(model, 600);
    assert.equal(layout.positions.size, 2);
    assert.equal(layout.positions.get("younger").rank - layout.positions.get("older").rank, 2);
});

test("contradictory ancestor constraints emit warnings without dropping Persons", () => {
    const rels = [
        relationship("r1", "parent_of", "parent", "child"),
        relationship("r2", "grandparent_of", "parent", "child"),
    ];
    const model = buildCharacterMapModel(snapshot({
        people: [person("parent"), person("child")],
        relationships: rels,
        components: [component("family", ["parent", "child"], ["r1", "r2"])],
    }));
    const result = computeGenerationRanks(model.components[0]);
    assert.equal(result.ranks.size, 2);
    assert.ok(result.warnings.some((w) => w.code === "contradictory_generation_constraint"));
});
