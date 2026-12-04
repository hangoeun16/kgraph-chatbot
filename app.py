"""FastAPI application for the KGraph chatbot.

Replaces the Flask app with async endpoints and native SSE streaming.
All routes are thin wrappers around the ChatPipeline orchestrator.
"""

import json
import os
import re
from hashlib import sha256
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request, Response
from fastapi.encoders import jsonable_encoder
from fastapi.responses import HTMLResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel

from models.character_map import CharacterMapSnapshot
from models.events import StreamEvent, StreamEventType
from pipeline.orchestrator import ChatPipeline

# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------

def _require_env(key: str) -> str:
    value = os.getenv(key)
    if not value:
        raise RuntimeError(f"Missing required environment variable: {key}")
    return value


# ---------------------------------------------------------------------------
# Application lifespan (startup / shutdown)
# ---------------------------------------------------------------------------

pipeline: ChatPipeline | None = None


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Manage pipeline lifecycle: connect on startup, close on shutdown."""
    global pipeline

    pipeline = ChatPipeline(
        openai_api_key=_require_env("OPENAI_API_KEY"),
        neo4j_uri=os.getenv("NEO4J_URI", "bolt://localhost:7687"),
        neo4j_user=os.getenv("NEO4J_USER", "neo4j"),
        neo4j_password=_require_env("NEO4J_PASSWORD"),
        model=os.getenv("LLM_MODEL", "gpt-4o"),
    )
    await pipeline.start()
    print("Pipeline ready.")

    yield

    await pipeline.shutdown()
    print("Pipeline shut down.")


app = FastAPI(
    title="KGraph Chatbot",
    description="Temporal Knowledge Graph chatbot with narrative memory",
    lifespan=lifespan,
)

templates = Jinja2Templates(directory="templates")
app.mount("/static", StaticFiles(directory="static"), name="static")


_FRONTEND_ASSET_PATHS = (
    Path("static/css/style.css"),
    Path("static/js/character-map.bundle.js"),
    Path("static/js/chat.js"),
)


def _frontend_asset_version() -> str:
    """Fingerprint the browser entrypoints so HTML and JavaScript stay in sync."""
    digest = sha256()
    for path in _FRONTEND_ASSET_PATHS:
        digest.update(path.read_bytes())
    return digest.hexdigest()[:12]


# ---------------------------------------------------------------------------
# Request / Response schemas
# ---------------------------------------------------------------------------

class ChatRequest(BaseModel):
    message: str
    story_id: str = "default"


class StoryRequest(BaseModel):
    story_id: str = "default"


class ClearResponse(BaseModel):
    message: str
    state_changed: StreamEvent


class NewConversationResponse(ClearResponse):
    story_id: str


class GraphDataResponse(BaseModel):
    nodes: list[dict]
    edges: list[dict]


def _character_map_etag(story_id: str, state_revision: int) -> str:
    return f'"character-map:{story_id}:{state_revision}"'


def _if_none_match_matches(value: str | None, etag: str) -> bool:
    if not value:
        return False
    candidates = {candidate.strip() for candidate in value.split(",")}
    return "*" in candidates or etag in candidates or f"W/{etag}" in candidates


# ---------------------------------------------------------------------------
# SSE stream helper
# ---------------------------------------------------------------------------

_UUID_PATTERN = re.compile(
    r"\b[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[1-5][0-9a-fA-F]{3}-"
    r"[89abAB][0-9a-fA-F]{3}-[0-9a-fA-F]{12}\b"
)


def _public_event(event: StreamEvent) -> StreamEvent:
    """Keep internal graph identifiers out of browser-visible prose."""
    if event.type in {
        StreamEventType.TOKEN,
        StreamEventType.REJECTED,
        StreamEventType.AMBIGUITY,
        StreamEventType.ERROR,
    } and event.content:
        content = _UUID_PATTERN.sub("an internal reference", event.content)
        content = re.sub(
            r"\b(?:person|relationship|attribute|event):[A-Za-z0-9_-]+\b",
            "an internal reference",
            content,
            flags=re.IGNORECASE,
        )
        return event.model_copy(update={"content": content})
    return event


async def event_stream(message: str, story_id: str = "default"):
    """Convert pipeline events to SSE format.

    Each event is sent as:
        data: {"type": "status", "content": "Checking timeline..."}\n\n
    """
    kwargs = {} if story_id == "default" else {"story_id": story_id}
    async for raw_event in pipeline.handle_message(message, **kwargs):
        event = _public_event(raw_event)
        data = json.dumps(event.model_dump(mode="json", exclude_none=True))
        yield f"data: {data}\n\n"


# ---------------------------------------------------------------------------
# Routes
# ---------------------------------------------------------------------------

@app.get("/", response_class=HTMLResponse)
async def index(request: Request):
    """Serve the chatbot frontend."""
    return templates.TemplateResponse(
        request,
        "index.html",
        # Compute this per HTML response. Uvicorn's Python reloader does not
        # necessarily restart for static-only changes, and a process-start
        # constant can therefore keep Chrome pinned to an obsolete chat.js.
        {"frontend_asset_version": _frontend_asset_version()},
        headers={"Cache-Control": "no-store"},
    )


@app.post("/chat-stream")
async def chat_stream(body: ChatRequest):
    """Stream chat responses via Server-Sent Events.

    The frontend receives events with these types:
    - status: Natural language progress message (e.g. "Checking timeline...")
    - token: A chunk of the response text
    - done: Response complete
    - rejected: Message blocked (moderation or conflict)
    - ambiguity: A graph mutation needs identity clarification
    - error: Something went wrong
    """
    return StreamingResponse(
        event_stream(body.message, body.story_id),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-store"},
    )


@app.post("/new-conversation", response_model=NewConversationResponse)
async def new_conversation():
    """Create and activate a fresh story without deleting existing data."""
    result = await pipeline.new_conversation()
    return NewConversationResponse(**result)


@app.post("/clear", response_model=ClearResponse)
async def clear_memory(body: StoryRequest | None = None):
    """Explicitly delete the selected story; this is not New Conversation."""
    result = await pipeline.clear_memory((body or StoryRequest()).story_id)
    return ClearResponse(**result)


@app.get("/graph-data", response_model=GraphDataResponse)
async def graph_data(story_id: str = "default"):
    """Get the knowledge graph data for frontend visualization."""
    data = await pipeline.get_graph_data(story_id)
    return GraphDataResponse(**data)


@app.get(
    "/character-map",
    response_model=CharacterMapSnapshot,
    responses={304: {"description": "Character Map has not changed"}},
)
async def character_map(request: Request, story_id: str = "default"):
    """Return one story at its persisted active narrative event."""
    data = await pipeline.get_character_map(story_id)
    snapshot = CharacterMapSnapshot.model_validate(data)
    etag = _character_map_etag(snapshot.story_id, snapshot.state_revision)
    headers = {"ETag": etag, "Cache-Control": "no-cache"}
    if _if_none_match_matches(request.headers.get("if-none-match"), etag):
        return Response(status_code=304, headers=headers)
    return JSONResponse(content=jsonable_encoder(snapshot), headers=headers)


# ---------------------------------------------------------------------------
# Dev server entry point
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    import uvicorn

    port = int(os.getenv("PORT", "8000"))
    print(f"Starting server at http://127.0.0.1:{port}")
    uvicorn.run("app:app", host="127.0.0.1", port=port, reload=True)
