import test from "node:test";
import assert from "node:assert/strict";
import { JSDOM } from "jsdom";

import { CharacterMapController } from "../../static/js/character-map.js";

const MARKUP = `<!doctype html><body>
<dialog id="graph-modal"></dialog><div id="character-map-stage">
<div id="character-map-loading" hidden></div><div id="character-map-empty" hidden></div>
<div id="character-map-error" hidden><p id="character-map-error-message"></p></div>
<svg id="character-map-svg" hidden><g id="character-map-viewport"></g></svg></div>
<aside id="character-map-warnings" hidden><ul id="character-map-warning-list"></ul></aside>
<span id="character-map-time"></span><span id="character-map-revision"></span>
<aside id="character-detail" hidden><button id="btn-close-detail"></button><div id="character-detail-body"></div></aside>
<button id="btn-map-refresh"></button><button id="btn-map-retry"></button>
<button id="btn-map-zoom-in"></button><button id="btn-map-zoom-out"></button><button id="btn-map-fit"></button>
<div id="character-map-announcer"></div></body>`;

function installDom() {
    const dom = new JSDOM(MARKUP, { pretendToBeVisual: true });
    globalThis.window = dom.window;
    globalThis.document = dom.window.document;
    Object.defineProperty(globalThis, "navigator", { value: dom.window.navigator, configurable: true });
    globalThis.HTMLElement = dom.window.HTMLElement;
    globalThis.SVGElement = dom.window.SVGElement;
    globalThis.requestAnimationFrame = () => 1;
    globalThis.cancelAnimationFrame = () => {};
    return dom;
}

function response(status, body = null, etag = null) {
    return {
        status,
        ok: status >= 200 && status < 300,
        headers: { get: (name) => name.toLowerCase() === "etag" ? etag : null },
        json: async () => body,
    };
}

function snapshot(revision, eventId = `event-${revision}`, { name = "Alice", empty = false } = {}) {
    return {
        schema_version: "character-map.v1",
        story_id: "default",
        active_event_id: empty ? null : eventId,
        narrative_time_label: empty ? "No narrative event selected" : `Event ${revision}`,
        state_revision: revision,
        persons: empty ? [] : [{
            person_id: "alice-uuid", display_name: name, name,
            aliases: [], sex: "female", birth_order: null,
            sibling_position: null, sex_position: null, is_placeholder: false,
        }],
        family_relationships: [],
        family_components: [],
        standalone_person_ids: empty ? [] : ["alice-uuid"],
        sibling_order_hints: [],
        warnings: [],
    };
}

function change(revision, eventId = `event-${revision}`, changeType = "navigation") {
    return {
        type: "state_changed", story_id: "default", active_event_id: eventId,
        state_revision: revision, change_type: changeType,
    };
}

function kimJimFamilySnapshot(revision, { children = false } = {}) {
    const eventId = children ? "event-children" : "event-marriage";
    const people = [
        ["kim-id", "Kim", false],
        ["jim-id", "Jim", false],
        ...(children ? [
            ["child-1", "Unnamed person · child-1", true],
            ["child-2", "Unnamed person · child-2", true],
            ["child-3", "Unnamed person · child-3", true],
        ] : []),
    ].map(([person_id, display_name, is_placeholder]) => ({
        person_id,
        display_name,
        name: is_placeholder ? null : display_name,
        aliases: [],
        sex: "unknown",
        birth_order: null,
        sibling_position: null,
        sex_position: null,
        is_placeholder,
    }));
    const relationships = [{
        relationship_id: "spouse-id",
        relation_type: "spouse_of",
        source_id: "kim-id",
        target_id: "jim-id",
        symmetric: true,
        valid_from_event_id: "event-marriage",
        valid_to_event_id: null,
        provenance_event_id: "event-marriage",
    }];
    if (children) {
        for (const parent of ["kim-id", "jim-id"]) {
            for (const child of ["child-1", "child-2", "child-3"]) {
                relationships.push({
                    relationship_id: `${parent}-${child}`,
                    relation_type: "parent_of",
                    source_id: parent,
                    target_id: child,
                    symmetric: false,
                    valid_from_event_id: "event-children",
                    valid_to_event_id: null,
                    provenance_event_id: "event-children",
                });
            }
        }
    }
    return {
        schema_version: "character-map.v1",
        story_id: "default",
        active_event_id: eventId,
        narrative_time_label: children
            ? "Kim & Jim have 3 children"
            : "Kim is spouse_of Jim",
        state_revision: revision,
        persons: people,
        family_relationships: relationships,
        family_components: [{
            component_id: "kim-jim-family",
            person_ids: people.map((person) => person.person_id),
            relationship_ids: relationships.map((relation) => relation.relationship_id),
        }],
        standalone_person_ids: [],
        sibling_order_hints: [],
        warnings: [],
    };
}

function twoCoupleSnapshot(revision, { lindaJakeConnected = false } = {}) {
    const people = [
        ["kim-id", "Kim"], ["jim-id", "Jim"],
        ["linda-id", "Linda"], ["jake-id", "Jake"],
    ].map(([person_id, display_name]) => ({
        person_id, display_name, name: display_name, aliases: [], sex: "unknown",
        birth_order: null, sibling_position: null, sex_position: null,
        is_placeholder: false,
    }));
    const relationships = [{
        relationship_id: "kim-jim-spouse", relation_type: "spouse_of",
        source_id: "kim-id", target_id: "jim-id", symmetric: true,
        valid_from_event_id: "event-kim-jim", valid_to_event_id: null,
        provenance_event_id: "event-kim-jim",
    }];
    if (lindaJakeConnected) relationships.push({
        relationship_id: "linda-jake-spouse", relation_type: "spouse_of",
        source_id: "linda-id", target_id: "jake-id", symmetric: true,
        valid_from_event_id: "event-linda-jake", valid_to_event_id: null,
        provenance_event_id: "event-linda-jake",
    });
    return {
        schema_version: "character-map.v1", story_id: "default",
        active_event_id: lindaJakeConnected ? "event-linda-jake" : "event-standalone",
        narrative_time_label: lindaJakeConnected ? "Linda and Jake married" : "Before marriage",
        state_revision: revision, persons: people, family_relationships: relationships,
        family_components: [
            {
                component_id: "kim-jim-family",
                person_ids: ["kim-id", "jim-id"],
                relationship_ids: ["kim-jim-spouse"],
            },
            ...(lindaJakeConnected ? [{
                component_id: "linda-jake-family",
                person_ids: ["linda-id", "jake-id"],
                relationship_ids: ["linda-jake-spouse"],
            }] : []),
        ],
        standalone_person_ids: lindaJakeConnected ? [] : ["linda-id", "jake-id"],
        sibling_order_hints: [], warnings: [],
    };
}

test("committed marriage moves standalone people into a new family without changing another family", async () => {
    const dom = installDom();
    const replies = [
        response(200, twoCoupleSnapshot(7), '"character-map:default:7"'),
        response(200, twoCoupleSnapshot(8, { lindaJakeConnected: true }), '"character-map:default:8"'),
    ];
    const controller = new CharacterMapController({
        fetchImpl: async () => replies.shift(),
    }).mount(document);

    await controller.open();
    assert.deepEqual(controller.model.standaloneIds, ["jake-id", "linda-id"]);
    assert.equal(controller.model.relationships.length, 1);

    await controller.handleStateChanged(change(8, "event-linda-jake", "family_relationship"));

    assert.deepEqual(controller.model.standaloneIds, []);
    assert.equal(controller.model.relationships.length, 2);
    assert.ok(controller.model.relationships.some((relationship) =>
        relationship.source_id === "kim-id" && relationship.target_id === "jim-id"));
    assert.ok(controller.model.relationships.some((relationship) =>
        relationship.source_id === "linda-id" && relationship.target_id === "jake-id"));
    assert.equal(document.querySelectorAll("[data-person-id]").length, 4);
    dom.window.close();
});

test("the committed two-turn family SSE redraws an already-open map", async () => {
    const dom = installDom();
    const requests = [];
    const replies = [
        response(200, kimJimFamilySnapshot(4), '"character-map:default:4"'),
        response(200, kimJimFamilySnapshot(5, { children: true }), '"character-map:default:5"'),
    ];
    const controller = new CharacterMapController({
        fetchImpl: async (_url, options) => {
            requests.push(options);
            return replies.shift();
        },
    }).mount(document);

    await controller.open();
    assert.equal(document.querySelectorAll("[data-person-id]").length, 2);
    await controller.handleStateChanged(change(5, "event-children", "family_relationship"));

    assert.equal(requests.length, 2);
    assert.equal(requests[1].headers["If-None-Match"], '"character-map:default:4"');
    assert.equal(controller.appliedRevision, 5);
    assert.equal(controller.model.peopleById.size, 5);
    assert.equal(controller.model.relationships.length, 7);
    assert.equal(document.querySelectorAll("[data-person-id]").length, 5);
    assert.equal(document.getElementById("character-map-revision").textContent, "Revision 5");
    const nodes = [...document.querySelectorAll(".character-node")];
    const visibleText = nodes.map((node) => node.textContent).join(" ");
    assert.match(visibleText, /Kim/);
    assert.match(visibleText, /Jim/);
    assert.match(visibleText, /Unnamed child A/);
    assert.match(visibleText, /Unnamed child B/);
    assert.match(visibleText, /Unnamed child C/);
    assert.doesNotMatch(visibleText, /child-[123]/);
    assert.equal(document.querySelectorAll(".character-node__meta").length, 0);
    for (const card of document.querySelectorAll(".character-node__card")) {
        assert.ok(Number(card.getAttribute("width")) <= 156);
        assert.ok(Number(card.getAttribute("height")) <= 46);
    }
    const parentConnectors = [...document.querySelectorAll(".relationship--parent")];
    assert.equal(parentConnectors.length, 9);
    assert.ok(parentConnectors.every((edge) => /[HV]/.test(edge.getAttribute("d"))));
    dom.window.close();
});

test("a rejected or unchanged turn cannot falsely refresh the open family map", async () => {
    const dom = installDom();
    let requests = 0;
    const controller = new CharacterMapController({
        fetchImpl: async () => {
            requests += 1;
            return response(
                200,
                kimJimFamilySnapshot(5, { children: true }),
                '"character-map:default:5"',
            );
        },
    }).mount(document);
    await controller.open();

    assert.equal(await controller.handleStateChanged({ type: "rejected" }), false);
    assert.equal(await controller.handleStateChanged(change(5, "event-children")), false);
    assert.equal(requests, 1);
    assert.equal(controller.model.peopleById.size, 5);
    dom.window.close();
});

test("a closed family map reopens from the latest authoritative five-person snapshot", async () => {
    const dom = installDom();
    const controller = new CharacterMapController({
        fetchImpl: async () => response(
            200,
            kimJimFamilySnapshot(5, { children: true }),
            '"character-map:default:5"',
        ),
    }).mount(document);

    assert.equal(
        await controller.handleStateChanged(change(5, "event-children", "family_relationship")),
        true,
    );
    assert.equal(controller.snapshot, null);
    await controller.open();

    assert.equal(controller.dirty, false);
    assert.equal(controller.model.peopleById.size, 5);
    assert.equal(controller.model.relationships.length, 7);
    assert.equal(document.querySelectorAll("[data-person-id]").length, 5);
    dom.window.close();
});

test("closed map becomes dirty without fetching and reopen loads authoritative state", async () => {
    const dom = installDom();
    const requests = [];
    const controller = new CharacterMapController({
        fetchImpl: async (...args) => {
            requests.push(args);
            return response(200, snapshot(10), '"character-map:default:10"');
        },
    }).mount(document);

    assert.equal(await controller.handleStateChanged(change(10)), true);
    assert.equal(requests.length, 0);
    assert.equal(controller.dirty, true);
    await controller.open();
    assert.equal(requests.length, 1);
    assert.equal(controller.appliedRevision, 10);
    assert.equal(controller.dirty, false);
    dom.window.close();
});

test("duplicate and out-of-order notifications are ignored", async () => {
    const dom = installDom();
    let requests = 0;
    const controller = new CharacterMapController({
        fetchImpl: async () => {
            requests += 1;
            return response(200, snapshot(12), '"character-map:default:12"');
        },
    }).mount(document);
    await controller.refresh();

    assert.equal(await controller.handleStateChanged(change(12)), false);
    assert.equal(await controller.handleStateChanged(change(11)), false);
    assert.equal(requests, 1);
    dom.window.close();
});

test("a slow older fetch cannot overwrite a newer committed revision", async () => {
    const dom = installDom();
    const pending = [];
    let requestNumber = 0;
    const controller = new CharacterMapController({
        fetchImpl: async () => {
            requestNumber += 1;
            if (requestNumber === 1) return response(200, snapshot(9), '"character-map:default:9"');
            return new Promise((resolve) => pending.push(resolve));
        },
    }).mount(document);
    await controller.refresh();
    controller.isOpen = true;

    const older = controller.handleStateChanged(change(10));
    const newer = controller.handleStateChanged(change(11));
    pending[0](response(200, snapshot(10), '"character-map:default:10"'));
    pending[1](response(200, snapshot(11), '"character-map:default:11"'));
    await Promise.all([older, newer]);

    assert.equal(controller.appliedRevision, 11);
    assert.equal(controller.model.active_event_id, "event-11");
    dom.window.close();
});

test("a stale 304 is retried without ETag until the notified revision is visible", async () => {
    const dom = installDom();
    const requests = [];
    const replies = [
        response(200, snapshot(9), '"character-map:default:9"'),
        response(304),
        response(200, snapshot(10), '"character-map:default:10"'),
    ];
    const controller = new CharacterMapController({
        fetchImpl: async (_url, options) => {
            requests.push(options);
            return replies.shift();
        },
    }).mount(document);
    await controller.refresh();
    controller.isOpen = true;
    await controller.handleStateChanged(change(10));

    assert.equal(requests[1].headers["If-None-Match"], '"character-map:default:9"');
    assert.equal(requests[2].headers["If-None-Match"], undefined);
    assert.equal(controller.appliedRevision, 10);
    dom.window.close();
});

test("placeholder naming keeps the UUID and reuses the existing layout", async () => {
    const dom = installDom();
    const replies = [
        response(200, snapshot(9, "event-9", { name: "Unnamed person · alice" }), '"character-map:default:9"'),
        response(200, snapshot(10, "event-9", { name: "Alice" }), '"character-map:default:10"'),
    ];
    const controller = new CharacterMapController({
        fetchImpl: async () => replies.shift(),
    }).mount(document);
    let layoutCalls = 0;
    const originalLayout = controller.elk.layout.bind(controller.elk);
    controller.elk.layout = (...args) => {
        layoutCalls += 1;
        return originalLayout(...args);
    };
    await controller.refresh();
    const originalLayoutObject = controller.layout;
    controller.isOpen = true;
    await controller.handleStateChanged(change(10, "event-9", "person_identity"));

    assert.equal(controller.layout, originalLayoutObject);
    assert.equal(layoutCalls, 0); // standalone packing does not invoke ELK
    assert.equal(document.querySelectorAll('[data-person-id="alice-uuid"]').length, 1);
    assert.match(document.querySelector('[data-person-id="alice-uuid"]').textContent, /Alice/);
    dom.window.close();
});

test("clear notification refreshes to an empty authoritative map", async () => {
    const dom = installDom();
    const replies = [
        response(200, snapshot(9), '"character-map:default:9"'),
        response(200, snapshot(10, null, { empty: true }), '"character-map:default:10"'),
    ];
    const controller = new CharacterMapController({
        fetchImpl: async () => replies.shift(),
    }).mount(document);
    await controller.refresh();
    controller.isOpen = true;
    await controller.handleStateChanged(change(10, null, "clear"));

    assert.equal(controller.model.peopleById.size, 0);
    assert.equal(document.getElementById("character-map-empty").hidden, false);
    dom.window.close();
});

test("SSE interruption recovery refetches authoritative state only while open", async () => {
    const dom = installDom();
    let requests = 0;
    const controller = new CharacterMapController({
        fetchImpl: async () => {
            requests += 1;
            return response(200, snapshot(requests + 8), `"character-map:default:${requests + 8}"`);
        },
    }).mount(document);

    assert.equal(await controller.recover(), false);
    assert.equal(requests, 0);
    await controller.open();
    assert.equal(controller.appliedRevision, 9);
    assert.equal(await controller.recover(), true);
    assert.equal(controller.appliedRevision, 10);
    assert.equal(requests, 2);
    dom.window.close();
});

test("switching stories clears cached state and an older fetch cannot overwrite it", async () => {
    const dom = installDom();
    const pending = [];
    const urls = [];
    const controller = new CharacterMapController({
        fetchImpl: (url) => {
            urls.push(url);
            return new Promise((resolve) => pending.push(resolve));
        },
    }).mount(document);

    const oldOpen = controller.open();
    await new Promise((resolve) => setTimeout(resolve, 0));
    const switched = controller.setStory("story-new", { refresh: true });
    await new Promise((resolve) => setTimeout(resolve, 0));
    const fresh = snapshot(0, null, { empty: true });
    fresh.story_id = "story-new";
    pending[1](response(200, fresh, '"character-map:story-new:0"'));
    await switched;
    pending[0](response(200, snapshot(99), '"character-map:default:99"'));
    await oldOpen;

    assert.deepEqual(urls, ["/character-map", "/character-map?story_id=story-new"]);
    assert.equal(controller.storyId, "story-new");
    assert.equal(controller.snapshot.story_id, "story-new");
    assert.equal(controller.model.peopleById.size, 0);
    assert.equal(controller.selectedPersonId, null);
    dom.window.close();
});
