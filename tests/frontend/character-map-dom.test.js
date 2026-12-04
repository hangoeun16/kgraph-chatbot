import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { JSDOM } from "jsdom";

import { CharacterMapController } from "../../static/js/character-map.js";

const STYLE = readFileSync(
    new URL("../../static/css/style.css", import.meta.url),
    "utf8",
);

const MARKUP = `<!doctype html><head><style>${STYLE}</style></head><body>
<dialog id="graph-modal"></dialog>
<div id="character-map-stage">
  <div id="character-map-loading" hidden></div>
  <div id="character-map-empty" hidden></div>
  <div id="character-map-error" hidden><p id="character-map-error-message"></p></div>
  <svg id="character-map-svg" hidden><g id="character-map-viewport"></g></svg>
</div>
<aside id="character-map-warnings" hidden><ul id="character-map-warning-list"></ul></aside>
<span id="character-map-time"></span><span id="character-map-revision"></span>
<aside id="character-detail" hidden><button id="btn-close-detail"></button><div id="character-detail-body"></div></aside>
<button id="btn-map-refresh"></button><button id="btn-map-retry"></button>
<button id="btn-map-zoom-in"></button><button id="btn-map-zoom-out"></button><button id="btn-map-fit"></button>
<div id="character-map-announcer"></div>
</body>`;

function installDom() {
    const dom = new JSDOM(MARKUP, { pretendToBeVisual: true });
    globalThis.window = dom.window;
    globalThis.document = dom.window.document;
    Object.defineProperty(globalThis, "navigator", {
        value: dom.window.navigator,
        configurable: true,
    });
    globalThis.HTMLElement = dom.window.HTMLElement;
    globalThis.SVGElement = dom.window.SVGElement;
    globalThis.requestAnimationFrame = (callback) => {
        callback(0);
        return 1;
    };
    globalThis.cancelAnimationFrame = () => {};
    return dom;
}

const LIVE_KIM_JIM_SNAPSHOT = {
    schema_version: "character-map.v1",
    story_id: "default",
    active_event_id: "f5c177ec-6666-43e6-8052-2b020cf210d4",
    narrative_time_label: "Kim is spouse_of Jim",
    state_revision: 4,
    persons: [
        {
            person_id: "c53cc945-5295-4fba-a3be-7c3a678ff48d",
            display_name: "Jim",
            name: "Jim",
            aliases: [],
            sex: "unknown",
            birth_order: null,
            sibling_position: null,
            sex_position: null,
            is_placeholder: false,
        },
        {
            person_id: "e66018fd-657c-4480-849f-0f0c30344956",
            display_name: "Kim",
            name: "Kim",
            aliases: [],
            sex: "unknown",
            birth_order: null,
            sibling_position: null,
            sex_position: null,
            is_placeholder: false,
        },
    ],
    family_relationships: [{
        relationship_id: "ab8c170a-e47c-4bb0-83d8-321b90832936",
        relation_type: "spouse_of",
        source_id: "c53cc945-5295-4fba-a3be-7c3a678ff48d",
        target_id: "e66018fd-657c-4480-849f-0f0c30344956",
        symmetric: true,
        valid_from_event_id: "f5c177ec-6666-43e6-8052-2b020cf210d4",
        valid_to_event_id: null,
        provenance_event_id: "f5c177ec-6666-43e6-8052-2b020cf210d4",
    }],
    family_components: [{
        component_id: "family:9797a66d4aa8ecda",
        person_ids: [
            "c53cc945-5295-4fba-a3be-7c3a678ff48d",
            "e66018fd-657c-4480-849f-0f0c30344956",
        ],
        relationship_ids: ["ab8c170a-e47c-4bb0-83d8-321b90832936"],
    }],
    standalone_person_ids: [],
    sibling_order_hints: [],
    warnings: [],
};

function response(status, body = null, etag = null) {
    return {
        status,
        ok: status >= 200 && status < 300,
        headers: { get: (name) => name.toLowerCase() === "etag" ? etag : null },
        json: async () => body,
    };
}

function mapSnapshot({ empty = false, warning = false } = {}) {
    const persons = empty ? [] : [
        {
            person_id: "alice-uuid",
            display_name: "Alice",
            name: "Alice",
            aliases: [],
            sex: "female",
            birth_order: null,
            sibling_position: null,
            sex_position: null,
            is_placeholder: false,
        },
        {
            person_id: "bob-uuid",
            display_name: "Bob",
            name: "Bob",
            aliases: [],
            sex: "male",
            birth_order: null,
            sibling_position: null,
            sex_position: null,
            is_placeholder: false,
        },
    ];
    return {
        schema_version: "character-map.v1",
        story_id: "default",
        active_event_id: "event-uuid",
        narrative_time_label: "When Alice and Bob were newlyweds",
        state_revision: 9,
        persons,
        family_relationships: empty ? [] : [{
            relationship_id: "relationship-uuid",
            relation_type: "spouse_of",
            source_id: "alice-uuid",
            target_id: "bob-uuid",
            valid_from_event_id: "event-uuid",
            valid_to_event_id: null,
        }],
        family_components: empty ? [] : [{
            component_id: "family-uuid",
            person_ids: ["alice-uuid", "bob-uuid"],
            relationship_ids: ["relationship-uuid"],
        }],
        standalone_person_ids: [],
        sibling_order_hints: [],
        warnings: warning ? [{
            code: "integrity_warning",
            message: "Review this family fact.",
            entity_ids: ["relationship-uuid"],
        }] : [],
    };
}

test("controller exposes loading, ready, warning, and ETag/304 states", async () => {
    const dom = installDom();
    let resolveFetch;
    const requests = [];
    const fetchImpl = (url, options) => {
        requests.push({ url, options });
        if (requests.length === 1) {
            return new Promise((resolve) => { resolveFetch = resolve; });
        }
        return Promise.resolve(response(304));
    };
    const controller = new CharacterMapController({ fetchImpl }).mount(document);
    const pending = controller.refresh();
    assert.equal(document.getElementById("character-map-loading").hidden, false);
    resolveFetch(response(200, mapSnapshot({ warning: true }), '"character-map:default:9"'));
    await pending;
    assert.equal(document.getElementById("character-map-svg").hasAttribute("hidden"), false);
    assert.equal(document.querySelectorAll(".character-node").length, 2);
    assert.equal(document.getElementById("character-map-warnings").hidden, false);
    assert.equal(document.getElementById("character-map-svg").getAttribute("role"), "group");
    assert.equal(
        document.getElementById("character-map-svg").getAttribute("aria-roledescription"),
        "family relationship diagram",
    );
    await controller.refresh();
    assert.equal(requests[1].options.headers["If-None-Match"], '"character-map:default:9"');
    assert.equal(document.querySelectorAll(".character-node").length, 2);
    dom.window.close();
});

test("SVG viewBox remains in viewport coordinates for correct D3 fit transforms", async () => {
    const dom = installDom();
    const stage = document.getElementById("character-map-stage");
    Object.defineProperty(stage, "clientWidth", { value: 840, configurable: true });
    Object.defineProperty(stage, "clientHeight", { value: 520, configurable: true });
    const controller = new CharacterMapController({
        fetchImpl: async () => response(200, mapSnapshot(), '"character-map:default:9"'),
    }).mount(document);

    await controller.refresh();

    assert.equal(document.getElementById("character-map-svg").getAttribute("viewBox"), "0 0 840 520");
    dom.window.close();
});

test("live Kim and Jim snapshot renders two visible spouse cards after fit-to-view", async () => {
    const dom = installDom();
    const stage = document.getElementById("character-map-stage");
    Object.defineProperty(stage, "clientWidth", { value: 840, configurable: true });
    Object.defineProperty(stage, "clientHeight", { value: 520, configurable: true });
    const errors = [];
    const originalError = console.error;
    console.error = (...values) => errors.push(values);
    try {
        const controller = new CharacterMapController({
            fetchImpl: async () => response(
                200,
                LIVE_KIM_JIM_SNAPSHOT,
                '"character-map:default:4"',
            ),
        }).mount(document);

        await controller.refresh();

        const nodes = [...document.querySelectorAll(".character-node")];
        const spouse = document.querySelectorAll(".relationship--spouse");
        const svg = document.getElementById("character-map-svg");
        assert.equal(nodes.length, 2);
        assert.deepEqual(
            nodes.map((node) => node.getAttribute("data-person-id")).sort(),
            LIVE_KIM_JIM_SNAPSHOT.persons.map((person) => person.person_id).sort(),
        );
        assert.equal(spouse.length, 1);
        assert.match(spouse[0].getAttribute("d"), /^M /);
        assert.equal(svg.hasAttribute("hidden"), false);
        assert.equal(window.getComputedStyle(svg).display, "block");
        assert.equal(errors.length, 0);
        assert.ok(controller.lastFitTransform);

        for (const person of LIVE_KIM_JIM_SNAPSHOT.persons) {
            const card = document.querySelector(
                `[data-person-id="${person.person_id}"] .character-node__card`,
            );
            const width = Number(card.getAttribute("width"));
            const height = Number(card.getAttribute("height"));
            assert.ok(width > 0 && height > 0);
            const position = controller.layout.positions.get(person.person_id);
            const screen = {
                x: controller.lastFitTransform.x + position.x * controller.lastFitTransform.k,
                y: controller.lastFitTransform.y + position.y * controller.lastFitTransform.k,
                width: width * controller.lastFitTransform.k,
                height: height * controller.lastFitTransform.k,
            };
            assert.ok(screen.x >= 0 && screen.y >= 0);
            assert.ok(screen.x + screen.width <= stage.clientWidth);
            assert.ok(screen.y + screen.height <= stage.clientHeight);
        }
        assert.match(
            document.getElementById("character-map-viewport").getAttribute("transform"),
            /^translate\(/,
        );
    } finally {
        console.error = originalError;
        dom.window.close();
    }
});

test("direct higher-order kinship renders a visible labeled family edge", async () => {
    const dom = installDom();
    const directKinship = mapSnapshot();
    directKinship.persons[0].display_name = directKinship.persons[0].name = "Kim";
    directKinship.persons[1].display_name = directKinship.persons[1].name = "Jin";
    directKinship.family_relationships[0].relation_type = "grandparent_of";
    const controller = new CharacterMapController({
        fetchImpl: async () => response(200, directKinship, '"character-map:default:9"'),
    }).mount(document);

    await controller.refresh();

    assert.equal(document.querySelectorAll(".character-node").length, 2);
    assert.equal(document.querySelectorAll(".relationship--kinship").length, 1);
    const label = document.querySelector('.relationship-label[data-relation-type="grandparent_of"]');
    assert.equal(label.textContent, "Grandparent / grandchild");
    assert.equal(document.querySelectorAll(".standalone-node").length, 0);
    dom.window.close();
});

test("grandchild joining an existing spouse-and-children family renders once", async () => {
    const dom = installDom();
    const snapshot = structuredClone(LIVE_KIM_JIM_SNAPSHOT);
    const kimId = "e66018fd-657c-4480-849f-0f0c30344956";
    const jimId = "c53cc945-5295-4fba-a3be-7c3a678ff48d";
    const childIds = ["child-a", "child-b", "child-c"];
    const jinId = "jin-person";
    snapshot.state_revision = 11;
    snapshot.persons.push(
        ...childIds.map((personId) => ({
            person_id: personId,
            display_name: "Unnamed person",
            name: null,
            aliases: [],
            sex: "unknown",
            birth_order: null,
            sibling_position: null,
            sex_position: null,
            is_placeholder: true,
        })),
        {
            person_id: jinId,
            display_name: "Jin",
            name: "Jin",
            aliases: [],
            sex: "unknown",
            birth_order: null,
            sibling_position: null,
            sex_position: null,
            is_placeholder: false,
        },
    );
    for (const [index, childId] of childIds.entries()) {
        snapshot.family_relationships.push(
            {
                relationship_id: `kim-child-${index}`,
                relation_type: "parent_of",
                source_id: kimId,
                target_id: childId,
                valid_from_event_id: "children-event",
                valid_to_event_id: null,
            },
            {
                relationship_id: `jim-child-${index}`,
                relation_type: "parent_of",
                source_id: jimId,
                target_id: childId,
                valid_from_event_id: "children-event",
                valid_to_event_id: null,
            },
        );
    }
    snapshot.family_relationships.push({
        relationship_id: "kim-jin-grandparent",
        relation_type: "grandparent_of",
        source_id: kimId,
        target_id: jinId,
        valid_from_event_id: "grandparent-event",
        valid_to_event_id: null,
    });
    snapshot.family_components = [{
        component_id: "merged-family",
        person_ids: [jimId, kimId, ...childIds, jinId],
        relationship_ids: snapshot.family_relationships.map(
            (relationship) => relationship.relationship_id,
        ),
    }];

    const controller = new CharacterMapController({
        fetchImpl: async () => response(200, snapshot, '"character-map:default:11"'),
    }).mount(document);
    await controller.refresh();

    assert.equal(document.querySelectorAll(".character-node").length, 6);
    assert.equal(document.querySelectorAll(`[data-person-id="${jinId}"]`).length, 1);
    assert.equal(document.querySelectorAll(`[data-person-id="${kimId}"]`).length, 1);
    assert.equal(document.querySelectorAll(`[data-person-id="${jimId}"]`).length, 1);
    assert.equal(document.querySelectorAll(".standalone-node").length, 0);
    const label = document.querySelector(
        '.relationship-label[data-relation-type="grandparent_of"]',
    );
    assert.equal(label.textContent, "Grandparent / grandchild");
    dom.window.close();
});

test("keyboard activation opens and closes the Person detail panel", async () => {
    const dom = installDom();
    const controller = new CharacterMapController({
        fetchImpl: async () => response(200, mapSnapshot(), '"character-map:default:9"'),
    }).mount(document);
    await controller.refresh();
    const node = document.querySelector('[data-person-id="alice-uuid"]');
    node.dispatchEvent(new window.KeyboardEvent("keydown", { key: "Enter", bubbles: true }));
    assert.equal(document.getElementById("character-detail").hidden, false);
    assert.match(document.getElementById("character-detail-body").textContent, /Alice/);
    assert.match(document.getElementById("character-detail-body").textContent, /Bob/);
    assert.doesNotMatch(
        document.getElementById("character-detail-body").textContent,
        /alice-uuid|relationship-uuid/,
    );
    document.getElementById("btn-close-detail").click();
    assert.equal(document.getElementById("character-detail").hidden, true);
    dom.window.close();
});

test("empty Character Map response displays the explicit empty state", async () => {
    const dom = installDom();
    const controller = new CharacterMapController({
        fetchImpl: async () => response(200, mapSnapshot({ empty: true }), '"character-map:default:9"'),
    }).mount(document);
    await controller.refresh();
    assert.equal(document.getElementById("character-map-empty").hidden, false);
    assert.equal(document.getElementById("character-map-svg").hasAttribute("hidden"), true);
    assert.notEqual(
        window.getComputedStyle(document.getElementById("character-map-svg")).display,
        "block",
    );
    dom.window.close();
});

test("failed Character Map response displays a retryable error without graph data", async () => {
    const dom = installDom();
    const originalError = console.error;
    console.error = () => {};
    const controller = new CharacterMapController({
        fetchImpl: async () => response(503),
    }).mount(document);
    await controller.refresh();
    assert.equal(document.getElementById("character-map-error").hidden, false);
    assert.match(document.getElementById("character-map-error-message").textContent, /could not be loaded/i);
    assert.equal(document.getElementById("character-map-svg").hasAttribute("hidden"), true);
    assert.notEqual(
        window.getComputedStyle(document.getElementById("character-map-svg")).display,
        "block",
    );
    console.error = originalError;
    dom.window.close();
});
