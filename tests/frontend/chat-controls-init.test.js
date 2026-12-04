import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import vm from "node:vm";

const source = readFileSync(new URL("../../static/js/chat.js", import.meta.url), "utf8");

function createPage({ previousStory = "", mapSetStory, fetchNewConversation } = {}) {
    const store = new Map(previousStory ? [["kgraph.activeStoryId", previousStory]] : []);
    const storage = {
        getItem: (key) => store.get(key) ?? null,
        setItem: (key, value) => { store.set(key, String(value)); },
        removeItem: (key) => { store.delete(key); },
    };
    const elements = new Map();
    function element(id) {
        const listeners = new Map();
        const e = {
            id, disabled: false, hidden: false, open: false, value: "", textContent: "",
            style: {}, dataset: {}, classList: { add() {} }, children: [], scrollHeight: 0,
            addEventListener(name, fn) { listeners.set(name, fn); },
            click() { if (!this.disabled) listeners.get("click")?.({target: this}); },
            showModal() { this.open = true; },
            close() { this.open = false; },
            querySelector() { return null; },
            querySelectorAll() { return []; },
            replaceChildren() { this.children = []; },
            appendChild(child) { this.children.push(child); },
            setAttribute(name, value) { this[name] = value; },
            focus() {},
        };
        Object.defineProperty(e, "innerHTML", {
            get() { return this._html ?? ""; },
            set(value) { this._html = value; this.children = value ? [{}] : []; },
        });
        elements.set(id, e);
        return e;
    }
    for (const id of [
        "chat", "input", "btn-send", "btn-new", "btn-delete", "btn-graph",
        "status-bar", "graph-modal", "btn-close-modal",
        "character-map-error", "character-map-error-message", "character-map-loading",
        "character-map-empty", "character-map-svg",
    ]) element(id);
    const map = {
        isOpen: false,
        opened: 0,
        setStory: mapSetStory ?? (async () => {}),
        handleStateChanged: async () => {},
        open: async function () { this.opened++; this.isOpen = true; },
        close() {}, closeDetail() {}, invalidate() {},
    };
    const window = {
        document: {
            getElementById: (id) => elements.get(id) ?? null,
            documentElement: {dataset: {}},
            createElement: () => element(`created-${elements.size}`),
        },
        sessionStorage: storage,
        localStorage: { getItem: () => null, setItem() {}, removeItem() {} },
        CharacterMap: { mountCharacterMap: () => map },
        addEventListener() {},
        console,
        setTimeout,
        clearTimeout,
        fetch: fetchNewConversation ?? (async (url) => {
            assert.equal(url, "/new-conversation");
            return {ok: true, json: async () => ({story_id: "fresh-story"})};
        }),
    };
    window.globalThis = window;
    vm.runInNewContext(source, window);
    return {window, elements, store, map};
}

const flush = async () => {
    for (let i = 0; i < 8; i++) await Promise.resolve();
};

test("a map refresh that never resolves does not lock New, Delete and Character Map", async () => {
    const page = createPage({mapSetStory: () => new Promise(() => {})});
    await flush();
    assert.equal(page.elements.get("btn-graph").disabled, false);
    assert.equal(page.elements.get("btn-delete").disabled, false);
    assert.equal(page.elements.get("btn-new").disabled, false);
    page.elements.get("btn-graph").click();
    await flush();
    assert.equal(page.elements.get("graph-modal").open, true);
    assert.equal(page.map.opened, 1);
    assert.equal(page.window.document.documentElement.dataset.storyReady, "true");
});

test("failed Character Map synchronization cannot undo successful new-story initialization", async () => {
    const page = createPage({mapSetStory: async () => { throw new Error("map unavailable"); }});
    await flush();
    assert.equal(page.store.get("kgraph.activeStoryId"), "fresh-story");
    assert.equal(page.elements.get("btn-new").disabled, false);
    assert.equal(page.elements.get("btn-delete").disabled, false);
    assert.equal(page.elements.get("btn-graph").disabled, false);
});

test("restored story enables controls without awaiting Character Map network work", async () => {
    const page = createPage({previousStory: "saved-story", mapSetStory: () => new Promise(() => {})});
    await flush();
    assert.equal(page.store.get("kgraph.activeStoryId"), "saved-story");
    assert.equal(page.elements.get("btn-delete").disabled, false);
    assert.equal(page.elements.get("btn-graph").disabled, false);
    assert.equal(page.elements.get("btn-new").disabled, false);
});

test("map can open with a non-interactive notice while fresh-story request is pending", async () => {
    const page = createPage({fetchNewConversation: () => new Promise(() => {})});
    await flush();
    assert.equal(page.elements.get("btn-graph").disabled, false);
    page.elements.get("btn-graph").click();
    await flush();
    assert.equal(page.elements.get("graph-modal").open, true);
    assert.match(page.elements.get("character-map-error-message").textContent, /Starting a conversation/);
    assert.equal(page.map.opened, 0);
});

test("New Conversation remains usable even if the previous map refresh is stalled", async () => {
    let next = 0;
    const page = createPage({
        previousStory: "old-story",
        mapSetStory: () => new Promise(() => {}),
        fetchNewConversation: async (url) => {
            assert.equal(url, "/new-conversation");
            next++;
            return {ok: true, json: async () => ({story_id: `story-${next}`})};
        },
    });
    await flush();
    page.elements.get("btn-new").click();
    await flush();
    assert.equal(page.store.get("kgraph.activeStoryId"), "story-1");
    assert.equal(page.elements.get("btn-new").disabled, false);
    assert.equal(page.elements.get("btn-graph").disabled, false);
});

test("Delete remains usable after story initialization even if the map never responds", async () => {
    let deleted = null;
    const page = createPage({
        previousStory: "old-story",
        mapSetStory: () => new Promise(() => {}),
        fetchNewConversation: async (url, options) => {
            assert.equal(url, "/clear");
            deleted = JSON.parse(options.body).story_id;
            return {ok: true, json: async () => ({})};
        },
    });
    page.window.confirm = () => true;
    await flush();
    page.elements.get("btn-delete").click();
    await flush();
    assert.equal(deleted, "old-story");
    assert.equal(page.elements.get("btn-delete").disabled, false);
});

test("a failed new-story request leaves New and Character Map clickable for recovery", async () => {
    const page = createPage({
        fetchNewConversation: async () => ({ok: false, status: 503}),
    });
    await flush();
    assert.equal(page.elements.get("btn-new").disabled, false);
    assert.equal(page.elements.get("btn-graph").disabled, false);
    assert.equal(page.elements.get("btn-delete").disabled, true);
    assert.equal(page.elements.get("btn-send").disabled, true);
});
