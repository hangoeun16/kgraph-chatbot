/**
 * KGraph chat client
 *
 * Handles:
 * - SSE streaming for real-time response display
 * - Status message rendering during pipeline stages
 * - Auto-resizing textarea
 * - Graph visualization modal
 * - Isolated new-conversation activation and explicit story deletion
 */

const chat      = document.getElementById("chat");
const input     = document.getElementById("input");
const btnSend   = document.getElementById("btn-send");
const btnNew    = document.getElementById("btn-new") || document.getElementById("btn-clear");
const btnDelete = document.getElementById("btn-delete");
const btnGraph  = document.getElementById("btn-graph");
const statusBar = document.getElementById("status-bar");
const modal     = document.getElementById("graph-modal");
const btnClose  = document.getElementById("btn-close-modal");

let isStreaming = false;
let streamGeneration = 0;
let streamAbortController = null;
let streamReader = null;
let characterMap = null;
const STORY_STORAGE_KEY = "kgraph.activeStoryId";
const TAB_SESSION_STORAGE_KEY = "kgraph.tabSessionId";
const CHAT_HISTORY_PREFIX = "kgraph.chatHistory.";
const TAB_CHANNEL_NAME = "kgraph.tab-lifecycle.v1";
const TAB_CLAIM_WAIT_MS = 75;
let activeStoryId = "";
let storyReady = false;
let tabChannel = null;
let tabSessionId = "";
let ownershipEstablished = false;
let lifecycleStarted = false;
const documentInstanceId = createOpaqueId();


function createOpaqueId() {
    if (typeof globalThis.crypto?.randomUUID === "function") {
        return globalThis.crypto.randomUUID();
    }
    return `${Date.now()}-${Math.random().toString(36).slice(2)}`;
}


function readStoredStoryId() {
    try {
        return globalThis.sessionStorage?.getItem(STORY_STORAGE_KEY) || "";
    } catch (err) {
        console.warn("Active conversation storage is unavailable:", err);
        return "";
    }
}

function storeActiveStoryId(storyId) {
    try {
        globalThis.sessionStorage?.setItem(STORY_STORAGE_KEY, storyId);
    } catch (err) {
        console.warn("Active conversation could not be saved:", err);
    }
}

function removeStoredStoryId() {
    try {
        globalThis.sessionStorage?.removeItem(STORY_STORAGE_KEY);
    } catch (err) {
        console.warn("Active conversation storage could not be cleared:", err);
    }
}

function removeLegacyStoryId() {
    try {
        // Older builds used localStorage, which made every tab share a story.
        // Remove that pointer only; the corresponding Neo4j story is preserved.
        globalThis.localStorage?.removeItem(STORY_STORAGE_KEY);
    } catch (err) {
        console.warn("Legacy conversation storage could not be cleared:", err);
    }
}

function chatHistoryKey(storyId) {
    return `${CHAT_HISTORY_PREFIX}${storyId}`;
}

function persistVisibleChat() {
    if (!activeStoryId) return;
    const messages = Array.from(chat.querySelectorAll(".message")).map((element) => ({
        role: Array.from(element.classList)
            .find((name) => name.startsWith("message--"))
            ?.slice("message--".length) || "assistant",
        content: element.textContent || "",
    }));
    try {
        globalThis.sessionStorage?.setItem(
            chatHistoryKey(activeStoryId),
            JSON.stringify(messages),
        );
    } catch (err) {
        console.warn("Conversation transcript could not be saved:", err);
    }
}

function removeStoredChat(storyId) {
    if (!storyId) return;
    try {
        globalThis.sessionStorage?.removeItem(chatHistoryKey(storyId));
    } catch (err) {
        console.warn("Conversation transcript could not be cleared:", err);
    }
}

function restoreVisibleChat(storyId) {
    let messages = [];
    try {
        const stored = globalThis.sessionStorage?.getItem(chatHistoryKey(storyId));
        const parsed = stored ? JSON.parse(stored) : [];
        if (Array.isArray(parsed)) messages = parsed;
    } catch (err) {
        console.warn("Conversation transcript could not be restored:", err);
    }

    chat.replaceChildren();
    for (const message of messages) {
        if (!message || typeof message.content !== "string") continue;
        const role = ["user", "assistant", "rejected", "error"].includes(message.role)
            ? message.role
            : "assistant";
        const div = document.createElement("div");
        div.classList.add("message", `message--${role}`);
        div.textContent = message.content;
        chat.appendChild(div);
    }
    if (!chat.children.length) {
        chat.innerHTML = '<div class="chat__welcome"><p>Continue your conversation.</p></div>';
    }
    scrollToBottom();
}

function setStoryReady(ready, { busy = false } = {}) {
    storyReady = ready;
    btnSend.disabled = !ready || isStreaming;
    input.disabled = !ready;
    // Character Map can open in a safe loading/error state while a story is
    // being initialized. It must not fall back to the legacy default story.
    btnGraph.disabled = false;
    btnDelete.disabled = !ready;
    btnNew.disabled = busy;
    document.documentElement.dataset.storyReady = String(ready);
    if (ready) {
        document.documentElement.dataset.activeStoryId = activeStoryId;
    } else {
        delete document.documentElement.dataset.activeStoryId;
    }
}

function closeTabChannel() {
    tabChannel?.close?.();
    tabChannel = null;
    ownershipEstablished = false;
}

async function claimTabSession() {
    let storedTabSessionId = "";
    try {
        storedTabSessionId = globalThis.sessionStorage?.getItem(TAB_SESSION_STORAGE_KEY) || "";
    } catch (err) {
        console.warn("Tab session storage is unavailable:", err);
    }
    tabSessionId = storedTabSessionId || createOpaqueId();
    try {
        globalThis.sessionStorage?.setItem(TAB_SESSION_STORAGE_KEY, tabSessionId);
    } catch (err) {
        console.warn("Tab session could not be saved:", err);
    }

    if (typeof globalThis.BroadcastChannel !== "function") {
        ownershipEstablished = true;
        return false;
    }

    closeTabChannel();
    const contenders = new Set();
    let liveOwnerDetected = false;
    tabChannel = new globalThis.BroadcastChannel(TAB_CHANNEL_NAME);
    tabChannel.onmessage = ({ data }) => {
        if (!data || data.tabSessionId !== tabSessionId
            || data.documentInstanceId === documentInstanceId) return;
        if (data.type === "probe") {
            if (ownershipEstablished) {
                tabChannel.postMessage({
                    type: "owned",
                    tabSessionId,
                    documentInstanceId,
                    targetDocumentInstanceId: data.documentInstanceId,
                });
            } else {
                contenders.add(String(data.documentInstanceId));
            }
        } else if (data.type === "owned"
            && data.targetDocumentInstanceId === documentInstanceId) {
            liveOwnerDetected = true;
        } else if (data.type === "claim") {
            if (ownershipEstablished) {
                tabChannel.postMessage({
                    type: "owned",
                    tabSessionId,
                    documentInstanceId,
                    targetDocumentInstanceId: data.documentInstanceId,
                });
            } else {
                contenders.add(String(data.documentInstanceId));
            }
        }
    };
    tabChannel.postMessage({ type: "probe", tabSessionId, documentInstanceId });
    await new Promise((resolve) => setTimeout(resolve, TAB_CLAIM_WAIT_MS));

    const contenderIds = [documentInstanceId, ...contenders].sort();
    const inheritedFromLiveTab = liveOwnerDetected || contenderIds[0] !== documentInstanceId;
    if (inheritedFromLiveTab) {
        closeTabChannel();
        tabSessionId = createOpaqueId();
        removeStoredStoryId();
        try {
            globalThis.sessionStorage?.setItem(TAB_SESSION_STORAGE_KEY, tabSessionId);
        } catch (err) {
            console.warn("Independent tab session could not be saved:", err);
        }
        tabChannel = new globalThis.BroadcastChannel(TAB_CHANNEL_NAME);
        ownershipEstablished = true;
        tabChannel.postMessage({ type: "claim", tabSessionId, documentInstanceId });
        return true;
    }

    ownershipEstablished = true;
    tabChannel.postMessage({ type: "claim", tabSessionId, documentInstanceId });
    return false;
}

function initializeCharacterMap() {
    if (characterMap) return characterMap;
    const mount = globalThis.CharacterMap?.mountCharacterMap;
    if (typeof mount !== "function") return null;

    try {
        characterMap = mount();
        return characterMap;
    } catch (err) {
        console.error("Character Map initialization failed:", err);
        return null;
    }
}


// Keep the authoritative story lifecycle independent of optional map rendering.
// A slow or failed Character Map fetch must never disable New, Delete or chat.
async function synchronizeCharacterMap(storyId, stateChanged = null) {
    const map = initializeCharacterMap();
    if (!map) return;
    try {
        await map.setStory?.(storyId, { refresh: true });
        if (storyId !== activeStoryId) return;
        if (stateChanged) await map.handleStateChanged?.(stateChanged);
        if (modal?.open && !map.isOpen) await map.open?.();
    } catch (err) {
        console.error("Character Map synchronization failed:", err);
        if (modal?.open && storyId === activeStoryId) {
            showCharacterMapError("Character Map could not refresh. Try again.");
        }
    }
}

function showCharacterMapError(message) {
    const error = document.getElementById("character-map-error");
    const label = document.getElementById("character-map-error-message");
    if (label) label.textContent = message;
    if (error) error.hidden = false;
    const loading = document.getElementById("character-map-loading");
    if (loading) loading.hidden = true;
    const empty = document.getElementById("character-map-empty");
    if (empty) empty.hidden = true;
    document.getElementById("character-map-svg")?.setAttribute("hidden", "");
}


// ---------------------------------------------------------------
// Message rendering
// ---------------------------------------------------------------

function addMessage(role, content) {
    // Remove welcome message on first interaction
    const welcome = chat.querySelector(".chat__welcome");
    if (welcome) welcome.remove();

    const div = document.createElement("div");
    div.classList.add("message", `message--${role}`);
    div.textContent = content;
    chat.appendChild(div);
    scrollToBottom();
    persistVisibleChat();
    return div;
}

function createAssistantBubble() {
    const welcome = chat.querySelector(".chat__welcome");
    if (welcome) welcome.remove();

    const div = document.createElement("div");
    div.classList.add("message", "message--assistant");
    chat.appendChild(div);
    scrollToBottom();
    return div;
}

function scrollToBottom() {
    chat.scrollTop = chat.scrollHeight;
}


// ---------------------------------------------------------------
// Status bar
// ---------------------------------------------------------------

function showStatus(text) {
    if (!text) {
        statusBar.hidden = true;
        statusBar.textContent = "";
        return;
    }
    statusBar.textContent = text;
    statusBar.hidden = false;
}


// ---------------------------------------------------------------
// Send message via SSE
// ---------------------------------------------------------------

async function sendMessage() {
    const text = input.value.trim();
    if (!text || isStreaming || !storyReady || !activeStoryId) return;

    isStreaming = true;
    btnSend.disabled = true;
    input.value = "";
    resetTextareaHeight();

    addMessage("user", text);

    let bubble = null;
    const generation = streamGeneration;
    const requestStoryId = activeStoryId;
    streamAbortController = new AbortController();

    try {
        const response = await fetch("/chat-stream", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ message: text, story_id: requestStoryId }),
            signal: streamAbortController.signal,
        });
        if (response.ok === false) throw new Error(`Chat request failed (${response.status}).`);
        if (generation !== streamGeneration || requestStoryId !== activeStoryId) return;

        const reader = response.body.getReader();
        streamReader = reader;
        const decoder = new TextDecoder();
        let buffer = "";

        while (true) {
            const { done, value } = await reader.read();
            if (done) break;
            if (generation !== streamGeneration || requestStoryId !== activeStoryId) {
                await reader.cancel();
                return;
            }

            buffer += decoder.decode(value, { stream: true });
            const lines = buffer.split("\n");
            buffer = lines.pop(); // Keep incomplete line in buffer

            for (const line of lines) {
                if (!line.startsWith("data: ")) continue;

                const data = JSON.parse(line.slice(6));
                if (generation !== streamGeneration || requestStoryId !== activeStoryId) return;

                switch (data.type) {
                    case "status":
                        showStatus(data.content);
                        break;

                    case "token":
                        if (!bubble) {
                            showStatus("");
                            bubble = createAssistantBubble();
                        }
                        bubble.textContent += data.content;
                        scrollToBottom();
                        persistVisibleChat();
                        break;

                    case "done":
                        showStatus("");
                        break;

                    case "rejected":
                        showStatus("");
                        addMessage("rejected", data.content);
                        break;

                    case "ambiguity":
                        showStatus("");
                        addMessage("rejected", data.content);
                        break;

                    case "error":
                        showStatus("");
                        addMessage("error", data.content);
                        break;

                    case "state_changed":
                        void initializeCharacterMap()?.handleStateChanged(data);
                        break;
                }
            }
        }
    } catch (err) {
        if (err.name === "AbortError" || generation !== streamGeneration) return;
        showStatus("");
        addMessage("error", "Connection failed. Please try again.");
        void initializeCharacterMap()?.recover();
        console.error("Stream error:", err);
    } finally {
        if (generation !== streamGeneration) return;
        streamReader = null;
        streamAbortController = null;
        isStreaming = false;
        btnSend.disabled = !storyReady;
        input.focus();
    }
}


// ---------------------------------------------------------------
// Conversation lifecycle
// ---------------------------------------------------------------

function resetVisibleConversation(message = "Start a new conversation.") {
    streamGeneration += 1;
    streamAbortController?.abort();
    void streamReader?.cancel();
    streamAbortController = null;
    streamReader = null;
    isStreaming = false;
    btnSend.disabled = !storyReady;
    input.value = "";
    resetTextareaHeight();
    showStatus("");
    chat.innerHTML = `<div class="chat__welcome"><p>${message}</p></div>`;
}

async function createFreshConversation({ initial = false } = {}) {
    const previousStoryId = activeStoryId;
    persistVisibleChat();
    activeStoryId = "";
    setStoryReady(false, { busy: true });
    resetVisibleConversation("Starting a new conversation…");

    try {
        const res = await fetch("/new-conversation", { method: "POST" });
        if (!res.ok) throw new Error(`New conversation failed (${res.status}).`);
        const data = await res.json();
        activeStoryId = String(data.story_id);
        storeActiveStoryId(activeStoryId);
        removeStoredChat(activeStoryId);
        resetVisibleConversation(initial
            ? "Start a new conversation."
            : "New conversation started.");
        setStoryReady(true);
        // Do not await optional rendering before enabling the controls.
        void synchronizeCharacterMap(activeStoryId, data.state_changed);
    } catch (err) {
        if (previousStoryId) {
            activeStoryId = previousStoryId;
            storeActiveStoryId(activeStoryId);
            restoreVisibleChat(activeStoryId);
            setStoryReady(true);
        } else {
            setStoryReady(false);
            addMessage("error", "Failed to start a new conversation. Use New Conversation to retry.");
        }
        console.error("New conversation error:", err);
    } finally {
        btnNew.disabled = false;
    }
}

async function newConversation() {
    await createFreshConversation({ initial: false });
}

async function initializeConversationLifecycle({ revalidateOwnership = false } = {}) {
    if (lifecycleStarted && !revalidateOwnership) return;
    lifecycleStarted = true;
    setStoryReady(false, { busy: true });
    removeLegacyStoryId();

    let duplicatedSession = false;
    try {
        duplicatedSession = await claimTabSession();
    } catch (err) {
        console.warn("Tab ownership check failed; using this tab's stored story:", err);
        closeTabChannel();
    }
    const storedStoryId = duplicatedSession ? "" : readStoredStoryId();
    if (!storedStoryId) {
        if (duplicatedSession) {
            activeStoryId = "";
            initializeCharacterMap()?.invalidate?.();
        }
        await createFreshConversation({ initial: true });
        return;
    }

    activeStoryId = storedStoryId;
    restoreVisibleChat(activeStoryId);
    setStoryReady(true);
    btnNew.disabled = false;
    void synchronizeCharacterMap(activeStoryId);
}

async function deleteCurrentStory() {
    if (!confirm("Delete this conversation and its stored characters? This cannot be undone.")) return;
    const storyToDelete = activeStoryId;
    setStoryReady(false, { busy: true });
    resetVisibleConversation("Deleting this conversation…");
    try {
        const res = await fetch("/clear", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ story_id: storyToDelete }),
        });
        if (!res.ok) throw new Error(`Delete failed (${res.status}).`);
        const data = await res.json();
        removeStoredChat(storyToDelete);
        resetVisibleConversation("Conversation deleted. You can start again here or create a new one.");
        setStoryReady(true);
        void synchronizeCharacterMap(storyToDelete, data.state_changed);
    } catch (err) {
        setStoryReady(true);
        addMessage("error", "Failed to delete this conversation.");
        console.error("Delete error:", err);
    } finally {
        btnNew.disabled = false;
    }
}


// ---------------------------------------------------------------
// Character Map modal
// ---------------------------------------------------------------

async function openGraph() {
    if (!modal.open) modal.showModal();
    if (!storyReady || !activeStoryId) {
        showCharacterMapError("Starting a conversation. Try again shortly.");
        return;
    }
    const map = initializeCharacterMap();
    if (!map) {
        showCharacterMapError("Character Map is unavailable. Reload the page to retry.");
        return;
    }
    try {
        await map.open();
    } catch (err) {
        console.error("Character Map failed to open:", err);
        showCharacterMapError("Character Map could not load. Try again.");
    }
}


// ---------------------------------------------------------------
// Auto-resize textarea
// ---------------------------------------------------------------

function autoResize() {
    input.style.height = "auto";
    input.style.height = Math.min(input.scrollHeight, 120) + "px";
}

function resetTextareaHeight() {
    input.style.height = "auto";
}


// ---------------------------------------------------------------
// Event listeners
// ---------------------------------------------------------------

btnSend?.addEventListener("click", sendMessage);

input?.addEventListener("keydown", (e) => {
    if (e.key === "Enter" && !e.shiftKey) {
        e.preventDefault();
        sendMessage();
    }
});

input?.addEventListener("input", autoResize);
btnNew?.addEventListener("click", newConversation);
btnDelete?.addEventListener("click", deleteCurrentStory);
btnGraph?.addEventListener("click", openGraph);
btnClose?.addEventListener("click", () => {
    initializeCharacterMap()?.closeDetail();
    initializeCharacterMap()?.close();
    modal.close();
});

modal?.addEventListener("click", (e) => {
    if (e.target === modal) {
        initializeCharacterMap()?.closeDetail();
        initializeCharacterMap()?.close();
        modal.close();
    }
});

modal?.addEventListener("close", () => {
    initializeCharacterMap()?.closeDetail();
    initializeCharacterMap()?.close();
});

globalThis.addEventListener?.("pagehide", () => {
    persistVisibleChat();
    closeTabChannel();
});

globalThis.addEventListener?.("pageshow", (event) => {
    if (!event.persisted) return;
    void initializeConversationLifecycle({ revalidateOwnership: true });
});

// Register controls before initializing optional dependencies. A failed map
// bundle or blocked browser storage must never disable the chat controls.
initializeCharacterMap();
setStoryReady(false, { busy: true });
document.documentElement.dataset.chatReady = "true";
void initializeConversationLifecycle();
