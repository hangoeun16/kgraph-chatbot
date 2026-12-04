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
<button id="btn-send"></button><button id="btn-clear"></button>
<button id="btn-delete"></button>
<button id="btn-graph"></button><div id="status-bar" hidden></div>
<dialog id="graph-modal"></dialog><button id="btn-close-modal"></button>
</body>`;

function seedStory(window, storyId = "default") {
    window.sessionStorage.setItem("kgraph.activeStoryId", storyId);
    window.sessionStorage.setItem("kgraph.tabSessionId", `tab-${storyId}`);
}

async function waitForStoryReady(window) {
    for (let attempt = 0; attempt < 40; attempt += 1) {
        if (window.document.documentElement.dataset.storyReady === "true") return;
        await new Promise((resolve) => setTimeout(resolve, 5));
    }
    throw new Error("Story initialization did not finish");
}

test("chat SSE forwards the committed state_changed event to the Character Map", async () => {
    const dom = new JSDOM(MARKUP, {
        pretendToBeVisual: true,
        runScripts: "outside-only",
        url: "http://test/",
    });
    const forwarded = [];
    const map = {
        handleStateChanged: async (event) => { forwarded.push(event); },
        recover: async () => {},
        invalidate: () => {},
        open: async () => {},
        close: () => {},
        closeDetail: () => {},
    };
    dom.window.CharacterMap = { mountCharacterMap: () => map };
    dom.window.TextDecoder = TextDecoder;
    const payloads = [
        {
            type: "state_changed",
            content: "",
            story_id: "default",
            active_event_id: "event-children",
            state_revision: 5,
            change_type: "family_relationship",
        },
        { type: "done", content: "" },
    ];
    const bytes = new TextEncoder().encode(
        payloads.map((payload) => `data: ${JSON.stringify(payload)}\n\n`).join(""),
    );
    let read = false;
    dom.window.fetch = async () => ({
        body: {
            getReader: () => ({
                read: async () => {
                    if (read) return { done: true, value: undefined };
                    read = true;
                    return { done: false, value: bytes };
                },
            }),
        },
    });
    seedStory(dom.window);
    dom.window.eval(CHAT_SOURCE);
    await waitForStoryReady(dom.window);

    dom.window.document.getElementById("input").value = "they have three children";
    dom.window.document.getElementById("btn-send").click();
    for (let attempt = 0; attempt < 20 && forwarded.length === 0; attempt += 1) {
        await new Promise((resolve) => setTimeout(resolve, 5));
    }

    assert.equal(JSON.stringify(forwarded), JSON.stringify([payloads[0]]));
    assert.equal(dom.window.document.getElementById("btn-send").disabled, false);
    dom.window.close();
});

test("new conversation clears bubbles, changes story, and resets the Character Map", async () => {
    const dom = new JSDOM(MARKUP, {
        pretendToBeVisual: true,
        runScripts: "outside-only",
        url: "http://test/",
    });
    dom.window.document.getElementById("chat").innerHTML = `
        <div class="message message--user">Old fact</div>
        <div class="message message--assistant">Old reply</div>`;
    const calls = [];
    const map = {
        setStory: async (...args) => { calls.push(["setStory", ...args]); },
        handleStateChanged: async (event) => { calls.push(["state", event.story_id]); },
        recover: async () => {}, invalidate: () => {}, open: async () => {},
        close: () => {}, closeDetail: () => {},
    };
    dom.window.CharacterMap = { mountCharacterMap: () => map };
    dom.window.TextDecoder = TextDecoder;
    dom.window.fetch = async (url) => {
        assert.equal(url, "/new-conversation");
        return {
            ok: true,
            json: async () => ({
                story_id: "story-new",
                state_changed: {
                    type: "state_changed", story_id: "story-new",
                    active_event_id: null, state_revision: 0,
                },
            }),
        };
    };
    seedStory(dom.window);
    dom.window.eval(CHAT_SOURCE);
    await waitForStoryReady(dom.window);
    dom.window.document.getElementById("btn-clear").click();
    for (let attempt = 0; attempt < 20
        && !dom.window.document.getElementById("chat").textContent.includes("New conversation started");
        attempt += 1) {
        await new Promise((resolve) => setTimeout(resolve, 5));
    }

    const text = dom.window.document.getElementById("chat").textContent;
    assert.doesNotMatch(text, /Old fact|Old reply/);
    assert.match(text, /New conversation started/);
    assert.equal(dom.window.sessionStorage.getItem("kgraph.activeStoryId"), "story-new");
    assert.equal(calls.some((call) => call[0] === "setStory" && call[1] === "story-new"), true);
    dom.window.close();
});

test("the first chat after New Conversation uses the same isolated story as the map", async () => {
    const dom = new JSDOM(MARKUP, {
        pretendToBeVisual: true,
        runScripts: "outside-only",
        url: "http://test/",
    });
    const activatedStories = [];
    const map = {
        setStory: async (storyId) => { activatedStories.push(storyId); },
        handleStateChanged: async () => {}, recover: async () => {},
        invalidate: () => {}, open: async () => {}, close: () => {}, closeDetail: () => {},
    };
    dom.window.CharacterMap = { mountCharacterMap: () => map };
    dom.window.TextDecoder = TextDecoder;
    const chatBodies = [];
    dom.window.fetch = async (url, options = {}) => {
        if (url === "/new-conversation") {
            return {
                ok: true,
                json: async () => ({
                    story_id: "story-new",
                    state_changed: {
                        type: "state_changed", story_id: "story-new",
                        active_event_id: null, state_revision: 0,
                    },
                }),
            };
        }
        if (url === "/chat-stream") {
            chatBodies.push(JSON.parse(options.body));
            let consumed = false;
            const bytes = new TextEncoder().encode(
                `data: ${JSON.stringify({ type: "done", content: "" })}\n\n`,
            );
            return {
                ok: true,
                body: { getReader: () => ({
                    read: async () => {
                        if (consumed) return { done: true };
                        consumed = true;
                        return { done: false, value: bytes };
                    },
                    cancel: async () => {},
                }) },
            };
        }
        throw new Error(`Unexpected request: ${url}`);
    };
    seedStory(dom.window);
    dom.window.eval(CHAT_SOURCE);
    await waitForStoryReady(dom.window);

    dom.window.document.getElementById("btn-clear").click();
    for (let attempt = 0; attempt < 20
        && dom.window.sessionStorage.getItem("kgraph.activeStoryId") !== "story-new";
        attempt += 1) {
        await new Promise((resolve) => setTimeout(resolve, 5));
    }
    dom.window.document.getElementById("input").value = "dev and lil are married";
    dom.window.document.getElementById("btn-send").click();
    for (let attempt = 0; attempt < 20 && chatBodies.length === 0; attempt += 1) {
        await new Promise((resolve) => setTimeout(resolve, 5));
    }

    assert.deepEqual(chatBodies, [{
        message: "dev and lil are married",
        story_id: "story-new",
    }]);
    assert.equal(activatedStories.includes("story-new"), true);
    dom.window.close();
});

test("an old in-flight SSE response cannot repopulate a new conversation", async () => {
    const dom = new JSDOM(MARKUP, {
        pretendToBeVisual: true,
        runScripts: "outside-only",
        url: "http://test/",
    });
    const map = {
        setStory: async () => {}, handleStateChanged: async () => {},
        recover: async () => {}, invalidate: () => {}, open: async () => {},
        close: () => {}, closeDetail: () => {},
    };
    dom.window.CharacterMap = { mountCharacterMap: () => map };
    dom.window.TextDecoder = TextDecoder;
    let releaseOld;
    const oldRead = new Promise((resolve) => { releaseOld = resolve; });
    dom.window.fetch = async (url, options = {}) => {
        if (url === "/chat-stream") {
            assert.equal(JSON.parse(options.body).story_id, "default");
            let reads = 0;
            return {
                ok: true,
                body: { getReader: () => ({
                    read: async () => {
                        reads += 1;
                        if (reads > 1) return { done: true };
                        return oldRead;
                    },
                    cancel: async () => {},
                }) },
            };
        }
        return {
            ok: true,
            json: async () => ({
                story_id: "story-new",
                state_changed: { type: "state_changed", story_id: "story-new", state_revision: 0 },
            }),
        };
    };
    seedStory(dom.window);
    dom.window.eval(CHAT_SOURCE);
    await waitForStoryReady(dom.window);
    const input = dom.window.document.getElementById("input");
    input.value = "old request";
    dom.window.document.getElementById("btn-send").click();
    await new Promise((resolve) => setTimeout(resolve, 0));
    dom.window.document.getElementById("btn-clear").click();
    await new Promise((resolve) => setTimeout(resolve, 5));
    releaseOld({
        done: false,
        value: new TextEncoder().encode(
            `data: ${JSON.stringify({ type: "token", content: "STALE RESPONSE" })}\n\n`,
        ),
    });
    await new Promise((resolve) => setTimeout(resolve, 10));

    assert.doesNotMatch(dom.window.document.getElementById("chat").textContent, /STALE RESPONSE|old request/);
    dom.window.close();
});

test("page reload keeps the active story and its tab-scoped chat bubbles", async () => {
    const dom = new JSDOM(MARKUP, {
        runScripts: "outside-only", url: "http://test/",
    });
    seedStory(dom.window, "story-persisted");
    dom.window.sessionStorage.setItem(
        "kgraph.chatHistory.story-persisted",
        JSON.stringify([
            { role: "user", content: "Persisted fact" },
            { role: "assistant", content: "Persisted reply" },
        ]),
    );
    const activated = [];
    dom.window.CharacterMap = { mountCharacterMap: () => ({
        setStory: async (story) => { activated.push(story); },
        handleStateChanged: async () => {}, recover: async () => {},
        invalidate: () => {}, open: async () => {}, close: () => {}, closeDetail: () => {},
    }) };
    dom.window.TextDecoder = TextDecoder;
    dom.window.fetch = async () => { throw new Error("unexpected fetch"); };
    dom.window.eval(CHAT_SOURCE);
    await waitForStoryReady(dom.window);

    assert.equal(dom.window.document.querySelectorAll(".message").length, 2);
    assert.match(dom.window.document.getElementById("chat").textContent, /Persisted fact/);
    assert.deepEqual(activated, ["story-persisted"]);
    dom.window.close();
});
