import json
import os
import re
from contextlib import aclosing, asynccontextmanager
from dataclasses import asdict
from pathlib import Path
from uuid import uuid4

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, StreamingResponse
from pydantic import BaseModel

from .chat import Session
from .llm import LLM
from .model import Story
from .timeline import visible_family, visible_people

DATA = Path("data")
INDEX = Path(__file__).parent / "templates" / "index.html"
COOKIE = "kg_session"
SESSION_ID = re.compile(r"[0-9a-f]{12}4[0-9a-f]{3}[89ab][0-9a-f]{15}")


@asynccontextmanager
async def lifespan(app: FastAPI):
    DATA.mkdir(exist_ok=True)
    app.state.sessions = {}
    app.state.llm = LLM(api_key=os.environ["OPENAI_API_KEY"])
    try:
        yield
    finally:
        await app.state.llm.client.close()


app = FastAPI(lifespan=lifespan)


@app.middleware("http")
async def session_cookie(request: Request, call_next):
    supplied = request.cookies.get(COOKIE, "")
    sessions = request.app.state.sessions
    sid = supplied
    if not SESSION_ID.fullmatch(sid) or (
        sid not in sessions and not (DATA / f"{sid}.json").is_file()
    ):
        sid = uuid4().hex
    if sid not in sessions:
        path = DATA / f"{sid}.json"
        story = Story.load(path) if path.is_file() else Story.new()
        sessions[sid] = Session(story, str(path), request.app.state.llm)
    request.state.session = sessions[sid]
    response = await call_next(request)
    response.headers["Cache-Control"] = "no-store"
    if supplied != sid:
        response.set_cookie(COOKIE, sid, httponly=True, samesite="lax",
                            secure=request.url.scheme == "https")
    return response


class ChatMessage(BaseModel):
    message: str


@app.get("/")
async def index():
    return FileResponse(INDEX, media_type="text/html")


@app.post("/chat")
async def chat(body: ChatMessage, request: Request):
    async def stream():
        async with aclosing(request.state.session.handle(body.message)) as events:
            async for event in events:
                yield f"data: {json.dumps(event)}\n\n"

    return StreamingResponse(stream(), media_type="text/event-stream")


@app.get("/graph")
async def graph(request: Request):
    story = request.state.session.story
    return {
        "cursor": story.cursor,
        "events": [asdict(event) for event in story.events],
        "nodes": [
            {"id": p.id, "label": p.name or "?", "unnamed": not p.name}
            for p in visible_people(story, story.cursor)
        ],
        "edges": [
            {"from": f.a, "to": f.b, "relation": f.kind}
            for f in visible_family(story, story.cursor)
        ],
    }


@app.post("/reset")
async def reset(request: Request):
    session = request.state.session
    async with session._lock:
        story = Story.new()
        story.save(session.path)
        session.story = story
        session.pending = None
    return {"cursor": story.cursor}
