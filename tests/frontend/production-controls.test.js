import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { JSDOM } from "jsdom";

const TEMPLATE = readFileSync(
    new URL("../../templates/index.html", import.meta.url),
    "utf8",
);
const CHARACTER_MAP_BUNDLE = readFileSync(
    new URL("../../static/js/character-map.bundle.js", import.meta.url),
    "utf8",
);
const CHAT_SOURCE = readFileSync(
    new URL("../../static/js/chat.js", import.meta.url),
    "utf8",
);

function waitFor(predicate, message) {
    return new Promise((resolve, reject) => {
        let attempts = 0;
        const poll = () => {
            if (predicate()) return resolve();
            attempts += 1;
            if (attempts >= 100) return reject(new Error(message));
            setTimeout(poll, 5);
        };
        poll();
    });
}

function response(body, { status = 200, etag = null } = {}) {
    return {
        ok: status >= 200 && status < 300,
        status,
        headers: { get: (name) => name.toLowerCase() === "etag" ? etag : null },
        json: async () => body,
    };
}

function emptySnapshot(storyId, revision) {
    return {
        schema_version: "character-map.v1",
        story_id: storyId,
        active_event_id: null,
        narrative_time_label: "Current narrative event",
        state_revision: revision,
        persons: [],
        family_relationships: [],
        family_components: [],
        warnings: [],
    };
}

test("production template and entrypoints bind Character Map, New Conversation, and Delete", async () => {
    const html = TEMPLATE.replaceAll("{{ frontend_asset_version }}", "production-test");
    const dom = new JSDOM(html, {
        pretendToBeVisual: true,
        runScripts: "outside-only",
        url: "http://127.0.0.1:8001/",
    });
    const { window } = dom;
    const modal = window.document.getElementById("graph-modal");
    Object.defineProperty(modal, "open", { value: false, writable: true });
    modal.showModal = () => { modal.open = true; };
    modal.close = () => { modal.open = false; modal.dispatchEvent(new window.Event("close")); };
    window.TextDecoder = TextDecoder;
    let confirmationRequests = 0;
    window.confirm = () => {
        confirmationRequests += 1;
        return true;
    };

    const calls = [];
    const revisionByStory = new Map([["default", 5], ["story-isolated", 0]]);
    window.fetch = async (url, options = {}) => {
        calls.push([url, options.method || "GET", options.body || null]);
        if (url === "/new-conversation") {
            return response({
                story_id: "story-isolated",
                message: "New conversation started.",
                state_changed: {
                    type: "state_changed", story_id: "story-isolated",
                    active_event_id: null, state_revision: 0,
                    change_type: "new_conversation",
                },
            });
        }
        if (url === "/clear") {
            revisionByStory.set("story-isolated", 1);
            return response({
                message: "Conversation deleted.",
                state_changed: {
                    type: "state_changed", story_id: "story-isolated",
                    active_event_id: null, state_revision: 1,
                    change_type: "story_deleted",
                },
            });
        }
        if (String(url).startsWith("/character-map")) {
            const parsed = new URL(String(url), window.location.href);
            const storyId = parsed.searchParams.get("story_id") || "default";
            const revision = revisionByStory.get(storyId) || 0;
            return response(
                emptySnapshot(storyId, revision),
                { etag: `"character-map:${storyId}:${revision}"` },
            );
        }
        throw new Error(`Unexpected request: ${url}`);
    };
    window.sessionStorage.setItem("kgraph.activeStoryId", "default");
    window.sessionStorage.setItem("kgraph.tabSessionId", "tab-production");

    assert.equal(
        window.document.querySelector("script[src='/static/js/chat.js?v=production-test']") !== null,
        true,
    );
    assert.equal(
        window.document.querySelector("script[src='/static/js/character-map.bundle.js?v=production-test']") !== null,
        true,
    );

    window.eval(CHARACTER_MAP_BUNDLE);
    window.eval(CHAT_SOURCE);
    assert.equal(window.document.documentElement.dataset.chatReady, "true");
    await waitFor(
        () => window.document.documentElement.dataset.storyReady === "true",
        "Stored story did not initialize",
    );

    window.document.getElementById("btn-graph").click();
    await waitFor(
        () => calls.some(([url]) => url === "/character-map")
            && window.document.getElementById("character-map-revision").textContent === "Revision 5",
        "Character Map did not render the active story snapshot",
    );
    assert.equal(modal.open, true);

    window.document.getElementById("chat").innerHTML = '<div class="message">Old bubble</div>';
    window.document.getElementById("btn-new").click();
    assert.doesNotMatch(window.document.getElementById("chat").textContent, /Old bubble/);
    await waitFor(
        () => calls.some(([url, method]) => url === "/new-conversation" && method === "POST"),
        "New Conversation did not call its endpoint",
    );
    await waitFor(
        () => window.sessionStorage.getItem("kgraph.activeStoryId") === "story-isolated",
        "New Conversation did not activate the isolated story",
    );
    assert.equal(
        calls.some(([url]) => url === "/character-map?story_id=story-isolated"),
        true,
    );
    await waitFor(
        () => window.document.getElementById("character-map-revision").textContent === "Revision 0",
        "New Conversation did not render the isolated story snapshot",
    );

    window.document.getElementById("btn-delete").click();
    await waitFor(
        () => calls.some(([url, method]) => url === "/clear" && method === "POST"),
        "Delete did not call its endpoint",
    );
    const deleteCall = calls.find(([url, method]) => url === "/clear" && method === "POST");
    assert.equal(confirmationRequests, 1);
    assert.deepEqual(JSON.parse(deleteCall[2]), { story_id: "story-isolated" });
    await waitFor(
        () => /Conversation deleted/.test(window.document.getElementById("chat").textContent)
            && window.document.getElementById("character-map-revision").textContent === "Revision 1",
        "Delete did not reset the conversation and Character Map",
    );

    dom.window.close();
});

test("optional Character Map initialization failure cannot suppress the three controls", async () => {
    const html = TEMPLATE.replaceAll("{{ frontend_asset_version }}", "failure-test");
    const dom = new JSDOM(html, {
        pretendToBeVisual: true,
        runScripts: "outside-only",
        url: "http://127.0.0.1:8001/",
    });
    const { window } = dom;
    const modal = window.document.getElementById("graph-modal");
    Object.defineProperty(modal, "open", { value: false, writable: true });
    modal.showModal = () => { modal.open = true; };
    modal.close = () => { modal.open = false; };
    window.confirm = () => true;
    window.console.error = () => {};

    let mountAttempts = 0;
    let opens = 0;
    const map = {
        setStory: async () => {}, handleStateChanged: async () => {},
        recover: async () => {}, close: () => {}, closeDetail: () => {},
        open: async () => { opens += 1; },
    };
    window.CharacterMap = {
        mountCharacterMap: () => {
            mountAttempts += 1;
            if (mountAttempts === 1) throw new Error("simulated optional dependency failure");
            return map;
        },
    };
    const calls = [];
    window.fetch = async (url) => {
        calls.push(url);
        if (url === "/new-conversation") {
            return response({ story_id: "story-retry", state_changed: null });
        }
        if (url === "/clear") {
            return response({ state_changed: null });
        }
        throw new Error(`Unexpected request: ${url}`);
    };
    window.sessionStorage.setItem("kgraph.activeStoryId", "default");
    window.sessionStorage.setItem("kgraph.tabSessionId", "tab-failure");

    window.eval(CHAT_SOURCE);
    assert.equal(window.document.documentElement.dataset.chatReady, "true");
    await waitFor(
        () => window.document.documentElement.dataset.storyReady === "true",
        "Stored story did not initialize after retrying the optional map",
    );
    window.document.getElementById("btn-graph").click();
    await waitFor(() => opens === 1, "Character Map did not retry initialization");
    window.document.getElementById("btn-new").click();
    await waitFor(() => calls.includes("/new-conversation"), "New Conversation was not bound");
    await waitFor(
        () => window.document.documentElement.dataset.storyReady === "true",
        "New Conversation did not finish initializing",
    );
    window.document.getElementById("btn-delete").click();
    await waitFor(() => calls.includes("/clear"), "Delete was not bound");
    await waitFor(
        () => window.document.documentElement.dataset.storyReady === "true",
        "Delete did not finish reactivating the empty story",
    );

    assert.equal(modal.open, true);
    assert.equal(mountAttempts, 2);
    dom.window.close();
});
