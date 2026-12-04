import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { JSDOM } from "jsdom";

const CHAT_SOURCE = readFileSync(
    new URL("../../static/js/chat.js", import.meta.url),
    "utf8",
);

const MARKUP = `<!doctype html><body>
<main id="chat"><div class="chat__welcome"></div></main>
<textarea id="input"></textarea>
<button id="btn-send"></button><button id="btn-new"></button>
<button id="btn-delete"></button><button id="btn-graph"></button>
<div id="status-bar" hidden></div><dialog id="graph-modal"></dialog>
<button id="btn-close-modal"></button>
</body>`;

class BroadcastHub {
    constructor() {
        this.channels = new Map();
    }

    channelClass() {
        const hub = this;
        return class MockBroadcastChannel {
            constructor(name) {
                this.name = name;
                this.onmessage = null;
                const peers = hub.channels.get(name) || new Set();
                peers.add(this);
                hub.channels.set(name, peers);
            }

            postMessage(data) {
                for (const peer of hub.channels.get(this.name) || []) {
                    if (peer === this) continue;
                    queueMicrotask(() => peer.onmessage?.({ data }));
                }
            }

            close() {
                hub.channels.get(this.name)?.delete(this);
            }
        };
    }
}

function copySession(window) {
    return Object.fromEntries(
        Array.from({ length: window.sessionStorage.length }, (_, index) => {
            const key = window.sessionStorage.key(index);
            return [key, window.sessionStorage.getItem(key)];
        }),
    );
}

function pageEvent(window, type, persisted) {
    const event = new window.Event(type);
    Object.defineProperty(event, "persisted", { value: persisted });
    return event;
}

function createClient({
    hub = new BroadcastHub(),
    session = {},
    local = {},
    createdStories = [],
} = {}) {
    const dom = new JSDOM(MARKUP, {
        pretendToBeVisual: true,
        runScripts: "outside-only",
        url: "http://127.0.0.1:8001/",
    });
    const { window } = dom;
    window.BroadcastChannel = hub.channelClass();
    window.TextDecoder = TextDecoder;
    for (const [key, value] of Object.entries(session)) {
        window.sessionStorage.setItem(key, value);
    }
    for (const [key, value] of Object.entries(local)) {
        window.localStorage.setItem(key, value);
    }

    const calls = [];
    const mapCalls = [];
    const map = {
        setStory: async (...args) => { mapCalls.push(["setStory", ...args]); },
        handleStateChanged: async (change) => {
            mapCalls.push(["state", change.story_id]);
        },
        invalidate: () => { mapCalls.push(["invalidate"]); },
        recover: async () => {}, open: async () => {}, close: () => {},
        closeDetail: () => {},
    };
    window.CharacterMap = { mountCharacterMap: () => map };
    window.confirm = () => true;
    window.fetch = async (url, options = {}) => {
        calls.push([url, options]);
        if (url === "/new-conversation") {
            const storyId = createdStories.shift();
            if (!storyId) throw new Error("Unexpected new-conversation request");
            return {
                ok: true,
                json: async () => ({
                    story_id: storyId,
                    state_changed: {
                        type: "state_changed",
                        story_id: storyId,
                        active_event_id: null,
                        state_revision: 0,
                    },
                }),
            };
        }
        throw new Error(`Unexpected request: ${url}`);
    };
    window.eval(CHAT_SOURCE);
    return { dom, window, calls, mapCalls, hub };
}

async function waitForReady(client) {
    for (let attempt = 0; attempt < 80; attempt += 1) {
        if (client.window.document.documentElement.dataset.storyReady === "true") {
            return;
        }
        await new Promise((resolve) => setTimeout(resolve, 5));
    }
    throw new Error("Conversation lifecycle did not become ready");
}

function closeClient(client, { persisted = false } = {}) {
    client.window.dispatchEvent(pageEvent(client.window, "pagehide", persisted));
    client.dom.window.close();
}

test("a genuinely fresh tab creates an empty independent story before enabling chat", async () => {
    const client = createClient({
        local: { "kgraph.activeStoryId": "legacy-shared-story" },
        createdStories: ["story-fresh"],
    });
    assert.equal(client.window.document.getElementById("btn-send").disabled, true);
    await waitForReady(client);

    assert.equal(
        client.window.sessionStorage.getItem("kgraph.activeStoryId"),
        "story-fresh",
    );
    assert.equal(client.window.localStorage.getItem("kgraph.activeStoryId"), null);
    assert.equal(client.calls.filter(([url]) => url === "/new-conversation").length, 1);
    assert.equal(
        client.mapCalls.some((call) => call[0] === "setStory"
            && call[1] === "story-fresh" && call[2].refresh === true),
        true,
    );
    assert.match(client.window.document.getElementById("chat").textContent, /Start a new/);
    assert.equal(client.window.document.getElementById("btn-send").disabled, false);
    closeClient(client);
});

test("refresh and hard refresh preserve the tab story and transcript", async () => {
    const sharedSession = {
        "kgraph.activeStoryId": "story-refresh",
        "kgraph.tabSessionId": "tab-refresh",
        "kgraph.chatHistory.story-refresh": JSON.stringify([
            { role: "user", content: "Remember this message" },
        ]),
    };
    for (const refreshKind of ["refresh", "hard refresh"]) {
        const client = createClient({ session: sharedSession });
        await waitForReady(client);
        assert.equal(client.calls.length, 0, refreshKind);
        assert.equal(
            client.window.sessionStorage.getItem("kgraph.activeStoryId"),
            "story-refresh",
            refreshKind,
        );
        assert.match(
            client.window.document.getElementById("chat").textContent,
            /Remember this message/,
            refreshKind,
        );
        closeClient(client);
    }
});

test("two independently opened tabs receive different new stories", async () => {
    const hub = new BroadcastHub();
    const first = createClient({ hub, createdStories: ["story-tab-one"] });
    const second = createClient({ hub, createdStories: ["story-tab-two"] });
    await Promise.all([waitForReady(first), waitForReady(second)]);

    assert.equal(first.window.sessionStorage.getItem("kgraph.activeStoryId"), "story-tab-one");
    assert.equal(second.window.sessionStorage.getItem("kgraph.activeStoryId"), "story-tab-two");
    assert.notEqual(
        first.window.sessionStorage.getItem("kgraph.tabSessionId"),
        second.window.sessionStorage.getItem("kgraph.tabSessionId"),
    );
    closeClient(first);
    closeClient(second);
});

test("a duplicated tab rejects copied sessionStorage and creates a new story", async () => {
    const hub = new BroadcastHub();
    const original = createClient({
        hub,
        session: {
            "kgraph.activeStoryId": "story-original",
            "kgraph.tabSessionId": "tab-original",
        },
    });
    await waitForReady(original);
    const copiedSession = copySession(original.window);
    const duplicate = createClient({
        hub,
        session: copiedSession,
        createdStories: ["story-duplicate"],
    });
    await waitForReady(duplicate);

    assert.equal(
        original.window.sessionStorage.getItem("kgraph.activeStoryId"),
        "story-original",
    );
    assert.equal(
        duplicate.window.sessionStorage.getItem("kgraph.activeStoryId"),
        "story-duplicate",
    );
    assert.notEqual(
        duplicate.window.sessionStorage.getItem("kgraph.tabSessionId"),
        copiedSession["kgraph.tabSessionId"],
    );
    assert.equal(
        duplicate.calls.filter(([url]) => url === "/new-conversation").length,
        1,
    );
    closeClient(original);
    closeClient(duplicate);
});

test("closing a tab and opening a genuinely new tab creates a different story", async () => {
    const first = createClient({ createdStories: ["story-before-close"] });
    await waitForReady(first);
    closeClient(first);

    const reopened = createClient({ createdStories: ["story-after-close"] });
    await waitForReady(reopened);
    assert.equal(
        reopened.window.sessionStorage.getItem("kgraph.activeStoryId"),
        "story-after-close",
    );
    assert.notEqual("story-before-close", "story-after-close");
    closeClient(reopened);
});

test("back-forward cache restoration retains the same tab story", async () => {
    const client = createClient({
        session: {
            "kgraph.activeStoryId": "story-bfcache",
            "kgraph.tabSessionId": "tab-bfcache",
        },
    });
    await waitForReady(client);
    client.window.dispatchEvent(pageEvent(client.window, "pagehide", true));
    client.window.dispatchEvent(pageEvent(client.window, "pageshow", true));
    await waitForReady(client);

    assert.equal(client.calls.length, 0);
    assert.equal(
        client.window.sessionStorage.getItem("kgraph.activeStoryId"),
        "story-bfcache",
    );
    closeClient(client);
});
