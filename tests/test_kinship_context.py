"""GraphRAG narrative context should include safe, derived family facts."""

import asyncio
from types import MethodType

from graph.store import GraphStore


def test_versioned_inferred_kinship_enters_answer_context_without_ids():
    store = GraphStore.__new__(GraphStore)

    async def subgraph(_self, event_id, *, story_id, legacy_event_order):
        assert story_id == "default"
        return [
            {"p": {"person_id": "id-kim", "name": "Kim"}, "attributes": [],
             "out_relations": [], "in_relations": []},
            {"p": {"person_id": "id-jin", "name": "Jin"}, "attributes": [],
             "out_relations": [], "in_relations": []},
        ]

    async def inference(_self, event_id, *, story_id):
        return {
            "siblings": [],
            "grandparents": [{"grandparent_id": "id-kim", "grandchild_id": "id-jin"}],
            "uncles_aunts": [], "cousins": [],
        }

    store.get_subgraph_at_event = MethodType(subgraph, store)
    store.infer_family_at_event = MethodType(inference, store)
    text = asyncio.run(store.build_context_string(2, event_id="some-event"))

    assert "Kim is grandparent of Jin" in text
    assert "id-kim" not in text and "id-jin" not in text


def test_inference_not_injected_without_event_reference():
    store = GraphStore.__new__(GraphStore)

    async def legacy(_self, order, story_id):
        return [{"p": {"person_id": "id-kim", "name": "Kim"},
                 "attributes": [], "out_relations": [], "in_relations": []}]

    store.get_subgraph_at_time = MethodType(legacy, store)
    text = asyncio.run(store.build_context_string(0))
    assert "Inferred from" not in text
