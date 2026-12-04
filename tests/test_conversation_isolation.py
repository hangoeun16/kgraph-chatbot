import asyncio
import re
from pathlib import Path
from types import SimpleNamespace

from fastapi import Request
from fastapi.testclient import TestClient

import app as app_module
from app import _frontend_asset_version, _public_event, app, index
from memory.manager import MemoryManager
from models.events import StreamEvent, StreamEventType
from pipeline.orchestrator import ChatPipeline, _StoryRuntime


class _NoopLlm:
    async def summarize(self, **_kwargs):
        return ""


class _StoryStateStore:
    def __init__(self):
        self.states = {
            "default": {
                "story_id": "default",
                "active_event_id": None,
                "state_revision": 7,
            }
        }

    async def ensure_story(self, story_id):
        return self.states.setdefault(story_id, {
            "story_id": story_id,
            "active_event_id": None,
            "state_revision": 0,
        })

    async def migrate_timeline_events(self, story_id):
        await self.ensure_story(story_id)
        return {"event_count": 0}

    async def get_timeline_events(self, story_id):
        return []

    async def get_timeline_state(self, story_id):
        return dict(await self.ensure_story(story_id))


def test_new_conversation_gets_empty_memory_without_erasing_old_runtime():
    store = _StoryStateStore()
    llm = _NoopLlm()
    old_memory = MemoryManager(llm, window_size=20)
    old_memory.add_user_turn("Kim and Jim are married")
    old_runtime = _StoryRuntime(
        timeline=SimpleNamespace(),
        applier=SimpleNamespace(),
        memory=old_memory,
        clarifications=SimpleNamespace(),
    )
    pipeline = object.__new__(ChatPipeline)
    pipeline._store = store
    pipeline._llm = llm
    pipeline._story_lock = asyncio.Lock()
    pipeline._story_runtimes = {"default": old_runtime}
    pipeline._active_story_id = "default"

    result = asyncio.run(pipeline.new_conversation())

    assert result["story_id"] != "default"
    assert result["state_changed"].story_id == result["story_id"]
    assert pipeline._memory.turn_count == 0
    assert pipeline._story_runtimes["default"].memory.turn_count == 1
    assert store.states["default"]["state_revision"] == 7


def test_public_chat_events_redact_internal_identifiers():
    identifier = "123e4567-e89b-42d3-a456-426614174000"
    event = StreamEvent(
        type=StreamEventType.REJECTED,
        content=f"Person person:{identifier} failed for {identifier}",
    )

    public = _public_event(event)

    assert identifier not in public.content
    assert "person:" not in public.content.casefold()
    assert "internal reference" in public.content


def test_index_disables_html_caching_and_versions_production_entrypoints():
    request = Request({
        "type": "http",
        "http_version": "1.1",
        "method": "GET",
        "scheme": "http",
        "path": "/",
        "raw_path": b"/",
        "query_string": b"",
        "headers": [],
        "client": ("test", 123),
        "server": ("test", 80),
        "root_path": "",
    })

    response = asyncio.run(index(request))
    body = response.body.decode()
    asset_version = _frontend_asset_version()

    assert response.headers["cache-control"] == "no-store"
    assert f"/static/js/chat.js?v={asset_version}" in body
    assert f"/static/js/character-map.bundle.js?v={asset_version}" in body


def test_index_recomputes_asset_version_after_static_only_change(tmp_path, monkeypatch):
    asset = tmp_path / "entrypoint.js"
    asset.write_text("old entrypoint", encoding="utf-8")
    monkeypatch.setattr(app_module, "_FRONTEND_ASSET_PATHS", (asset,))
    request = Request({
        "type": "http",
        "http_version": "1.1",
        "method": "GET",
        "scheme": "http",
        "path": "/",
        "raw_path": b"/",
        "query_string": b"",
        "headers": [],
        "client": ("test", 123),
        "server": ("test", 80),
        "root_path": "",
    })

    first = asyncio.run(index(request)).body.decode()
    asset.write_text("new entrypoint", encoding="utf-8")
    second = asyncio.run(index(request)).body.decode()

    first_version = re.search(r"/static/js/chat\.js\?v=([a-f0-9]+)", first).group(1)
    second_version = re.search(r"/static/js/chat\.js\?v=([a-f0-9]+)", second).group(1)
    assert first_version != second_version


def test_fastapi_serves_current_template_and_production_javascript():
    client = TestClient(app)

    html_response = client.get("/")
    assert html_response.status_code == 200
    assert html_response.headers["cache-control"] == "no-store"
    html = html_response.text
    for element_id in ("btn-graph", "btn-new", "btn-delete", "graph-modal"):
        assert f'id="{element_id}"' in html

    version = re.search(r"/static/js/chat\.js\?v=([a-f0-9]+)", html).group(1)
    chat_response = client.get(f"/static/js/chat.js?v={version}")
    map_response = client.get(f"/static/js/character-map.bundle.js?v={version}")

    assert chat_response.status_code == 200
    assert map_response.status_code == 200
    assert chat_response.text == Path("static/js/chat.js").read_text()
    assert map_response.content == Path(
        "static/js/character-map.bundle.js",
    ).read_bytes()
    assert 'btnNew?.addEventListener("click", newConversation)' in chat_response.text
    assert 'btnDelete?.addEventListener("click", deleteCurrentStory)' in chat_response.text
    assert 'btnGraph?.addEventListener("click", openGraph)' in chat_response.text
